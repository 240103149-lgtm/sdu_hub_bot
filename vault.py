"""Remembered sign-ins ("Remember me on this device") that the team cannot read.

When a student ticks "Remember me", their MySDU or Moodle username and password
are encrypted with a random key made for that one browser:

    browser  cookie sdu_web_vault = {"id", "key"}   HttpOnly, 180 days, sent only
             to /api/me, and itself encrypted with the site secret (web_accounts)
    Redis    sduhub:bot:vault:<id>:<account> = Fernet(key)({"u": username, "p": password})

The key is never stored on our side: it lives only in the student's browser. The
database holds ciphertext that nobody on the SDU Hub team (or anyone with a copy
of the database) can open. When the MySDU or Moodle session expires, the site
signs in again with the remembered password while the student is using it. A
wrong (changed) password erases the entry, Disconnect erases it, and so does
signing in again without "Remember me".

Without a Redis database (bot_store.current() is None) nothing is remembered.
"""
from __future__ import annotations

import json
import logging
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken

import bot_store

log = logging.getLogger(__name__)

TTL = 180 * 86400  # seconds a remembered sign-in is kept, renewed by every use
ACCOUNTS = ("mysdu", "moodle")
_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{20,64}")


def new_device() -> dict:
    """A fresh browser identity: a random id and a random encryption key."""
    return {"id": secrets.token_urlsafe(24), "key": Fernet.generate_key().decode()}


def valid(device) -> bool:
    if not isinstance(device, dict) or not _DEVICE_ID.fullmatch(str(device.get("id") or "")):
        return False
    try:
        Fernet(str(device.get("key") or "").encode())
    except (ValueError, TypeError):
        return False
    return True


def _key(device: dict, account: str) -> str:
    if account not in ACCOUNTS:
        raise ValueError(account)
    return f"{bot_store.PREFIX}vault:{device['id']}:{account}"


def available() -> bool:
    return bot_store.current() is not None


async def save(device: dict, account: str, username: str, password: str) -> bool:
    """Remember this sign-in for the browser; True if it was stored."""
    store = bot_store.current()
    if store is None or not valid(device) or not username or not password:
        return False
    sealed = Fernet(device["key"].encode()).encrypt(
        json.dumps({"u": username, "p": password}, separators=(",", ":")).encode()).decode()
    try:
        await store.command("SET", _key(device, account), sealed, "EX", TTL)
    except bot_store.StoreError as exc:
        log.warning("Vault: could not save (%s)", exc)
        return False
    return True


async def load(device: dict | None, account: str) -> tuple[str, str] | None:
    """(username, password) remembered for this browser, or None."""
    store = bot_store.current()
    if store is None or not valid(device):
        return None
    try:
        sealed = await store.command("GET", _key(device, account))
    except bot_store.StoreError as exc:
        log.warning("Vault: could not read (%s)", exc)
        return None
    if not sealed:
        return None
    try:
        data = json.loads(Fernet(device["key"].encode()).decrypt(str(sealed).encode()))
        return str(data["u"]), str(data["p"])
    except (InvalidToken, ValueError, KeyError, TypeError):
        return None


async def forget(device: dict | None, account: str | None = None) -> None:
    """Erase one remembered account (or both) of this browser."""
    store = bot_store.current()
    if store is None or not valid(device):
        return
    try:
        await store.command("DEL", *(_key(device, name) for name in ([account] if account else ACCOUNTS)))
    except bot_store.StoreError as exc:
        log.warning("Vault: could not delete (%s)", exc)
