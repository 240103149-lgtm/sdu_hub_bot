"""The reminder test: a made-up timetable and made-up tasks for the test account.

TEST_TELEGRAM_IDS (Vercel -> Settings -> Environment Variables) holds the Telegram
user IDs of the test accounts, comma separated. /test (reminder_demo_bot.py)
starts a test for such an account:

    at once          a class that starts in 15 minutes and a task due in 12 hours:
                     both reminders are due now, and the bot sends them
    3 minutes later  the next class and task reach 15 minutes and 12 hours. Only the
                     automatic check (notifications.tick, or durable_tick on Vercel)
                     sends these two, so they show whether the scheduler works.

notifications.py sends the test reminders with the wording, the claims and the
retries of every other reminder; only the classes and tasks are made up, and their
titles say so. The account's own sign-ins, timetable and reminder settings are never
touched, and the test also works at night, at weekends and after the term.

Everything the bot keeps in Redis is encrypted (bot_store.py). For the test account
alone, publish() also saves a readable copy of the test, so that its values can be
looked at in the Redis data browser (Vercel -> Storage). It holds the made-up items,
the reminder times and the reminder switches: no sign-in, no chat, no student data.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime

import bot_store
import core
import i18n
import moodle
import rooms

log = logging.getLogger(__name__)

CLASS_LEAD = 15 * 60        # the default lead times (notifications.DEFAULT_LEADS)
DEADLINE_LEAD = 12 * 3600
AUTO_AFTER = 3 * 60         # the second part becomes due this long after /test
CLASS_LENGTH = 50 * 60
RESULT_FOR = 86400          # notifications.py forgets what it sent after a day
COPY_KEY = "sduhub:test:"   # + the Telegram ID
COPY_TTL = 30 * 86400

# (part, course, class, room, task): the courses of the website's test account (demo_account.py)
MADE_UP = (
    ("now", "CSS 301", "Software Architecture", "G107", "Lab 4: Architecture diagram"),
    ("auto", "CSS 315", "Mobile Development", "H 202", "Lab 2: App prototype"),
)


def texts(lang: str) -> dict[str, str]:
    return i18n.section(core.normalize_lang(lang), "reminder_test")


def tester_ids() -> set[int]:
    """Telegram user IDs of the test accounts (TEST_TELEGRAM_IDS)."""
    parts = os.getenv("TEST_TELEGRAM_IDS", "").replace(";", ",").split(",")
    return {int(part) for part in map(str.strip, parts) if part.isdigit()}


def is_tester(user_id: int | None) -> bool:
    return user_id is not None and int(user_id) in tester_ids()


# ------------------------------------------------------------- the test ----


def start(data: dict, now: datetime) -> None:
    """A new test for this account; a running one is replaced."""
    started = int(now.timestamp())
    # "until": the second class starts, so no reminder is of use any more. Until then
    # the scheduled check includes this account (bot_store.subscribed).
    data["reminder_test"] = {"started": started, "until": started - started % 60 + AUTO_AFTER + CLASS_LEAD}
    sent = data.get("reminders_sent") or {}
    for key in [key for key in sent if key.startswith("test:")]:
        del sent[key]  # results of earlier tests
    data.pop("reminders_blocked", None)  # they are writing to the bot, so it is not blocked


def current(data: dict, stamp: int) -> dict | None:
    """The last test, while its results are still known."""
    test = data.get("reminder_test")
    return test if test and stamp - test["started"] < RESULT_FOR else None


def running(data: dict, stamp: int) -> bool:
    return bool(data.get("reminder_test")) and stamp < data["reminder_test"]["until"]


def items(test: dict, lang: str) -> list[dict]:
    """The made-up classes and tasks. "remind": when the reminder is due; "at": when the
    class starts or the task is due; "last": the reminder is of no use from then on."""
    started, mark = test["started"], texts(lang)["mark"]
    result = []
    for part, course, title, room, task in MADE_UP:
        remind = started - started % 60 + (AUTO_AFTER if part == "auto" else 0)
        begins = remind + CLASS_LEAD
        clock = datetime.fromtimestamp(begins, rooms.CAMPUS_TZ)
        result.append({
            "kind": "class", "part": part, "key": f"test:{started}:{part}:class",
            "remind": remind, "at": begins, "last": begins,
            "course": course, "title": f"{title} ({mark})", "room": room, "section": "",
            "day": rooms.DAYS[clock.weekday()], "start": f"{clock:%H:%M}",
            "end": f"{datetime.fromtimestamp(begins + CLASS_LENGTH, rooms.CAMPUS_TZ):%H:%M}",
        })
        result.append({
            "kind": "deadline", "part": part, "key": f"test:{started}:{part}:deadline",
            # The first one is sent within the same second, exactly 12 hours before.
            "remind": remind, "at": (started if part == "now" else remind) + DEADLINE_LEAD, "last": test["until"],
            "course": course, "title": f"{task} ({mark})",
        })
    return result


def due(data: dict, stamp: int, lang: str) -> list[dict]:
    """The items whose reminder must be sent now (notifications.py sends each once)."""
    if not running(data, stamp):
        return []
    return [item for item in items(data["reminder_test"], lang) if item["remind"] <= stamp < item["last"]]


# ---------------------------------- shown in /schedule and /deadline ----


def _shown(data: dict, kind: str, lang: str) -> list[dict]:
    """The test's items until its tasks are due. Only for an account without its own
    MySDU or Moodle sign-in: made-up and real data are never mixed."""
    stamp = int(datetime.now(rooms.CAMPUS_TZ).timestamp())
    test = data.get("reminder_test")
    if not test or stamp >= test["started"] + DEADLINE_LEAD:
        return []
    return [item for item in items(test, lang) if item["kind"] == kind]


def timetable(data: dict, lang: str) -> list[dict]:
    """The made-up classes in the form of portal_schedule.fetch_schedule, or []."""
    if data.get("portal"):
        return []
    fields = ("day", "start", "end", "room", "course", "title", "section")
    return [{field: item[field] for field in fields} for item in _shown(data, "class", lang)]


def tasks(data: dict, lang: str) -> list[moodle.Deadline]:
    """The made-up tasks in the form of moodle.fetch_deadlines, or []."""
    if data.get("moodle"):
        return []
    return [moodle.Deadline(course=item["course"], title=item["title"], due=item["at"], kind="due")
            for item in _shown(data, "deadline", lang)]


# ------------------------------------------- the readable copy in Redis ----


def readable(user_id: int, data: dict, now: datetime) -> dict:
    """What the readable copy holds. Fields are picked one by one: nothing else of the
    account's record (sign-ins, chat history, student number) can end up in it."""
    import notifications

    def clock(stamp: int | None) -> str | None:
        return None if stamp is None else f"{datetime.fromtimestamp(stamp, rooms.CAMPUS_TZ):%Y-%m-%d %H:%M:%S}"

    lang = core.normalize_lang(data.get("lang", "en"))
    sent = data.get("reminders_sent") or {}
    classes, deadlines = [], []
    for item in items(data["reminder_test"], lang):
        result = {"reminder_expected": clock(item["remind"]), "reminder_sent": clock(sent.get(item["key"]))}
        if item["kind"] == "class":
            classes.append({"course": item["course"], "title": item["title"], "room": item["room"],
                            "starts": clock(item["at"]), **result})
        else:
            deadlines.append({"course": item["course"], "title": item["title"], "due": clock(item["at"]), **result})
    settings = {"language": lang}
    for kind, unit in (("class", "minutes"), ("deadline", "hours")):
        settings[f"{kind}_reminders"] = "on" if notifications.enabled(data, f"{kind}_notifications") else "off"
        settings[f"{kind}_reminder_{unit}"] = ", ".join(map(str, notifications.leads(data, kind)))
    for account, field in (("portal", "mysdu_connected"), ("moodle", "moodle_connected")):
        settings[field] = bool(data.get(account))
    return {
        "about": texts(lang)["copy_about"],
        "telegram_id": int(user_id),
        "updated": clock(int(now.timestamp())),
        "test_started": clock(data["reminder_test"]["started"]),
        "timetable": classes,
        "deadlines": deadlines,
        "settings": settings,
    }


async def publish(user_id: int, data: dict, now: datetime) -> None:
    """Save the readable copy: only ever for a test account, about its last test."""
    store = bot_store.current()
    if store is None or not is_tester(user_id) or not current(data, int(now.timestamp())):
        return
    try:
        await store.command("SET", f"{COPY_KEY}{int(user_id)}",
                            json.dumps(readable(user_id, data, now), ensure_ascii=False, indent=2), "EX", COPY_TTL)
    except bot_store.StoreError as exc:
        log.warning("Reminder test: the readable copy could not be saved (%s)", exc)
