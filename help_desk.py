"""Help desk: a student writes to the SDU Hub administrator, who answers.

    Telegram  /help -> "Write to the administrator" (or t.me/<bot>?start=help)
              -> the student's next message becomes a ticket (help_bot.py)
    website   the Help button -> POST /api/me/help -> a ticket (main.py)

Every ticket goes to each administrator (ADMIN_IDS: Telegram user IDs, comma
separated) as a bot message that starts with its number, e.g. "#T-7KQ2M". The
administrator answers by replying to that message, or with
"/reply T-7KQ2M text". A Telegram student gets the answer in the bot and can
reply to it to continue. A website ticket is answered the same way when it was
sent from the Telegram mini app; otherwise the administrator sees the contact
the student left and answers there.

Tickets are kept 30 days in Redis (bot_store, encrypted like the rest of the
bot state), else in this process's memory.
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import secrets
import time
from datetime import datetime

import httpx

import bot_store
import core
import i18n
import rooms

log = logging.getLogger(__name__)

TICKET_TTL = 30 * 86400
RECENT = 30                 # tickets listed by /admin
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
TICKET = re.compile(r"#?\b(T-[A-Z2-9]{5})\b")
MAX_TEXT = 2000
MAX_CONTACT = 120
RATE_LIMIT = 5              # website messages per address ...
RATE_WINDOW = 3600          # ... per hour
WAIT_SECONDS = 15 * 60      # the bot waits this long for the message after the button
TIMEOUT = 8

_tickets: dict[str, dict] = {}   # without Redis
_recent: list[str] = []
_rate: dict[str, list[float]] = {}


class HelpDeskError(Exception):
    """A ticket could not be delivered to any administrator."""


def admin_ids() -> set[int]:
    """Telegram user IDs of the SDU Hub administrators (ADMIN_IDS)."""
    ids = set()
    for part in os.getenv("ADMIN_IDS", "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.add(int(part))
    return ids


def is_admin(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) in admin_ids()


def admin_lang() -> str:
    return core.normalize_lang(os.getenv("ADMIN_LANG") or "kk", default="kk")


def text(key: str, lang: str) -> str:
    return i18n.section(core.normalize_lang(lang), "help_desk")[key]


def ticket_in(source: str | None) -> str | None:
    """The ticket number a message refers to, e.g. "T-7KQ2M"."""
    match = TICKET.search(source or "")
    return match.group(1) if match else None


def _clip(value: str, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# ------------------------------------------------------------- storage ----

def _key(ticket_id: str) -> str:
    return f"{bot_store.PREFIX}help:{ticket_id}"


async def save_ticket(ticket: dict) -> None:
    store = bot_store.current()
    if store is not None:
        try:
            await store.command("SET", _key(ticket["id"]), store.seal(ticket), "EX", TICKET_TTL)
            recent = store._open(await store.command("GET", bot_store.PREFIX + "help:recent")) or {}
            ids = [ticket["id"]] + [value for value in recent.get("ids", []) if value != ticket["id"]]
            await store.command("SET", bot_store.PREFIX + "help:recent", store.seal({"ids": ids[:RECENT]}), "EX", TICKET_TTL)
            return
        except bot_store.StoreError as exc:
            log.warning("Help desk: could not save a ticket in Redis (%s); kept in memory", exc)
    _tickets[ticket["id"]] = ticket
    _recent[:] = ([ticket["id"]] + [value for value in _recent if value != ticket["id"]])[:RECENT]


async def load_ticket(ticket_id: str) -> dict | None:
    store = bot_store.current()
    if store is not None:
        try:
            found = store._open(await store.command("GET", _key(ticket_id)))
            if found:
                return found
        except bot_store.StoreError as exc:
            log.warning("Help desk: could not read a ticket (%s)", exc)
    return _tickets.get(ticket_id)


async def recent_tickets() -> list[dict]:
    store = bot_store.current()
    ids = list(_recent)
    if store is not None:
        try:
            ids = (store._open(await store.command("GET", bot_store.PREFIX + "help:recent")) or {}).get("ids", []) or ids
        except bot_store.StoreError as exc:
            log.warning("Help desk: could not list tickets (%s)", exc)
    tickets = [await load_ticket(ticket_id) for ticket_id in ids]
    return [ticket for ticket in tickets if ticket]


async def open_ticket(*, source: str, message: str, lang: str, chat_id: int | None = None,
                      who: str = "", contact: str = "", page: str = "") -> dict:
    ticket = {
        "id": "T-" + "".join(secrets.choice(ALPHABET) for _ in range(5)),
        "source": "web" if source == "web" else "telegram",
        "chat_id": int(chat_id) if chat_id else None,
        "lang": core.normalize_lang(lang),
        "who": _clip(who, MAX_CONTACT),
        "contact": _clip(contact, MAX_CONTACT),
        "page": _clip(page, 20),
        "text": str(message or "").strip()[:MAX_TEXT],
        "created": time.time(),
        "answered": False,
    }
    await save_ticket(ticket)
    return ticket


# ------------------------------------------------------------ messages ----

def _when(ticket: dict) -> str:
    return datetime.fromtimestamp(float(ticket.get("created") or 0), rooms.CAMPUS_TZ).strftime("%d.%m %H:%M")


def admin_message(ticket: dict, follow_up: str | None = None) -> str:
    """The HTML message an administrator receives for a ticket (or a follow-up)."""
    lang = admin_lang()
    source = text("source_web" if ticket["source"] == "web" else "source_telegram", lang)
    head = text("admin_follow_up" if follow_up else "admin_new", lang).format(ticket=f"#{ticket['id']}", source=source)
    lines = [f"<b>{html.escape(head)}</b>"]
    if ticket.get("who"):
        lines.append(html.escape(text("admin_from", lang).format(who=ticket["who"])))
    if ticket["source"] == "web":
        contact = ticket.get("contact") or text("admin_no_contact", lang)
        lines.append(html.escape(text("admin_contact", lang).format(contact=contact)))
    lines.append(f"🌐 {html.escape(ticket.get('lang', ''))} · {html.escape(_when(ticket))}"
                 + (f" · {html.escape(ticket['page'])}" if ticket.get("page") else ""))
    lines.append(f"<blockquote>{html.escape(follow_up if follow_up else ticket['text'])}</blockquote>")
    lines.append(html.escape(text("admin_reply_hint" if ticket.get("chat_id") else "admin_web_hint", lang)))
    return "\n".join(lines)


def answer_message(ticket: dict, answer: str) -> str:
    """The HTML message the student receives with the administrator's answer."""
    lang = ticket.get("lang") or "en"
    return (f"💬 <b>{html.escape(text('answer_title', lang))}</b> · #{ticket['id']}\n\n"
            f"{html.escape(answer.strip()[:MAX_TEXT])}\n\n{html.escape(text('answer_hint', lang))}")


def panel_message(tickets: list[dict], reminders: int | None) -> str:
    lang = admin_lang()
    waiting = sum(1 for ticket in tickets if not ticket.get("answered"))
    lines = [f"<b>{html.escape(text('admin_title', lang))}</b>",
             html.escape(text("admin_counts", lang).format(count=len(tickets), open=waiting))]
    if reminders is not None:
        lines.append(html.escape(text("admin_reminders", lang).format(count=reminders)))
    lines.append("")
    if not tickets:
        lines.append(html.escape(text("admin_empty", lang)))
    for ticket in tickets[:10]:
        mark = "✅" if ticket.get("answered") else "⏳"
        preview = " ".join(ticket.get("text", "").split())
        preview = preview[:60] + ("…" if len(preview) > 60 else "")
        source = text("source_web" if ticket["source"] == "web" else "source_telegram", lang)
        lines.append(f"{mark} <code>#{ticket['id']}</code> · {html.escape(source)} · {html.escape(_when(ticket))}\n   {html.escape(preview)}")
    lines.append("")
    lines.append(html.escape(text("admin_how", lang)))
    return "\n".join(lines)


# ------------------------------------------------------------ delivery ----

async def _send_via_api(chat_id: int, message: str) -> None:
    """Send with the Bot API directly (the website has no running bot)."""
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        raise HelpDeskError("no bot token")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(f"https://api.telegram.org/bot{token}/sendMessage", json={
                "chat_id": chat_id, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True})
        if response.status_code != 200 or not response.json().get("ok"):
            raise HelpDeskError(f"HTTP {response.status_code}")
    except (httpx.HTTPError, ValueError) as exc:
        raise HelpDeskError(type(exc).__name__) from None


async def notify_admins(message: str, bot=None) -> int:
    """Send one message to every administrator; how many received it."""
    delivered = 0
    for admin in sorted(admin_ids()):
        try:
            if bot is not None:
                await bot.send_message(chat_id=admin, text=message, parse_mode="HTML", disable_web_page_preview=True)
            else:
                await _send_via_api(admin, message)
            delivered += 1
        except Exception as exc:  # noqa: BLE001 - one unreachable admin must not stop the rest
            log.warning("Help desk: could not notify an administrator (%s)", type(exc).__name__)
    return delivered


async def allow(address: str) -> bool:
    """Website rate limit: RATE_LIMIT messages per address per RATE_WINDOW."""
    digest = hashlib.sha256(("SDU-Hub-help-v1\0" + (address or "?")).encode()).hexdigest()[:32]
    store = bot_store.current()
    if store is not None:
        key = f"{bot_store.PREFIX}help:rate:{digest}"
        try:
            count = int(await store.command("INCR", key))
            if count == 1:
                await store.command("EXPIRE", key, RATE_WINDOW)
            return count <= RATE_LIMIT
        except (bot_store.StoreError, TypeError, ValueError) as exc:
            log.warning("Help desk: rate limit unavailable (%s)", exc)
    now = time.time()
    hits = [moment for moment in _rate.get(digest, []) if now - moment < RATE_WINDOW] + [now]
    _rate[digest] = hits
    return len(hits) <= RATE_LIMIT
