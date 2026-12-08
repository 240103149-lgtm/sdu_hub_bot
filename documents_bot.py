"""/documents - US8: check enrollment documents before taking them to SDU.

    /documents  or the 📄 menu button (private chat only)
      |- portal not linked ...... sign in first (the shared portal sign-in in
      |                           accounts_bot), then the checklist opens
      |- no track yet ........... [🎓 State grant] [💳 Tuition-based]
      '- checklist .............. a button per document
            tap a document, send the file -> format and size are checked, then
                the AI checks that it IS that document and meets the conditions
                of the official list (doc_check.py). The result goes into the
                checklist: ✅ meets the conditions · ⚠️ does not, and why ·
                ❓ unclear · ⏳ the format is right, the content is not checked yet

The bot sends the documents nowhere and keeps only the result of each check,
never the file. Students take the originals and copies to the SDU Admissions
Office themselves; the office checks that they are genuine.

The rules, the results and the database live in documents.py.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import datetime
from functools import wraps

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import core
import doc_check
import documents
import i18n
import grade_bot
from documents import MISSING, NOT_READY, READY, UNCHECKED, UNCLEAR
from telegram_bot import keep_typing, on_unsupported, render_chunks, user_lang

UPLOAD_TTL = 600     # seconds a chosen document waits for its file

ICONS = {MISSING: "⬜", READY: "✅", NOT_READY: "⚠️", UNCLEAR: "❓", UNCHECKED: "⏳"}
TRACK_ICONS = {"grant": "🎓", "paid": "💳"}

# What each outcome of the AI check (doc_check.py) is recorded as.
RESULT_OF = {"ok": READY, "unmet": NOT_READY, "wrong": NOT_READY, "unclear": UNCLEAR,
             "unavailable": UNCHECKED, "off": UNCHECKED}

# ------------------------------------------------------------------ texts ----

T: dict[str, dict[str, str]] = i18n.by_key("documents")  # locales/<lang>.json, section "documents"


def t(key: str, lang: str) -> str:
    return T[key].get(core.normalize_lang(lang), T[key]["en"])


# ---------------------------------------------------------------- helpers ----


def _student_id(context: ContextTypes.DEFAULT_TYPE) -> str | None:
    """The student number confirmed by the portal sign-in (US7), if any."""
    portal = (context.user_data or {}).get("portal") or {}
    value = str(portal.get("student_id") or "").strip()
    return value or None


def _mb(size: int | float) -> str:
    """Megabytes without a needless '.0': 10485760 -> '10', 1300000 -> '1.2'."""
    return f"{size / (1024 * 1024):.1f}".removesuffix(".0")


def _formats(formats) -> str:
    return ", ".join(fmt.upper() for fmt in formats)


async def _send(bot, chat_id: int, source: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Plain text with **bold** as Telegram HTML; long texts are split."""
    chunks = render_chunks(source)
    for index, chunk in enumerate(chunks):
        await bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=markup if index == len(chunks) - 1 else None,
        )


async def _edit(update: Update, source: str, markup: InlineKeyboardMarkup | None) -> None:
    """Redraw the message under a tapped button; send a new one if that fails."""
    chunks = render_chunks(source)
    if len(chunks) == 1:
        try:
            await update.callback_query.edit_message_text(
                chunks[0], parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=markup
            )
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return
    await _send(update.get_bot(), update.effective_chat.id, source, markup)


async def _set_buttons(query, keyboard: InlineKeyboardMarkup | None) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=keyboard)
    except TelegramError as exc:
        if "not modified" not in str(exc).lower():
            print(f"[documents] could not change the buttons: {exc}")


def guarded(handler):
    """A missing checklist file or a database failure becomes a polite message."""

    @wraps(handler)
    async def run(update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            return await handler(update, context)
        except documents.CatalogError as exc:
            key, detail = "catalog_missing", exc
        except (sqlite3.Error, documents.StorageError) as exc:
            key, detail = "storage_error", repr(exc)
        print(f"[documents] {detail}")
        if update.callback_query:
            try:
                await update.callback_query.answer()
            except TelegramError:
                pass
        if update.effective_chat:
            await update.get_bot().send_message(
                chat_id=update.effective_chat.id, text=t(key, user_lang(update, context))
            )
        return ConversationHandler.END

    return run


# -------------------------------------------------------------- rendering ----


def _kind_name(detected: str | None, catalog: documents.Catalog, lang: str) -> str:
    """What the file looks like instead: 'a passport', or «School certificate» for
    another checklist document."""
    if detected and f"kind_{detected}" in T:
        return t(f"kind_{detected}", lang)
    other = catalog.get(detected or "")
    return f"«{other.label(lang)}»" if other else t("kind_other_document", lang)


def _why(doc: documents.DocType, check: documents.DocCheck, catalog: documents.Catalog, lang: str) -> str:
    """Why a document does not meet the conditions, for its checklist line."""
    failed = [cond.fail(lang) for cond in doc.conditions if cond.id in check.unmet]
    if failed:
        return "; ".join(failed)
    if check.detected:
        return t("why_looks_like", lang).format(kind=_kind_name(check.detected, catalog, lang))
    return t("why_other", lang)  # e.g. a condition the list no longer has


def _doc_line(doc: documents.DocType, check: documents.DocCheck | None, catalog: documents.Catalog, lang: str) -> str:
    result = check.result if check else MISSING
    if result == MISSING:
        state = doc.condition(lang) if not doc.required and doc.when else t("doc_missing", lang)
    elif result == NOT_READY:
        state = t("doc_not_ready", lang).format(why=_why(doc, check, catalog, lang))
    else:
        state = t(f"doc_{result}", lang)
    return f"{ICONS.get(result, '•')} {doc.label(lang)} — {state}"


def checklist_text(catalog: documents.Catalog, checklist: documents.Checklist, lang: str) -> str:
    lang = core.normalize_lang(lang)
    track = checklist.track
    required = catalog.required(track)
    left = documents.not_ready(catalog, checklist)
    lines = [
        f"📄 **{t('title', lang)}** · {TRACK_ICONS.get(track, '')} {catalog.track_name(track, lang)}",
        t("student", lang).format(id=checklist.student_id),
        "",
        t("all_ready", lang) if not left else t("progress", lang).format(done=len(required) - len(left),
                                                                          total=len(required)),
        "",
        f"**{t('required', lang)}**",
    ]
    docs = catalog.for_track(track)
    lines += [_doc_line(doc, checklist.checks.get(doc.id), catalog, lang) for doc in docs if doc.required]
    optional = [doc for doc in docs if not doc.required]
    if optional:
        lines += ["", f"**{t('optional', lang)}**"]
        lines += [_doc_line(doc, checklist.checks.get(doc.id), catalog, lang) for doc in optional]
    all_formats = list(dict.fromkeys(fmt for doc in docs for fmt in doc.formats))
    checked = catalog.checked
    try:
        checked = datetime.strptime(catalog.checked, "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        pass
    lines += [
        "",
        t("rules", lang).format(formats=_formats(all_formats), mb=_mb(catalog.max_bytes)),
        t("source", lang).format(url=catalog.source, date=checked),
        "",
        t("prototype", lang),
    ]
    return "\n".join(lines)


def checklist_keyboard(catalog: documents.Catalog, checklist: documents.Checklist, lang: str) -> InlineKeyboardMarkup:
    """A button for every document: to check it, or to check a new file of it."""
    buttons = []
    for doc in catalog.for_track(checklist.track):
        check = checklist.checks.get(doc.id)
        label = f"{ICONS.get(check.result if check else MISSING, '•')} {doc.label(lang, short=True)}"
        buttons.append(InlineKeyboardButton(label, callback_data=f"docs:up:{doc.id}"))
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(t("btn_refresh", lang), callback_data="docs:refresh"),
                 InlineKeyboardButton(t("btn_track", lang), callback_data="docs:tracks")])
    return InlineKeyboardMarkup(rows)


def track_keyboard(catalog: documents.Catalog, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"{TRACK_ICONS.get(track, '')} {catalog.track_name(track, lang)}".strip(),
            callback_data=f"docs:track:{track}",
        )
        for track in catalog.tracks
    ]])


def _board(student_id: str, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    """The checklist (or the track question) for a signed-in student."""
    catalog = documents.load_catalog()
    checklist = documents.store().get(student_id)
    if checklist is None or checklist.track not in catalog.tracks:
        return f"{t('choose_track', lang)}\n\n{t('prototype', lang)}", track_keyboard(catalog, lang)
    return checklist_text(catalog, checklist, lang), checklist_keyboard(catalog, checklist, lang)


# --------------------------------------------------------- student flow ----


@guarded
async def cmd_documents(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """/documents and the 📄 menu button. An entry point of the shared sign-in
    conversation in accounts_bot: without a linked portal it asks to sign in."""
    lang = user_lang(update, context)
    student_id = _student_id(context)
    if student_id is None:
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(t("btn_signin", lang), callback_data="docs:signin"),
            InlineKeyboardButton(t("btn_cancel", lang), callback_data="docs:nosignin"),
        ]])
        text = f"{t('need_link', lang)}\n\n{t('prototype', lang)}"
        await update.effective_message.reply_text(text, reply_markup=keyboard)
        return grade_bot.CHOOSE
    text, markup = _board(student_id, lang)
    await _send(context.bot, update.effective_chat.id, text, markup)
    return ConversationHandler.END


async def on_signin_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """[🔐 Sign in] continues with the portal sign-in steps of grade_bot."""
    lang = user_lang(update, context)
    query = update.callback_query
    await query.answer()
    if query.data == "docs:nosignin":
        await query.edit_message_text(t("cancelled", lang))
        return ConversationHandler.END
    await query.edit_message_text(grade_bot.t("ask_id", lang))
    return grade_bot.ASK_ID


@guarded
async def show_documents(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Open the checklist in a new message (used right after the sign-in)."""
    student_id = _student_id(context)
    if student_id is None:
        return
    text, markup = _board(student_id, user_lang(update, context))
    await _send(context.bot, update.effective_chat.id, text, markup)


@guarded
async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """docs:track:<id> · docs:tracks · docs:up:<doc> · docs:stop · docs:refresh · docs:recheck
    (docs:submit and docs:unchecked are buttons of the old review flow)"""
    query = update.callback_query
    lang = user_lang(update, context)
    chat_id = update.effective_chat.id
    if update.effective_chat.type != "private":
        await query.answer(t("private_only", lang), show_alert=True)
        return
    student_id = _student_id(context)
    action, _, arg = query.data.removeprefix("docs:").partition(":")
    if student_id is None or action in ("signin", "nosignin"):  # signed out, or an old button
        await query.answer()
        await _send(context.bot, chat_id, t("start_again", lang))
        return

    catalog = documents.load_catalog()
    if action == "stop":
        context.user_data.pop("doc_pending", None)
        await query.answer()
        await _edit(update, t("upload_cancelled", lang), None)
        return
    if action == "track" and arg in catalog.tracks:
        documents.store().start(catalog, student_id, arg)
    if action == "tracks":
        await query.answer()
        await _edit(update, t("choose_track", lang), track_keyboard(catalog, lang))
        return
    if action == "up":
        await _ask_for_file(update, context, catalog, student_id, arg, lang)
        return
    if action in ("recheck", "unchecked"):
        await _recheck(update, context, catalog, student_id, action, lang)
        return
    await query.answer()
    await _edit(update, *_board(student_id, lang))


async def _ask_for_file(update, context, catalog, student_id: str, doc_id: str, lang: str) -> None:
    query = update.callback_query
    checklist = documents.store().get(student_id)
    doc = catalog.get(doc_id)
    if checklist is None or doc is None or checklist.track not in doc.tracks:
        await query.answer()
        await _send(context.bot, update.effective_chat.id, *_board(student_id, lang))
        return
    context.user_data["doc_pending"] = {"type": doc.id, "at": time.time()}
    await query.answer()
    cancel = InlineKeyboardMarkup([[InlineKeyboardButton(t("btn_cancel", lang), callback_data="docs:stop")]])
    text = t("ask_file", lang).format(doc=doc.label(lang), formats=_formats(doc.formats), mb=_mb(catalog.max_bytes))
    if doc.note(lang):
        text += f"\nℹ️ {doc.note(lang)}"
    await _send(context.bot, update.effective_chat.id, text, cancel)


@guarded
async def on_file(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A document or photo in the private chat: the file for the chosen document."""
    message = update.effective_message
    lang = user_lang(update, context)
    chat_id = update.effective_chat.id
    pending = context.user_data.get("doc_pending")
    if pending and time.time() - pending.get("at", 0) > UPLOAD_TTL:
        context.user_data.pop("doc_pending", None)
        pending = None

    student_id = _student_id(context)
    checklist = documents.store().get(student_id) if student_id else None
    if checklist is None:
        await on_unsupported(update, context)  # not using /documents: the old answer
        return
    catalog = documents.load_catalog()
    doc = catalog.get(pending["type"]) if pending else None
    if doc is None or checklist.track not in doc.tracks:
        context.user_data.pop("doc_pending", None)
        text = f"{t('no_type', lang)}\n\n{checklist_text(catalog, checklist, lang)}"
        await _send(context.bot, chat_id, text, checklist_keyboard(catalog, checklist, lang))
        return

    if message.document:
        item = message.document
        file_name, mime_type = item.file_name, item.mime_type
    else:  # a photo Telegram has compressed: always JPEG
        item = message.photo[-1]
        file_name, mime_type = None, "image/jpeg"
    problem = documents.check_file(doc, file_name, mime_type, item.file_size, catalog.max_bytes)
    if problem == "bad_format":
        got = documents.describe_format(file_name, mime_type)
        text = t("bad_format", lang).format(doc=doc.label(lang), got=got, formats=_formats(doc.formats))
        await _send(context.bot, chat_id, text)
        return  # nothing is recorded; the document stays chosen, so the right file can follow
    if problem == "too_large":
        text = t("too_large", lang).format(doc=doc.label(lang), size=_mb(item.file_size), mb=_mb(catalog.max_bytes))
        await _send(context.bot, chat_id, text)
        return

    upload = {"type": doc.id, "file_id": item.file_id, "file_name": file_name, "mime_type": mime_type}
    await _check_and_record(context, chat_id, catalog, student_id, doc, upload, lang)


async def _check_and_record(context, chat_id: int, catalog, student_id: str, doc, upload: dict, lang: str) -> None:
    """Check the file, keep the result (never the file) and show the checklist."""
    verdict = await _check_type(context, chat_id, catalog, doc, upload, lang)
    checklist = documents.store().record(
        catalog, student_id, doc.id, RESULT_OF[verdict.outcome],
        detected=(verdict.detected or "") if verdict.outcome == "wrong" else "", unmet=verdict.unmet,
    )
    if verdict.outcome == "unavailable":  # [🔄 Check again] needs the file for a while
        context.user_data["doc_unchecked"] = {**upload, "at": time.time()}
    else:
        context.user_data.pop("doc_unchecked", None)
    if verdict.outcome in ("wrong", "unclear", "unmet"):
        context.user_data["doc_pending"] = {"type": doc.id, "at": time.time()}  # the right file can follow
    else:
        context.user_data.pop("doc_pending", None)
    await _send(context.bot, chat_id, checklist_text(catalog, checklist, lang),
                checklist_keyboard(catalog, checklist, lang))


async def _recheck(update, context, catalog, student_id: str, action: str, lang: str) -> None:
    """[🔄 Check again] under "the automatic check is not available": the file
    waits in user_data for UPLOAD_TTL seconds."""
    query = update.callback_query
    upload = context.user_data.get("doc_unchecked")
    doc = catalog.get(upload["type"]) if upload else None
    checklist = documents.store().get(student_id)
    if action != "recheck" or doc is None or checklist is None or checklist.track not in doc.tracks \
            or time.time() - upload.get("at", 0) > UPLOAD_TTL:
        context.user_data.pop("doc_unchecked", None)
        await query.answer(t("unchecked_expired", lang), show_alert=True)
        return
    await query.answer()
    await _set_buttons(query, None)  # each tap checks once
    await _check_and_record(context, update.effective_chat.id, catalog, student_id, doc, upload, lang)


AI_MIME = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


async def _check_type(context, chat_id: int, catalog, doc, upload: dict, lang: str) -> doc_check.Verdict:
    """The AI check (doc_check.py). Shows "Checking…" and replaces it with the
    result. The file is downloaded into memory only, for this check; nothing
    read from it is stored or logged."""
    name = doc.label(lang)
    if not doc_check.enabled():
        await context.bot.send_message(chat_id=chat_id, text=t("check_off", lang).format(doc=name))
        return doc_check.Verdict("off")
    status = await context.bot.send_message(chat_id, t("checking", lang).format(doc=name))
    typing = asyncio.create_task(keep_typing(context.bot, chat_id))
    try:
        telegram_file = await context.bot.get_file(upload["file_id"])
        data = bytes(await telegram_file.download_as_bytearray())
        mime = AI_MIME[documents.file_format(upload["file_name"], upload["mime_type"])]
        verdict = await asyncio.to_thread(doc_check.check, data, mime, doc, catalog)
        del data
    except TelegramError as exc:
        print(f"[documents] could not download the file for the AI check: {exc}")
        verdict = doc_check.Verdict("unavailable")
    finally:
        typing.cancel()

    markup = None
    if verdict.outcome == "wrong":
        text = t("check_wrong", lang).format(doc=name, kind=_kind_name(verdict.detected, catalog, lang))
    elif verdict.outcome == "unmet":
        items = "\n".join(f"• {cond.fail(lang)}" for cond in doc.conditions if cond.id in verdict.unmet)
        text = t("check_unmet", lang).format(doc=name, items=items)
    elif verdict.outcome == "unclear":
        text = t("check_unclear", lang).format(doc=name)
    elif verdict.outcome == "unavailable":
        text = t("check_unavailable", lang).format(doc=name)
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(t("btn_recheck", lang), callback_data="docs:recheck")]])
    else:
        text = t("check_ok", lang).format(doc=name)
    try:
        await status.edit_text(text, reply_markup=markup)
    except TelegramError:
        await context.bot.send_message(chat_id, text, reply_markup=markup)
    return verdict


async def on_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cancel while a file is awaited (runs before the sign-in /cancel)."""
    if context.user_data is None or context.user_data.pop("doc_pending", None) is None:
        return
    if context.user_data.get("login_flow"):
        return  # a sign-in is open too: its own /cancel answers
    await update.effective_message.reply_text(t("upload_cancelled", user_lang(update, context)))
    raise ApplicationHandlerStop


# ----------------------------------------------------------- registration ----


def register_documents(app: Application) -> None:
    """/documents itself and the 📄 menu button are entry points of the shared
    sign-in conversation (accounts_bot). This adds the buttons and the file
    handler. Call it before the generic handlers."""
    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("cancel", on_cancel), group=-1)
    app.add_handler(CallbackQueryHandler(on_button, pattern=r"^docs:"))
    app.add_handler(MessageHandler(private & (filters.Document.ALL | filters.PHOTO), on_file))
    if not doc_check.enabled():
        print("[documents] the AI document check is off (no GEMINI_API_KEY): uploads are checked for format only")
