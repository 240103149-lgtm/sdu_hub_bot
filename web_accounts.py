"""Website account sessions and the authenticated My week API.

Sessions use encrypted, HttpOnly cookies so Vercel cold starts do not erase
them. Passwords and OTPs are never returned to the browser. A password is kept
only when the student ticks "Remember me", and then only encrypted with a key
that lives in their own browser (vault.py), so the team cannot read it.
The test account (demo_account.py) never contacts MySDU or Moodle.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import os
import time
from datetime import date, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

import core
import demo_account
import grade
import moodle
import portal_schedule
import rooms
import saved_schedule
import vault

router = APIRouter(prefix="/api/me")
SESSION_TTL = 8 * 3600
PENDING_TTL = 600
STUDENT_TTL = 180 * 86400  # which student this browser belongs to: finds the saved timetable
PREFIX = "sdu_web_"


def _cipher() -> Fernet:
    secret = (os.getenv("WEB_SESSION_SECRET") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not secret:
        raise HTTPException(503, detail="accounts_not_configured")
    key = hashlib.sha256(b"SDU-Hub-website-sessions-v1\0" + secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _ttl(account: str) -> int:
    return {"pending": PENDING_TTL, "student": STUDENT_TTL, "vault": vault.TTL}.get(account, SESSION_TTL)


def read_session(request: Request, account: str) -> dict:
    token = request.cookies.get(PREFIX + account, "")
    if not token or len(token) > 3800:
        return {}
    try:
        raw = _cipher().decrypt(token.encode(), ttl=_ttl(account))
        data = json.loads(raw)
        return data["session"] if data.get("account") == account and isinstance(data.get("session"), dict) else {}
    except (InvalidToken, ValueError, KeyError, TypeError):
        return {}


def write_session(response: Response, request: Request, account: str, session: dict):
    token = _cipher().encrypt(json.dumps({"account": account, "session": session}, separators=(",", ":")).encode()).decode()
    if len(token) > 3800:
        raise HTTPException(503, detail="session_too_large")
    response.set_cookie(PREFIX + account, token, max_age=_ttl(account),
                        httponly=True, secure=bool(os.getenv("VERCEL")) or request.url.scheme == "https",
                        samesite="strict", path="/api/me")


def clear_session(response: Response, account: str):
    response.delete_cookie(PREFIX + account, path="/api/me")


def same_origin(request: Request):
    if request.headers.get("x-sdu-hub") != "1":
        raise HTTPException(403, detail="invalid_origin")
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.url.netloc:
        raise HTTPException(403, detail="invalid_origin")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, detail="invalid_origin")


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: SecretStr = Field(min_length=1, max_length=1024)
    remember: bool = False  # "Remember me on this device" (vault.py)


class Code(BaseModel):
    code: SecretStr = Field(min_length=4, max_length=16)


class Disconnect(BaseModel):
    account: Literal["mysdu", "moodle"]


def _pending(login) -> dict:
    form = login._code_form
    if form is None:
        raise HTTPException(502, detail="unexpected_page")
    # Reconstruct only the form controls needed by the existing login client.
    # Password fields or hidden password values are never serialized.
    inputs = []
    for item in form.find_all("input"):
        name = str(item.get("name") or "")
        if not name or "pass" in name.casefold() or "pwd" in name.casefold() or item.get("type") == "password":
            continue
        attributes = {key: str(item.get(key) or "") for key in ("name", "type", "id", "value", "placeholder", "autocomplete")}
        if attributes["type"] in ("text", "number", "tel", "email", ""):
            attributes["value"] = ""
        inputs.append("<input " + " ".join(f'{key}="{html.escape(value, quote=True)}"' for key, value in attributes.items()) + ">")
    serialized = '<form method="' + html.escape(form.get("method") or "get", quote=True) + '" action="' + html.escape(form.get("action") or "", quote=True) + '">' + "".join(inputs) + "</form>"
    return {"cookies": login.cookies(), "form": serialized, "url": login._code_url}


# US7 on the website too: wrong passwords per account, shared with the bot's
# sign-in through Redis (login_guard.*_shared). Without Redis this table is
# the instance's own.
_FAILURES: dict = {}


async def check_not_locked(system: str, account: str) -> None:
    """429 while the account's sign-in is locked; MySDU/Moodle are not contacted."""
    import login_guard

    seconds = await login_guard.locked_for_shared(_FAILURES, system, account)
    if seconds:
        raise HTTPException(429, detail="account_locked", headers={"Retry-After": str(max(1, int(seconds)))})


async def bad_password(system: str, account: str) -> HTTPException:
    """Count one wrong password; the error to send (locked once none are left)."""
    import login_guard

    if await login_guard.record_failure_shared(_FAILURES, system, account):
        return HTTPException(401, detail="bad_credentials")
    return HTTPException(429, detail="account_locked", headers={"Retry-After": str(int(login_guard.LOCK_SECONDS))})


async def good_password(system: str, account: str) -> None:
    import login_guard

    await login_guard.record_success_shared(_FAILURES, system, account)


def remember_student(response: Response, request: Request, student_id: str | None, cookies: dict):
    """The MySDU session, and (for the saved timetable) which student it is."""
    session = {"cookies": cookies}
    if student_id and core.valid_student_id(student_id):
        session["student_id"] = student_id
        write_session(response, request, "student", {"student_id": student_id})
    write_session(response, request, "mysdu", session)


# ------------------------------------------------- remembered sign-ins ----

def _device(request: Request) -> dict | None:
    device = read_session(request, "vault")
    return device if vault.valid(device) else None


async def remember_login(request: Request, response: Response, account: str, username: str, password: str) -> bool:
    """Keep the password for this browser only (vault.py); True if it was kept."""
    device = _device(request) or vault.new_device()
    if not await vault.save(device, account, username, password):
        return False
    write_session(response, request, "vault", device)
    return True


async def forget_login(request: Request, account: str | None = None) -> None:
    await vault.forget(_device(request), account)


async def restore_mysdu(request: Request, response: Response) -> tuple[dict, str | None]:
    """Sign in to MySDU again with the remembered password: (session, problem).

    problem: None, "code_required" (MySDU e-mailed a code: the site asks only
    for it), "expired" (the password changed: forgotten) or "unavailable"."""
    device = _device(request)
    if device is None:
        return {}, None
    if read_session(request, "pending"):
        return {}, "code_required"  # a code was already sent; do not send another
    remembered = await vault.load(device, "mysdu")
    if not remembered:
        return {}, None
    username, password = remembered
    login = grade.PortalLogin()
    try:
        if await login.submit_credentials(username, password):
            write_session(response, request, "pending", {**_pending(login), "student_id": username})
            return {}, "code_required"
        cookies = login.cookies()
        if not cookies:
            return {}, "unavailable"
        remember_student(response, request, username, cookies)
        await vault.save(device, "mysdu", username, password)  # another 180 days
        return {"cookies": cookies, "student_id": username}, None
    except grade.PortalError as exc:
        if exc.key == "bad_credentials":
            await vault.forget(device, "mysdu")
            return {}, "expired"
        return {}, "unavailable"
    except HTTPException:
        return {}, "unavailable"
    finally:
        await login.close()


async def restore_moodle(request: Request, response: Response) -> dict:
    """Sign in to Moodle again with the remembered password, or {}."""
    device = _device(request)
    remembered = await vault.load(device, "moodle") if device else None
    if not remembered:
        return {}
    try:
        session = await moodle.login(*remembered)
    except moodle.MoodleError as exc:
        if exc.key == "bad_credentials":
            await vault.forget(device, "moodle")
        return {}
    write_session(response, request, "moodle", session)
    await vault.save(device, "moodle", *remembered)
    return session


async def _keep_or_forget(request: Request, response: Response, account: str, body: Credentials) -> bool:
    if body.remember:
        return await remember_login(request, response, account, body.username.strip(), body.password.get_secret_value())
    await forget_login(request, account)
    return False


async def _demo_sign_in(body: Credentials, request: Request, response: Response, account: str) -> dict | None:
    """The test account: a sample-data session, nothing sent to MySDU or Moodle."""
    if not demo_account.is_demo_id(body.username):
        return None
    system = "portal" if account == "mysdu" else "moodle"
    if not demo_account.matches(body.username, body.password.get_secret_value()):
        raise await bad_password(system, body.username.strip())
    await good_password(system, body.username.strip())
    write_session(response, request, account, demo_account.session())
    if account == "mysdu":
        clear_session(response, "pending")
    return {"status": "connected", "demo": True}


@router.post("/demo")
async def demo_login(request: Request, response: Response):
    """"Use the test account" on My calendar: MySDU and Moodle as the test account in
    one tap (sample data only, nothing sent to the university). Off with the account."""
    same_origin(request)
    _cipher()
    if not demo_account.credentials():
        raise HTTPException(404, detail="demo_off")
    for account in ("mysdu", "moodle"):
        write_session(response, request, account, demo_account.session())
    clear_session(response, "pending")
    return {"status": "connected", "demo": True}


@router.post("/mysdu/login")
async def portal_login(body: Credentials, request: Request, response: Response):
    same_origin(request)
    _cipher()  # Fail before sending credentials if sessions cannot be retained.
    if not core.valid_student_id(body.username):
        raise HTTPException(422, detail="invalid_student_id")
    await check_not_locked("portal", body.username.strip())
    demo = await _demo_sign_in(body, request, response, "mysdu")
    if demo:
        return demo
    login = grade.PortalLogin()
    try:
        try:
            needs_code = await login.submit_credentials(body.username.strip(), body.password.get_secret_value())
        except grade.PortalError as exc:
            if exc.key == "bad_credentials":
                raise await bad_password("portal", body.username.strip()) from None
            raise
        await good_password("portal", body.username.strip())
        remembered = await _keep_or_forget(request, response, "mysdu", body)
        if needs_code:
            write_session(response, request, "pending", {**_pending(login), "student_id": body.username.strip()})
            return {"status": "code_required", **({"remembered": True} if remembered else {})}
        cookies = login.cookies()
        if not cookies:
            raise grade.PortalError("unexpected_page")
        remember_student(response, request, body.username.strip(), cookies)
        clear_session(response, "pending")
        return {"status": "connected", **({"remembered": True} if remembered else {})}
    except grade.PortalError as exc:
        raise HTTPException(401 if exc.key == "bad_credentials" else 502, detail=exc.key) from None
    finally:
        await login.close()


@router.post("/mysdu/code")
async def portal_code(body: Code, request: Request, response: Response):
    same_origin(request)
    pending = read_session(request, "pending")
    if not pending:
        raise HTTPException(401, detail="session_expired")
    login = grade.PortalLogin()
    try:
        for name, value in pending["cookies"].items():
            login.client.cookies.set(name, value, domain=urlsplit(grade.PORTAL_BASE).hostname, path="/")
        login._code_form = grade._soup(pending["form"]).find("form")
        login._code_url = pending["url"]
        await login.submit_code(body.code.get_secret_value().strip())
        remember_student(response, request, pending.get("student_id"), login.cookies())
        clear_session(response, "pending")
        return {"status": "connected"}
    except grade.PortalError as exc:
        raise HTTPException(401 if exc.key in ("bad_code", "session_lost") else 502, detail=exc.key) from None
    finally:
        await login.close()


@router.post("/moodle/login")
async def moodle_login(body: Credentials, request: Request, response: Response):
    same_origin(request)
    _cipher()
    if not core.valid_student_id(body.username):  # the Moodle username is the student number
        raise HTTPException(422, detail="invalid_student_id")
    await check_not_locked("moodle", body.username.strip())
    demo = await _demo_sign_in(body, request, response, "moodle")
    if demo:
        return demo
    try:
        session = await moodle.login(body.username.strip(), body.password.get_secret_value())
    except moodle.MoodleError as exc:
        if exc.key == "bad_credentials":
            raise await bad_password("moodle", body.username.strip()) from None
        raise HTTPException(502, detail=exc.key) from None
    await good_password("moodle", body.username.strip())
    write_session(response, request, "moodle", session)
    remembered = await _keep_or_forget(request, response, "moodle", body)
    return {"status": "connected", **({"remembered": True} if remembered else {})}


TELEGRAM_AUTH_MAX_AGE = 3600  # seconds; Telegram signs initData when the mini app opens


class TelegramAuth(BaseModel):
    init_data: SecretStr = Field(min_length=1, max_length=4096)


def telegram_user_id(init_data: str, bot_token: str, now: float | None = None) -> int | None:
    """The Telegram user who opened the mini app, or None if initData is not genuine.

    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
    secret = HMAC-SHA256(key="WebAppData", msg=bot_token); the hash is
    HMAC-SHA256(key=secret, msg=sorted "key=value" lines without "hash")."""
    if not bot_token:
        return None
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = fields.pop("hash", "")
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not received or not hmac.compare_digest(expected, received):
        return None
    try:
        signed_at = int(fields.get("auth_date", "0"))
        user = json.loads(fields.get("user", ""))
        user_id = int(user["id"])
    except (ValueError, TypeError, KeyError):
        return None
    if abs((now or time.time()) - signed_at) > TELEGRAM_AUTH_MAX_AGE or user_id <= 0:
        return None
    return user_id


@router.post("/telegram")
async def telegram_sign_in(body: TelegramAuth, request: Request, response: Response):
    """Inside the Telegram mini app: reuse the MySDU and Moodle sign-ins the
    student already made in the bot, so the site does not ask again."""
    same_origin(request)
    _cipher()
    user_id = telegram_user_id(body.init_data.get_secret_value(), (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip())
    if user_id is None:
        raise HTTPException(401, detail="invalid_telegram_data")
    import bot_store
    store = bot_store.current()
    if store is None:
        raise HTTPException(503, detail="bot_state_not_configured")
    try:
        record = await store.load_user(user_id) or {}
    except bot_store.StoreError:
        raise HTTPException(502, detail="bot_state_unavailable") from None
    # The help desk answers a website message from the mini app in the bot.
    write_session(response, request, "telegram", {"user_id": user_id})
    # A sign-in made on the site itself is kept; only missing ones come from the bot.
    linked = {"mysdu": bool(read_session(request, "mysdu")), "moodle": bool(read_session(request, "moodle"))}
    portal = record.get("portal")
    if not linked["mysdu"] and isinstance(portal, dict) and isinstance(portal.get("cookies"), dict) and portal["cookies"]:
        remember_student(response, request, str(portal.get("student_id") or ""), portal["cookies"])
        linked["mysdu"] = True
    session = record.get("moodle")
    if not linked["moodle"] and isinstance(session, dict) and session:
        write_session(response, request, "moodle", session)
        linked["moodle"] = True
    return linked


@router.post("/disconnect")
async def disconnect(body: Disconnect, request: Request, response: Response):
    same_origin(request)
    clear_session(response, body.account)
    await forget_login(request, body.account)
    if body.account == "mysdu":
        student = read_session(request, "student").get("student_id") or read_session(request, "mysdu").get("student_id")
        await saved_schedule.forget(student)
        clear_session(response, "student")
        import sdu_oauth
        await sdu_oauth.disconnect(request, response)
        clear_session(response, "pending")
    return {"status": "disconnected"}


@router.get("/week")
async def my_week(request: Request, response: Response, week: date | None = None):
    today = datetime.now(rooms.CAMPUS_TZ).date()
    first = week or today
    if abs((first - today).days) > 732:
        raise HTTPException(422, detail="invalid_week")
    first -= timedelta(days=first.weekday())
    last = first + timedelta(days=7)
    start = datetime.combine(first, datetime.min.time(), tzinfo=rooms.CAMPUS_TZ)
    finish = datetime.combine(last, datetime.min.time(), tzinfo=rooms.CAMPUS_TZ)
    portal, linked_moodle = read_session(request, "mysdu"), read_session(request, "moodle")

    async def schedule():
        if not portal:
            return {"status": "disconnected", "items": []}
        try:
            items = await portal_classes(portal)
            dated = [{**item, "date": (first + timedelta(days=rooms.DAYS.index(item["day"]))).isoformat()} for item in items
                     if teaching_day(first + timedelta(days=rooms.DAYS.index(item["day"])))]
            return {"status": "ready", "items": dated, "synced_at": datetime.now(rooms.CAMPUS_TZ).isoformat()}
        except grade.PortalError as exc:
            if exc.key == "session_expired":
                clear_session(response, "mysdu")
            status = {"session_expired": "expired", "two_factor_required": "code_required"}.get(exc.key, "unavailable")
            return {"status": status, "error": exc.key, "items": []}

    async def deadlines():
        if not linked_moodle:
            return {"status": "disconnected", "items": []}
        try:
            items = (demo_account.deadlines() if demo_account.is_demo(linked_moodle) else
                     await moodle.fetch_deadlines(linked_moodle, window=(int(start.timestamp()), int(finish.timestamp()) - 1)))
            return {"status": "ready", "synced_at": datetime.now(rooms.CAMPUS_TZ).isoformat(), "items": [
                {"course": item.course, "title": item.title,
                 "due": datetime.fromtimestamp(item.due, rooms.CAMPUS_TZ).isoformat(), "source": "moodle"}
                for item in items if start.timestamp() <= item.due < finish.timestamp()
                and item.kind.lower() in ("", "due", "close")]}
        except moodle.MoodleError as exc:
            if exc.key == "session_expired":
                clear_session(response, "moodle")
            return {"status": "expired" if exc.key == "session_expired" else "unavailable", "items": []}

    mysdu, tasks = await asyncio.gather(schedule(), deadlines())
    return {"week_start": first.isoformat(), "week_end": (last - timedelta(days=1)).isoformat(),
            "today": today.isoformat(), "timezone": "Asia/Almaty", "mysdu": mysdu, "moodle": tasks}


def teaching_day(day: date) -> bool:
    """Classes take place on this date: a teaching day of the academic calendar
    (data/teaching_terms.json, the same dates the class reminders use)."""
    import student_schedule
    try:
        return student_schedule.active(day)
    except (OSError, ValueError, KeyError):
        return True  # unknown term dates: show the timetable as the portal gives it


async def portal_session(request):
    """The student's own MySDU session from the direct my.sdu.edu.kz sign-in.

    Connections through the third-party SDU Platform provider (sdu_oauth) are
    no longer used for data; /api/me/disconnect still revokes an old one."""
    return read_session(request, 'mysdu')


async def portal_classes(session):
    if demo_account.is_demo(session):
        return demo_account.timetable()
    if session.get('mode') == 'oauth':
        import sdu_oauth
        return await sdu_oauth.schedule(session)
    return await portal_schedule.fetch_schedule(session.get('cookies') or {})


async def portal_grades(session):
    if demo_account.is_demo(session):
        return demo_account.transcript()
    if session.get('mode') == 'oauth':
        import sdu_oauth
        return await sdu_oauth.transcript(session)
    return await grade.fetch_transcript(session.get('cookies') or {})


@router.get('/month')
async def my_month(request: Request, response: Response, month: date | None = None):
    """A full calendar month; sources fail independently and completion is explicit."""
    import calendar
    today = datetime.now(rooms.CAMPUS_TZ).date()
    first = (month or today).replace(day=1)
    if not 2000 <= first.year <= 2100 or abs((first - today).days) > 732:
        raise HTTPException(422, detail='invalid_month')
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    linked_moodle = read_session(request, 'moodle')

    def dated(rows):
        items = []
        for offset in range(last.day):
            day = first + timedelta(days=offset)
            if not teaching_day(day):
                continue  # the weekly timetable does not repeat outside the semester
            items += [{**row, 'date': day.isoformat()} for row in rows if row['day'] == rooms.DAYS[day.weekday()]]
        return items

    async def saved_copy(result, student):
        """When MySDU cannot be read: the last timetable saved for this student."""
        saved = await saved_schedule.load(student)
        if saved and saved['items']:
            result.update(items=dated(saved['items']),
                          saved_at=datetime.fromtimestamp(saved['saved_at'], rooms.CAMPUS_TZ).isoformat())
        return result

    async def classes():
        portal = await portal_session(request)
        student = portal.get('student_id') or read_session(request, 'student').get('student_id')
        try:
            if not portal:
                # "Remember me": sign in again with the password kept for this browser.
                portal, problem = await restore_mysdu(request, response)
                student = portal.get('student_id') or student
                if problem:
                    reason = {'code_required': 'two_factor_required', 'expired': 'session_expired'}.get(problem, 'unavailable')
                    status = {'code_required': 'code_required', 'expired': 'expired'}.get(problem, 'unavailable')
                    return await saved_copy({'status': status, 'error': reason, 'items': [], 'remembered': problem == 'code_required'}, student)
            if not portal:
                if student:  # signed out by an expired session, not by the student
                    return await saved_copy({'status': 'expired', 'error': 'session_expired', 'items': []}, student)
                return {'status': 'disconnected', 'items': []}
            rows = await portal_classes(portal)
            if demo_account.is_demo(portal):
                return {'status': 'ready', 'demo': True, 'items': dated(rows), 'synced_at': datetime.now(rooms.CAMPUS_TZ).isoformat()}
            await saved_schedule.save(student, rows)
            return {'status': 'ready', 'items': dated(rows), 'synced_at': datetime.now(rooms.CAMPUS_TZ).isoformat(),
                    'remembered': bool(await vault.load(_device(request), 'mysdu'))}
        except (grade.PortalError, HTTPException) as exc:
            reason = exc.key if isinstance(exc, grade.PortalError) else str(exc.detail)
            if reason == 'session_expired':
                clear_session(response, 'mysdu')
            status = {'session_expired': 'expired', 'two_factor_required': 'code_required', 'permission_denied': 'permission_required', 'oauth_storage_not_configured': 'not_configured'}.get(reason, 'unavailable')
            return await saved_copy({'status': status, 'error': reason, 'items': []}, student)

    async def tasks():
        nonlocal linked_moodle
        if not linked_moodle:
            linked_moodle = await restore_moodle(request, response)
        if not linked_moodle:
            return {'status': 'disconnected', 'items': []}
        try:
            demo = demo_account.is_demo(linked_moodle)
            rows = demo_account.month(first.year, first.month) if demo else await moodle.fetch_month(linked_moodle, first.year, first.month)
            items = []
            for row in rows:
                due = datetime.fromtimestamp(row.due, rooms.CAMPUS_TZ)
                if first <= due.date() <= last:
                    items.append({'id': row.event_id, 'course': row.course, 'title': row.title,
                                  'due': due.isoformat(), 'source': 'moodle', 'kind': row.kind,
                                  'completed': row.completed, 'url': row.url})
            remembered = False if demo else bool(await vault.load(_device(request), 'moodle'))
            return {'status': 'ready', 'items': items, 'synced_at': datetime.now(rooms.CAMPUS_TZ).isoformat(),
                    'demo': demo, 'remembered': remembered}
        except moodle.MoodleError as exc:
            if exc.key == 'session_expired':
                clear_session(response, 'moodle')
            return {'status': 'expired' if exc.key == 'session_expired' else 'unavailable',
                    'error': exc.key, 'items': []}

    mysdu, tasks = await asyncio.gather(classes(), tasks())
    return {'month_start': first.isoformat(), 'month_end': last.isoformat(), 'today': today.isoformat(),
            'timezone': 'Asia/Almaty', 'mysdu': mysdu, 'moodle': tasks}
