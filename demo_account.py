"""The test account: try the website and the bot with sample data, no real SDU account needed.

Sign in on the MySDU or the Moodle form (website) or with /login (bot) with DEMO_ACCOUNT_ID and
DEMO_ACCOUNT_PASSWORD (see env.example and README). The site then shows a sample
timetable, sample Moodle deadlines and a sample transcript. Nothing is sent to
my.sdu.edu.kz or moodle.sdu.edu.kz, nothing is saved, and no real student's
data is ever involved. DEMO_ACCOUNT_PASSWORD=off turns the test account off.
"""
from __future__ import annotations

import hmac
import os
from datetime import datetime, time, timedelta

import grade
import moodle
import rooms

DEFAULT_ID = "000000000"          # no real SDU student number starts like this
DEFAULT_PASSWORD = "sdu-hub-demo"  # sample data only; override in the environment

# Rooms that exist on the campus map, including two "barrels" (D117 = A1, E221 = D2).
TIMETABLE = [
    {"course": "CSS 301", "title": "Software Architecture", "day": "Mo", "start": "09:00", "end": "09:50", "room": "G107", "section": "01-L"},
    {"course": "CSS 301", "title": "Software Architecture", "day": "Mo", "start": "10:00", "end": "10:50", "room": "D117", "section": "01-P"},
    {"course": "MAT 251", "title": "Probability and Statistics", "day": "Tu", "start": "11:00", "end": "11:50", "room": "E221", "section": "02-L"},
    {"course": "INF 406", "title": "Data Ethics", "day": "We", "start": "13:00", "end": "13:50", "room": "F305", "section": "03-L"},
    {"course": "CSS 315", "title": "Mobile Development", "day": "Th", "start": "14:00", "end": "14:50", "room": "H 202", "section": "01-L"},
    {"course": "CSS 315", "title": "Mobile Development", "day": "Th", "start": "15:00", "end": "15:50", "room": "H 202", "section": "01-P"},
    {"course": "KAZ 201", "title": "Kazakh Language", "day": "Fr", "start": "09:00", "end": "09:50", "room": "I 110", "section": "05-P"},
]

# (course, title, days from today, due time, completed)
DEADLINES = [
    ("CSS 301", "Lab 3: Layered design", -3, time(23, 59), True),
    ("CSS 301", "Lab 4: Architecture diagram", 2, time(23, 59), False),
    ("MAT 251", "Quiz 3", 5, time(18, 0), None),
    ("INF 406", "Essay: a data ethics case", 9, time(23, 59), False),
    ("KAZ 201", "Vocabulary test", 16, time(12, 0), False),
]


def credentials() -> tuple[str, str] | None:
    """(student number, password) of the test account, or None when it is off."""
    password = os.getenv("DEMO_ACCOUNT_PASSWORD", DEFAULT_PASSWORD).strip()
    if not password or password.lower() == "off":
        return None
    return (os.getenv("DEMO_ACCOUNT_ID", "").strip() or DEFAULT_ID), password


def is_demo_id(username: str) -> bool:
    pair = credentials()
    return bool(pair) and (username or "").strip() == pair[0]


def matches(username: str, password: str) -> bool:
    pair = credentials()
    return bool(pair) and (username or "").strip() == pair[0] and hmac.compare_digest(
        (password or "").encode(), pair[1].encode())


def session() -> dict:
    """The website session of the test account (MySDU and Moodle alike)."""
    return {"demo": True, "student_id": credentials()[0] if credentials() else DEFAULT_ID}


def is_demo(session: dict | None) -> bool:
    return bool(session) and session.get("demo") is True


# The bot keeps a MySDU sign-in as {"student_id", "cookies"}; the test account's
# "cookies" hold only this marker, so grade.fetch_transcript and
# portal_schedule.fetch_schedule answer with sample data instead of asking MySDU.
COOKIE = "sduhub_demo"


def portal_cookies() -> dict:
    return {COOKIE: "1"}


def is_demo_cookies(cookies: dict | None) -> bool:
    return bool(cookies) and cookies.get(COOKIE) == "1"


def deadlines_between(start: int, end: int) -> list[moodle.Deadline]:
    """The sample Moodle deadlines due in [start, end] (moodle.fetch_deadlines)."""
    return [item for item in deadlines() if start <= item.due <= end]


def timetable() -> list[dict]:
    return [{**row, "source": "mysdu"} for row in TIMETABLE]


def deadlines(now: datetime | None = None) -> list[moodle.Deadline]:
    today = (now or datetime.now(rooms.CAMPUS_TZ)).astimezone(rooms.CAMPUS_TZ).date()
    items = []
    for number, (course, title, days, due, completed) in enumerate(DEADLINES, start=1):
        moment = datetime.combine(today + timedelta(days=days), due, tzinfo=rooms.CAMPUS_TZ)
        items.append(moodle.Deadline(course=course, title=title, due=int(moment.timestamp()), url="",
                                     kind="due", completed=completed, event_id=900000 + number))
    return items


def month(year: int, month_number: int, now: datetime | None = None) -> list[moodle.Deadline]:
    def in_month(item: moodle.Deadline) -> bool:
        when = datetime.fromtimestamp(item.due, rooms.CAMPUS_TZ)
        return (when.year, when.month) == (year, month_number)

    return [item for item in deadlines(now) if in_month(item)]


def transcript() -> list[grade.Semester]:
    course = grade.Course
    return [
        grade.Semester(title="2025 - 2026. 1", gpa="3.42", spa="3.55", courses=[
            course("CSS 205", "Algorithms and Data Structures", "3", "6", "91", "A-", "3.67", "passed"),
            course("MAT 201", "Linear Algebra", "3", "5", "84", "B+", "3.33", "passed"),
            course("HIS 101", "History of Kazakhstan", "3", "5", "95", "A", "4.0", "passed"),
        ]),
        grade.Semester(title="2025 - 2026. 2", courses=[
            course("CSS 301", "Software Architecture", "3", "6", "", "", "", "in progress"),
            course("MAT 251", "Probability and Statistics", "3", "5", "", "", "", "in progress"),
        ]),
    ]
