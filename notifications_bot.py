"""Private reminders sourced only from the student's linked accounts."""
from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, filters

import i18n
import rooms
import grade
import notifications
import reminder_demo
import saved_schedule
from telegram_bot import reply, user_lang


SETTINGS_PATTERN = r"^notify:(home|deadline|class|times|noop|lead:(class|deadline):\d+)$"


def labels(lang):
    return i18n.section(lang, "notifications")


def lead_label(lead: int, kind: str, lang: str) -> str:
    """15 -> "15 min"; 48 hours -> "2 d"."""
    t = labels(lang)
    if kind == "class":
        return t["unit_hour"].format(n=lead // 60) if lead >= 60 and lead % 60 == 0 else t["unit_min"].format(n=lead)
    return t["unit_day"].format(n=lead // 24) if lead >= 24 and lead % 24 == 0 else t["unit_hour"].format(n=lead)


def chosen_label(data, kind: str, lang: str) -> str:
    return ", ".join(lead_label(lead, kind, lang) for lead in sorted(notifications.leads(data, kind), reverse=True))


def times_card(data, lang):
    """⏱ Several lead times per kind; at least one stays selected."""
    t = labels(lang)

    def row(kind, options):
        chosen = notifications.leads(data, kind)
        buttons = [InlineKeyboardButton(("✅ " if lead in chosen else "") + lead_label(lead, kind, lang),
                                        callback_data=f"notify:lead:{kind}:{lead}") for lead in options]
        return [buttons[i:i + 3] for i in range(0, len(buttons), 3)]

    keyboard = [[InlineKeyboardButton(t["times_deadlines"], callback_data="notify:noop")]]
    keyboard += row("deadline", notifications.DEADLINE_LEADS)
    keyboard += [[InlineKeyboardButton(t["times_classes"], callback_data="notify:noop")]]
    keyboard += row("class", notifications.CLASS_LEADS)
    keyboard += [[InlineKeyboardButton(t["times_back"], callback_data="notify:home")]]
    text = "\n\n".join([t["times_title"], t["times_text"], t["timing_short"].format(
        classes=chosen_label(data, "class", lang), deadlines=chosen_label(data, "deadline", lang))])
    return text, InlineKeyboardMarkup(keyboard)


def account_needed_card(kind, lang):
    """Right after switching on a reminder whose account is not connected:
    the sign-in is the next step, not a line at the bottom of the card."""
    t = labels(lang)
    moodle = kind == "deadline"
    return t["enabled_needs_moodle" if moodle else "enabled_needs_portal"], InlineKeyboardMarkup([
        [InlineKeyboardButton(t["connect_moodle" if moodle else "connect_portal"],
                              callback_data="notify:link_moodle" if moodle else "notify:link_portal")],
        [InlineKeyboardButton(t["times_back"], callback_data="notify:home")],
    ])


def settings(data, lang, paused=False):
    """The reminder card. `paused`: nothing will deliver later (see
    notifications.delivery_paused), so the card says so instead of implying
    that a switched-on reminder will arrive."""
    t = labels(lang)
    state = lambda key: t["on"] if notifications.enabled(data, key) else t["off"]
    keyboard = [
        [InlineKeyboardButton(f"{t['deadlines'].format(times=chosen_label(data, 'deadline', lang))} · "
                              f"{state('deadline_notifications')}", callback_data="notify:deadline")],
        [InlineKeyboardButton(f"{t['classes'].format(times=chosen_label(data, 'class', lang))} · "
                              f"{state('class_notifications')}", callback_data="notify:class")],
        # New university announcements have their own topic picker (announcements_bot).
        [InlineKeyboardButton(f"{i18n.section(lang, 'announcements')['notify_row']} · "
                              f"{state('announcement_notifications')}", callback_data="news:sub")],
    ]
    keyboard.append([InlineKeyboardButton(t["times_button"], callback_data="notify:times")])
    if not data.get("portal"):
        keyboard.append([InlineKeyboardButton(t["connect_portal"], callback_data="notify:link_portal")])
    if not data.get("moodle"):
        keyboard.append([InlineKeyboardButton(t["connect_moodle"], callback_data="notify:link_moodle")])
    text = t["settings"] + "\n\n" + t["timing_short"].format(
        classes=chosen_label(data, "class", lang), deadlines=chosen_label(data, "deadline", lang))
    # A switched-on reminder without its account would silently never arrive.
    if notifications.enabled(data, "deadline_notifications") and not data.get("moodle"):
        text += "\n\n⚠️ " + t["needs_moodle"]
    if notifications.enabled(data, "class_notifications") and not data.get("portal"):
        text += "\n\n⚠️ " + t["needs_portal"]
    if paused:
        text += "\n\n⚠️ " + t["service_paused"]
    return text, InlineKeyboardMarkup(keyboard)


async def render_card(update, text, keyboard):
    if update.callback_query:
        try:
            await update.callback_query.edit_message_text(text, reply_markup=keyboard)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
    else:
        await reply(update.effective_message, text, reply_markup=keyboard)


async def cmd_notifications(update, context):
    lang = user_lang(update, context)
    if update.effective_chat.type != "private":
        await reply(update.effective_message, labels(lang)["private"])
        return
    text, keyboard = settings(context.user_data, lang, paused=await notifications.delivery_paused())
    await render_card(update, text, keyboard)


async def on_settings(update, context):
    parts = update.callback_query.data.split(":")
    action = parts[1]
    lang = user_lang(update, context)
    if action == "noop":  # a row heading
        await update.callback_query.answer()
        return
    if action == "lead" and len(parts) == 4 and parts[3].isdigit():
        kind, lead = parts[2], int(parts[3])
        allowed = notifications.CLASS_LEADS if kind == "class" else notifications.DEADLINE_LEADS
        chosen = set(notifications.leads(context.user_data, kind))
        if kind in ("class", "deadline") and lead in allowed and update.effective_chat.type == "private":
            if lead in chosen and len(chosen) == 1:
                await update.callback_query.answer(labels(lang)["times_keep_one"], show_alert=True)
                return
            chosen.symmetric_difference_update({lead})
            context.user_data[f"{kind}_leads"] = sorted(chosen)
        action = "times"
    await update.callback_query.answer()
    if update.effective_chat.type != "private":
        return
    if action == "times":
        text, keyboard = times_card(context.user_data, lang)
        await render_card(update, text, keyboard)
        return
    if action in ("deadline", "class"):
        key = "deadline_notifications" if action == "deadline" else "class_notifications"
        context.user_data[key] = not notifications.enabled(context.user_data, key)
        context.user_data.pop("reminders_blocked", None)
        account = "moodle" if action == "deadline" else "portal"
        if context.user_data[key] and not context.user_data.get(account):
            text, keyboard = account_needed_card(action, lang)
            await render_card(update, text, keyboard)
            return
    await cmd_notifications(update, context)
    if action in ("deadline", "class") and notifications.enabled(context.user_data, key):
        await notifications.check_now(context.application, update.effective_user.id)


async def personal_schedule_card(data, lang, query="", page=0):
    t = labels(lang)
    if not data.get("portal"):
        made_up = reminder_demo.timetable(data, lang)  # the test account after /test
        if made_up:
            return _schedule_lines(t, made_up, page, reminder_demo.texts(lang)["timetable_note"])
        return t["connect_for_schedule"], InlineKeyboardMarkup([
            [InlineKeyboardButton(t["connect_portal"], callback_data="notify:link_portal")],
            [InlineKeyboardButton(t["settings"], callback_data="notify:home")],
        ])
    try:
        items = await notifications.personal_classes(data)
    except grade.PortalError as exc:
        if exc.key in ("session_expired", "two_factor_required"):
            data.pop("portal", None)
            data.pop("personal_schedule_cache", None)
            text, keyboard = await personal_schedule_card(data, lang, query, page)
            if exc.key == "two_factor_required":
                text = t["portal_two_factor_required"] + "\n\n" + text
            return text, keyboard
        notifications.watch_portal(data)
        saved = await saved_schedule.load((data.get("portal") or {}).get("student_id"))
        if saved and saved["items"]:
            text, keyboard = _schedule_lines(t, saved["items"], page)
            return t["unavailable"] + "\n" + t["saved_schedule_note"] + "\n\n" + text, keyboard
        return t["unavailable"] + "\n" + t["portal_watch_note"], InlineKeyboardMarkup([
            [InlineKeyboardButton(t["schedule"], callback_data="schedule:home")],
            [InlineKeyboardButton(t["settings"], callback_data="notify:home")],
        ])
    return _schedule_lines(t, items, page)


def _schedule_lines(t, items, page, source=None):
    page = max(0, min(page, max(0, (len(items) - 1) // 8)))
    lines = [t["schedule"], source or t["portal_schedule"]]
    for item in items[page * 8:(page + 1) * 8]:
        lines += ["", f"{item['day']} {item['start']}–{item.get('end') or '?'} · "
                  f"{item.get('room') or t['tbc']}\n{item['course']} · {item['title']}"]
    if not items:
        lines += ["", t["empty_portal_schedule"]]
    nav = []
    if page:
        nav.append(InlineKeyboardButton(t["previous"], callback_data=f"schedule:page:{page - 1}"))
    if (page + 1) * 8 < len(items):
        nav.append(InlineKeyboardButton(t["next"], callback_data=f"schedule:page:{page + 1}"))
    keyboard = ([nav] if nav else []) + [[InlineKeyboardButton(t["settings"], callback_data="notify:home")]]
    return "\n".join(lines), InlineKeyboardMarkup(keyboard)


async def show_schedule(update, context, query="", page=0):
    lang = user_lang(update, context)
    if update.effective_chat.type != "private":
        await reply(update.effective_message, labels(lang)["private"])
        return
    context.user_data["schedule_search"] = query[:100]
    try:
        text, keyboard = await personal_schedule_card(context.user_data, lang, query, page)
    except rooms.ScheduleError:
        await reply(update.effective_message, labels(lang)["unavailable"])
        return
    await render_card(update, text, keyboard)


async def cmd_schedule(update, context):
    await show_schedule(update, context, " ".join(context.args or [])[:100])


async def on_schedule(update, context):
    await update.callback_query.answer()
    if update.effective_chat.type != "private":
        return
    parts = update.callback_query.data.split(":")
    query = context.user_data.get("schedule_search", "")
    page = 0
    if parts[1] == "home":
        query = ""
    elif parts[1] == "page" and parts[-1].isdigit():
        page = int(parts[-1])
    # Old section-selection buttons now open the personal timetable only.
    await show_schedule(update, context, query, page)


def register(app):
    app.add_handler(CommandHandler(["notify", "notifications"], cmd_notifications, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("schedule", cmd_schedule, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_settings, pattern=SETTINGS_PATTERN))
    app.add_handler(CallbackQueryHandler(on_schedule, pattern=r"^schedule:(home|toggle:[a-f0-9]{16}|page:\d+)$"))
