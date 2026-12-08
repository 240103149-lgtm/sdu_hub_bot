"""US8 enrollment documents: the official checklist, the file rules and the
result of checking each file.

The bot does not take documents in. Students bring the originals and copies
to the SDU Admissions Office themselves, and the office checks that they are
genuine. Before that visit the bot tells a student whether each file meets
the conditions of the official list: the right format, the right document,
readable, and the parts the list asks for (doc_check.py). Only the RESULT of
each check is kept, never the file.

Like rooms.py it knows nothing about Telegram, so the website could use the
same rules later:

    catalog = load_catalog()      # data/required_documents.json
    problem = check_file(doc_type, file_name, mime_type, size, catalog.max_bytes)
    db = store()                  # data/documents.db (SQLite), or Redis when set up
    db.start(...)  db.record(...)  db.get(...)

The checklist is copied from the official SDU admission page (see "source"
and "checked" in the JSON file). When the admissions office changes the list,
only that file is edited; it is re-read automatically.

Storage
-------
DocumentStore keeps each student's track and check results in a local SQLite
database, and RedisDocumentStore in the bot's Redis database (bot_store) when
one is set up: on Vercel /tmp is wiped on every cold start. Each public method
runs as one transaction:

    start()    choose / change the enrollment track
    record()   the result of checking one document (the newest one counts)
    get()      the track and the results

The earlier version sent the files to admissions staff for review. Its data
(the stored Telegram file ids) is removed the first time a store opens it;
only the student's track is kept.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx

BASE_DIR = Path(__file__).parent
CATALOG_FILE = BASE_DIR / "data" / "required_documents.json"

# Without a Redis database (see store()) the SQLite file is used. Vercel can
# write only to /tmp, which is wiped between cold starts, so there the Redis
# database is needed for the results to last.
DB_PATH = Path(
    os.getenv("DOCUMENTS_DB_PATH", "").strip()
    or (
        Path(tempfile.gettempdir()) / "documents.db"
        if os.getenv("VERCEL")
        else BASE_DIR / "data" / "documents.db"
    )
)

# The result of checking one document.
READY = "ready"            # meets the conditions of the official list
NOT_READY = "not_ready"    # another document, or a condition is not met
UNCLEAR = "unclear"        # too blurred, dark or cut off to check
UNCHECKED = "unchecked"    # the format is right; the AI could not check the content
MISSING = "missing"        # never stored: no file of that document checked yet
RESULTS = (READY, NOT_READY, UNCLEAR, UNCHECKED)

# File formats. The extension and the MIME type the client reports must agree.
EXTENSIONS = {"pdf": "pdf", "jpg": "jpg", "jpeg": "jpg", "png": "png"}
MIME_TYPES = {
    "pdf": {"application/pdf", "application/x-pdf"},
    "jpg": {"image/jpeg", "image/jpg", "image/pjpeg"},
    "png": {"image/png"},
}

LANG_FALLBACK = "en"
ID_PATTERN = re.compile(r"^[a-z0-9_]{1,24}$")  # short: it travels in button data


def _pick(texts: dict[str, str], lang: str) -> str:
    return texts.get(lang) or texts.get(LANG_FALLBACK) or next(iter(texts.values()), "")


# ---------------------------------------------------------------- catalog ----


class CatalogError(Exception):
    """data/required_documents.json is missing or malformed."""


@dataclass(frozen=True, eq=False)
class Condition:
    """One condition of the official list that the AI checks in the file."""
    id: str
    check: str               # the yes/no question for the model, in English
    fails: dict[str, str]    # what the student is told when it is not met

    def fail(self, lang: str) -> str:
        return _pick(self.fails, lang)


@dataclass(frozen=True, eq=False)
class DocType:
    id: str
    tracks: tuple[str, ...]
    required: bool
    formats: tuple[str, ...]
    names: dict[str, str]
    shorts: dict[str, str]
    when: dict[str, str]                 # optional documents: when they apply
    conditions: tuple[Condition, ...] = ()
    notes: dict[str, str] | None = None  # a reminder from the official page

    def label(self, lang: str, short: bool = False) -> str:
        return _pick(self.shorts, lang) if short and self.shorts else _pick(self.names, lang)

    def condition(self, lang: str) -> str:
        return _pick(self.when, lang) if self.when else ""

    def note(self, lang: str) -> str:
        return _pick(self.notes, lang) if self.notes else ""


@dataclass(frozen=True, eq=False)
class Catalog:
    source: str
    checked: str          # YYYY-MM-DD: when the list was compared with the source
    max_bytes: int
    tracks: dict[str, dict[str, str]]  # track id -> name per language, file order
    documents: tuple[DocType, ...]

    def get(self, doc_id: str) -> DocType | None:
        return next((doc for doc in self.documents if doc.id == doc_id), None)

    def for_track(self, track: str) -> list[DocType]:
        return [doc for doc in self.documents if track in doc.tracks]

    def required(self, track: str) -> list[DocType]:
        return [doc for doc in self.for_track(track) if doc.required]

    def track_name(self, track: str, lang: str) -> str:
        return _pick(self.tracks.get(track) or {track: track}, lang)


def _texts(value: Any, what: str) -> dict[str, str]:
    texts = {str(k): str(v) for k, v in dict(value).items() if str(v).strip()}
    if LANG_FALLBACK not in texts:
        raise ValueError(f"{what}: an English text is required")
    return texts


def _conditions(doc_id: str, items: Any) -> tuple[Condition, ...]:
    conditions: list[Condition] = []
    for item in items or []:
        cond_id = str(item["id"])
        if not ID_PATTERN.match(cond_id) or any(c.id == cond_id for c in conditions):
            raise ValueError(f"{doc_id}: bad or repeated condition id {cond_id!r}")
        check = str(item["check"]).strip()
        if not check:
            raise ValueError(f"{doc_id}.{cond_id}: the question for the AI check is empty")
        conditions.append(Condition(id=cond_id, check=check, fails=_texts(item["fail"], f"{doc_id}.{cond_id}")))
    return tuple(conditions)


def parse_catalog(raw: Any) -> Catalog:
    """Validate the JSON so a typo fails loudly instead of confusing students."""
    if not isinstance(raw, dict):
        raise ValueError("the file must contain a JSON object")

    tracks: dict[str, dict[str, str]] = {}
    for item in raw["tracks"]:
        track_id = str(item["id"])
        if not ID_PATTERN.match(track_id) or track_id in tracks:
            raise ValueError(f"bad or repeated track id {track_id!r}")
        tracks[track_id] = dict(item["name"])
    if not tracks:
        raise ValueError("no tracks")

    docs: list[DocType] = []
    for item in raw["documents"]:
        doc_id = str(item["id"])
        if not ID_PATTERN.match(doc_id) or any(d.id == doc_id for d in docs):
            raise ValueError(f"bad or repeated document id {doc_id!r}")
        doc_tracks = tuple(item["tracks"])
        formats = tuple(item["formats"])
        if not doc_tracks or not set(doc_tracks) <= set(tracks):
            raise ValueError(f"{doc_id}: unknown track in {doc_tracks}")
        if not formats or not set(formats) <= set(MIME_TYPES):
            raise ValueError(f"{doc_id}: formats must be among {sorted(MIME_TYPES)}")
        names = dict(item["name"])
        if LANG_FALLBACK not in names:
            raise ValueError(f"{doc_id}: an English name is required")
        docs.append(
            DocType(
                id=doc_id,
                tracks=doc_tracks,
                required=bool(item.get("required", True)),
                formats=formats,
                names=names,
                shorts=dict(item.get("short") or {}),
                when=dict(item.get("when") or {}),
                conditions=_conditions(doc_id, item.get("conditions")),
                notes=_texts(item["note"], f"{doc_id} note") if item.get("note") else None,
            )
        )
    if not docs:
        raise ValueError("no documents")

    max_mb = float(raw.get("max_file_mb", 10))
    if max_mb <= 0:
        raise ValueError("max_file_mb must be positive")
    return Catalog(
        source=str(raw.get("source", "")),
        checked=str(raw.get("checked", "")),
        max_bytes=int(max_mb * 1024 * 1024),
        tracks=tracks,
        documents=tuple(docs),
    )


_catalog_cache: tuple[Path, float, Catalog] | None = None


def load_catalog() -> Catalog:
    """The checklist, re-read only when the file has changed on disk."""
    global _catalog_cache
    path = CATALOG_FILE
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise CatalogError(f"{path} not found") from exc
    if _catalog_cache is None or _catalog_cache[:2] != (path, mtime):
        try:
            catalog = parse_catalog(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CatalogError(f"{path.name} could not be read: {exc}") from exc
        _catalog_cache = (path, mtime, catalog)
    return _catalog_cache[2]


# ------------------------------------------------------- validation rules ----


def _extension(file_name: str | None) -> str:
    name = (file_name or "").strip()
    return name.rsplit(".", 1)[1].strip().lower() if "." in name else ""


def file_format(file_name: str | None, mime_type: str | None) -> str | None:
    """'pdf', 'jpg' or 'png' - or None for anything else.

    A known extension and a known MIME type must agree, so a picture renamed
    to .pdf is not accepted as a PDF. A generic MIME type (octet-stream) is
    left to the extension.
    """
    extension = _extension(file_name)
    by_name = EXTENSIONS.get(extension) if extension else None
    if extension and by_name is None:
        return None  # .docx, .heic, .zip ...
    mime = (mime_type or "").split(";")[0].strip().lower()
    by_mime = next((fmt for fmt, types in MIME_TYPES.items() if mime in types), None)
    if by_name and by_mime and by_name != by_mime:
        return None
    return by_name or by_mime


def describe_format(file_name: str | None, mime_type: str | None) -> str:
    """What the student actually sent, for the error message: 'DOCX', 'image/heic'."""
    extension = _extension(file_name)
    return extension.upper() if extension else (mime_type or "?")


def check_file(
    doc: DocType, file_name: str | None, mime_type: str | None, size: int | None, max_bytes: int
) -> str | None:
    """None if the file can be checked as `doc`, else 'bad_format' or 'too_large'."""
    fmt = file_format(file_name, mime_type)
    if fmt is None or fmt not in doc.formats:
        return "bad_format"
    if size is not None and size > max_bytes:
        return "too_large"
    return None


# ---------------------------------------------------------------- results ----


@dataclass(frozen=True)
class DocCheck:
    doc_type: str
    result: str                 # ready | not_ready | unclear | unchecked
    detected: str               # the AI's label when the file is another document, else ""
    unmet: tuple[str, ...]      # ids of the conditions the file does not meet
    checked_at: str             # ISO 8601, UTC


@dataclass(frozen=True)
class Checklist:
    student_id: str
    track: str
    updated_at: str
    checks: dict[str, DocCheck]  # the newest result of each document


def not_ready(catalog: Catalog, checklist: Checklist) -> list[DocType]:
    """Required documents of the student's track that do not meet the conditions yet."""
    return [
        doc for doc in catalog.required(checklist.track)
        if doc.id not in checklist.checks or checklist.checks[doc.id].result != READY
    ]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate(catalog: Catalog, doc_type: str, result: str) -> None:
    if catalog.get(doc_type) is None:
        raise ValueError(f"unknown document {doc_type!r}")
    if result not in RESULTS:
        raise ValueError(f"unknown result {result!r}")


# --------------------------------------------------------------- database ----

SCHEMA = """
CREATE TABLE IF NOT EXISTS checklists (
    student_id   TEXT PRIMARY KEY,      -- university student number
    track        TEXT NOT NULL,         -- grant | paid
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_checks (
    student_id   TEXT NOT NULL REFERENCES checklists(student_id),
    doc_type     TEXT NOT NULL,
    result       TEXT NOT NULL,         -- ready | not_ready | unclear | unchecked
    detected     TEXT,                  -- the AI's label when it is another document
    unmet        TEXT,                  -- condition ids, comma-separated
    checked_at   TEXT NOT NULL,
    PRIMARY KEY (student_id, doc_type)
);
"""


class DocumentStore:
    """The students' tracks and check results in SQLite: one row per
    document, replaced by every new check of it."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._tx() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """The submissions of the old review flow: keep the track, drop the files."""
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "submissions" in tables:
            conn.execute(
                "INSERT OR IGNORE INTO checklists (student_id, track, updated_at)"
                " SELECT student_id, track, updated_at FROM submissions"
            )
        conn.execute("DROP TABLE IF EXISTS submitted_documents")
        conn.execute("DROP TABLE IF EXISTS submissions")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:  # commit on success, roll back on any error
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _checklist(conn: sqlite3.Connection, student_id: str) -> Checklist | None:
        row = conn.execute("SELECT * FROM checklists WHERE student_id = ?", (student_id,)).fetchone()
        if row is None:
            return None
        checks = {
            check["doc_type"]: DocCheck(
                doc_type=check["doc_type"],
                result=check["result"],
                detected=check["detected"] or "",
                unmet=tuple(filter(None, (check["unmet"] or "").split(","))),
                checked_at=check["checked_at"],
            )
            for check in conn.execute(
                "SELECT * FROM document_checks WHERE student_id = ? ORDER BY checked_at, doc_type", (student_id,)
            )
        }
        return Checklist(student_id=row["student_id"], track=row["track"], updated_at=row["updated_at"], checks=checks)

    def get(self, student_id: str) -> Checklist | None:
        with self._tx() as conn:
            return self._checklist(conn, student_id)

    def start(self, catalog: Catalog, student_id: str, track: str) -> Checklist:
        """Create the checklist, or switch its track (grant / paid). Results stay."""
        if track not in catalog.tracks:
            raise ValueError(f"unknown track {track!r}")
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO checklists (student_id, track, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT (student_id) DO UPDATE SET track = excluded.track, updated_at = excluded.updated_at",
                (student_id, track, now_iso()),
            )
            return self._checklist(conn, student_id)

    def record(self, catalog: Catalog, student_id: str, doc_type: str, result: str, *,
               detected: str = "", unmet: tuple[str, ...] = ()) -> Checklist:
        """The result of checking a file of `doc_type`; it replaces the earlier one."""
        _validate(catalog, doc_type, result)
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM checklists WHERE student_id = ?", (student_id,)).fetchone() is None:
                raise LookupError(f"no checklist for {student_id}: choose a track first")
            now = now_iso()
            conn.execute(
                "INSERT OR REPLACE INTO document_checks (student_id, doc_type, result, detected, unmet, checked_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (student_id, doc_type, result, detected or None, ",".join(unmet) or None, now),
            )
            conn.execute("UPDATE checklists SET updated_at = ? WHERE student_id = ?", (now, student_id))
            return self._checklist(conn, student_id)


class StorageError(Exception):
    """The Redis database could not be reached, or kept changing under us."""


# Compare-and-set of one student's record. KEYS: the record.
# ARGV: the record as it was read ('' = none), the new record.
CAS_SCRIPT = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2])
return 1
"""
CAS_RETRIES = 5


class RedisDocumentStore:
    """The procedures of DocumentStore in the bot's Redis database (Upstash
    REST, the same one bot_store uses), for serverless hosts:

        sduhub:bot:documents:checklist:<HMAC(student number)>
                  the track and the newest result of each document, Fernet-encrypted

    A procedure reads the student's record, changes it and writes it back only
    if nobody changed it meanwhile (CAS_SCRIPT); otherwise it starts again, like
    a retried transaction. The methods are synchronous like DocumentStore's.

    A record of the old review flow (documents:student:<digest>, with the
    Telegram file ids) is replaced by a checklist with its track, then deleted.
    """

    def __init__(self, url: str, token: str, cipher, secret: str,
                 transport: httpx.BaseTransport | None = None) -> None:
        import bot_store

        self.url, self.cipher, self.secret = url, cipher, secret
        self.prefix = bot_store.PREFIX + "documents:"
        self.client = httpx.Client(timeout=bot_store.TIMEOUT, transport=transport,
                                   headers={"Authorization": f"Bearer {token}"})

    # ---------------------------------------------------------- transport ----

    def _command(self, *args: Any) -> Any:
        for attempt in range(2):
            try:
                response = self.client.post(self.url, json=[str(arg) for arg in args])
            except httpx.HTTPError as exc:
                if attempt:
                    raise StorageError(type(exc).__name__) from None
                continue
            if response.status_code >= 500 and not attempt:
                continue
            try:
                payload = response.json()
            except ValueError:
                raise StorageError(f"HTTP {response.status_code}") from None
            if response.status_code != 200 or not isinstance(payload, dict) or payload.get("error"):
                raise StorageError(f"HTTP {response.status_code}")
            return payload.get("result")
        raise StorageError("unreachable")

    def _digest(self, student_id: str) -> str:
        return hmac.new(("SDU-Hub-documents-v1\0" + self.secret).encode(), str(student_id).encode(),
                        hashlib.sha256).hexdigest()

    def _record_key(self, digest: str) -> str:
        return self.prefix + "checklist:" + digest

    def _old_key(self, digest: str) -> str:
        return self.prefix + "student:" + digest

    def _open(self, sealed: Any) -> dict | None:
        if not sealed:
            return None
        from cryptography.fernet import InvalidToken

        try:
            record = json.loads(self.cipher.decrypt(str(sealed).encode()))
        except (InvalidToken, ValueError) as exc:
            # Never treat it as "no checklist": that would overwrite the real one.
            raise StorageError("a checklist record could not be decrypted") from exc
        return record if isinstance(record, dict) else None

    def _seal(self, record: dict) -> str:
        return self.cipher.encrypt(json.dumps(record, ensure_ascii=False, sort_keys=True).encode()).decode()

    def _cas(self, key: str, sealed: str, record: dict) -> str | None:
        """Write `record` if the key still holds `sealed`: the new sealed value, or None."""
        new = self._seal(record)
        return new if int(self._command("EVAL", CAS_SCRIPT, 1, key, sealed, new) or 0) == 1 else None

    # ------------------------------------------------------------ records ----

    def _read(self, digest: str) -> tuple[str, dict | None]:
        """(sealed value, record) of a student; an old review-flow record is migrated."""
        key = self._record_key(digest)
        sealed = self._command("GET", key)
        if sealed:
            return str(sealed), self._open(sealed)
        old = self._open(self._command("GET", self._old_key(digest)))
        if old is None:
            return "", None
        record = {"student_id": str(old.get("student_id") or ""), "track": old.get("track") or "",
                  "updated_at": now_iso(), "checks": {}}
        written = self._cas(key, "", record)
        if written is None:  # another instance migrated it first
            sealed = self._command("GET", key)
            return str(sealed or ""), self._open(sealed)
        self._command("DEL", self._old_key(digest))  # the old record held the Telegram file ids
        return written, record

    @staticmethod
    def _checklist(record: dict | None) -> Checklist | None:
        if record is None:
            return None
        checks = {
            doc_type: DocCheck(doc_type=doc_type, result=row["result"], detected=row.get("detected") or "",
                               unmet=tuple(row.get("unmet") or ()), checked_at=row["checked_at"])
            for doc_type, row in sorted(record.get("checks", {}).items(), key=lambda item: (item[1]["checked_at"], item[0]))
        }
        return Checklist(student_id=record["student_id"], track=record["track"],
                         updated_at=record["updated_at"], checks=checks)

    def _change(self, digest: str, change: Callable[[dict | None], dict]) -> Checklist:
        """change(a copy of the record, or None) returns the new record, which is
        written back atomically; if someone else wrote it meanwhile, the whole
        procedure runs again on their version."""
        key = self._record_key(digest)
        for _ in range(CAS_RETRIES):
            sealed, before = self._read(digest)
            record = change(copy.deepcopy(before) if before is not None else None)
            if self._cas(key, sealed, record) is not None:
                return self._checklist(record)
        raise StorageError("the checklist kept changing; try again")

    # ------------------------------------------------------- procedures ----

    def get(self, student_id: str) -> Checklist | None:
        return self._checklist(self._read(self._digest(student_id))[1])

    def start(self, catalog: Catalog, student_id: str, track: str) -> Checklist:
        """Create the checklist, or switch its track (grant / paid). Results stay."""
        if track not in catalog.tracks:
            raise ValueError(f"unknown track {track!r}")

        def change(record):
            record = record or {"student_id": str(student_id), "checks": {}}
            record.update(track=track, updated_at=now_iso())
            return record

        return self._change(self._digest(student_id), change)

    def record(self, catalog: Catalog, student_id: str, doc_type: str, result: str, *,
               detected: str = "", unmet: tuple[str, ...] = ()) -> Checklist:
        """The result of checking a file of `doc_type`; it replaces the earlier one."""
        _validate(catalog, doc_type, result)

        def change(record):
            if record is None:
                raise LookupError(f"no checklist for {student_id}: choose a track first")
            now = now_iso()
            record.setdefault("checks", {})[doc_type] = {
                "result": result, "detected": detected or "", "unmet": list(unmet), "checked_at": now}
            record["updated_at"] = now
            return record

        return self._change(self._digest(student_id), change)


_stores: dict[Any, Any] = {}


def _redis_store() -> RedisDocumentStore | None:
    """The bot's Redis database, unless DOCUMENTS_DB_PATH asks for SQLite."""
    if os.getenv("DOCUMENTS_DB_PATH", "").strip():
        return None
    import bot_store

    config, cipher = bot_store.redis_config(), bot_store._cipher()
    secret = ((os.getenv("WEB_SESSION_SECRET") or "").strip() or (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip())
    if not config or cipher is None or not secret:
        return None
    signature = ("redis", config, (os.getenv("WEB_SESSION_SECRET") or "").strip(),
                 (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip())
    if signature not in _stores:
        _stores[signature] = RedisDocumentStore(*config, cipher, secret)
    return _stores[signature]


def store() -> DocumentStore | RedisDocumentStore:
    """Where the results are kept: the bot's Redis database when one is set up
    (it outlives Vercel's cold starts), else the SQLite file at DB_PATH. Each is
    opened once per process."""
    redis = _redis_store()
    if redis is not None:
        return redis
    path = Path(DB_PATH)
    if path not in _stores:
        _stores[path] = DocumentStore(path)
    return _stores[path]
