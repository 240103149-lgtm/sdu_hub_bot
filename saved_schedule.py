"""Each student's last MySDU timetable, kept in the bot's Redis database.

The website and the bot both read the timetable from my.sdu.edu.kz. Every
successful read is saved here, keyed by the student number, so that when
MySDU is down or the portal session has expired the calendar still shows the
last known timetable (with its date). Class reminders use it only while it is
recent (notifications.STALE_SCHEDULE, a week).

    key    sduhub:bot:schedule:<HMAC-SHA256(secret, student number)>
    value  Fernet-encrypted {"student_id", "items", "saved_at"}
    TTL    SAVE_TTL (a semester and a half)

Without a Redis database (bot_store.current() is None) nothing is saved and
everything works as before. A Redis error never breaks a request.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time

import bot_store
import core

log = logging.getLogger(__name__)

SAVE_TTL = 200 * 86400  # seconds a saved timetable is kept
REFRESH = 6 * 3600      # rewrite an unchanged timetable at most this often
FIELDS = ("course", "title", "day", "start", "end", "room", "section", "source")


def _key(student_id: str) -> str:
    secret = ((os.getenv("WEB_SESSION_SECRET") or "").strip()
              or (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip())
    digest = hmac.new(("SDU-Hub-schedule-v1\0" + secret).encode(), student_id.encode(), hashlib.sha256).hexdigest()
    return bot_store.PREFIX + "schedule:" + digest


def _clean(items: list[dict]) -> list[dict]:
    return [{field: item.get(field) for field in FIELDS} for item in items if isinstance(item, dict)]


def _store(student_id: str | None):
    if not student_id or not core.valid_student_id(str(student_id)):
        return None
    return bot_store.current()


async def load(student_id: str | None) -> dict | None:
    """{"items": [...], "saved_at": unix seconds} or None."""
    store = _store(student_id)
    if store is None:
        return None
    try:
        record = store._open(await store.command("GET", _key(str(student_id))))
    except bot_store.StoreError as exc:
        log.warning("Saved schedule: could not read (%s)", exc)
        return None
    if not record or record.get("student_id") != str(student_id) or not isinstance(record.get("items"), list):
        return None
    return {"items": record["items"], "saved_at": float(record.get("saved_at") or 0)}


async def save(student_id: str | None, items: list[dict]) -> bool:
    """Keep this timetable for the student; True if it was written."""
    store = _store(student_id)
    if store is None:
        return False
    items = _clean(items)
    previous = await load(student_id)
    if previous and previous["items"] == items and time.time() - previous["saved_at"] < REFRESH:
        return False
    record = {"student_id": str(student_id), "items": items, "saved_at": time.time()}
    try:
        await store.command("SET", _key(str(student_id)), store.seal(record), "EX", SAVE_TTL)
    except bot_store.StoreError as exc:
        log.warning("Saved schedule: could not write (%s)", exc)
        return False
    return True


async def forget(student_id: str | None) -> None:
    store = _store(student_id)
    if store is None:
        return
    try:
        await store.command("DEL", _key(str(student_id)))
    except bot_store.StoreError as exc:
        log.warning("Saved schedule: could not delete (%s)", exc)

