"""/test: the reminder test of the test account (the test itself is in reminder_demo.py).

    test account   /test -> the two reminders that are due, then a card: the made-up
                   timetable and tasks, which reminders have arrived and when the last
                   automatic check ran. Buttons: refresh the card, start a new test.
    anyone else    their own Telegram ID, to be added to TEST_TELEGRAM_IDS.
"""
from __future__ import annotations

import os
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, filters

import bot_store
import i18n
import notifications
import reminder_demo
import rooms
from notifications_bot import render_card
from telegram_bot import reply, user_lang


def _clock(stamp: float, pattern: str = "%H:%M") -> str:
    return datetime.fromtimestamp(stamp, rooms.CAMPUS_TZ).strftime(pattern)


def _left(seconds: int, lang: str) -> str:
    """How long before the event: 880 s -> "15 min", 43200 s -> "12 h"."""
    units = i18n.section(lang, "notifications")
    hours, minutes = divmod(-(-seconds // 60), 60)
    parts = [units["unit_hour"].format(n=hours)] if hours else []
    if minutes or not hours:
        parts.append(units["unit_min"].format(n=minutes))
    return " ".join(parts)


def _item_lines(item: dict, sent: dict, stamp: int, lang: str) -> list[str]:
    """One made-up class or task, and what became of its reminder."""
    t = reminder_demo.texts(lang)
    if item["kind"] == "class":
        head = t["class_line"].format(time=item["start"], title=item["title"], room=item["room"])
    else:
        head = t["task_line"].format(time=_clock(item["at"], "%d.%m %H:%M"), title=item["title"])
    arrived = sent.get(item["key"])
    if arrived is not None:
        return [head, t["class_sent" if item["kind"] == "class" else "task_sent"].format(
            time=_clock(arrived), left=_left(item["at"] - arrived, lang))]
    return [head, t["waiting" if stamp < item["last"] else "missed"].format(time=_clock(item["remind"]))]


async def _scheduler_lines(lang: str, waiting: bool) -> list[str]:
    """When the automatic check last ran and, while the second part has not arrived
    (`waiting`), what is missing if nothing runs it."""
    t = reminder_demo.texts(lang)
    if notifications._turned_off():
        return [t["turned_off"]]
    if not os.getenv("VERCEL"):
        return [t["every_minute"]]
    store, last = bot_store.current(), None
    if store is not None:
        try:
            last = await store.last_heartbeat()
        except bot_store.StoreError:
            pass
    lines = [t["last_check"].format(time=_clock(last, "%d.%m %H:%M") if last else t["never"])]
    if waiting and await notifications.delivery_paused():
        lines.append(t["paused"])
    return lines


async def card(user_id: int, data: dict, lang: str, now: datetime) -> tuple[str, InlineKeyboardMarkup]:
    t, stamp = reminder_demo.texts(lang), int(now.timestamp())
    restart = InlineKeyboardButton(t["restart"], callback_data="test:start")
    test = reminder_demo.current(data, stamp)
    if test is None:
        return t["over"], InlineKeyboardMarkup([[restart]])
    sent, items = data.get("reminders_sent") or {}, reminder_demo.items(test, lang)
    lines, part = [t["title"], "", t["intro"]], None
    for item in items:
        if item["part"] != part:
            part = item["part"]
            lines += ["", t[f"part_{part}"]]
        lines += _item_lines(item, sent, stamp, lang)
    lines += ["", *await _scheduler_lines(lang, any(item["key"] not in sent for item in items))]
    if bot_store.current() is not None:
        lines.append(t["stored"].format(key=f"{reminder_demo.COPY_KEY}{user_id}"))
    return "\n".join(lines), InlineKeyboardMarkup([
        [InlineKeyboardButton(t["refresh"], callback_data="test:status"), restart]])


async def cmd_test(update, context) -> None:
    """/test and the "start again" button: a new test."""
    lang, user_id = user_lang(update, context), update.effective_user.id
    if not reminder_demo.is_tester(user_id):
        # <code>: a tap copies the ID.
        await update.effective_message.reply_text(
            reminder_demo.texts(lang)["not_tester"].format(id=f"<code>{user_id}</code>"), parse_mode=ParseMode.HTML)
        return
    now = datetime.now(rooms.CAMPUS_TZ)
    reminder_demo.start(context.user_data, now)
    await notifications.check_test(context.application, user_id, now)
    text, keyboard = await card(user_id, context.user_data, lang, now)
    await reply(update.effective_message, text, reply_markup=keyboard)


async def on_test(update, context) -> None:
    await update.callback_query.answer()
    user_id = update.effective_user.id
    if update.callback_query.data == "test:start" or not reminder_demo.is_tester(user_id):
        await cmd_test(update, context)
        return
    now = datetime.now(rooms.CAMPUS_TZ)
    await render_card(update, *await card(user_id, context.user_data, user_lang(update, context), now))
    await reminder_demo.publish(user_id, context.user_data, now)


def register(app) -> None:
    app.add_handler(CommandHandler("test", cmd_test, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_test, pattern=r"^test:(status|start)$"))
