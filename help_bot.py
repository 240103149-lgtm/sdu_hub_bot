"""The help desk in Telegram (help_desk.py holds the tickets and texts).

    student        /help -> "Write to the administrator" (or /start help)
                   -> the next message becomes a ticket for the administrators
    administrator  reply to the ticket message (or /reply T-XXXXX text): the
                   student gets the answer and can reply to it to continue
                   /admin: the recent tickets
"""
from __future__ import annotations

import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import bot_store
import core
import help_desk


def _lang(context: ContextTypes.DEFAULT_TYPE) -> str:
    stored = context.user_data.get("lang") if context.user_data is not None else None
    return core.normalize_lang(stored or core.DEFAULT_LANG)


def write_button(lang: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(help_desk.text("button", lang), callback_data="help:write")


def _who(update: Update) -> str:
    user = update.effective_user
    name = " ".join(part for part in (user.first_name, user.last_name) if part) or "—"
    handle = f"@{user.username}, " if user.username else ""
    return f"{name} ({handle}id {user.id})"


async def start_writing(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The "Write to the administrator" button, or the t.me/<bot>?start=help link."""
    lang = _lang(context)
    message = update.effective_message
    if update.effective_chat.type != "private":
        return
    if not help_desk.admin_ids():
        await message.reply_text(help_desk.text("not_configured", lang))
        return
    context.user_data["help_waiting"] = time.time()
    await message.reply_text(help_desk.text("prompt", lang), reply_markup=InlineKeyboardMarkup(
        [[InlineKeyboardButton(help_desk.text("cancel_button", lang), callback_data="help:cancel")]]))


async def on_write(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    await start_writing(update, context)


async def on_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    context.user_data.pop("help_waiting", None)
    try:
        await query.edit_message_text(help_desk.text("cancelled", _lang(context)))
    except TelegramError:
        pass


async def _deliver_answer(update: Update, context: ContextTypes.DEFAULT_TYPE, ticket_id: str, answer: str) -> None:
    lang = _lang(context)
    message = update.effective_message
    ticket = await help_desk.load_ticket(ticket_id)
    if ticket is None:
        await message.reply_text(help_desk.text("admin_unknown", lang).format(ticket=f"#{ticket_id}"))
        return
    if not ticket.get("chat_id"):
        contact = ticket.get("contact") or help_desk.text("admin_no_contact", lang)
        await message.reply_text(help_desk.text("admin_web_ticket", lang).format(contact=contact))
        return
    try:
        await context.bot.send_message(chat_id=ticket["chat_id"], text=help_desk.answer_message(ticket, answer),
                                       parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except TelegramError:
        await message.reply_text(help_desk.text("admin_failed", lang))
        return
    ticket["answered"] = True
    await help_desk.save_ticket(ticket)
    await message.reply_text(help_desk.text("admin_delivered", lang).format(ticket=f"#{ticket_id}"))


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Before every other handler: tickets, answers and follow-ups. Anything
    else goes on to the assistant as usual."""
    message = update.message
    user = update.effective_user
    if message is None or user is None or not message.text:
        return
    replied = message.reply_to_message
    replied_ticket = None
    if replied is not None and replied.from_user is not None and replied.from_user.id == context.bot.id:
        replied_ticket = help_desk.ticket_in(replied.text or replied.caption)

    # An administrator answers a ticket by replying to it.
    if replied_ticket and help_desk.is_admin(user.id):
        await _deliver_answer(update, context, replied_ticket, message.text)
        raise ApplicationHandlerStop

    lang = _lang(context)
    # A student replies to an answer: the conversation goes on in the same ticket.
    if replied_ticket:
        ticket = await help_desk.load_ticket(replied_ticket)
        if ticket and ticket.get("chat_id") == update.effective_chat.id:
            ticket["answered"] = False
            await help_desk.save_ticket(ticket)
            sent = await help_desk.notify_admins(help_desk.admin_message(ticket, follow_up=message.text[:help_desk.MAX_TEXT]), bot=context.bot)
            await message.reply_text(help_desk.text("sent" if sent else "failed", lang).format(ticket=f"#{ticket['id']}"))
            raise ApplicationHandlerStop

    # The message after "Write to the administrator".
    waiting = context.user_data.get("help_waiting") if context.user_data is not None else None
    if not waiting:
        return
    context.user_data.pop("help_waiting", None)
    from telegram_bot import keyboard_action

    if time.time() - float(waiting) > help_desk.WAIT_SECONDS or keyboard_action(message.text):
        return  # an old button, or a tap on the keyboard: not a message for the administrator
    if len(message.text) > help_desk.MAX_TEXT:
        context.user_data["help_waiting"] = time.time()
        await message.reply_text(help_desk.text("too_long", lang).format(limit=help_desk.MAX_TEXT))
        raise ApplicationHandlerStop
    ticket = await help_desk.open_ticket(source="telegram", message=message.text, lang=lang,
                                         chat_id=update.effective_chat.id, who=_who(update))
    sent = await help_desk.notify_admins(help_desk.admin_message(ticket), bot=context.bot)
    await message.reply_text(help_desk.text("sent" if sent else "failed", lang).format(ticket=f"#{ticket['id']}"))
    raise ApplicationHandlerStop


async def cmd_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/reply T-XXXXX text (administrators)."""
    lang = _lang(context)
    if not help_desk.is_admin(update.effective_user.id):
        await update.effective_message.reply_text(help_desk.text("admin_only", lang))
        return
    parts = (update.effective_message.text or "").split(maxsplit=2)
    ticket_id = help_desk.ticket_in(parts[1].upper()) if len(parts) > 1 else None
    if not ticket_id or len(parts) < 3 or not parts[2].strip():
        await update.effective_message.reply_text(help_desk.text("reply_usage", lang))
        return
    await _deliver_answer(update, context, ticket_id, parts[2])


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/admin: the administrator's inbox."""
    if not help_desk.is_admin(update.effective_user.id):
        await update.effective_message.reply_text(help_desk.text("admin_only", _lang(context)))
        return
    reminders = None
    store = bot_store.current()
    if store is not None:
        try:
            reminders = len(await store.reminder_users())
        except bot_store.StoreError:
            reminders = None
    await update.effective_message.reply_text(help_desk.panel_message(await help_desk.recent_tickets(), reminders),
                                              parse_mode=ParseMode.HTML, disable_web_page_preview=True)


def register(app: Application) -> None:
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_text), group=-1)
    app.add_handler(CallbackQueryHandler(on_write, pattern=r"^help:write$"))
    app.add_handler(CallbackQueryHandler(on_cancel, pattern=r"^help:cancel$"))
    app.add_handler(CommandHandler("reply", cmd_reply))
    app.add_handler(CommandHandler("admin", cmd_admin))
    if not help_desk.admin_ids():
        print("[help] ADMIN_IDS is empty: the Help button tells students the administrator is not set up yet")
