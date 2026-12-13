"""/grade - link the student's university portal account to the bot.

Flow (all texts in kk / ru / en, following the language chosen in the bot):

    /grade
      |- already linked ........... show grades
      '- not linked ............... "sign in to the portal?"  [Register] [Cancel]
            |- Cancel ............. "you cancelled" - end
            '- Register
                 -> student number
                 -> password        (the message is deleted right away)
                 -> 2FA code        (sent to the student's e-mail; deleted too)
                 -> linked

What is kept: the student number and the portal *session cookies*, in the
student's own user_data. The password is never stored; the 2FA code is used
once. /unlink removes everything.

Sign-in routing is owned by accounts_bot.register_accounts.
register_grade adds the menu, transcript navigation and unlink command.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time
from dataclasses import dataclass, field

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
)

import core
import grade
import i18n
import demo_account
import login_guard
import notifications
from grade import PortalError
from telegram_bot import keep_typing, retry_keyboard, user_lang

CHOOSE, ASK_ID, ASK_PASSWORD, ASK_CODE = range(4)

MAX_CODE_ATTEMPTS = 3
PENDING_TTL = 600  # seconds a half-finished sign-in may wait for the 2FA code

# ------------------------------------------------------------------ texts ----

G: dict[str, dict[str, str]] = i18n.by_key("grade")  # locales/<lang>.json, section "grade"



def t(key: str, lang: str) -> str:
    return G[key].get(core.normalize_lang(lang), G[key]["en"])


def _error_text(exc: PortalError, lang: str) -> str:
    if exc.key not in G:
        return core.msg("unexpected", lang)
    return t(exc.key, lang).replace("{command}", "/grade")


# ------------------------------------------------------- pending sign-ins ----


@dataclass
class _Pending:
    login: grade.PortalLogin
    student_id: str
    attempts: int = 0
    created: float = field(default_factory=time.monotonic)


# A PortalLogin holds a live HTTP session, which cannot be pickled, so it lives
# here (in memory, per Telegram user) rather than in user_data.
PENDING: dict[int, _Pending] = {}


async def _drop_pending(user_id: int) -> None:
    pending = PENDING.pop(user_id, None)
    if pending is not None:
        await pending.login.close()


async def _purge_stale() -> None:
    now = time.monotonic()
    for user_id in [u for u, p in PENDING.items() if now - p.created > PENDING_TTL]:
        await _drop_pending(user_id)


async def _forget(message) -> None:
    """Delete a message that contained a secret (password / 2FA code)."""
    try:
        await message.delete()
    except TelegramError as exc:
        print(f"[grade] could not delete a secret message: {exc}")


def _link(context: ContextTypes.DEFAULT_TYPE, student_id: str, cookies: dict[str, str]) -> None:
    context.user_data["portal"] = {"student_id": student_id, "cookies": cookies}
    context.user_data.pop("personal_schedule_cache", None)
    context.user_data.pop("portal_expired", None)
    context.user_data.get("reminders_sent", {}).pop("portal:expired", None)
    login_guard.note_signed_in(context.user_data)


# --------------------------------------------------------------- handlers ----


async def cmd_grade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    await _purge_stale()
    await _drop_pending(update.effective_user.id)

    if context.user_data.get("portal"):
        await _show_grades(update, context, lang)
        return ConversationHandler.END

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(t("btn_register", lang), callback_data="grade:register"),
                InlineKeyboardButton(t("btn_cancel", lang), callback_data="grade:cancel"),
            ]
        ]
    )
    await update.effective_message.reply_text(t("need_link", lang), reply_markup=keyboard)
    return CHOOSE


async def on_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    query = update.callback_query
    await query.answer()

    if query.data == "grade:cancel":
        await query.edit_message_text(t("cancelled", lang))
        return ConversationHandler.END

    await query.edit_message_text(t("ask_id", lang))
    return ASK_ID


async def on_student_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    value = (update.message.text or "").strip()
    if not core.valid_student_id(value):
        await update.effective_message.reply_text(t("invalid_id", lang))
        return ASK_ID

    locked = await login_guard.locked_for_shared(context.bot_data, "portal", value)
    if locked:  # US7: no password is asked for, and the portal is not contacted
        await update.effective_message.reply_text(login_guard.locked_text(lang, locked))
        return ConversationHandler.END

    context.user_data["grade_sid"] = value
    await update.effective_message.reply_text(t("ask_password", lang))
    return ASK_PASSWORD


def _change_id_keyboard(lang: str) -> InlineKeyboardMarkup:
    """Under "wrong password": the mistake may be in the student number instead."""
    return InlineKeyboardMarkup([[InlineKeyboardButton(t("btn_change_id", lang), callback_data="grade:newid")]])


async def on_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    user_id = update.effective_user.id
    password = update.message.text or ""
    await _forget(update.message)

    student_id = context.user_data.pop("grade_sid", "")
    if not student_id or not password:
        await context.bot.send_message(update.effective_chat.id, t("session_lost", lang))
        return ConversationHandler.END

    locked = await login_guard.locked_for_shared(context.bot_data, "portal", student_id)
    if locked:
        await context.bot.send_message(update.effective_chat.id, login_guard.locked_text(lang, locked))
        return ConversationHandler.END

    await _drop_pending(user_id)
    status = await context.bot.send_message(update.effective_chat.id, t("logging_in", lang))
    typing = asyncio.create_task(keep_typing(context.bot, update.effective_chat.id))
    login = grade.PortalLogin()
    started = time.monotonic()
    demo = demo_account.is_demo_id(student_id)  # the test account never reaches MySDU
    try:
        if demo:
            if not demo_account.matches(student_id, password):
                raise PortalError("bad_credentials")
            needs_code = False
        else:
            needs_code = await login.submit_credentials(student_id, password)
    except PortalError as exc:
        await login.close()
        if exc.key == "bad_credentials":
            # US7: every wrong password counts. Until the account locks, the
            # student simply types the password again here - no command needed,
            # and a retyped password can never land in the AI chat.
            left = await login_guard.record_failure_shared(context.bot_data, "portal", student_id)
            if left:
                context.user_data["grade_sid"] = student_id
                text = f"{t('wrong_credentials', lang)} {login_guard.attempts_text(lang, left)}\n{t('retry_password', lang)}"
                await status.edit_text(text, reply_markup=_change_id_keyboard(lang))
                return ASK_PASSWORD
            await status.edit_text(login_guard.locked_text(lang, login_guard.LOCK_SECONDS))
        elif exc.key == "unavailable":
            import notifications

            notifications.watch_portal(context.user_data)
            await status.edit_text(_error_text(exc, lang) + "\n" + i18n.section(lang, "notifications")["portal_watch_note"])
        else:
            await status.edit_text(_error_text(exc, lang))
        login_guard.note_failed_signin(context.user_data)
        return ConversationHandler.END
    except Exception as exc:  # noqa: BLE001 - the student still gets an answer
        await login.close()
        print(f"[grade] unexpected error during sign-in: {exc!r}")
        login_guard.note_failed_signin(context.user_data)
        await status.edit_text(core.msg("unexpected", lang))
        return ConversationHandler.END
    finally:
        typing.cancel()
        password = ""  # never kept longer than this request

    login_guard.log_timing("portal", "password check", time.monotonic() - started)
    await login_guard.record_success_shared(context.bot_data, "portal", student_id)
    if needs_code:
        PENDING[user_id] = _Pending(login=login, student_id=student_id)
        await status.edit_text(t("ask_code", lang))
        return ASK_CODE

    _link(context, student_id, demo_account.portal_cookies() if demo else login.cookies())
    await login.close()
    await status.edit_text(t("linked_ok", lang))
    return ConversationHandler.END


async def on_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    user_id = update.effective_user.id
    code = (update.message.text or "").strip()
    await _forget(update.message)

    pending = PENDING.get(user_id)
    if pending is None or time.monotonic() - pending.created > PENDING_TTL:
        await _drop_pending(user_id)
        await context.bot.send_message(update.effective_chat.id, t("session_lost", lang))
        return ConversationHandler.END

    typing = asyncio.create_task(keep_typing(context.bot, update.effective_chat.id))
    started = time.monotonic()
    try:
        await pending.login.submit_code(code)
        login_guard.log_timing("portal", "e-mail code check", time.monotonic() - started)
    except PortalError as exc:
        if exc.key == "bad_code":
            pending.attempts += 1
            if pending.attempts < MAX_CODE_ATTEMPTS:
                await context.bot.send_message(update.effective_chat.id, t("bad_code", lang))
                return ASK_CODE
            await _drop_pending(user_id)
            login_guard.note_failed_signin(context.user_data)
            await context.bot.send_message(update.effective_chat.id, t("too_many_codes", lang))
            return ConversationHandler.END
        await _drop_pending(user_id)
        login_guard.note_failed_signin(context.user_data)
        await context.bot.send_message(update.effective_chat.id, _error_text(exc, lang))
        return ConversationHandler.END
    except Exception as exc:  # noqa: BLE001
        await _drop_pending(user_id)
        print(f"[grade] unexpected error during 2FA: {exc!r}")
        login_guard.note_failed_signin(context.user_data)
        await context.bot.send_message(update.effective_chat.id, core.msg("unexpected", lang))
        return ConversationHandler.END
    finally:
        typing.cancel()

    _link(context, pending.student_id, pending.login.cookies())
    await _drop_pending(user_id)
    await context.bot.send_message(update.effective_chat.id, t("linked_ok", lang))
    return ConversationHandler.END


async def on_change_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """[🔢 Change student number] under "wrong password": ask for it again."""
    lang = user_lang(update, context)
    query = update.callback_query
    await query.answer()
    context.user_data.pop("grade_sid", None)
    await query.edit_message_text(t("ask_id", lang))
    return ASK_ID


async def on_stale_change_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The same button after the sign-in has already ended."""
    await update.callback_query.answer(t("session_lost", user_lang(update, context)), show_alert=True)


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = user_lang(update, context)
    context.user_data.pop("grade_sid", None)
    await _drop_pending(update.effective_user.id)
    await update.effective_message.reply_text(t("cancelled", lang))
    return ConversationHandler.END


async def cmd_unlink(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = user_lang(update, context)
    _CACHE.pop(update.effective_user.id, None)
    portal = context.user_data.pop("portal", None)
    context.user_data.pop("portal_expired", None)  # signing out stops the reminders too
    if portal is None:
        await update.effective_message.reply_text(t("not_linked", lang))
        return
    import saved_schedule
    await saved_schedule.forget(portal.get("student_id"))
    await update.effective_message.reply_text(t("unlinked", lang))


# ------------------------------------------------------------- transcript ----

TRANSCRIPT_TTL = 300  # seconds a downloaded transcript is reused while the student flips pages
NUMBERS_PER_ROW = 3  # semester buttons ("2025–26 · 1") per row

# Kept in memory (not in user_data): parsed pages are cheap to re-download.
_CACHE: dict[int, tuple[float, list[grade.Semester]]] = {}


async def _load_semesters(
    context: ContextTypes.DEFAULT_TYPE, user_id: int, force: bool = False
) -> list[grade.Semester]:
    cached = _CACHE.get(user_id)
    if cached and not force and time.monotonic() - cached[0] < TRANSCRIPT_TTL:
        return cached[1]
    portal = context.user_data.get("portal") or {}
    semesters = await grade.fetch_transcript(portal.get("cookies") or {})
    _CACHE[user_id] = (time.monotonic(), semesters)
    return semesters


def _e(value: str) -> str:
    return html.escape(value or "", quote=False)


# Course names come from the portal in one language. They are translated into
# the student's language (chosen in /start) with Gemini, once per name.
_NAMES: dict[tuple[str, str], str] = {}
TRANSLATE_BUDGET = 8.0  # seconds; after that the original names are shown


def _translate_blocking(names: list[str], lang: str) -> list[str]:
    language = core.LANGS[lang]
    system = (
        f"You translate university course names into {language}. Use the standard academic "
        f"wording a {language}-speaking university would use. If a name is already in "
        f"{language}, return it unchanged. Return ONLY a JSON array of strings with exactly "
        "the same number of items, in the same order. No comments and no code fences."
    )
    response = core.ask_gemini(
        [json.dumps(names, ensure_ascii=False)], system, deadline=time.monotonic() + TRANSLATE_BUDGET
    )
    text = (response.text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    result = json.loads(text)
    if not (isinstance(result, list) and len(result) == len(names) and all(isinstance(x, str) for x in result)):
        raise ValueError("translation came back in an unexpected shape")
    return [x.strip() or src for x, src in zip(result, names)]


async def _translate_names(names: list[str], lang: str) -> dict[str, str]:
    """original name -> name in `lang`. Never raises: on any problem the
    student simply sees the portal's original names."""
    todo = [n for n in dict.fromkeys(names) if (lang, n) not in _NAMES]
    if todo:
        try:
            for source, translated in zip(todo, await asyncio.to_thread(_translate_blocking, todo, lang)):
                _NAMES[(lang, source)] = translated
        except Exception as exc:  # noqa: BLE001
            print(f"[grade] could not translate course names, showing originals: {exc!r}")
    return {n: _NAMES.get((lang, n), n) for n in names}


def _title(sem: grade.Semester, lang: str) -> str:
    """"2024 - 2025. 2" -> "2024–2025, семестр 2" (or kk / en)."""
    match = re.match(r"^(\d{4})\s*-\s*(\d{4})\.\s*(\d+)$", sem.title)
    if not match:
        return sem.title
    return t("semester_title", lang).format(years=f"{match.group(1)}–{match.group(2)}", n=match.group(3))


def _render(
    sem: grade.Semester, index: int, total: int, lang: str, names: dict[str, str] | None = None
) -> str:
    """One line per course:  📌 CSS 217 | Software Architecture | 5 ECTS | B+

    US5: a grade the portal has not published yet (empty, or "IP" - in
    progress) is labelled "Not published"; it is never shown as a zero.
    """
    names = names or {}
    lines = [f"📊 <b>{_e(_title(sem, lang))}</b>  ({index + 1}/{total})", ""]
    for course in sem.courses:
        mark = course.letter or course.score.replace("*", "").strip()
        parts = [f"<b>{_e(course.code)}</b>", _e(names.get(course.name, course.name))]
        if course.ects:
            parts.append(f"{_e(course.ects)} ECTS")
        if mark and mark.upper() != "IP":
            parts.append(f"<b>{_e(mark)}</b>")
        else:
            parts.append(f"<i>{_e(t('not_published', lang))}</i>")
        lines.append("📌 " + " | ".join(parts))

    totals = [
        f"ECTS {sem.ects}" if sem.ects else "",
        f"SPA {sem.spa}" if sem.spa else "",
        f"GPA {sem.gpa}" if sem.gpa else "",
    ]
    totals = [x for x in totals if x]
    if totals:
        lines += ["", "<b>Σ</b>  " + "  ·  ".join(_e(x) for x in totals)]
    return "\n".join(lines)


async def _page(semesters: list[grade.Semester], index: int, lang: str):
    """Text + keyboard for one semester, with course names in the student's language."""
    sem = semesters[index]
    names = await _translate_names([c.name for c in sem.courses], lang)
    return (
        _render(sem, index, len(semesters), lang, names),
        _keyboard(semesters, index, lang),
    )


def _render_courses(
    matches: list[tuple[grade.Semester, grade.Course]], lang: str, names: dict[str, str] | None = None
) -> str:
    """One block per matching course - every attempt, when it was retaken:

        📘 MAT 156 · Discrete Mathematics
        🗓 2025–2026, Semester 2 · 6 ECTS
        Score 91 · A- · 3.67
    """
    names = names or {}
    blocks = []
    for semester, course in matches:
        mark = course.letter or course.score.replace("*", "").strip()
        details = [_e(_title(semester, lang))] + ([f"{_e(course.ects)} ECTS"] if course.ects else [])
        if mark and mark.upper() != "IP":
            result = [f"<b>{_e(mark)}</b>"]
            score = course.score.replace("*", "").strip()
            if course.letter and score:
                result.insert(0, f"{_e(t('score', lang))} {_e(score)}")
            if course.points:
                result.append(_e(course.points))
        else:  # US5: in progress or not published yet - never a zero
            result = [f"<i>{_e(t('not_published', lang))}</i>"]
        blocks.append("\n".join([
            f"📘 <b>{_e(course.code)}</b> · {_e(names.get(course.name, course.name))}",
            "🗓 " + " · ".join(details),
            " · ".join(result),
        ]))
    return "\n\n".join(blocks)


async def course_page(matches: list[tuple[grade.Semester, grade.Course]], lang: str):
    """Text + keyboard for the grades of one course (the AI assistant's
    "my grade in Discrete Mathematics"); the button opens all the grades."""
    names = await _translate_names([course.name for _, course in matches], lang)
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(t("btn_all_grades", lang), callback_data="gr:now")]])
    return _render_courses(matches, lang, names), keyboard


def _short(sem: grade.Semester, index: int) -> str:
    """A semester button: "2025–26 · 1" from "2025 - 2026. 1" (else its number)."""
    match = re.match(r"^(\d{4})\s*-\s*(\d{4})\.\s*(\d+)$", sem.title)
    return f"{match.group(1)}–{match.group(2)[2:]} · {match.group(3)}" if match else str(index + 1)


def _keyboard(semesters: list[grade.Semester], index: int, lang: str) -> InlineKeyboardMarkup:
    """Top: the previous and the next semester. Below: every semester by its
    year and number ("2025–26 · 1"), the open one marked with ✓."""
    total = len(semesters)
    top = []
    if index > 0:
        top.append(InlineKeyboardButton(t("btn_prev", lang), callback_data=f"gr:{index - 1}"))
    if index < total - 1:
        top.append(InlineKeyboardButton(t("btn_next", lang), callback_data=f"gr:{index + 1}"))
    labels = [("✓ " if i == index else "") + _short(sem, i) for i, sem in enumerate(semesters)]
    buttons = [InlineKeyboardButton(label, callback_data=f"gr:{i}") for i, label in enumerate(labels)]
    rows = ([top] if top else []) + [buttons[i : i + NUMBERS_PER_ROW] for i in range(0, total, NUMBERS_PER_ROW)]
    return InlineKeyboardMarkup(rows)


def _records_error(exc: PortalError, lang: str, data: dict | None = None) -> tuple[str, InlineKeyboardMarkup | None]:
    """A temporary failure gets the US5 message and Retry; it is never shown
    as an empty transcript. During an outage the bot also promises to say
    when MySDU works again (notifications.watch_portal)."""
    if exc.key == "unavailable":
        text = t("records_unavailable", lang)
        if data is not None:
            import notifications

            notifications.watch_portal(data)
            text += "\n" + i18n.section(core.normalize_lang(lang), "notifications")["portal_watch_note"]
        return text, retry_keyboard("gr:retry", lang)
    return _error_text(exc, lang), None


async def _show_grades(update: Update, context: ContextTypes.DEFAULT_TYPE, lang: str) -> None:
    """/grade for a linked student: open the latest semester."""
    typing = asyncio.create_task(keep_typing(context.bot, update.effective_chat.id))
    try:
        semesters = await _load_semesters(context, update.effective_user.id, force=True)
        page = await _page(semesters, len(semesters) - 1, lang) if semesters else None
    except PortalError as exc:
        if exc.key in ("session_expired", "two_factor_required"):
            notifications.session_ended(context.user_data)
            _CACHE.pop(update.effective_user.id, None)
        text, retry = _records_error(exc, lang, context.user_data)
        await update.effective_message.reply_text(text, reply_markup=retry)
        return
    except Exception as exc:  # noqa: BLE001
        print(f"[grade] unexpected error while reading grades: {exc!r}")
        await update.effective_message.reply_text(core.msg("unexpected", lang))
        return
    finally:
        typing.cancel()

    if page is None:
        await update.effective_message.reply_text(t("grades_empty", lang))
        return
    text, keyboard = page
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def show_after_sign_in(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/grade continues by itself once the sign-in succeeds: the student does
    not have to send /grade again to see the grades."""
    await _show_grades(update, context, user_lang(update, context))


async def on_grade_nav(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A tap on Previous / Now / a semester number."""
    lang = user_lang(update, context)
    query = update.callback_query
    await query.answer()

    if not context.user_data.get("portal"):
        await query.edit_message_text(t("not_linked", lang))
        return
    arg = query.data.split(":", 1)[1]
    try:
        # Retry after a failure always asks the portal again instead of the cache.
        semesters = await _load_semesters(context, update.effective_user.id, force=arg == "retry")
        page = None
        if semesters:
            index = len(semesters) - 1 if arg in ("now", "retry") else min(int(arg), len(semesters) - 1)
            page = await _page(semesters, index, lang)
    except PortalError as exc:
        if exc.key in ("session_expired", "two_factor_required"):
            notifications.session_ended(context.user_data)
            _CACHE.pop(update.effective_user.id, None)
        text, retry = _records_error(exc, lang, context.user_data)
        await query.edit_message_text(text, reply_markup=retry)
        return
    except Exception as exc:  # noqa: BLE001
        print(f"[grade] unexpected error while flipping semesters: {exc!r}")
        await query.edit_message_text(core.msg("unexpected", lang))
        return

    if page is None:
        await query.edit_message_text(t("grades_empty", lang))
        return
    text, keyboard = page
    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():  # tapping the open semester is harmless
            raise


# ----------------------------------------------------------- registration ----


def register_grade(app: Application) -> None:
    """Add /grade and /unlink to the bot. Call it BEFORE the generic text
    handler is added, so the sign-in steps get the student's messages first."""
    app.add_handler(CallbackQueryHandler(on_grade_nav, pattern=r"^gr:(now|retry|\d+)$"))
    app.add_handler(CallbackQueryHandler(on_stale_change_id, pattern=r"^grade:newid$"))
    app.add_handler(CommandHandler("unlink", cmd_unlink))
