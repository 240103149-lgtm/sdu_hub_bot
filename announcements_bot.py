"""Announcements card - the latest university news, by topic, with subscriptions.

Opened by asking the AI assistant, the 📰 button or /start news; /news is a
hidden alias (not in the menu or /help), like /events.

    /news                      newest posts from sdu.edu.kz and the SDU Telegram channels
    /news scholarships         only one topic (any topic key from announcements.TOPICS)
    topic / source buttons     filter the same card in place
    🔔 Notifications           choose topics and switch new-post alerts on/off

New posts are pushed by the reminder check (notifications.py), so they work
wherever class and deadline reminders work, including Vercel with Redis.
"""
from __future__ import annotations

import time
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler

import announcements
import core
import i18n
import notifications
from rooms import CAMPUS_TZ
from telegram_bot import render_chunks, reply, retry_keyboard, user_lang

LISTED = 8
SUMMARY = 160
ICONS = {"website": "🌐", "telegram": "✈️"}


def labels(lang: str) -> dict:
    return i18n.section(core.normalize_lang(lang), "announcements")


def _topic(value: str | None) -> str:
    return value if value in announcements.TOPICS else "all"


def _source(value: str | None) -> str:
    return value if value in announcements.SOURCES else "all"


def _clean(text: str) -> str:
    """Text that cannot break the **bold** / [link](url) markup of the card."""
    return text.replace("[", "(").replace("]", ")").replace("*", "").replace("`", "'")


def _date(item: dict) -> str:
    return datetime.fromisoformat(item["published"]).astimezone(CAMPUS_TZ).strftime("%d.%m.%Y")


def subscription_state(data: dict, lang: str) -> str:
    t = labels(lang)
    return t["on"] if notifications.enabled(data, "announcement_notifications") else t["off"]


def render_list(feed: dict, lang: str, topic: str = "all", source: str = "all",
                data: dict | None = None, private: bool = True) -> tuple[str, InlineKeyboardMarkup]:
    lang = core.normalize_lang(lang)
    t = labels(lang)
    topic, source = _topic(topic), _source(source)
    lines = ["# " + t["title"], t["showing"].format(topic=t["topics"][topic], source=t["sources"][source])]
    if feed.get("stale"):
        lines.append(t["stale"])
    states = feed.get("sources", {})
    if source in ("all", "website") and states.get("website") == "error":
        lines.append(t["website_error"])
    if source in ("all", "telegram") and states.get("telegram") == "error":
        lines.append(t["telegram_error"])
    rows = announcements.select(feed.get("items", []), topic, source)
    if not rows:
        lines += ["", t["empty"]]
    for item in rows[:LISTED]:
        icon = ICONS.get(item["source"], "📰")
        tags = " · ".join(t["topics"][name] for name in item["topics"] if name in t["topics"])
        summary = item.get("summary") or ""
        if len(summary) > SUMMARY:
            summary = summary[:SUMMARY - 1].rstrip() + "…"
        lines += ["", f"{icon} {_date(item)} · {tags}", f"**[{_clean(item['title'])}]({item['url']})**"]
        if summary:
            lines.append(_clean(summary))
    return "\n".join(lines), keyboard(lang, topic, source, data or {}, private)


def keyboard(lang: str, topic: str, source: str, data: dict, private: bool) -> InlineKeyboardMarkup:
    t = labels(lang)

    def mark(selected: bool, text: str) -> str:
        return f"• {text}" if selected else text

    chips = [InlineKeyboardButton(mark(topic == name, t["topics"][name]), callback_data=f"news:v:{name}:{source}")
             for name in ("all", *announcements.TOPICS)]
    rows = [chips[i:i + 3] for i in range(0, len(chips), 3)]
    sources = [InlineKeyboardButton(mark(source == name, t["sources"][name]), callback_data=f"news:v:{topic}:{name}")
               for name in ("all", *announcements.SOURCES)]
    rows.append(sources)
    if private:
        rows.append([InlineKeyboardButton(f"{t['subscribe']} · {subscription_state(data, lang)}", callback_data="news:sub")])
    rows.append([InlineKeyboardButton(t["open_website"], url=announcements.WEBSITE_NEWS[core.normalize_lang(lang)]),
                 InlineKeyboardButton(t["open_telegram"], url=f"https://t.me/{announcements.DEFAULT_CHANNELS.split(',')[0]}")])
    return InlineKeyboardMarkup(rows)


def render_subscription(data: dict, lang: str, paused: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    """Two clear states. Off: what alerts are and one button to turn them on.
    On: the topics to choose ("All topics" by default) and a button to turn off."""
    t = labels(lang)
    back = [InlineKeyboardButton(t["back"], callback_data="news:v:all:all")]
    if not notifications.enabled(data, "announcement_notifications"):
        text = t["sub_title"] + "\n\n" + t["sub_off_text"]
        return text, InlineKeyboardMarkup([[InlineKeyboardButton(t["sub_enable"], callback_data="news:on")], back])
    topics = announcements.wanted_topics(data)
    chosen = ", ".join(t["topics"][name] for name in announcements.TOPICS if name in topics)
    text = "\n\n".join([t["sub_title"], t["sub_on_text"],
                         t["sub_now_some"].format(topics=chosen) if topics else t["sub_now_all"]])
    if paused:
        text += "\n\n⚠️ " + i18n.section(core.normalize_lang(lang), "notifications")["service_paused"]
    mark = lambda selected, label: f"✅ {label}" if selected else label
    rows = [[InlineKeyboardButton(mark(not topics, t["sub_all_topics"]), callback_data="news:st:all")]]
    toggles = [InlineKeyboardButton(mark(name in topics, t["topics"][name]), callback_data=f"news:st:{name}")
               for name in announcements.TOPICS]
    rows += [toggles[i:i + 2] for i in range(0, len(toggles), 2)]
    rows += [[InlineKeyboardButton(t["sub_disable"], callback_data="news:on")], back]
    return text, InlineKeyboardMarkup(rows)


async def _edit_html(update, text: str, markup) -> None:
    """Replace the card the button belongs to (one message, HTML)."""
    chunk = render_chunks(text)[0]
    try:
        await update.callback_query.edit_message_text(
            chunk, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=markup)
    except BadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            await reply(update.effective_message, text, reply_markup=markup)


def _editing(update) -> bool:
    """A button of the card itself changes the card; other buttons (the main
    menu) keep their message and get a new card below."""
    query = update.callback_query
    return bool(query and (query.data or "").startswith("news:"))


async def show_list(update, context, topic: str = "all", source: str = "all") -> None:
    lang = user_lang(update, context)
    private = update.effective_chat.type == "private"
    try:
        feed = await announcements.fetch_announcements(lang)
    except announcements.FeedError as exc:
        print(f"[news] {exc}")
        text, markup = labels(lang)["error"], retry_keyboard(f"news:v:{_topic(topic)}:{_source(source)}", lang)
        if _editing(update):
            await _edit_html(update, text, markup)
        else:
            await update.effective_message.reply_text(text, reply_markup=markup)
        return
    text, markup = render_list(feed, lang, topic, source, context.user_data, private)
    if _editing(update):
        await _edit_html(update, text, markup)
    else:
        await reply(update.effective_message, text, reply_markup=markup)


async def cmd_news(update, context):
    words = [word.casefold() for word in (context.args or [])]
    topic = next((word for word in words if word in announcements.TOPICS), "all")
    source = next((word for word in words if word in announcements.SOURCES), "all")
    await show_list(update, context, topic, source)


async def on_view(update, context):
    await update.callback_query.answer()
    _, _, topic, source = (update.callback_query.data.split(":") + ["all", "all"])[:4]
    await show_list(update, context, topic, source)


async def show_subscription(update, context) -> None:
    lang = user_lang(update, context)
    if update.effective_chat.type != "private":
        await reply(update.effective_message, labels(lang)["private"])
        return
    text, markup = render_subscription(context.user_data, lang, paused=await notifications.delivery_paused())
    if _editing(update):
        await _edit_html(update, text, markup)
    else:
        await reply(update.effective_message, text, reply_markup=markup)


async def on_subscription(update, context):
    await update.callback_query.answer()
    if update.effective_chat.type != "private":
        await show_subscription(update, context)  # says to open a private chat
        return
    parts = update.callback_query.data.split(":")
    data = context.user_data
    if parts[1] == "on":
        if notifications.enabled(data, "announcement_notifications"):
            data["announcement_notifications"] = False
        else:
            data["announcement_notifications"] = True
            # Only posts published from now on are pushed: no backlog flood.
            data["announcements_since"] = time.time()
            data.pop("reminders_blocked", None)
    elif parts[1] == "st" and len(parts) == 3 and parts[2] == "all":
        data["announcement_topics"] = []  # every topic
    elif parts[1] == "st" and len(parts) == 3 and parts[2] in announcements.TOPICS:
        topics = announcements.wanted_topics(data)
        topics.symmetric_difference_update({parts[2]})
        data["announcement_topics"] = sorted(topics)
    await show_subscription(update, context)


def register(app):
    app.add_handler(CommandHandler(["news", "announcements"], cmd_news))
    app.add_handler(CallbackQueryHandler(on_view, pattern=r"^news:v:[a-z]+:[a-z]+$"))
    app.add_handler(CallbackQueryHandler(on_subscription, pattern=r"^news:(sub|on|st:[a-z]+)$"))
