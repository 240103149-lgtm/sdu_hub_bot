"""Class (15 min) and Moodle deadline (12 h) reminders, and new university
announcements for students subscribed to them (announcements.py).

Two ways to run the check:

* A persistent host (python bot.py, or uvicorn with TELEGRAM_MODE=webhook
  outside Vercel): install() adds a job that runs tick() every minute.
* Vercel: no process stays alive, so /api/cron/reminders runs durable_tick()
  each time it is called (.github/workflows/reminders.yml, every 5 minutes).
  It reads the students' records from Redis (bot_store); without Redis the
  endpoint does nothing and /notify says delivery is paused.

With Redis every reminder is claimed there before it is sent, so two checks
running at once (a tick and an "enable" click) never send it twice.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import os
import random
import time
import weakref
from datetime import datetime
from types import SimpleNamespace

from telegram.error import Forbidden, TelegramError

import bot_store
import core
import demo_account
import i18n
import moodle
import reminder_demo
import rooms
import saved_schedule
import student_schedule
import grade
import portal_schedule

log = logging.getLogger(__name__)
_limit = asyncio.Semaphore(5)
_user_locks = weakref.WeakKeyDictionary()
TICK_BUDGET = 40  # seconds one scheduled check may spend; the rest waits for the next


# Lead times the student can choose (several at once). The defaults keep the
# original reminder keys, so nothing is sent twice after an update.
CLASS_LEADS = (5, 10, 15, 30, 60)       # minutes before a class
DEADLINE_LEADS = (1, 3, 6, 12, 24, 48)  # hours before a Moodle deadline
DEFAULT_LEADS = {"class": (15,), "deadline": (12,)}
STALE_SCHEDULE = 7 * 86400   # during an outage the last timetable is used this long
OUTAGE_NOTICE = 10 * 60      # a portal outage is announced once it lasts this long
WATCH_FOR = 86400            # "tell me when MySDU works again" expires after a day


def leads(data, kind: str) -> list[int]:
    """The student's chosen lead times for "class" (minutes) or "deadline" (hours)."""
    allowed = CLASS_LEADS if kind == "class" else DEADLINE_LEADS
    chosen = sorted({int(v) for v in data.get(f"{kind}_leads") or [] if str(v).isdigit() and int(v) in allowed})
    return chosen or list(DEFAULT_LEADS[kind])


def due_lead(remaining: float, chosen: list[int], unit: int) -> tuple[int | None, list[int]]:
    """The lead time whose reminder is due now, and the larger ones already
    passed (they are marked as sent, so enabling late sends one message)."""
    due = [lead for lead in chosen if 0 < remaining <= lead * unit]
    if not due:
        return None, []
    return min(due), [lead for lead in due if lead != min(due)]


def session_ended(data, stamp: int | None = None) -> None:
    """MySDU ended the saved session (not a sign-out): forget the session, but keep
    reminding from the saved timetable (saved_schedule, at most STALE_SCHEDULE old)
    until the student signs in again. No password is kept for this."""
    portal = data.pop("portal", None) or {}
    data.pop("personal_schedule_cache", None)
    if portal.get("student_id"):
        data["portal_expired"] = {"student_id": str(portal["student_id"]),
                                  "since": int(time.time() if stamp is None else stamp)}


async def expired_classes(data, stamp: int) -> list:
    """Classes after the session ended: the saved timetable while it is recent."""
    expired = data.get("portal_expired")
    if not expired:
        return []
    if stamp - int(expired.get("since") or 0) > STALE_SCHEDULE:
        data.pop("portal_expired", None)
        return []
    try:
        return await saved_classes(expired)
    except (bot_store.StoreError, OSError, ValueError, KeyError):
        log.warning("Class reminders skipped: the saved timetable is unavailable")
        return []


def watch_portal(data) -> None:
    """MySDU failed during a student's request: tell them when it works again."""
    data["portal_watch"] = int(time.time())


def enabled(data, key):
    """Account linking alone does not subscribe a student to notifications."""
    return bool(data.get(key, False))


def _turned_off() -> bool:
    return os.getenv("REMINDERS_ENABLED", "on").strip().lower() == "off"


async def delivery_paused() -> bool:
    """True when nothing will send a reminder later, whatever the buttons say.

    A persistent host runs the minute job (install() fails loudly without it).
    On Vercel delivery needs Redis and a recent scheduled check.
    """
    if _turned_off():
        return True
    if not os.getenv("VERCEL"):
        return False
    store = bot_store.current()
    if store is None:
        return True
    try:
        last = await store.last_heartbeat()
    except bot_store.StoreError:
        return True
    return last is None or time.time() - last > bot_store.HEARTBEAT_FRESH


def _session_tag(session) -> str:
    """A short fingerprint of one linked session (never the session itself)."""
    raw = repr(sorted((session.get("cookies") or {}).items())) + str(session.get("token") or "")
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


async def check_now(app, user_id):
    """Catch up within the current window as soon as a student enables delivery."""
    if _turned_off():
        return
    await check_user(app, user_id, datetime.now(rooms.CAMPUS_TZ))
    await app.update_persistence()


async def personal_classes(data):
    portal = data.get("portal")
    if not portal:
        return []
    signature = hashlib.sha256(repr((portal.get("student_id"), sorted((portal.get("cookies") or {}).items()))).encode()).hexdigest()
    cache = data.get("personal_schedule_cache", {})
    if cache.get("session") == signature and 0 <= time.time() - cache.get("fetched", 0) < 900:
        return cache["items"]
    portal.setdefault("cookies", {})
    async with _limit:
        # fetch_schedule writes a renewed session cookie back into portal["cookies"],
        # so the saved session stays the live one.
        items = await portal_schedule.fetch_schedule(portal["cookies"])
    if data.get("portal") != portal:
        return []
    signature = hashlib.sha256(repr((portal.get("student_id"), sorted(portal["cookies"].items()))).encode()).hexdigest()
    data["personal_schedule_cache"] = {"session": signature, "fetched": time.time(), "items": items}
    await saved_schedule.save(portal.get("student_id"), items)  # the website reads it too
    return items


def stale_classes(data, portal) -> list:
    """The last timetable of this same session, for reminders during an outage."""
    signature = hashlib.sha256(repr((portal.get("student_id"), sorted((portal.get("cookies") or {}).items()))).encode()).hexdigest()
    cache = data.get("personal_schedule_cache", {})
    if cache.get("session") == signature and 0 <= time.time() - cache.get("fetched", 0) < STALE_SCHEDULE:
        return cache["items"]
    return []


async def saved_classes(portal) -> list:
    """The timetable saved in Redis (by the bot or the website), for reminders
    during an outage: only one read in the last STALE_SCHEDULE. An older one may
    be from another semester, and a reminder for a class that is not there any
    more is worse than none."""
    saved = await saved_schedule.load(portal.get("student_id"))
    if saved and 0 <= time.time() - saved["saved_at"] < STALE_SCHEDULE:
        return saved["items"]
    return []


def _lead_key(base: str, lead: int, kind: str) -> str:
    return base if lead in DEFAULT_LEADS[kind] else f"{base}:{lead}"


_calendar_warned: set = set()  # days on which the "calendar ran out" warning was logged


def upcoming_personal(items, now, chosen=(15,), any_day=False):
    # Classes only on teaching days of the academic calendar (data/teaching_terms.json);
    # the test account's sample timetable (any_day) runs every week, so it can be tried any time.
    if not any_day and not student_schedule.active(now.date()):
        last = student_schedule.last_teaching_day()
        if (last is None or now.date() > last) and now.date() not in _calendar_warned:
            _calendar_warned.add(now.date())
            log.warning("No class reminders: data/teaching_terms.json ends on %s; add the next term", last)
        return []
    result = []
    for item in items:
        if item["day"] != rooms.DAYS[now.weekday()]:
            continue
        hour, minute = map(int, item["start"].split(":"))
        moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        lead, passed = due_lead((moment - now).total_seconds(), list(chosen), 60)
        if lead is not None:
            identity = f"{item['course']}|{item.get('section', '')}|{moment.isoformat()}"
            base = "class:portal:" + hashlib.sha256(identity.encode()).hexdigest()
            result.append({**item, "key": _lead_key(base, lead, "class"), "at": int(moment.timestamp()),
                           "skip": [_lead_key(base, other, "class") for other in passed]})
    return result


def deadline_key(item: moodle.Deadline) -> str:
    raw = f"{item.course}|{item.title}|{item.due}|{item.url}"
    return "deadline:" + hashlib.sha256(raw.encode()).hexdigest()


def _class_text(labels, title: str, start: str, room: str) -> str:
    return labels["class_message"].format(course=title, time=start, room=room or labels["tbc"])


def _deadline_text(labels, course: str, title: str, due: int, stamp: int) -> str:
    hours, minutes = divmod(max(1, (due - stamp) // 60), 60)
    return labels["deadline_message"].format(
        course=course, title=title, due=f"{datetime.fromtimestamp(due, rooms.CAMPUS_TZ):%d.%m.%Y %H:%M}",
        hours=hours, minutes=minutes)


def _test_messages(data, labels, lang: str, stamp: int) -> list[tuple]:
    """The due reminders of a test account's running test (reminder_demo.py). What is
    remembered as the event time is when they were sent: /test shows it."""
    messages = []
    for item in reminder_demo.due(data, stamp, lang):
        if item["kind"] == "class":
            text = _class_text(labels, item["title"], item["start"], item["room"])
        else:
            text = _deadline_text(labels, item["course"], item["title"], item["at"], stamp)
        messages.append((item["key"], stamp, text, item["key"]))
    return messages


def _user_lock(user_id: int) -> asyncio.Lock:
    # A settings click and the minute job can overlap; serialize one student's
    # fetch/send/persist decisions so they cannot send the same event twice.
    locks = _user_locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(user_id, asyncio.Lock())


async def check_user(app, user_id: int, now: datetime) -> None:
    async with _user_lock(user_id):
        await _check_user(app, user_id, now)


async def check_test(app, user_id: int, now: datetime) -> None:
    """Right after /test: send the test reminders that are due, and nothing else."""
    if _turned_off():
        return
    async with _user_lock(user_id):
        data = app.user_data[user_id]
        lang = core.normalize_lang(data.get("lang", "en"))
        await _deliver(app, user_id, now, _test_messages(
            data, i18n.section(lang, "notifications"), lang, int(now.timestamp())))
    await app.update_persistence()


async def _check_user(app, user_id: int, now: datetime) -> None:
    data = app.user_data[user_id]
    if data.get("reminders_blocked"):
        return
    lang = core.normalize_lang(data.get("lang", "en"))
    labels = i18n.section(lang, "notifications")
    stamp = int(now.timestamp())
    sent = data.setdefault("reminders_sent", {})
    for key in list(sent):
        if sent[key] < stamp - 86400:
            del sent[key]
    messages = _test_messages(data, labels, lang, stamp)
    skipped = {}  # larger lead times already passed: remembered as sent, not sent
    portal = data.get("portal")
    if portal:
        data.pop("portal_expired", None)  # signed in again
    portal_ok = None  # True: MySDU answered; False: it failed (an outage)
    source = portal  # the session the class reminders come from (None: the saved timetable)
    if enabled(data, "class_notifications") and not portal and data.get("portal_expired"):
        raw = await expired_classes(data, stamp)
        try:
            for item in upcoming_personal(raw, now, leads(data, "class")):
                messages.append((item["key"], item["at"], _class_text(
                    labels, item["title"], item["start"], item["room"]), item["key"]))
                skipped.update({key: item["at"] for key in item["skip"]})
        except (rooms.ScheduleError, OSError, ValueError, KeyError):
            log.warning("Class reminders skipped: timetable unavailable")
    if enabled(data, "class_notifications") and portal:
        raw = []
        try:
            raw = await personal_classes(data)
            portal_ok = True
        except grade.PortalError as exc:
            if exc.key in ("session_expired", "two_factor_required") and data.get("portal") == portal:
                after_outage = data.pop("portal_down_notified", None)
                data.pop("portal_down_since", None)
                session_ended(data, stamp)
                source = None  # the reminders below come from the saved timetable, without a session
                raw = await expired_classes(data, stamp)
                text = (labels["portal_two_factor_required"] if exc.key == "two_factor_required"
                        else labels["portal_back_relink"] if after_outage else labels["portal_expired"])
                messages.append(("portal:expired", stamp, text, "portal:expired:" + _session_tag(portal)))
            elif exc.key not in ("session_expired", "two_factor_required"):
                portal_ok = False
                # Reminders keep coming from the last timetable: this session's, else the saved one.
                raw = stale_classes(data, portal) or await saved_classes(portal)
                log.warning("MySDU unavailable; class reminders use the saved timetable")
        except (rooms.ScheduleError, OSError, ValueError):
            log.warning("Class reminders skipped: timetable unavailable")
        try:
            for item in upcoming_personal(raw, now, leads(data, "class"),
                                         any_day=demo_account.is_demo_cookies((portal or {}).get("cookies"))):
                messages.append((item["key"], item["at"], _class_text(
                    labels, item["title"], item["start"], item["room"]), item["key"]))
                skipped.update({key: item["at"] for key in item["skip"]})
        except (rooms.ScheduleError, OSError, ValueError, KeyError):
            log.warning("Class reminders skipped: timetable unavailable")
    if portal_ok is False:
        since = data.setdefault("portal_down_since", stamp)
        if stamp - since >= OUTAGE_NOTICE and not data.get("portal_down_notified"):
            data["portal_down_notified"] = stamp
            messages.append((f"portal:down:{since}", stamp, labels["portal_down"], f"portal:down:{since}"))
    elif portal_ok:
        since = data.pop("portal_down_since", None)
        if data.pop("portal_down_notified", None):
            data.pop("portal_watch", None)
            messages.append((f"portal:back:{since}", stamp, labels["portal_back"], f"portal:back:{since}"))
    watch = data.get("portal_watch")
    if watch and portal_ok is not False:
        if stamp - int(watch) > WATCH_FOR:
            data.pop("portal_watch", None)
        elif portal_ok or await grade.portal_up():
            data.pop("portal_watch", None)
            messages.append((f"portal:watch:{watch}", stamp, labels["portal_back_retry"], f"portal:watch:{watch}"))
    session = data.get("moodle")
    if enabled(data, "deadline_notifications") and session:
        try:
            async with _limit:
                items = await moodle.fetch_deadlines(session, upcoming_only=True)
            if data.get("moodle") != session or not enabled(data, "deadline_notifications"):
                items = []
            chosen = leads(data, "deadline")
            for item in items:
                remaining = item.due - stamp
                lead, passed = due_lead(remaining, chosen, 3600)
                if lead is not None and item.kind.lower() in ("", "due", "close"):
                    key = _lead_key(deadline_key(item), lead, "deadline")
                    messages.append((key, item.due, _deadline_text(
                        labels, item.course, item.title, item.due, stamp), key))
                    skipped.update({_lead_key(deadline_key(item), other, "deadline"): item.due for other in passed})
        except moodle.MoodleError as exc:
            if exc.key == "session_expired" and data.get("moodle") == session:
                data.pop("moodle", None)
                # Once per expired session; the next successful link can resume.
                messages.append(("moodle:expired", stamp, labels["session_expired"],
                                 "moodle:expired:" + _session_tag(session)))
            else:
                log.warning("Deadline reminders skipped: Moodle unavailable")
    if enabled(data, "announcement_notifications"):
        import announcements

        try:
            feed = await announcements.fetch_announcements(lang)
            news = i18n.section(lang, "announcements")
            for item in announcements.due_for(data, feed["items"], stamp):
                key = "ann:" + item["id"]
                summary = item.get("summary") or ""
                summary = summary if len(summary) <= 300 else summary[:299].rstrip() + "…"
                messages.append((key, int(announcements.timestamp(item)), news["push"].format(
                    source=news["sources"][item["source"]], title=item["title"],
                    summary=summary, url=item["url"]).replace("\n\n\n", "\n\n").strip(), key))
        except announcements.FeedError:
            log.warning("Announcement alerts skipped: no source available")
    for key, event_time in skipped.items():
        sent.setdefault(key, event_time)
    await _deliver(app, user_id, now, messages, source)


async def _deliver(app, user_id: int, now: datetime, messages: list[tuple], portal=None) -> None:
    """Send the collected (key, event time, text, claim), each once. `portal`: the MySDU
    session the class reminders were made from."""
    data = app.user_data[user_id]
    sent = data.setdefault("reminders_sent", {})
    store = bot_store.current()
    for key, event_time, text, claim in messages:
        if key.startswith("class:") and (not enabled(data, "class_notifications") or data.get("portal") != portal):
            continue
        if key.startswith("deadline:") and not enabled(data, "deadline_notifications"):
            continue
        if key.startswith("ann:") and not enabled(data, "announcement_notifications"):
            continue
        if key in sent:
            continue
        claim = f"{user_id}:{claim}"
        claimed = False
        if store is not None:
            try:
                if not await store.claim(claim):
                    sent[key] = event_time  # another check (another instance) sent it
                    continue
                claimed = True
            except bot_store.StoreError:
                # Better a rare duplicate than a missed class.
                log.warning("Reminder claim unavailable; sending with local deduplication only")
        try:
            await app.bot.send_message(chat_id=user_id, text=text, disable_web_page_preview=True)
        except Forbidden:
            data["reminders_blocked"] = True
            await _release(store, claim, claimed)
            break
        except TelegramError:
            log.warning("Reminder delivery failed; it will be retried")
            await _release(store, claim, claimed)
            continue
        sent[key] = event_time
    app.mark_data_for_update_persistence(user_ids=[user_id])
    if reminder_demo.running(data, int(now.timestamp())):
        await reminder_demo.publish(user_id, data, now)


async def _release(store, claim, claimed):
    if claimed:
        try:
            await store.release(claim)
        except bot_store.StoreError:
            log.warning("Reminder claim could not be released; this reminder may be skipped")


async def tick(context) -> None:
    app = context.application
    now = datetime.now(rooms.CAMPUS_TZ)
    users = [uid for uid, data in app.user_data.items() if bot_store.subscribed(data)]
    # Batch users so a large installation doesn't create an unbounded task list.
    for offset in range(0, len(users), 20):
        results = await asyncio.gather(*(check_user(app, uid, now) for uid in users[offset:offset + 20]),
                                       return_exceptions=True)
        if any(isinstance(result, Exception) for result in results):
            log.warning("One reminder check failed; other students were processed")
    if users:
        await app.update_persistence()


def _merge(latest: dict, before: dict, after: dict) -> bool:
    """Put what one scheduled check changed into the newest copy of a record.

    The check worked on a copy that may be a few seconds old: the student can
    have relinked, unlinked or chatted meanwhile. Only the check's own
    results move over, and only while they still apply to the same session.
    """
    changed = False
    for account in ("portal", "moodle"):
        if account in before and account not in after and latest.get(account) == before[account]:
            latest.pop(account, None)  # this session expired during the check
            if account == "portal":
                latest.pop("personal_schedule_cache", None)
            changed = True
    cache = after.get("personal_schedule_cache")
    if (cache and cache != before.get("personal_schedule_cache") and after.get("portal")
            and latest.get("portal") == after.get("portal")):
        latest["personal_schedule_cache"] = cache
        changed = True
    old_sent, new_sent = before.get("reminders_sent") or {}, after.get("reminders_sent") or {}
    added = {key: value for key, value in new_sent.items() if old_sent.get(key) != value}
    pruned = [key for key in old_sent if key not in new_sent]  # older than a day
    if added or pruned:
        sent = latest.setdefault("reminders_sent", {})
        sent.update(added)
        for key in pruned:
            sent.pop(key, None)
        changed = True
    for key in ("portal_down_since", "portal_down_notified", "portal_watch"):
        if after.get(key) != before.get(key) and latest.get(key) == before.get(key):
            if key in after:
                latest[key] = after[key]
            else:
                latest.pop(key, None)
            changed = True
    if after.get("reminders_blocked") and not latest.get("reminders_blocked"):
        latest["reminders_blocked"] = True
        changed = True
    return changed


async def durable_tick(bot, store, now: datetime) -> dict:
    """One scheduled check on a serverless host, from the records in Redis.

    It works on copies, never on the live Application's user_data, so a
    student's message that arrives meanwhile is not held up or overwritten.
    """
    started = time.monotonic()
    ids = await store.reminder_users()
    records = await store.load_users(ids)
    active = {uid: record for uid, record in records.items() if record and bot_store.subscribed(record)}
    stale = [uid for uid in ids if uid not in active]
    if stale:
        await store.unsubscribe(stale)
    before = {uid: copy.deepcopy(record) for uid, record in active.items()}
    shim = SimpleNamespace(user_data=active, bot=bot, mark_data_for_update_persistence=lambda **_: None)
    order = list(active)
    random.shuffle(order)  # if the time budget runs out, the next check starts elsewhere
    checked = failed = 0
    for offset in range(0, len(order), 20):
        if time.monotonic() - started > TICK_BUDGET:
            break
        batch = order[offset:offset + 20]
        results = await asyncio.gather(*(check_user(shim, uid, now) for uid in batch), return_exceptions=True)
        checked += len(batch)
        failed += sum(isinstance(result, Exception) for result in results)
    if failed:
        log.warning("%s reminder checks failed; other students were processed", failed)
    saved = 0
    for uid in order[:checked]:
        if bot_store.dump(active[uid]) == bot_store.dump(before[uid]):
            continue
        try:
            latest = await store.load_user(uid)
            if latest is not None and _merge(latest, before[uid], active[uid]):
                await store.save_user(uid, latest, was_subscribed=True)
                saved += 1
        except bot_store.StoreError:
            log.warning("A reminder record could not be updated; it is retried next time")
    await store.heartbeat()
    return {"students": len(active), "checked": checked, "failed": failed, "updated": saved}


def install(app) -> None:
    if os.getenv("VERCEL") or _turned_off():
        return
    if app.job_queue is None:
        raise RuntimeError("Install requirements.txt including python-telegram-bot[job-queue] for reminders")
    if not app.job_queue.get_jobs_by_name("student-reminders"):
        app.job_queue.run_repeating(tick, interval=60, first=5, name="student-reminders")
