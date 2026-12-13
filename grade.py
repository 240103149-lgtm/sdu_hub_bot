"""Client for the student portal (https://my.sdu.edu.kz) used by /grade.

Nothing here knows about Telegram or Gemini, so the same code can later back a
website endpoint too. The portal has no public API, so we behave like a
browser: open the login page, submit the form, then submit the e-mail 2FA code.

The forms are read from the portal's own HTML (field names, hidden tokens,
form action), so we do not hard-code any of them. If the portal changes its
markup, the worst case is a PortalError("unexpected_page") - never a crash.

Flow used by the bot:

    login = PortalLogin()
    needs_code = await login.submit_credentials(student_id, password)
    if needs_code:
        await login.submit_code(code_from_email)
    cookies = login.cookies()      # keep these, NOT the password
    await login.close()
    ...
    rows = await fetch_grades(cookies)
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from bs4.element import Tag

PORTAL_BASE = os.getenv("PORTAL_BASE_URL", "https://my.sdu.edu.kz").strip().rstrip("/")
LOGIN_URL = os.getenv("PORTAL_LOGIN_URL", "").strip() or PORTAL_BASE + "/"
# The Transcript page: every semester with its courses, grades and GPA.
GRADES_URL = os.getenv("PORTAL_GRADES_URL", "").strip() or PORTAL_BASE + "/index.php?mod=transkript"
TIMEOUT = float(os.getenv("PORTAL_TIMEOUT_SECONDS", "15"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; UniversityHubBot/1.0)",
    "Accept-Language": "en",
}

TEXT_INPUT_TYPES = {"", "text", "number", "tel", "email", "search"}
CODE_HINTS = ("code", "otp", "token", "verif", "2fa", "pin", "код", "растау")


class PortalError(Exception):
    """A failure the bot can explain to the student.

    `key` is one of: bad_credentials, bad_code, unavailable, unexpected_page,
    session_expired, session_lost, two_factor_required, grades_not_configured.
    """

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


# ------------------------------------------------------------ HTML helpers --


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _has_password(form: Tag) -> bool:
    return form.find("input", attrs={"type": "password"}) is not None


def _text_inputs(form: Tag) -> list[Tag]:
    return [
        i
        for i in form.find_all("input")
        if i.get("name") and (i.get("type") or "text").lower() in TEXT_INPUT_TYPES
    ]


def _is_code_input(field: Tag) -> bool:
    blob = " ".join(
        str(field.get(a) or "") for a in ("name", "id", "placeholder", "autocomplete", "aria-label")
    ).lower()
    return any(hint in blob for hint in CODE_HINTS)


def _find_login_form(soup: BeautifulSoup) -> Tag | None:
    for form in soup.find_all("form"):
        if _has_password(form) and _text_inputs(form):
            return form
    return None


def _has_portal_navigation(soup: BeautifulSoup) -> bool:
    """A dashboard hint for the next read, never proof of authentication."""
    links = " ".join(str(a.get("href") or "") + " " + a.get_text(" ", strip=True)
                     for a in soup.find_all("a")).casefold()
    return any(marker in links for marker in ("logout", "log out", "sign out", "mod=transkript",
                                               "course schedule", "system calendar", "course registration"))


def _find_code_form(soup: BeautifulSoup) -> Tag | None:
    """The 'enter the code we e-mailed you' form, or None.

    A form counts when one of its inputs looks like a code field, or when it
    has a single text input and the page itself talks about a code - so an
    ordinary search box on a dashboard is not mistaken for the 2FA step.
    """
    page_text = soup.get_text(" ").lower()
    mentions_code = any(word in page_text for word in ("code", "код"))
    for form in soup.find_all("form"):
        if _has_password(form):
            continue
        inputs = _text_inputs(form)
        if not inputs:
            continue
        if any(_is_code_input(i) for i in inputs) or (len(inputs) == 1 and mentions_code):
            return form
    return None


def _payload(form: Tag) -> dict[str, str]:
    """Everything the browser would send, e.g. hidden CSRF tokens included."""
    data: dict[str, str] = {}
    for control in form.find_all("input"):
        name = control.get("name")
        if not name:
            continue
        kind = (control.get("type") or "text").lower()
        if kind in ("button", "image", "file", "reset", "submit"):
            continue
        if kind in ("checkbox", "radio") and not control.has_attr("checked"):
            continue
        data[name] = control.get("value") or ""
    submit = form.find(["input", "button"], attrs={"type": "submit"})
    if submit is not None and submit.get("name"):
        data[submit["name"]] = submit.get("value") or ""
    return data


def _same_portal(url: str) -> bool:
    target, base = urlsplit(url), urlsplit(PORTAL_BASE)
    return (target.scheme, target.netloc) == (base.scheme, base.netloc) and not target.username


def _client_redirect(soup: BeautifulSoup) -> str | None:
    """Read literal page redirects, without executing any JavaScript.

    httpx follows HTTP redirects, but MySDU can also send a small redirect
    document before verification.php. Menu links and conditional scripts are
    deliberately not treated as redirects.
    """
    for meta in soup.find_all("meta"):
        if str(meta.get("http-equiv", "")).casefold() == "refresh":
            match = re.fullmatch(r"\s*\d+(?:\.\d+)?\s*;\s*url\s*=\s*['\"]?([^'\"<>]+?)['\"]?\s*",
                                 str(meta.get("content", "")), re.I)
            if match:
                return match[1]
    for script in soup.find_all("script", src=False):
        match = re.fullmatch(
            r"\s*(?:(?:window|document)\.)?location(?:\.href)?\s*=\s*(['\"])([^'\"\\<>]+)\1\s*;?\s*",
            script.get_text(), re.I)
        if not match:
            match = re.fullmatch(
                r"\s*(?:(?:window|document)\.)?location\.(?:replace|assign)\(\s*(['\"])([^'\"\\<>]+)\1\s*\)\s*;?\s*",
                script.get_text(), re.I)
        if match:
            return match[2]
    return None


async def _portal_request(client: httpx.AsyncClient, method: str, url: str,
                          data: dict[str, str] | None = None) -> httpx.Response:
    """Bounded same-origin HTTP and literal HTML redirects, retaining cookies."""
    for _ in range(8):
        if not _same_portal(url):
            raise PortalError("unexpected_page")
        try:
            response = await client.request(method, url, data=data, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise PortalError("unavailable") from exc
        if response.status_code >= 500:
            raise PortalError("unavailable")
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("location")
            if not location:
                raise PortalError("unavailable")
            url = urljoin(str(response.url), location)
            if response.status_code == 303 or (response.status_code in (301, 302) and method == "POST"):
                method, data = "GET", None
            continue
        soup = _soup(response.text)
        location = None if _find_code_form(soup) is not None else _client_redirect(soup)
        if location and response.is_success:
            url, method, data = urljoin(str(response.url), location), "GET", None
            continue
        return response
    raise PortalError("unavailable")


# ------------------------------------------------------------------- login --


class PortalLogin:
    """One sign-in in progress. Holds the HTTP session between the password
    step and the 2FA step, so the cookies the portal sets stay together."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.client = httpx.AsyncClient(
            follow_redirects=True, timeout=TIMEOUT, headers=HEADERS, transport=transport
        )
        self._code_form: Tag | None = None
        self._code_url = ""

    async def _submit(self, form: Tag, page_url: str, data: dict[str, str]) -> httpx.Response:
        action = urljoin(str(page_url), form.get("action") or "")
        # A form with a password must never be sent as GET (it would end up in the URL).
        # OTPs are credentials too. Never put either credential in a URL.
        return await _portal_request(self.client, "POST", action, data)

    async def _verify_access(self, response: httpx.Response, *, code_sent: bool) -> bool:
        """Return True for a pending challenge; only protected data proves login."""
        for protected in (False, True):
            soup = _soup(response.text)
            if response.status_code in (400, 401, 403, 422) or _find_login_form(soup) is not None:
                key = "session_lost" if protected else ("bad_code" if code_sent else "bad_credentials")
                raise PortalError(key)
            if response.status_code >= 400:
                raise PortalError("unavailable")
            code_form = _find_code_form(soup)
            if code_form is not None:
                self._code_form, self._code_url = code_form, str(response.url)
                if code_sent:
                    raise PortalError("bad_code")
                return True
            if protected:
                _checked_transcript(response)
                if not self.cookies():
                    raise PortalError("unavailable")
                self._code_form = None
                return False
            if not _has_portal_navigation(soup) and not parse_transcript(soup):
                raise PortalError("unavailable")
            response = await _portal_request(self.client, "GET", GRADES_URL)
        raise PortalError("unavailable")

    async def submit_credentials(self, student_id: str, password: str) -> bool:
        """Sign in. Returns True if the portal now wants the e-mail 2FA code."""
        page = await _portal_request(self.client, "GET", LOGIN_URL)

        form = _find_login_form(_soup(page.text))
        if form is None:
            raise PortalError("unavailable")

        password_field = form.find("input", attrs={"type": "password"})
        id_field = _text_inputs(form)[0]
        data = _payload(form)
        data[id_field["name"]] = student_id
        data[password_field["name"]] = password

        response = await self._submit(form, str(page.url), data)
        return await self._verify_access(response, code_sent=False)

    async def submit_code(self, code: str) -> None:
        """Send the 2FA code from the e-mail. Raises PortalError("bad_code")
        if the portal rejects it; the same PortalLogin can then try again."""
        form = self._code_form
        if form is None:
            raise PortalError("session_lost")

        inputs = _text_inputs(form)
        field = next((i for i in inputs if _is_code_input(i)), inputs[0])
        data = _payload(form)
        data[field["name"]] = code

        response = await self._submit(form, self._code_url, data)
        await self._verify_access(response, code_sent=True)

    def cookies(self) -> dict[str, str]:
        """The portal session. Treat it like a password: it is what proves the
        student is signed in, so the bot keeps it instead of the real password."""
        return {cookie.name: cookie.value for cookie in self.client.cookies.jar}

    async def close(self) -> None:
        await self.client.aclose()


# ------------------------------------------------------------------ grades --


def parse_grades(soup: BeautifulSoup) -> list[list[str]]:
    """Rows of the biggest table on the page, header first.

    Generic on purpose: it works for any plain HTML table. Once we have the
    real grades page we can replace this with exact, per-column parsing.
    """
    tables = soup.find_all("table")
    if not tables:
        return []
    biggest = max(tables, key=lambda table: len(table.find_all("tr")))
    rows: list[list[str]] = []
    for tr in biggest.find_all("tr"):
        cells = [" ".join(cell.get_text(" ").split()) for cell in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append(cells)
    return rows


async def fetch_grades(
    cookies: dict[str, str], transport: httpx.AsyncBaseTransport | None = None
) -> list[list[str]]:
    """Open the grades page with a saved portal session and read it."""
    if not GRADES_URL:
        raise PortalError("grades_not_configured")
    async with httpx.AsyncClient(
        cookies=cookies, follow_redirects=True, timeout=TIMEOUT, headers=HEADERS, transport=transport
    ) as client:
        response = await _portal_request(client, "GET", GRADES_URL)
        _checked_transcript(response)
        keep_cookies(cookies, client)
    return parse_grades(_soup(response.text))


# -------------------------------------------------------------- transcript --

SEMESTER_RE = re.compile(r"^\d{4}\s*-\s*\d{4}\.\s*\d+$")  # "2024 - 2025. 1"
COURSE_CODE_RE = re.compile(r"^[A-Z]{2,5}\s*\d{3}[A-Za-z]?$")  # "CSS 105"
NUMBER_RE = re.compile(r"^\d+(\.\d+)?$")


@dataclass
class Course:
    code: str
    name: str
    credits: str
    ects: str
    score: str
    letter: str
    points: str
    status: str


@dataclass
class Semester:
    title: str  # "2024 - 2025. 1"
    courses: list[Course] = field(default_factory=list)
    credits: str = ""
    ects: str = ""
    spa: str = ""  # this semester's GPA
    gpa: str = ""  # cumulative GPA after this semester


def _cells(tr: Tag) -> list[str]:
    return [" ".join(cell.get_text(" ").split()) for cell in tr.find_all(["td", "th"])]


def _labelled(text: str, label: str) -> str:
    match = re.search(rf"\b{label}\s*:\s*([\d.]+)", text)
    return match.group(1) if match else ""


def parse_transcript(soup: BeautifulSoup) -> list[Semester]:
    """Semesters of the Transcript page, oldest first.

    Works on the text of each table row, so it does not depend on CSS classes
    or column positions beyond: a semester title row ("2024 - 2025. 1"),
    course rows that start with a course code, and a totals row with SPA/GPA.
    Semesters without any course are dropped.
    """
    semesters: list[Semester] = []
    current: Semester | None = None
    for tr in soup.find_all("tr"):
        if tr.find("tr") is not None:  # a layout table that wraps other tables
            continue
        cells = _cells(tr)
        text = " ".join(c for c in cells if c)
        if not text:
            continue

        if SEMESTER_RE.match(text):
            current = Semester(title=text)
            semesters.append(current)
        elif current is None:
            continue
        elif "GPA" in text and "SPA" in text:
            numbers = [c for c in cells if NUMBER_RE.match(c)]
            current.credits = numbers[0] if len(numbers) > 0 else ""
            current.ects = numbers[1] if len(numbers) > 1 else ""
            current.spa = _labelled(text, "SPA")
            current.gpa = _labelled(text, "GPA")
        elif len(cells) >= 6 and COURSE_CODE_RE.match(cells[0]):
            cells = (cells + [""] * 8)[:8]
            current.courses.append(Course(*cells))
    return [s for s in semesters if s.courses]


_probe: dict = {}
PROBE_TTL = 60  # one anonymous check per minute is enough for every student


async def portal_up(transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """True if MySDU answers and shows its sign-in page to an anonymous visitor.

    Used to tell an outage from an expired session (a broken portal can also
    answer with 401/403 or a sign-in page), and to tell students that the
    portal works again after an outage.
    """
    now = time.monotonic()
    if transport is None and _probe and now - _probe["at"] < PROBE_TTL:
        return _probe["up"]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS, transport=transport) as client:
            response = await _portal_request(client, "GET", PORTAL_BASE + "/")
        up = response.status_code < 400 and _find_login_form(_soup(response.text)) is not None
    except PortalError:
        up = False
    if transport is None:
        _probe.update(at=now, up=up)
    return up


def keep_cookies(cookies: dict, client: httpx.AsyncClient) -> None:
    """MySDU may renew its session cookie on any page. Copy the newest values into
    the caller's dict (the saved session) so the bot keeps a session that is still
    alive instead of the first one, which the portal later treats as signed out."""
    for cookie in client.cookies.jar:
        if cookie.value and cookies.get(cookie.name) != cookie.value:
            cookies[cookie.name] = cookie.value


async def confirm_expired(transport: httpx.AsyncBaseTransport | None = None) -> PortalError:
    """A saved session looked signed out: expired only if the portal itself works."""
    return PortalError("session_expired" if await portal_up(transport) else "unavailable")


async def fetch_transcript(
    cookies: dict[str, str], transport: httpx.AsyncBaseTransport | None = None
) -> list[Semester]:
    """Download the Transcript page with a saved portal session and parse it."""
    import demo_account  # imported here: demo_account imports this module

    if demo_account.is_demo_cookies(cookies):  # the test account: sample data, MySDU is never asked
        return demo_account.transcript()
    async with httpx.AsyncClient(
        cookies=cookies, follow_redirects=True, timeout=TIMEOUT, headers=HEADERS, transport=transport
    ) as client:
        response = await _portal_request(client, "GET", GRADES_URL)
        if response.status_code < 400:
            keep_cookies(cookies, client)
    try:
        return _checked_transcript(response)
    except PortalError as exc:
        if exc.key == "session_expired":
            raise await confirm_expired(transport) from None
        raise


def _checked_transcript(response: httpx.Response) -> list[Semester]:
    """Distinguish real records (including an explicit empty state) from errors."""
    if response.status_code in (401, 403):
        raise PortalError("session_expired")
    if response.status_code >= 400:
        raise PortalError("unavailable")
    soup = _soup(response.text)
    if _find_login_form(soup) is not None or response.text.startswith("#!"):
        raise PortalError("session_expired")
    if _find_code_form(soup) is not None:
        raise PortalError("two_factor_required")
    semesters = parse_transcript(soup)
    if semesters:
        return semesters
    # A missing/maintenance page must never look like an empty transcript.
    heading = " ".join(tag.get_text(" ", strip=True) for tag in soup.find_all(["h1", "h2", "h3", "caption"]))
    text = soup.get_text(" ", strip=True)
    if (re.search(r"transcript|транскрипт", heading, re.I) and
            re.search(r"no (?:academic records|courses|records)|нет (?:записей|данных)|академиялық жазбалар жоқ", text, re.I)):
        return []
    raise PortalError("unavailable")


# ------------------------------------------------------------ one course --


# Roman numbers are numbers: "Calculus II" is "Calculus 2".
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}


def _words(value: str) -> list[str]:
    return [_ROMAN.get(word, word) for word in re.sub(r"[^\w]+", " ", (value or "").casefold()).split()]


def match_courses(semesters: list[Semester], query: str) -> list[tuple[Semester, Course]]:
    """The courses a student means by `query`, from every semester (a retaken
    course appears once per attempt): its code ("MAT 156", "mat156") or words
    of its name as on the transcript ("Discrete Mathematics", "discrete math").

    Nicknames ("дискретка") are turned into the official name by the AI before
    it asks; this only compares text.
    """
    words = _words(query)
    compact = "".join(words)
    if not compact:
        return []
    # Words start the name's words ("math" -> "mathematics"); numbers must be
    # exact, so "Calculus 2" is not "Calculus 1".
    meaningful = [word for word in words if len(word) > 2 or word.isdigit()]
    found: list[tuple[Semester, Course]] = []
    for semester in semesters:
        for course in semester.courses:
            code = "".join(_words(course.code))
            name = _words(course.name)
            by_code = bool(code) and (compact == code or code in compact)
            by_name = bool(meaningful) and bool(name) and all(
                any(part == word if word.isdigit() else part.startswith(word) for part in name)
                for word in meaningful
            )
            if by_code or by_name:
                found.append((semester, course))
    return found
