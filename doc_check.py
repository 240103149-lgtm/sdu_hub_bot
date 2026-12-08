"""US8: the AI checks that an uploaded file meets the conditions of the
document it was sent for.

documents.check_file() only knows the format and the size, so a class
timetable saved as PDF used to pass as a "UNT certificate". Every file that
passes those checks is also shown to a vision model (Gemini). It sorts the
file into one document type and answers the yes/no questions of the official
list (is the transcript there, is there a physician's report...); the bot
compares that with the requested document:

    verdict = check(data, "application/pdf", requested_doc, catalog)
    verdict.outcome    "ok" | "unmet" | "wrong" | "unclear" | "unavailable" | "off"

    requested UNT certificate + UNT certificate .......... ok      meets the conditions
    school certificate without its transcript page ....... unmet   verdict.unmet names what is missing
    requested UNT certificate + timetable / passport ..... wrong   "it looks like ..."
    blurred, dark or cut-off photo ....................... unclear send a clearer one
    the AI could not be reached .......................... unavailable  the format only: check again
    no Gemini key or DOCUMENT_CHECK=off .................. off     the format only

Whether a document is genuine is not decided here: students bring the
originals to the Admissions Office, which checks that.

The model is NOT told which document was requested, so it cannot lean towards
the expected answer: every request asks the same question, with the yes/no
questions of every document.

Privacy: the model may look at the content to answer the yes/no questions,
but its reply is limited by a JSON schema to a type label, booleans and a
confidence - there is no field in which a name, a passport or IIN number, a
date of birth, a score or any other text from the file could come back. The
file's bytes stay in memory for this one call; nothing is written to disk,
and the log holds only the labels.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

from google.genai import errors

import core
import documents

# The model's labels. A catalog document is checked against its own id,
# except where several documents look alike (the two receipts).
SAME_KIND = {
    "student_fee_receipt": "payment_receipt",
    "tuition_receipt": "payment_receipt",
    "photo_3x4": "portrait_photo",
}

# What each type looks like, for the model.
DESCRIPTIONS = {
    "application_form": "an admission application form printed or saved from admissions.sdu.edu.kz",
    "school_certificate": "a school leaving certificate (аттестат / attestat) or a college diploma, with a transcript of grades",
    "unt_certificate": "a UNT (ҰБТ / ЕНТ) certificate from the National Testing Center with test subjects and scores",
    "medical_075": "a medical certificate on form 075 (075/у) from a clinic",
    "fluorography": "a chest fluorography / X-ray image or its report from a physician",
    "vaccination_063": "a vaccination record card (form 063)",
    "portrait_photo": "a portrait photo of one person's face and shoulders on a plain background, like a 3x4 ID photo",
    "payment_receipt": "a payment receipt or bank / Kaspi payment confirmation",
    "grant_certificate": "a certificate of a state educational grant award (свидетельство о присуждении гранта)",
    "english_certificate": "an English language certificate (IELTS, TOEFL, SDU Language School)",
    "pedagogical_exam": "the result of a pedagogical examination",
    "interview_protocol": "an interview protocol from a university admissions interview",
    "military_id": "a military ID booklet (военный билет / әскери билет)",
    "passport": "a passport (a booklet page with a photo and a machine-readable zone)",
    "identity_card": "a national identity card (удостоверение личности / жеке куәлік)",
    "student_id_card": "a university student card / student ID",
    "timetable": "a class schedule or timetable",
    "other_document": "some other document that is none of the types above",
    "not_a_document": "not a document at all: an ordinary photo, a screenshot, a drawing",
}
# Types that are never requested, so the bot can name what was sent instead.
OTHER_KINDS = ("passport", "identity_card", "student_id_card", "timetable", "other_document", "not_a_document")

MODEL = os.getenv("DOCUMENT_CHECK_MODEL", "").strip()
# Tried after the configured models, so that a fallback model that no longer
# exists, a model over its per-minute quota or an overloaded model family does
# not switch the check off. gemini-flash-latest runs on other capacity than the
# lite models. The named stable models come last, for when an alias is
# refused or slow.
LAST_RESORT = ("gemini-flash-latest", "gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
BUDGET = float(os.getenv("DOCUMENT_CHECK_SECONDS", "30"))  # all attempts together
ATTEMPT_SECONDS = 10  # one request: an overloaded model is left for the next one
ROUNDS = 2            # times through the list of models

SYSTEM = (
    "You check files that students upload to a university admissions checklist. Name the DOCUMENT "
    "TYPE from the layout, the headings and the kind of document, and answer the yes/no questions. "
    "PRIVACY RULE: never read out, copy, summarize or return any text or personal data from the "
    "file - no names, ID, passport or IIN numbers, dates of birth, addresses, scores or amounts. "
    "Reply only with the JSON fields asked for."
)


@dataclass(frozen=True)
class Verdict:
    outcome: str            # ok | unmet | wrong | unclear | unavailable | off
    detected: str | None = None  # the model's label, for the "it looks like ..." message
    unmet: tuple[str, ...] = ()  # ids of the requested document's conditions that are not met


def label_for(doc_id: str) -> str:
    return SAME_KIND.get(doc_id, doc_id)


def labels(catalog: documents.Catalog) -> list[str]:
    """Every type the model may answer: the catalog's documents, then the others."""
    found = dict.fromkeys(label_for(doc.id) for doc in catalog.documents)
    return list(found) + [kind for kind in OTHER_KINDS if kind not in found]


def _describe(label: str, catalog: documents.Catalog) -> str:
    if label in DESCRIPTIONS:
        return DESCRIPTIONS[label]
    doc = catalog.get(label)
    return doc.label("en") if doc else label.replace("_", " ")


def question_key(doc: documents.DocType, condition: documents.Condition) -> str:
    return f"{doc.id}__{condition.id}"


def questions(catalog: documents.Catalog) -> list[tuple[str, str]]:
    """(key, question) for every condition of every document, in catalog order."""
    return [(question_key(doc, cond), cond.check) for doc in catalog.documents for cond in doc.conditions]


def schema(catalog: documents.Catalog) -> dict:
    """The only reply the model may give: enums and booleans, no free text."""
    properties = {
        "document_type": {"type": "string", "enum": labels(catalog)},
        "readable": {"type": "boolean"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    }
    required = ["document_type", "readable", "confidence"]
    keys = [key for key, _ in questions(catalog)]
    if keys:
        properties["conditions"] = {
            "type": "object",
            "properties": {key: {"type": "boolean"} for key in keys},
            "required": keys,
        }
        required.append("conditions")
    return {"type": "object", "properties": properties, "required": required}


def prompt(catalog: documents.Catalog) -> str:
    kinds = "\n".join(f"- {label}: {_describe(label, catalog)}" for label in labels(catalog))
    text = (
        f"Document types:\n{kinds}\n\n"
        "Which ONE type is this file? Set readable to false when the file is too blurred, dark, "
        "small or cut off to tell what it is. Use confidence low when you are unsure."
    )
    asked = questions(catalog)
    if asked:
        lines = "\n".join(f"- {key}: {question}" for key, question in asked)
        text += (
            "\n\nQuestions about this file, whatever its type: in conditions, answer every one with "
            f"true (yes, it is so in this file) or false (no, or you cannot see it).\n{lines}"
        )
    return text


# ------------------------------------------------------------- the model ----

_client = None


def _gemini():
    """The Gemini client: core's when Gemini is the chat provider, otherwise one
    from GEMINI_API_KEY (DeepSeek has no image input)."""
    global _client
    if core.AI_PROVIDER == "gemini":
        return core.client
    if _client is None:
        from google import genai
        from google.genai import types

        _client = genai.Client(
            api_key=os.environ["GEMINI_API_KEY"],
            http_options=types.HttpOptions(timeout=int(core.REQUEST_TIMEOUT * 1000)),
        )
    return _client


def _models() -> list[str]:
    if MODEL:
        models = [MODEL]
    elif core.AI_PROVIDER == "gemini":
        models = [core.MODEL, core.FALLBACK_MODEL]
    else:
        models = [os.getenv("GEMINI_MODEL", "").strip()]
    return list(dict.fromkeys(m.strip() for m in [*models, *LAST_RESORT] if m and m.strip()))


PROBE_EVERY = 120     # seconds a probe result is reused (the health page may be opened often)
PROBE_SECONDS = 25    # all probe requests together
# Also probed (not used by the check) to see which other models this key can use.
PROBE_CANDIDATES = ("gemini-3.7-flash", "gemini-3.6-flash", "gemini-3.5-flash", "gemini-3-flash-preview",
                    "gemini-2.5-flash", "gemini-2.5-flash-lite")
_probe: tuple[float, dict] | None = None


def probe() -> dict:
    """Can the check reach Gemini right now? One tiny text request per model.

    For /api/health?documents=1: shows per model whether it answered, how long
    it took and the error type and code (429 quota, 400/403 key, 404 model gone,
    504/timeout overloaded). Never the key, never any file.
    """
    global _probe
    now = time.monotonic()
    if _probe and now - _probe[0] < PROBE_EVERY:
        return _probe[1]
    status = {
        "enabled": enabled(),
        "gemini_key_set": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "models": {},
    }
    if status["enabled"]:
        from google.genai import types

        deadline = now + PROBE_SECONDS
        for model in dict.fromkeys([*_models(), *PROBE_CANDIDATES]):
            remaining = deadline - time.monotonic()
            if remaining < 2:
                status["models"][model] = {"ok": False, "error": "skipped: no time left"}
                continue
            started = time.monotonic()
            try:
                _gemini().models.generate_content(
                    model=model, contents="Reply with the single word: ok",
                    config=types.GenerateContentConfig(
                        temperature=0,
                        http_options=types.HttpOptions(timeout=int(min(ATTEMPT_SECONDS, remaining) * 1000)),
                    ),
                )
                status["models"][model] = {"ok": True, "seconds": round(time.monotonic() - started, 1)}
            except Exception as exc:  # noqa: BLE001 - only the error type and code are shown
                code = exc.code if isinstance(exc, errors.APIError) else ""
                status["models"][model] = {"ok": False, "error": f"{type(exc).__name__} {code}".strip(),
                                           "seconds": round(time.monotonic() - started, 1)}
    status["working"] = any(m.get("ok") for m in status["models"].values())
    _probe = (now, status)
    return status


def enabled() -> bool:
    """The check needs a Gemini key; without one, uploads are checked for format only."""
    if os.getenv("DOCUMENT_CHECK", "on").strip().lower() in ("off", "0", "false", "no"):
        return False
    return core.AI_PROVIDER == "gemini" or bool(os.getenv("GEMINI_API_KEY", "").strip())


def classify(data: bytes, mime_type: str, catalog: documents.Catalog) -> dict:
    """The model's answer about one file: {document_type, readable, confidence}.

    Each model is asked once per round, within BUDGET seconds in all: when one
    is overloaded or slow (a 504, a timeout), the next one is asked at once
    instead of the same one again. Raises the last error when none answered.
    """
    from google.genai import types

    contents = [types.Content(role="user", parts=[
        types.Part.from_bytes(data=data, mime_type=mime_type),
        types.Part(text=prompt(catalog)),
    ])]
    deadline = time.monotonic() + BUDGET
    models, last = _models(), None
    for round_ in range(ROUNDS):
        for model in list(models):
            remaining = deadline - time.monotonic()
            if remaining < 2:
                raise last or TimeoutError("no time left for the document check")
            config = types.GenerateContentConfig(
                system_instruction=SYSTEM,
                temperature=0,
                response_mime_type="application/json",
                response_json_schema=schema(catalog),
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                http_options=types.HttpOptions(timeout=int(min(ATTEMPT_SECONDS, remaining) * 1000)),
            )
            try:
                response = _gemini().models.generate_content(model=model, contents=contents, config=config)
                result = json.loads(response.text or "")
                if not isinstance(result, dict) or result.get("document_type") not in labels(catalog):
                    raise ValueError("the reply is not one of the document types")
                if questions(catalog) and not isinstance(result.get("conditions"), dict):
                    raise ValueError("the reply has no answers to the questions")
                return result
            except Exception as exc:  # noqa: BLE001 - only the error type is logged, never content
                last = exc
                code = exc.code if isinstance(exc, errors.APIError) else ""
                print(f"[documents] AI check round {round_ + 1} ({model}) failed: {type(exc).__name__} {code}".rstrip())
                if isinstance(exc, errors.APIError) and (exc.code not in core.RETRYABLE or exc.code == 429):
                    models.remove(model)  # gone, refused or over its quota: not asked again
    raise last or TimeoutError("no model is configured for the document check")


def decide(requested: documents.DocType, result: dict) -> Verdict:
    """Compare the model's answer with the requested document."""
    detected = result.get("document_type")
    readable = bool(result.get("readable"))
    confidence = result.get("confidence")
    if detected == label_for(requested.id):
        if not readable:
            return Verdict("unclear", detected)
        answers = result.get("conditions") or {}
        unmet = tuple(cond.id for cond in requested.conditions
                      if answers.get(question_key(requested, cond)) is not True)
        return Verdict("unmet", detected, unmet) if unmet else Verdict("ok", detected)
    if detected == "not_a_document" and confidence != "low":
        return Verdict("wrong", detected)
    if not readable or confidence == "low":
        return Verdict("unclear", detected)
    return Verdict("wrong", detected)


def check(data: bytes, mime_type: str, requested: documents.DocType, catalog: documents.Catalog) -> Verdict:
    """The verdict for one uploaded file (blocking: run it in a thread)."""
    if not enabled():
        return Verdict("off")
    started = time.monotonic()
    try:
        result = classify(data, mime_type, catalog)
    except Exception:  # noqa: BLE001 - the format is still checked; the student can check it again
        print(f"[documents] AI check unavailable for {requested.id} after {time.monotonic() - started:.1f}s")
        return Verdict("unavailable")
    verdict = decide(requested, result)
    # Labels only - never anything read from the file.
    print(
        f"[documents] AI check: requested={requested.id} detected={result.get('document_type')} "
        f"readable={result.get('readable')} confidence={result.get('confidence')} -> {verdict.outcome} "
        f"{'unmet=' + ','.join(verdict.unmet) + ' ' if verdict.unmet else ''}"
        f"({time.monotonic() - started:.1f}s)"
    )
    return verdict
