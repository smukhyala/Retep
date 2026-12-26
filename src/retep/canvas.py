"""Reads assignments from Canvas through its official API. It only ever sends GET.

The API is described at https://developerdocs.instructure.com/services/canvas. Requests go out
one at a time, which it says is unlikely to be throttled.
"""

import re
from datetime import datetime

import httpx

TIMEOUT = 15.0
MAX_PAGES = 20
HANDED_IN = ("submitted", "graded", "pending_review")
# Canvas does not see whether these were done, for example on Gradescope.
ELSEWHERE = {"external_tool", "none", "on_paper", "not_graded"}

KIND_SPELLINGS = {"discussiontopic": "discussion_topic", "quizzes::quiz": "quiz"}


class CanvasError(Exception):
    """Canvas cannot be read. The message is one line."""


class _NotOpen(CanvasError):
    """Canvas does not let the person see one address. The token itself may be fine."""


def site_of(text: str) -> str:
    """Return the host name in what the person gave, such as bcourses.berkeley.edu."""
    host = re.sub(r"^https://", "", text.strip().lower()).rstrip("/")
    if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host) is None:
        # Not repeated: it may be the token, given in the wrong place.
        raise ValueError(
            "That is no Canvas address, such as bcourses.berkeley.edu. If it was your token:"
            " Retep asks for that separately."
        )
    return host


class Canvas:
    """One person's Canvas."""

    def __init__(self, site: str, token: str, transport: httpx.BaseTransport | None = None):
        self._site = site
        # Redirects are not followed, so the token goes to this site only.
        self._connection = httpx.Client(
            base_url=f"https://{site}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()

    def check(self) -> None:
        """Raise CanvasError unless the token works."""
        self._pages("/api/v1/courses?per_page=1", only_first=True)

    def open_assignments(self) -> tuple[list[dict], list[tuple[str, str]]]:
        """Return what is not handed in, and the name and address of courses it could not read.

        An assignment has course, name, url, due_at (Unix seconds or None), missing (Canvas
        says so) and elsewhere (Canvas cannot tell whether it is done).
        """
        found = []
        closed = []
        courses = self._pages(
            "/api/v1/courses?enrollment_state=active&enrollment_type=student&per_page=100"
        )
        ticked = self._marked_complete()
        for course in courses:
            name = course.get("course_code") or course.get("name")
            if not name:
                continue  # Outside its dates, Canvas gives only the ID.
            address = (
                f"/api/v1/courses/{int(course['id'])}/assignments"
                "?include[]=submission&order_by=due_at&per_page=100"
            )
            try:
                assignments = self._pages(address)
            except _NotOpen:
                closed.append((str(name), f"https://{self._site}/courses/{int(course['id'])}/"))
                continue
            for assignment in assignments:
                if not _is_done(assignment) and not _is_ticked(assignment, ticked):
                    found.append(_summary(str(name), assignment, self._site))
        return found, closed

    def _marked_complete(self) -> set[tuple[str, str]]:
        """Return the kind and ID of what the person ticked off in Canvas's own to-do list."""
        try:
            overrides = self._pages("/api/v1/planner/overrides?per_page=100")
        except _NotOpen:
            return set()
        ticked = set()
        for override in overrides:
            if override.get("marked_complete"):
                # The documentation spells the same kind as "Assignment" and "assignment".
                kind = str(override.get("plannable_type")).lower()
                kind = KIND_SPELLINGS.get(kind, kind)
                ticked.add((kind, str(override.get("plannable_id"))))
        return ticked

    def _pages(self, address: str, only_first: bool = False) -> list[dict]:
        items = []
        for _ in range(MAX_PAGES):
            response = self._get(address)
            try:
                page = response.json()
            except ValueError:
                page = None
            if type(page) is not list:
                raise CanvasError(f"{self._site} did not answer as Canvas does.")
            items.extend(page)
            following = response.links.get("next", {}).get("url")
            if only_first or following is None:
                return items
            url = httpx.URL(following)
            if url.is_absolute_url and (url.scheme, url.host) != ("https", self._site):
                raise CanvasError(f"{self._site} pointed to another site.")
            address = following
        return items

    def _get(self, address: str) -> httpx.Response:
        try:
            response = self._connection.get(address)
        except httpx.HTTPError as error:
            raise CanvasError(f"{self._site} cannot be reached ({type(error).__name__}).") from None
        # With this header a 401 is about the token, and without it about what was asked for.
        if response.status_code == 401 and "WWW-Authenticate" in response.headers:
            raise CanvasError(
                f"{self._site} refused the token. It may be wrong, expired or revoked."
                f" To give another: retep connect canvas {self._site}"
            )
        limited = response.status_code == 403 and "rate limit exceeded" in response.text.lower()
        if response.status_code == 429 or limited:
            raise CanvasError(f"{self._site} asks to slow down. Retep tries again by itself.")
        if response.status_code in (401, 403, 404):
            raise _NotOpen(f"{self._site} does not let this token see your courses.")
        if response.status_code != 200:
            raise CanvasError(f"{self._site} answered with HTTP {response.status_code}.")
        return response


def _is_done(assignment: dict) -> bool:
    submission = assignment.get("submission") or {}
    if submission.get("excused") or submission.get("submitted_at"):
        return True
    # A teacher's automatic zero for a missing assignment also counts as graded.
    return submission.get("workflow_state") in HANDED_IN and not submission.get("missing")


def _is_ticked(assignment: dict, ticked: set[tuple[str, str]]) -> bool:
    """A quiz or discussion is ticked off under its own ID, and not the assignment's."""
    topic = assignment.get("discussion_topic") or {}
    names = [
        ("assignment", assignment.get("id")),
        ("quiz", assignment.get("quiz_id")),
        ("discussion_topic", topic.get("id")),
    ]
    for kind, number in names:
        if number is not None and (kind, str(number)) in ticked:
            return True
    return False


def _summary(course: str, assignment: dict, site: str) -> dict:
    types = set(assignment.get("submission_types") or ["none"])
    submission = assignment.get("submission") or {}
    url = str(assignment.get("html_url") or "")
    if not url.startswith(f"https://{site}/"):
        url = f"https://{site}/"
    return {
        "course": course,
        "name": str(assignment.get("name") or "Untitled"),
        "url": url,
        "due_at": _seconds(assignment.get("due_at")),
        "missing": bool(submission.get("missing")),
        "elsewhere": types <= ELSEWHERE,
    }


def _seconds(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None
