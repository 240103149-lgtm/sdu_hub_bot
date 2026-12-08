"""University AI Knowledge Hub - website / REST API.

    uvicorn main:app --reload

All of the thinking lives in core.py, which the Telegram bot imports as well,
so the website and the bot always answer from the same knowledge base with the
same prompt and the same error messages.

Setting TELEGRAM_MODE=webhook additionally serves the Telegram bot from this
same process - useful once the project is deployed behind an HTTPS domain.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import bot_store
import core
import i18n
import campus_events
import event_translation
import rooms
import student_schedule
import web_accounts
import sdu_oauth

TELEGRAM_MODE = os.getenv("TELEGRAM_MODE", "off").strip().lower()  # off | webhook
WEBHOOK_BASE = os.getenv("TELEGRAM_WEBHOOK_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
WEBHOOK_PATH = "/telegram/webhook"

# Vercel sets this automatically in both the build and the function runtime.
IS_VERCEL = bool(os.getenv("VERCEL"))

# Built lazily (once per warm instance) instead of only in `lifespan`,
# because ASGI startup/shutdown events are not reliably invoked between
# cold starts on Vercel's Python runtime - so the webhook handler below
# builds it itself on the first update if `lifespan` never ran.
_telegram_app = None
_telegram_app_lock = asyncio.Lock()
_telegram_update_lock = asyncio.Lock()


async def _get_telegram_app():
    global _telegram_app
    if _telegram_app is not None:
        return _telegram_app
    async with _telegram_app_lock:
        if _telegram_app is None:
            from telegram_bot import build_application

            telegram_app = build_application()
            await telegram_app.initialize()
            if telegram_app.post_init:
                await telegram_app.post_init(telegram_app)
            # A persistent webhook process must start the job queue even when
            # initialized lazily rather than through ASGI lifespan.
            if not IS_VERCEL:
                await telegram_app.start()
            _telegram_app = telegram_app
    return _telegram_app


@asynccontextmanager
async def lifespan(app: FastAPI):
    """On a persistent host (Railway, Render, a VPS), build the bot once at
    startup and register the webhook URL with Telegram automatically.

    Skipped on Vercel: lifespan events aren't guaranteed to run on every
    cold start there, so registering the webhook here would be unreliable
    (and, since a new instance may spin up per request, wasteful). On
    Vercel, register the webhook once with `scripts/register_webhook.py`
    after deploying - the Application itself is still built lazily, on the
    first incoming update, by _get_telegram_app() above.
    """
    if TELEGRAM_MODE == "webhook" and not IS_VERCEL:
        if not WEBHOOK_BASE.startswith("https://"):
            raise RuntimeError(
                "TELEGRAM_MODE=webhook үшін TELEGRAM_WEBHOOK_URL https:// мекенжайы болуы керек "
                "(мысалы https://my-app.up.railway.app)."
            )
        from telegram import Update as TelegramUpdate

        telegram_app = await _get_telegram_app()
        if not telegram_app.running:
            await telegram_app.start()
        await telegram_app.bot.set_webhook(
            url=f"{WEBHOOK_BASE}{WEBHOOK_PATH}",
            secret_token=WEBHOOK_SECRET or None,
            allowed_updates=TelegramUpdate.ALL_TYPES,
            drop_pending_updates=True,
        )
        print(f"[main] Telegram webhook registered at {WEBHOOK_BASE}{WEBHOOK_PATH}")
        if not WEBHOOK_SECRET:
            print("[main] WARNING: TELEGRAM_WEBHOOK_SECRET is empty - the endpoint is unprotected.")

    try:
        yield
    finally:
        global _telegram_app
        if _telegram_app is not None:
            if _telegram_app.running:
                await _telegram_app.stop()
            await _telegram_app.shutdown()
            _telegram_app = None


app = FastAPI(title="University AI Knowledge Hub", lifespan=lifespan)
app.include_router(web_accounts.router)
app.include_router(sdu_oauth.router)


@app.exception_handler(RequestValidationError)
async def account_validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/me/"):
        return JSONResponse(status_code=422, content={"detail": "invalid_input"},
                            headers={"Cache-Control": "private, no-store"})
    return await request_validation_exception_handler(request, exc)


@app.middleware("http")
async def private_account_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/me/"):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# ------------------------------------------------------------------ API ----


@app.get("/api/config")
def public_config():
    from urllib.parse import urlparse

    bot_url = os.getenv("TELEGRAM_PUBLIC_URL", "https://t.me/sdu_hub_bot").strip()
    parsed = urlparse(bot_url)
    if parsed.scheme != "https" or parsed.hostname != "t.me":
        bot_url = "https://t.me/sdu_hub_bot"
    import vault

    # remember_me: "Remember me on this device" needs the Redis database (vault.py).
    return {"telegram_url": bot_url, "timezone": "Asia/Almaty", "remember_me": vault.available()}


@app.get("/api/events")
async def public_events(lang: str | None = None):
    """SDU Life events. With ?lang= the titles, venues and organizers are in
    that language (event_translation); descriptions come with /api/events/{id}."""
    try:
        feed = await campus_events.fetch_events()
    except campus_events.FeedError:
        raise HTTPException(status_code=503, detail="SDU Life is temporarily unavailable") from None
    if lang is None:
        return feed
    events, _ = await event_translation.localize(feed["events"], lang, ("title", "venue", "organizer"))
    return {**feed, "events": events, "lang": core.normalize_lang(lang)}


@app.get("/api/events/{event_id}")
async def public_event(event_id: int, lang: str = "en"):
    """One SDU Life event, its description included, in the site's language.
    translation: original (nothing to translate), translated or failed (shown
    as published)."""
    try:
        feed = await campus_events.fetch_events()
    except campus_events.FeedError:
        raise HTTPException(status_code=503, detail="SDU Life is temporarily unavailable") from None
    event = next((row for row in feed["events"] if row["id"] == event_id), None)
    if event is None:
        raise HTTPException(status_code=404, detail="This event is no longer published")
    (event,), translation = await event_translation.localize(
        [event], lang, ("title", "venue", "organizer", "description"), budget=event_translation.DETAILS_BUDGET)
    return {"event": event, "translation": translation, "lang": core.normalize_lang(lang), "stale": feed["stale"]}


@app.get("/api/announcements")
async def public_announcements(lang: str = "en", topic: str = "all", source: str = "all"):
    """US16: the latest official announcements (sdu.edu.kz + Telegram channels), filterable by topic."""
    import announcements

    if topic not in ("all", *announcements.TOPICS) or source not in ("all", *announcements.SOURCES):
        raise HTTPException(status_code=422, detail="unknown topic or source")
    try:
        feed = await announcements.fetch_announcements(core.normalize_lang(lang))
    except announcements.FeedError:
        raise HTTPException(status_code=503, detail="Announcements are temporarily unavailable") from None
    return {"items": announcements.select(feed["items"], topic, source)[:30], "sources": feed["sources"],
            "stale": feed["stale"], "topics": list(announcements.TOPICS)}


@app.get("/api/rooms/now")
def rooms_now(response: Response):
    """The campus map's "free now": every classroom free in the current class
    period (or the next one during a break), with when its next class starts.

    Only room numbers and times, from the public timetable (data/schedule.json)."""
    try:
        view = rooms.current_view()
        schedule = rooms.load_schedule()
        free = rooms.free_rooms(view)
    except (rooms.ScheduleError, OSError, ValueError):
        raise HTTPException(status_code=503, detail="The timetable is temporarily unavailable") from None
    response.headers["Cache-Control"] = "public, max-age=60"
    updated = rooms.schedule_updated()
    return {
        "day": view.day, "status": view.status or "now",
        "start": rooms.hhmm(view.slot.start), "end": rooms.hhmm(view.slot.end),
        "free": {rooms.room_key(item.room.name): rooms.hhmm(item.until) if item.until is not None else None
                 for item in free},
        "rooms": sorted(schedule.rooms),
        "updated": updated.isoformat() if updated else None,
    }


@app.get("/api/schedule")
def public_schedule(course: str = "", offset: int = 0):
    if len(course) > 100 or not 0 <= offset <= 10000:
        raise HTTPException(status_code=422, detail="Invalid search")
    try:
        # A search is required: don't send the university's entire timetable.
        groups = student_schedule.groups(course) if len(course.strip()) >= 2 else []
        return {"groups": groups[offset:offset + 30], "total": len(groups),
                "next_offset": offset + 30 if offset + 30 < len(groups) else None,
                **student_schedule.term()}
    except (rooms.ScheduleError, OSError, ValueError):
        raise HTTPException(status_code=503, detail="The timetable is temporarily unavailable") from None


class Message(BaseModel):
    role: str  # "user" or "assistant"
    text: str


class ChatRequest(BaseModel):
    message: str
    # The page sends its last 10 messages; only core.HISTORY_TURNS are used.
    history: list[Message] = Field(default_factory=list, max_length=50)
    lang: str = "en"  # interface language: kk, ru or en


@app.post("/api/chat")
async def chat(req: ChatRequest):
    """Public service tools and approved knowledge, without personal sessions."""
    import web_assistant
    try:
        return await web_assistant.answer(req.message, [m.model_dump() for m in req.history], core.normalize_lang(req.lang))
    except core.AssistantError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.localized(req.lang)) from None


@app.post("/api/me/chat")
async def personal_chat(req: ChatRequest, request: Request, response: Response):
    """Same-origin chat with access only to this visitor's own linked accounts."""
    import web_assistant
    web_accounts.same_origin(request)
    try:
        return await web_assistant.answer(req.message, [m.model_dump() for m in req.history],
                                          core.normalize_lang(req.lang), request, response)
    except core.AssistantError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.localized(req.lang)) from None


class HelpRequest(BaseModel):
    message: str = Field(min_length=5, max_length=2000)
    contact: str = Field(default="", max_length=120)
    lang: str = "en"
    page: str = Field(default="", max_length=20)


def client_address(request: Request) -> str:
    """The visitor's address for the help rate limit (Vercel sets these headers itself)."""
    for header in ("x-vercel-forwarded-for", "x-real-ip", "x-forwarded-for"):
        value = (request.headers.get(header) or "").split(",")[0].strip()
        if value:
            return value
    return request.client.host if request.client else "?"


@app.post("/api/me/help")
async def help_request(body: HelpRequest, request: Request):
    """The website's Help button: a message to the SDU Hub administrator (help_desk.py).

    From the Telegram mini app the answer comes back in the bot; otherwise the
    administrator answers through the contact the student left."""
    import help_desk

    web_accounts.same_origin(request)
    if not help_desk.admin_ids():
        raise HTTPException(status_code=503, detail="help_not_configured")
    if not await help_desk.allow(client_address(request)):
        raise HTTPException(status_code=429, detail="too_many")
    telegram_user = web_accounts.read_session(request, "telegram").get("user_id")
    ticket = await help_desk.open_ticket(
        source="web", message=body.message, lang=body.lang, contact=body.contact, page=body.page,
        chat_id=telegram_user if isinstance(telegram_user, int) and telegram_user > 0 else None)
    if not await help_desk.notify_admins(help_desk.admin_message(ticket)):
        raise HTTPException(status_code=502, detail="help_unavailable")
    return {"status": "sent", "ticket": ticket["id"], "answer_in_telegram": bool(ticket["chat_id"])}


@app.get("/api/guide", response_class=PlainTextResponse)
def guide(lang: str = "kk"):
    """US2: the registration guide for the requested language.

    404: not published for this semester; 503: temporarily unreadable (the
    page then offers Retry).
    """
    lang = core.normalize_lang(lang, default="kk")
    try:
        text = core.load_guide(lang)
    except core.GuideError as exc:
        print(f"[main] registration guide: {exc}")
        raise HTTPException(status_code=503, detail=core.msg("guide_error", lang))
    if text is None or not text.strip():
        raise HTTPException(status_code=404, detail=core.msg("guide_missing", lang))
    return text


@app.get("/api/health")
def health(documents: bool = False):
    """Quick check that the server is up and can see its documents.

    ?documents=1 also asks Gemini whether the document check can run (doc_check.probe).
    """
    result = {
        "status": "ok",
        "provider": core.AI_PROVIDER,
        "model": core.MODEL,
        "documents": [path.name for path in core.knowledge_files()],
        "telegram": TELEGRAM_MODE,
        # "redis": settings and reminders survive Vercel cold starts (bot_store).
        "bot_state": "redis" if bot_store.current() else "memory",
    }
    if documents:
        import doc_check

        result["document_check"] = doc_check.probe()
    return result


# ------------------------------------------------------ Telegram webhook ----


@app.post(WEBHOOK_PATH)
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
):
    """Receive updates from Telegram when TELEGRAM_MODE=webhook."""
    if TELEGRAM_MODE != "webhook":
        raise HTTPException(status_code=404, detail="Telegram webhook is disabled")
    if WEBHOOK_SECRET and not hmac.compare_digest(
            (x_telegram_bot_api_secret_token or "").encode(), WEBHOOK_SECRET.encode()):
        raise HTTPException(status_code=403, detail="Bad secret token")

    from telegram import Update as TelegramUpdate

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid update") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid update")
    telegram_app = await _get_telegram_app()
    update = TelegramUpdate.de_json(payload, telegram_app.bot)
    # ConversationHandler requires sequential updates, including webhook requests.
    async with _telegram_update_lock:
        # With Redis (bot_store) the student's settings and linked accounts
        # survive Vercel cold starts and are seen by the reminder check.
        async with bot_store.synced(telegram_app, update):
            await telegram_app.process_update(update)
    return {"ok": True}


@app.api_route("/api/cron/reminders", methods=["GET", "POST"])
async def reminders_cron(authorization: str | None = Header(default=None)):
    """Run one reminder check (US14/US15) on a host without a minute timer.

    Vercel keeps no process alive, so an outside scheduler calls this: every
    minute from cron-job.org (README, "Ескертулер Vercel-де"), and as a backup
    .github/workflows/reminders.yml, which GitHub runs only every few hours.
    It needs the durable bot state in Redis (bot_store); until that exists it
    answers "skipped".
    When CRON_SECRET is set, the caller must send "Authorization: Bearer
    <CRON_SECRET>". A call within 50 seconds of the last one does nothing, and
    the answer holds counts only, never student data.
    """
    import notifications

    secret = os.getenv("CRON_SECRET", "").strip()
    if secret and not hmac.compare_digest((authorization or "").encode(), f"Bearer {secret}".encode()):
        raise HTTPException(status_code=401, detail="unauthorized")
    if os.getenv("REMINDERS_ENABLED", "on").strip().lower() == "off":
        return {"status": "skipped", "reason": "reminders_disabled"}
    if TELEGRAM_MODE != "webhook":
        return {"status": "skipped", "reason": "telegram_webhook_off"}
    store = bot_store.current()
    if store is None:
        return {"status": "skipped", "reason": "storage_not_configured"}
    try:
        if not await store.begin_tick():
            return {"status": "skipped", "reason": "ran_recently"}
        telegram_app = await _get_telegram_app()
        result = await notifications.durable_tick(telegram_app.bot, store, datetime.now(rooms.CAMPUS_TZ))
    except bot_store.StoreError:
        raise HTTPException(status_code=503, detail="storage_unavailable") from None
    return {"status": "ok", **result}


# --------------------------------------------------------------- website ----

if core.STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=core.STATIC_DIR), name="static")


@app.get("/", response_class=HTMLResponse)
def index():
    """The website, with its texts from locales/<lang>.json put into the page (US6)."""
    page = core.STATIC_DIR / "index.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="static/index.html not found")
    texts = {lang: i18n.section(lang, "web") for lang in i18n.LANGS}
    # "<" is escaped so no text can ever close the <script> element early.
    payload = json.dumps(texts, ensure_ascii=False).replace("<", "\\u003c")
    return page.read_text(encoding="utf-8").replace("/*I18N*/null", payload, 1)
