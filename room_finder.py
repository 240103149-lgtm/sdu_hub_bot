"""Where a room is: its block and floor, from the campus map's plan.

The website's map (static/map.js) draws static/map-plan.js; this module reads
the same file, so the AI assistant in the bot and on the website answers
"Where is D107?" exactly as the map shows it, with a link that opens the room
on the map:

    find("Д107")    -> {"room": "D107", "block": "D", "floor": "1", "on_plan": True, ...}
    find("бочка A2") -> the round lecture hall A2: D218, block D, floor 2
    find("H111")    -> block H, floor 1, "on_plan": False (the plan does not draw it)
    find("Z9")      -> None

The search works like the map's: room letters typed on a Russian or Kazakh
keyboard count ("Д107" is D107), spaces and dashes do not ("f 105"). Standard
library only, like rooms.py.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

PLAN_FILE = Path(__file__).parent / "static" / "map-plan.js"
SITE_URL = "https://sdu-hub-bot.vercel.app"  # WEBAPP_URL overrides it, as for the bot's menu button
FLOORS = ("1", "2", "3")

# Room letters typed on a Russian / Kazakh keyboard (the same table as static/map.js).
CYRILLIC = str.maketrans({"А": "A", "В": "B", "С": "C", "Д": "D", "Е": "E", "Ё": "E", "Ф": "F",
                          "Г": "G", "Н": "H", "И": "I", "І": "I", "Һ": "H"})
_SEPARATORS = re.compile(r"[\s._\-–—·]")
_ROUGH = re.compile(r"^([A-I])(\d{2,3})$")  # a room the plan does not draw: H01, H111


def code_of(text: str) -> str:
    """ "д 107" -> "D107": the form room numbers have on the plan."""
    return _SEPARATORS.sub("", str(text or "").upper().translate(CYRILLIC))


@lru_cache(maxsize=1)
def _rooms(stamp: int) -> dict[str, dict]:
    source = PLAN_FILE.read_text(encoding="utf-8")
    plan = json.loads(source.split("window.SDU_PLAN =", 1)[1].strip().rstrip(";"))
    found: dict[str, dict] = {}
    for floor, items in plan["floors"].items():
        for item in items:
            numbers = [item[key] for key in ("n", "n2") if item.get(key)]
            for number in numbers:
                # One large room can have two numbers: "I110, I111", as in the timetable.
                found.setdefault(number, {"room": ", ".join(numbers), "block": item.get("b"), "floor": floor})
    # The round lecture halls ("бочки"): A1 is D117 on floor 1, A2 is D218 on floor 2.
    for barrel in plan.get("barrels", []):
        for index, number in enumerate(barrel["rooms"]):
            entry = {"room": number, "block": barrel["b"], "floor": str(index + 1),
                     "barrel": f"{barrel['id']}{index + 1}"}
            found[number] = entry
            found[entry["barrel"]] = entry
    return found


def rooms() -> dict[str, dict]:
    """Every room number (and barrel name) on the plan; re-read when the file changes."""
    return _rooms(PLAN_FILE.stat().st_mtime_ns)


def map_link(code: str | None = None) -> str:
    """The website's map, showing this room (static/app.js reads ?view=map&room=)."""
    base = (os.getenv("WEBAPP_URL") or SITE_URL).strip().rstrip("/")
    return f"{base}/?view=map" + (f"&room={quote(code)}" if code else "")


# Timetable rooms the plan does not draw, and where they are (the same table
# as OFF_PLAN in static/map.js). Floor 0 is below floor 1 and is not drawn.
OFF_PLAN = {
    "H01": ("H", "0", "mapHintOppositeH"), "H02": ("H", "0", "mapHintOppositeH"),
    "H03": ("H", "0", "mapHintOppositeH"), "H111": ("H", "1", "mapHintOppositeH"),
    "SH5": ("H", "0", "mapHintUnderH107"),
}
# The same places in English, for the assistant's facts.
HINTS_EN = {"mapHintOppositeH": "opposite rooms H101-H105", "mapHintUnderH107": "under room H107"}


def _lookup(code: str) -> dict | None:
    entry = rooms().get(code)
    if entry:
        return {**entry, "on_plan": True, "map_link": map_link(code)}
    if code in OFF_PLAN:
        block, floor, hint = OFF_PLAN[code]
        return {"room": code, "block": block, "floor": floor, "on_plan": False, "hint": hint,
                "place": HINTS_EN[hint], "map_link": map_link(code)}
    match = _ROUGH.match(code)
    if match:
        number = match.group(2)
        floor = number[0] if len(number) == 3 else "0" if number[0] == "0" else "1"
        if floor in FLOORS or floor == "0":
            return {"room": code, "block": match.group(1), "floor": floor, "on_plan": False,
                    "map_link": map_link(code)}
    return None


def find(query: str) -> dict | None:
    """The room the query names, or None. "аудитория Д107" and "бочка A1"
    work too: when the whole text is not a room, each word is tried."""
    text = str(query or "").split(",")[0]  # "I 110, I 111" as in the timetable
    found = _lookup(code_of(text)) if code_of(text) else None
    if found:
        return found
    words = re.split(r"[\s,;:()\"'«»]+", text)
    # A letter and its number may be apart: "D 107".
    candidates = [code_of(a + b) for a, b in zip(words, words[1:])] + [code_of(w) for w in words]
    for code in candidates:
        if code and (found := _lookup(code)):
            return found
    return None
