"""US7: sign-in protection shared by the portal (/grade, /documents, /login)
and Moodle (/deadline) sign-ins.

    - After MAX_FAILURES wrong passwords in a row for one account, signing in
      to that account through the bot is locked for LOCK_MINUTES; the bot then
      says "Account temporarily locked" and does not contact the portal.
    - Every sign-in is timed against the 3-second target and logged, like the
      chatbot's answers (US1).

Failures are counted per account (student number / Moodle username), not per
Telegram user, so trying one account from several chats does not help. They
live in bot_data, which the bot's persistence keeps across restarts, and,
when Redis is configured, also in Redis (the *_shared functions), so every
Vercel instance and the website's own sign-in see the same lock.
"""
from __future__ import annotations

import math
import os
import re
import time

import core
import i18n

MAX_FAILURES = int(os.getenv("LOGIN_MAX_FAILURES", "5"))
LOCK_SECONDS = float(os.getenv("LOGIN_LOCK_MINUTES", "15")) * 60
TARGET_SECONDS = float(os.getenv("LOGIN_TARGET_SECONDS", "3"))

TEXTS = i18n.by_key("accounts")  # locales/<lang>.json, section "accounts"


def _table(bot_data: dict) -> dict:
    return bot_data.setdefault("login_failures", {})


def _key(system: str, account: str) -> str:
    return f"{system}:{account.strip().lower()}"


def locked_for(bot_data: dict, system: str, account: str, now: float | None = None) -> float:
    """Seconds the account's sign-in stays locked; 0 when it is not locked."""
    now = time.time() if now is None else now
    entry = _table(bot_data).get(_key(system, account))
    return max(0.0, entry.get("until", 0) - now) if entry else 0.0


def record_failure(bot_data: dict, system: str, account: str, now: float | None = None) -> int:
    """One wrong password. Returns the attempts left; 0 means it is locked now."""
    now = time.time() if now is None else now
    entry = _table(bot_data).setdefault(_key(system, account), {"count": 0, "until": 0})
    if entry["until"] and entry["until"] <= now:  # an old lock has ended: start again
        entry.update(count=0, until=0)
    entry["count"] += 1
    if entry["count"] >= MAX_FAILURES:
        entry.update(count=0, until=now + LOCK_SECONDS)
        print(f"[auth] {system} sign-in for {account!r} locked for {LOCK_SECONDS / 60:g} min")
        return 0
    return MAX_FAILURES - entry["count"]


def record_success(bot_data: dict, system: str, account: str) -> None:
    _table(bot_data).pop(_key(system, account), None)


# --------------------------------------------- shared across instances ----
#
# bot_data lives in the memory of one process. On Vercel every instance has
# its own, and the website has none, so with Redis (bot_store) the count and
# the lock are also kept there: the bot on any instance and the website's
# sign-in then share one lock per account. Keys hold a hash of the account,
# never the student number itself. Without Redis, or when it cannot be
# reached, the in-memory table alone decides, as before.

def _redis_keys(system: str, account: str) -> tuple[str, str]:
    import hashlib

    import bot_store

    digest = hashlib.sha256(_key(system, account).encode()).hexdigest()
    return bot_store.PREFIX + "signin:fail:" + digest, bot_store.PREFIX + "signin:lock:" + digest


async def locked_for_shared(table: dict, system: str, account: str) -> float:
    """locked_for(), also counting a lock set by another instance or the website."""
    import bot_store

    local = locked_for(table, system, account)
    store = bot_store.current()
    if store is None:
        return local
    try:
        remaining = await store.command("TTL", _redis_keys(system, account)[1])
    except bot_store.StoreError:
        return local
    return max(local, float(remaining)) if isinstance(remaining, int) and remaining > 0 else local


async def record_failure_shared(table: dict, system: str, account: str) -> int:
    """record_failure(), with the count shared through Redis. Attempts left; 0 = locked."""
    import bot_store

    left = record_failure(table, system, account)
    store = bot_store.current()
    if store is None:
        return left
    fail_key, lock_key = _redis_keys(system, account)
    try:
        count = (await store.pipeline([["INCR", fail_key], ["EXPIRE", fail_key, int(LOCK_SECONDS)]]))[0]
        left = min(left, max(0, MAX_FAILURES - int(count)))
        if left == 0:
            await store.pipeline([["SET", lock_key, "1", "EX", max(1, int(LOCK_SECONDS))], ["DEL", fail_key]])
    except (bot_store.StoreError, TypeError, ValueError):
        return left
    if left == 0:  # locked by the shared count: this instance knows it too
        _table(table)[_key(system, account)] = {"count": 0, "until": time.time() + LOCK_SECONDS}
    return left


async def record_success_shared(table: dict, system: str, account: str) -> None:
    import bot_store

    record_success(table, system, account)
    store = bot_store.current()
    if store is None:
        return
    try:
        await store.command("DEL", _redis_keys(system, account)[0])
    except bot_store.StoreError:
        pass


def locked_text(lang: str, seconds: float) -> str:
    text = TEXTS["account_locked"].get(core.normalize_lang(lang), TEXTS["account_locked"]["en"])
    return text.format(max=MAX_FAILURES, minutes=max(1, math.ceil(seconds / 60)))


def attempts_text(lang: str, left: int) -> str:
    text = TEXTS["attempts_left"].get(core.normalize_lang(lang), TEXTS["attempts_left"]["en"])
    return text.format(left=left)


SECRET_WINDOW = 180  # seconds after a sign-in ended badly in which a password may be retyped


def note_failed_signin(user_data: dict) -> None:
    """A sign-in just ended without success (locked, portal down...). A password
    the student types again now must not reach the AI chat."""
    user_data["signin_failed_at"] = time.time()


def note_signed_in(user_data: dict) -> None:
    user_data.pop("signin_failed_at", None)


SIGNIN_WINDOW = 600  # seconds a sign-in may wait for its next step (accounts_bot.FLOW_TTL)


def note_signin_started(user_data: dict) -> None:
    """A sign-in conversation began. Wall-clock time: unlike time.monotonic(),
    it means the same on every server instance."""
    user_data["signin_started_at"] = time.time()


def note_signin_closed(user_data: dict) -> None:
    user_data.pop("signin_started_at", None)


def interrupted_signin(user_data: dict, text: str | None) -> bool:
    """True for a student number, username or password that reached the chat
    because the sign-in step itself was lost.

    On Vercel a pause can move the next message to a new server instance that
    has the student's saved data (bot_store) but not the conversation step,
    so without this the password would go to the AI like a question.
    """
    started = user_data.get("signin_started_at")
    return (isinstance(started, (int, float)) and 0 <= time.time() - started <= SIGNIN_WINDOW
            and looks_like_password(text))


YES_WORDS = {
    "иә", "ия", "иа", "йә", "иэ", "әрине", "арине", "жарайды", "болады", "қосайық", "қос", "кірейік", "кәне", "керек",
    "да", "даа", "ага", "угу", "давай", "конечно", "хорошо", "ладно", "подключи", "подключай", "войти",
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "ок", "окей", "go", "connect", "y", "👍", "✅",
}
NO_WORDS = {
    "жоқ", "жок", "кейін", "болмайды",
    "нет", "неа", "потом", "позже", "отмена", "отменить",
    "no", "nope", "nah", "later", "cancel", "n", "👎", "❌",
}
NO_PHRASES = {"бас тарту", "қазір емес", "керек емес", "қажет емес", "не надо", "не нужно", "не сейчас", "not now"}


def yes_no(text: str | None) -> bool | None:
    """A short typed answer to a yes/no question: True, False or None (something else).

    Only short replies count ("иә", "жоқ, кейін", "да, давай", "ok"), so a real
    question such as "да, а где посмотреть оценки?" is not taken as consent.
    """
    plain = re.sub(r"[^\w\s👍👎✅❌]", " ", (text or "").casefold()).split()
    if not plain or len(plain) > 3:
        return None
    joined = " ".join(plain)
    if joined in NO_PHRASES or plain[0] in NO_WORDS:
        return False
    if plain[0] in YES_WORDS and not any(word in NO_WORDS for word in plain[1:]):
        return True
    return None


def looks_like_password(text: str | None) -> bool:
    """One word with a digit or a symbol: "Qwerty123!" - not "GPA?" or "Почему?"."""
    word = (text or "").strip().rstrip("?")
    return (4 <= len(word) <= 64 and not any(ch.isspace() for ch in word)
            and any(ch.isalnum() for ch in word) and any(not ch.isalpha() for ch in word))


def maybe_secret(user_data: dict, text: str) -> bool:
    """True for a message that is probably a password typed again right after a
    sign-in ended (within SECRET_WINDOW)."""
    failed = user_data.get("signin_failed_at")
    return bool(failed) and time.time() - failed <= SECRET_WINDOW and looks_like_password(text)


def log_timing(system: str, step: str, seconds: float) -> None:
    """[auth] portal sign-in: 1.4s (target 3s)"""
    flag = "  <-- slower than the US7 target" if seconds > TARGET_SECONDS else ""
    print(f"[auth] {system} {step}: {seconds:.1f}s (target {TARGET_SECONDS:g}s){flag}")
