"""One private-chat conversation for portal and Moodle sign-in.

Switching /grade <-> /deadline ends the previous login. Other bot commands
also end it, then run normally. Passwords never reach the AI text handler.

After a successful sign-in the student's request continues by itself:
/grade shows the grades, /deadline the deadlines, /documents the checklist,
/login the personal menu - and a question the AI assistant could not answer
without an account ("What are my grades?") is answered right away
(assistant_bot.resume). The assistant's [🔐 Sign in] button (auth:portal /
auth:moodle) enters this same conversation, so the password is only ever
typed into these steps, whose messages are deleted.
"""
from __future__ import annotations

from functools import wraps
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CommandHandler, ConversationHandler, CallbackQueryHandler, MessageHandler, filters

import deadline_bot as deadline
import documents_bot as docs
import grade_bot as grade
import i18n
import login_bot as login
import login_guard
import telegram_bot as bot

FLOW_TTL = 600
A = i18n.by_key("accounts")  # locales/<lang>.json, section "accounts"


def texts_for(feature):
    """The module whose t() words the sign-in messages of this feature."""
    return {"deadline": deadline, "assistant_moodle": deadline, "notify_moodle": deadline, "documents": docs, "login": login}.get(feature, grade)


async def clear_login(update, context):
    await grade._drop_pending(update.effective_user.id)
    context.user_data.pop("grade_sid", None)
    deadline._close_flow(update.effective_user.id, context)
    context.user_data.pop("login_flow", None)
    context.user_data.pop("login_started", None)
    login_guard.note_signin_closed(context.user_data)


def entry(feature, callback):
    @wraps(callback)
    async def run(update, context):
        await clear_login(update, context)
        context.user_data["login_flow"] = feature
        context.user_data["login_started"] = time.monotonic()
        login_guard.note_signin_started(context.user_data)
        state = await callback(update, context)
        if state == ConversationHandler.END:
            await clear_login(update, context)
        return state
    return run


def step(callback):
    @wraps(callback)
    async def run(update, context):
        feature = context.user_data.get("login_flow", "grade")
        if time.monotonic() - context.user_data.get("login_started", 0) >= FLOW_TTL:
            await clear_login(update, context)
            if update.callback_query:
                await update.callback_query.answer()
            elif update.message and login_guard.looks_like_password(update.message.text):
                # Probably the password, typed after the sign-in expired: delete it too.
                await grade._forget(update.message)
                login_guard.note_failed_signin(context.user_data)
            module = texts_for(feature)
            await update.effective_message.reply_text(module.t("session_lost", bot.user_lang(update, context)))
            return ConversationHandler.END
        state = await callback(update, context)
        if state == ConversationHandler.END:
            await clear_login(update, context)
            # Signed in: continue with what the student asked for.
            if feature == "documents" and context.user_data.get("portal"):
                await docs.show_documents(update, context)
            elif feature == "login" and context.user_data.get("portal"):
                await login.after_login(update, context)
            elif feature == "grade" and context.user_data.get("portal"):
                await grade.show_after_sign_in(update, context)
            if feature in ("notify_portal", "notify_moodle"):
                from notifications_bot import cmd_notifications
                import notifications

                await cmd_notifications(update, context)
                await notifications.check_now(context.application, update.effective_user.id)
            if feature in ("login", "assistant_portal", "assistant_moodle"):
                from assistant_bot import resume  # a question waiting for this sign-in
                await resume(update, context)
        return state
    return run


async def cancel(update, context):
    feature = context.user_data.get("login_flow", "grade")
    lang = bot.user_lang(update, context)
    await clear_login(update, context)
    module = texts_for(feature)
    await update.effective_message.reply_text(module.t("cancelled", lang))
    return ConversationHandler.END


def leave(callback):
    @wraps(callback)
    async def run(update, context):
        await clear_login(update, context)
        await callback(update, context)
        return ConversationHandler.END
    return run


async def private_only(update, context):
    await update.effective_message.reply_text(A["private_only"][bot.user_lang(update, context)])


async def assistant_portal(update, context):
    """[🔐 Sign in] under the AI assistant's offer: straight to the student number."""
    if context.user_data.get("portal"):  # signed in meanwhile: just answer the question
        from assistant_bot import resume
        await resume(update, context)
        return ConversationHandler.END
    await update.callback_query.edit_message_text(grade.t("ask_id", bot.user_lang(update, context)))
    return grade.ASK_ID


async def assistant_moodle(update, context):
    """The same for Moodle: straight to the Moodle username."""
    if context.user_data.get("moodle"):
        from assistant_bot import resume
        await resume(update, context)
        return ConversationHandler.END
    deadline._open_flow(update.effective_user.id)
    await update.callback_query.edit_message_text(deadline.t("ask_user", bot.user_lang(update, context)))
    return deadline.ASK_USER


def typed_choice(portal: bool):
    """A typed answer to "Connect now?" (✅ Sign up / ✖️ Cancel): "иә", "да",
    "ok" work like the first button, "жоқ", "нет", "later" like the second.
    Anything else is a new question: the sign-in is left and the AI answers it."""
    async def run(update, context):
        answer = login_guard.yes_no(update.message.text)
        lang = bot.user_lang(update, context)
        if answer is True:
            if portal:
                await update.effective_message.reply_text(grade.t("ask_id", lang))
                return grade.ASK_ID
            deadline._open_flow(update.effective_user.id)
            await update.effective_message.reply_text(deadline.t("ask_user", lang))
            return deadline.ASK_USER
        if answer is False:
            return await cancel(update, context)
        await clear_login(update, context)
        from assistant_bot import answer_question

        await answer_question(update, context)
        return ConversationHandler.END
    return run


class PendingAnswer(filters.MessageFilter):
    """A short yes/no typed right after the AI assistant offered a sign-in
    ([🔐 Sign in] [✖️ Not now]). It reads the student's saved state, so it never
    matches during a sign-in (a password is never taken for an answer)."""

    def __init__(self, app):
        super().__init__(name="PendingAnswer")
        self.app = app

    def filter(self, message) -> bool:
        from assistant_bot import PENDING_TTL

        user = message.from_user
        if user is None or message.chat.type != "private":
            return False
        data = self.app.user_data.get(user.id) or {}
        pending = data.get("pending_ask")
        if not pending or data.get("login_flow") or time.time() - pending.get("at", 0) > PENDING_TTL:
            return False
        return login_guard.yes_no(message.text) is not None


async def typed_pending(update, context):
    """The typed answer to the assistant's sign-in offer."""
    pending = context.user_data.get("pending_ask") or {}
    lang = bot.user_lang(update, context)
    if login_guard.yes_no(update.message.text) is False:
        from assistant_bot import t as assistant_text

        context.user_data.pop("pending_ask", None)
        await update.effective_message.reply_text(assistant_text("later", lang))
        return ConversationHandler.END
    if pending.get("account") == "moodle":
        if context.user_data.get("moodle"):
            from assistant_bot import resume
            await resume(update, context)
            return ConversationHandler.END
        deadline._open_flow(update.effective_user.id)
        await update.effective_message.reply_text(deadline.t("ask_user", lang))
        return deadline.ASK_USER
    if context.user_data.get("portal"):
        from assistant_bot import resume
        await resume(update, context)
        return ConversationHandler.END
    await update.effective_message.reply_text(grade.t("ask_id", lang))
    return grade.ASK_ID


async def pending_entry(update, context):
    feature = "assistant_moodle" if (context.user_data.get("pending_ask") or {}).get("account") == "moodle" \
        else "assistant_portal"
    return await entry(feature, typed_pending)(update, context)


async def reminder_signin(update, context):
    """Link an account directly from /notify without involving the AI."""
    if update.callback_query.data == "notify:link_portal":
        if context.user_data.get("portal"):
            return ConversationHandler.END
        await update.callback_query.edit_message_text(grade.t("ask_id", bot.user_lang(update, context)))
        return grade.ASK_ID
    if context.user_data.get("moodle"):
        return ConversationHandler.END
    deadline._open_flow(update.effective_user.id)
    await update.callback_query.edit_message_text(deadline.t("ask_user", bot.user_lang(update, context)))
    return deadline.ASK_USER


def menu_entry(feature, callback):
    """Enter the shared sign-in conversation from a main-menu button."""
    begin = entry(feature, callback)

    async def run(update, context):
        await update.callback_query.answer()
        if update.effective_chat.type != "private":
            await private_only(update, context)
            return ConversationHandler.END
        return await begin(update, context)
    return run


def account_keyboard(context, lang):
    """Grades and deadlines first (they sign the student in when needed),
    then sign in, link Moodle or unlink: one button per account."""
    t = lambda key: A[key][lang]
    from notifications_bot import labels as reminder_labels

    portal = login._student_id(context)
    moodle = (context.user_data or {}).get("moodle")
    labels = bot.KEYBOARD_LABELS[lang]
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(labels["grade"], callback_data="menu:grade"),
         InlineKeyboardButton(labels["deadline"], callback_data="menu:deadline")],
        [InlineKeyboardButton(reminder_labels(lang)["settings"], callback_data="notify:home"),
         InlineKeyboardButton(reminder_labels(lang)["schedule"], callback_data="schedule:home")],
        [InlineKeyboardButton(t("btn_unlink_portal") if portal else t("btn_signin_portal"),
                              callback_data="account:unlink" if portal else "account:login")],
        [InlineKeyboardButton(t("btn_unlink_moodle") if moodle else t("btn_link_moodle"),
                              callback_data="account:unlink_moodle" if moodle else "menu:deadline")],
    ])


async def cmd_account(update, context):
    """/account: one place for both accounts (replaces /login, /unlink and
    /unlink_moodle in the menu; those commands still work)."""
    if update.effective_chat.type != "private":
        await private_only(update, context)
        return
    lang = bot.user_lang(update, context)
    portal = login._student_id(context)
    moodle = (context.user_data or {}).get("moodle")
    lines = [
        A["account_title"][lang],
        A["account_portal_on"][lang].format(id=portal) if portal else A["account_portal_off"][lang],
        A["account_moodle_on"][lang] if moodle else A["account_moodle_off"][lang],
    ]
    await bot.reply(update.effective_message, "\n".join(lines), reply_markup=account_keyboard(context, lang))


def account_button(callback):
    """An /account button that runs a plain command handler."""
    async def run(update, context):
        await update.callback_query.answer()
        await callback(update, context)
    return run


def register_accounts(app):
    from notifications_bot import SETTINGS_PATTERN, cmd_notifications, cmd_schedule, on_settings, on_schedule
    from events_bot import cmd_events
    from reminder_demo_bot import cmd_test
    from rooms_bot import cmd_rooms

    private = filters.ChatType.PRIVATE
    # Keyboard taps are not a student number or a password.
    only_text = filters.TEXT & ~filters.COMMAND & private & ~filters.Text(bot.keyboard_labels(*bot.KEYBOARD_ACTIONS, *bot.OLD_KEYBOARD_ACTIONS))
    tapped = lambda *actions: private & filters.Text(bot.keyboard_labels(*actions))
    commands = {
        "notify": cmd_notifications, "notifications": cmd_notifications, "schedule": cmd_schedule,
        "start": bot.cmd_start, "help": bot.cmd_help, "lang": bot.cmd_lang,
        "reset": bot.cmd_reset, "guide": bot.cmd_guide,
        "rooms": cmd_rooms, "room": cmd_rooms, "events": cmd_events,
        "unlink": grade.cmd_unlink, "unlink_moodle": deadline.cmd_unlink_moodle,
        "review": docs.cmd_review, "account": cmd_account, "test": cmd_test,
    }
    app.add_handler(ConversationHandler(
        entry_points=[
            CallbackQueryHandler(menu_entry("notify_portal", reminder_signin), pattern=r"^notify:link_portal$"),
            CallbackQueryHandler(menu_entry("notify_moodle", reminder_signin), pattern=r"^notify:link_moodle$"),
            CallbackQueryHandler(menu_entry("grade", grade.cmd_grade), pattern=r"^menu:grade$"),
            CallbackQueryHandler(menu_entry("deadline", deadline.cmd_deadline), pattern=r"^menu:deadline$"),
            CallbackQueryHandler(menu_entry("documents", docs.cmd_documents), pattern=r"^menu:documents$"),
            CallbackQueryHandler(menu_entry("login", login.cmd_login), pattern=r"^account:login$"),
            CallbackQueryHandler(menu_entry("assistant_portal", assistant_portal), pattern=r"^auth:portal$"),
            CallbackQueryHandler(menu_entry("assistant_moodle", assistant_moodle), pattern=r"^auth:moodle$"),
            MessageHandler(filters.TEXT & ~filters.COMMAND & PendingAnswer(app), pending_entry),
            MessageHandler(tapped("grade"), entry("grade", grade.cmd_grade)),
            MessageHandler(tapped("deadline"), entry("deadline", deadline.cmd_deadline)),
            MessageHandler(tapped("documents"), entry("documents", docs.cmd_documents)),
            CommandHandler("grade", entry("grade", grade.cmd_grade), filters=private),
            CommandHandler(["deadline", "deadlines"], entry("deadline", deadline.cmd_deadline), filters=private),
            CommandHandler("documents", entry("documents", docs.cmd_documents), filters=private),
            CommandHandler("login", entry("login", login.cmd_login), filters=private),
        ],
        states={
            grade.CHOOSE: [
                CallbackQueryHandler(step(grade.on_choice), pattern=r"^grade:(register|cancel)$"),
                CallbackQueryHandler(step(docs.on_signin_choice), pattern=r"^docs:(signin|nosignin)$"),
                CallbackQueryHandler(step(login.on_choice), pattern=r"^login:(signin|cancel)$"),
                MessageHandler(only_text, step(typed_choice(portal=True))),
            ],
            grade.ASK_ID: [MessageHandler(only_text, step(grade.on_student_id))],
            grade.ASK_PASSWORD: [
                MessageHandler(only_text, step(grade.on_password)),
                CallbackQueryHandler(step(grade.on_change_id), pattern=r"^grade:newid$"),
            ],
            grade.ASK_CODE: [MessageHandler(only_text, step(grade.on_code))],
            deadline.CHOOSE: [CallbackQueryHandler(step(deadline.on_choice), pattern=r"^deadline:(register|cancel)$"),
                              MessageHandler(only_text, step(typed_choice(portal=False)))],
            deadline.ASK_USER: [MessageHandler(only_text, step(deadline.on_username))],
            deadline.ASK_PASS: [
                MessageHandler(only_text, step(deadline.on_password)),
                CallbackQueryHandler(step(deadline.on_change_user), pattern=r"^deadline:newuser$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CallbackQueryHandler(leave(bot.on_menu), pattern=bot.MENU_PATTERN),
            CallbackQueryHandler(leave(bot.on_section), pattern=bot.SECTION_PATTERN),
            CallbackQueryHandler(leave(bot.on_lang_chosen), pattern=r"^lang:"),
            MessageHandler(tapped(*bot.KEYBOARD_ACTIONS, "calendar", "rooms", "events", "news", "canteen", "guide", "account"),
                           leave(bot.on_keyboard_button)),
            CallbackQueryHandler(leave(on_settings), pattern=SETTINGS_PATTERN),
            CallbackQueryHandler(leave(on_schedule), pattern=r"^schedule:(home|toggle:[a-f0-9]{16}|page:\d+)$"),
            CallbackQueryHandler(leave(account_button(grade.cmd_unlink)), pattern=r"^account:unlink$"),
            CallbackQueryHandler(leave(account_button(deadline.cmd_unlink_moodle)), pattern=r"^account:unlink_moodle$"),
        ] + [
            CommandHandler(name, leave(callback)) for name, callback in commands.items()
        ] + [MessageHandler(filters.COMMAND, cancel)],
        allow_reentry=True,
    ))
    grade.register_grade(app)
    deadline.register_deadline(app)
    app.add_handler(CommandHandler(["grade", "deadline", "deadlines", "documents", "login"], private_only, filters=~private))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("account", cmd_account))
    app.add_handler(CallbackQueryHandler(account_button(grade.cmd_unlink), pattern=r"^account:unlink$"))
    app.add_handler(CallbackQueryHandler(account_button(deadline.cmd_unlink_moodle), pattern=r"^account:unlink_moodle$"))
