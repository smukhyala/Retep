"""Signs in to Google and reads mail and calendars. Only the sign-in is not a GET.

Each person makes their own client in Google Cloud ("Personal" mode, type "Desktop app"), so
no one else's program stands between them and their account. Described at
https://developers.google.com/identity/protocols/oauth2/native-app.
"""

import base64
import hashlib
import html
import json
import secrets
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from retep import plaintext

SIGN_IN = "https://accounts.google.com/o/oauth2/v2/auth"
TOKENS = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3"
# The narrowest that can open a message. Sign-ins made before had gmail.metadata, which still
# lists messages but cannot open one.
MAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
CALENDARS_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"
SCOPES = [MAIL_SCOPE, EVENTS_SCOPE, CALENDARS_SCOPE]
TIMEOUT = 15.0
SIGN_IN_SECONDS = 300
MAX_CLIENT_FILE = 20_000
DAYS_AHEAD = 14
MAX_UNREAD = 100
MAX_PAGES = 20
# Gmail's tabs other than Primary.
TABS = {
    "CATEGORY_PROMOTIONS": "promotions",
    "CATEGORY_SOCIAL": "social",
    "CATEGORY_FORUMS": "forums",
    "CATEGORY_UPDATES": "updates",
}
PRIMARY = "primary"
NEWSLETTERS = "newsletters"
OWN = {"DRAFT", "SENT"}


class GoogleError(Exception):
    """Google cannot be read. The message is one line, and holds no secret."""


class GoneError(GoogleError):
    """One message, event or calendar is not there, or not for this account."""


class SignInError(GoogleError):
    """Only signing in again helps."""


class ScopeError(SignInError):
    """The sign-in is from before Retep asked to open messages."""


def explain(error: Exception, address: str) -> str:
    """Return an error's line, with the command for this account if only a new sign-in helps."""
    if type(error) in (SignInError, ScopeError):
        # With the address, the client made before is used again.
        return f"{error} Sign in again: retep connect google {address}"
    return str(error)


def read_client(path: Path) -> dict:
    """Return the id and secret in the file Google gives for a Desktop client."""
    try:
        with path.open("rb") as file:
            data = json.loads(file.read(MAX_CLIENT_FILE))
        installed = data["installed"]
        client = {"id": installed["client_id"], "secret": installed["client_secret"]}
    except OSError as error:
        raise GoogleError(f"{path} cannot be read: {error.strerror}.") from None
    except (ValueError, KeyError, TypeError):
        raise GoogleError(
            f'{path} is not the file of a Google client of the type "Desktop app".'
        ) from None
    for text in client.values():
        if type(text) is not str or not text:
            raise GoogleError(f"{path} lacks the client's ID or secret.")
    return client


class SignIn:
    """One sign-in in the browser, which comes back to a port that only this Mac can reach."""

    def __init__(self, client: dict, mail_only: bool = False):
        self._client = client
        self._mail_only = mail_only
        self._scopes = [MAIL_SCOPE] if mail_only else SCOPES
        self._state = secrets.token_urlsafe(24)
        self._verifier = secrets.token_urlsafe(64)
        self._answer: dict[str, str] | None = None
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self._address = f"http://127.0.0.1:{self._server.server_port}"
        digest = hashlib.sha256(self._verifier.encode()).digest()
        self.url = SIGN_IN + "?" + urlencode(
            {
                "client_id": client["id"],
                "redirect_uri": self._address,
                "response_type": "code",
                "scope": " ".join(self._scopes),
                "state": self._state,
                "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
                "code_challenge_method": "S256",
                "access_type": "offline",
                # Without this, a second sign-in would give no lasting token.
                "prompt": "consent select_account",
            }
        )

    def wait(self) -> dict:
        """Wait for the person, and return {"client", "refresh_token", "mail_only"} to keep."""
        end = time.monotonic() + SIGN_IN_SECONDS
        try:
            while self._answer is None:
                self._server.timeout = end - time.monotonic()
                if self._server.timeout <= 0:
                    raise GoogleError("Nobody signed in within five minutes. Nothing was changed.")
                self._server.handle_request()
        finally:
            self._server.server_close()
        if "code" not in self._answer:
            reason = self._answer.get("error", "")
            if reason == "admin_policy_enforced":
                raise GoogleError("The administrator of this account does not allow this.")
            raise GoogleError(f"Google did not allow it ({reason[:60]}). Nothing was changed.")
        answer = _ask_token(
            {
                "client_id": self._client["id"],
                "client_secret": self._client["secret"],
                "code": self._answer["code"],
                "code_verifier": self._verifier,
                "grant_type": "authorization_code",
                "redirect_uri": self._address,
            }
        )
        if set(self._scopes) - set(str(answer.get("scope", "")).split()):
            raise GoogleError("Retep needs every box ticked on Google's page. Please try again.")
        if not answer.get("refresh_token"):
            raise GoogleError("Google gave no lasting access. Please try again.")
        return {
            "client": self._client,
            "refresh_token": answer["refresh_token"],
            "mail_only": self._mail_only,
        }

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        sign_in = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 5

            def do_GET(self) -> None:
                given = {}
                for name, values in parse_qs(urlsplit(self.path).query).items():
                    given[name] = values[0]
                # Any page in the browser can call this port, but none knows the state.
                known = secrets.compare_digest(
                    given.get("state", "").encode(), sign_in._state.encode()
                )
                if known and ("code" in given or "error" in given):
                    sign_in._answer = given
                    self._say(200, "Done. You can close this tab and go back to Retep.")
                else:
                    self._say(404, "This is not a page.")

            def _say(self, status: int, text: str) -> None:
                body = f"<!doctype html><title>Retep</title><p>{html.escape(text)}</p>".encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:
                """Say nothing: the address holds the code."""

        return Handler


class Google:
    """One signed-in account. kept is what SignIn.wait returned."""

    def __init__(self, kept: dict):
        answer = _ask_token(
            {
                "client_id": kept["client"]["id"],
                "client_secret": kept["client"]["secret"],
                "refresh_token": kept["refresh_token"],
                "grant_type": "refresh_token",
            }
        )
        self._connection = httpx.Client(
            headers={"Authorization": f"Bearer {answer['access_token']}"}, timeout=TIMEOUT
        )

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()

    def address(self) -> str:
        """Return the account's email address."""
        return str(self._get(GMAIL + "/profile", {})["emailAddress"]).lower()

    def message_ids(self, labels: list[str], limit: int) -> list[str]:
        """Return the newest messages that have all the labels."""
        answer = self._get(GMAIL + "/messages", {"labelIds": labels, "maxResults": limit})
        ids = []
        for message in answer.get("messages", []):
            ids.append(str(message["id"]))
        return ids

    def search(self, words: str, limit: int) -> list[str]:
        """Return the newest messages that fit a Gmail search."""
        answer = self._get(GMAIL + "/messages", {"q": words, "maxResults": limit})
        ids = []
        for message in answer.get("messages", []):
            ids.append(str(message["id"]))
        return ids

    def message(self, message_id: str) -> dict:
        """Return a message's sender, subject, time, labels, and whether it went to a list."""
        answer = self._get(
            f"{GMAIL}/messages/{quote(message_id, safe='')}",
            {"format": "metadata", "metadataHeaders": ["From", "Subject", "List-Unsubscribe"]},
        )
        headers = {}
        for header in answer.get("payload", {}).get("headers", []):
            headers[str(header["name"]).lower()] = str(header["value"])
        return {
            "id": message_id,
            "from": headers.get("from", ""),
            "subject": headers.get("subject") or "(no subject)",
            "at": int(answer.get("internalDate", 0)) / 1000,
            "labels": answer.get("labelIds", []),
            "bulk": "list-unsubscribe" in headers,
        }

    def open_message(self, message_id: str) -> dict:
        """Return what a message says, and to whom. Opening it does not mark it as read."""
        answer = self._get(f"{GMAIL}/messages/{quote(message_id, safe='')}", {"format": "full"})
        payload = answer.get("payload", {})
        headers = {}
        for header in payload.get("headers", []):
            headers[str(header["name"]).lower()] = str(header["value"])
        text, files = plaintext.of_message(payload)
        return {
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "subject": headers.get("subject") or "(no subject)",
            "at": int(answer.get("internalDate", 0)) / 1000,
            "text": text,
            "files": files,
        }

    def open_event(self, calendar_id: str, event_id: str) -> dict:
        """Return an event with its description and guests."""
        event = self._get(
            f"{CALENDAR}/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}", {}
        )
        summary = _event(event, {"id": calendar_id})
        if summary is None:
            raise GoogleError("This event was cancelled or declined.")
        guests = []
        for guest in event.get("attendees", []):
            if guest.get("resource"):
                continue  # A room.
            email = str(guest.get("email") or "")
            guests.append(
                {
                    "name": str(guest.get("displayName") or email), "answer": str(guest.get("responseStatus") or ""),
                    "email": email, "is_self": bool(guest.get("self")),
                }
            )
        summary["guests"] = guests
        summary["link"] = str(event.get("hangoutLink") or "")
        summary["text"] = plaintext.tidy(plaintext.from_html(_with_breaks(event.get("description"))))
        return summary

    def events(self, now: float) -> list[dict]:
        """Return what is on the shown calendars in the next days, without what was declined.

        uid is the same in every calendar and account that has the event.
        """
        found = {}
        for calendar in self._items(CALENDAR + "/users/me/calendarList", {"maxResults": 250}):
            if not (calendar.get("selected") or calendar.get("primary")):
                continue
            asked = {
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": _written(now),
                "timeMax": _written(now + DAYS_AHEAD * 86400),
                "maxResults": 250,
            }
            try:
                events = self._items(f"{CALENDAR}/calendars/{quote(calendar['id'], safe='')}/events", asked)
            except GoneError:
                continue  # Somebody no longer shares it. The other calendars still count.
            for event in events:
                summary = _event(event, calendar)
                if summary is not None:
                    # An invitation can be on several of the person's calendars.
                    summary["uid"] = str(event.get("iCalUID") or event.get("id"))
                    found.setdefault((summary["uid"], summary["start"]), summary)
        return list(found.values())

    def _items(self, url: str, params: dict) -> list[dict]:
        """Return what is on every page. Calendar may leave a page short, or even empty."""
        items = []
        for _ in range(MAX_PAGES):
            answer = self._get(url, params)
            items.extend(answer.get("items", []))
            if not answer.get("nextPageToken"):
                return items
            params = {**params, "pageToken": answer["nextPageToken"]}
        return items

    def _get(self, url: str, params: dict) -> dict:
        try:
            response = self._connection.get(url, params=params)
        except httpx.HTTPError as error:
            raise GoogleError(f"Google cannot be reached ({type(error).__name__}).") from None
        data = _object(response)
        if response.status_code == 200:
            return data
        reasons = json.dumps(data)
        if "SERVICE_DISABLED" in reasons or "accessNotConfigured" in reasons:
            name = "Gmail API" if url.startswith(GMAIL) else "Google Calendar API"
            raise GoogleError(f"The {name} is not turned on in your Google Cloud project.")
        # Gmail words it as "Metadata scope doesn't allow format FULL" for older sign-ins.
        too_narrow = ("insufficientPermissions", "SCOPE_INSUFFICIENT", "Metadata scope")
        if any(word in reasons for word in too_narrow):
            raise ScopeError("This sign-in may only list messages, not open them.")
        if response.status_code == 404:
            raise GoneError("Google does not have it any more.")
        # It is spelled rateLimitExceeded and userRateLimitExceeded.
        if response.status_code == 429 or "ratelimitexceeded" in reasons.lower():
            raise GoogleError("Google asks to slow down. Retep tries again by itself.")
        raise GoogleError(f"Google answered with HTTP {response.status_code}.")


def group_of(message: dict) -> str:
    """Return the tab a message is in, or NEWSLETTERS for bulk mail in Primary.

    Accounts without tabs, as many school ones are, have everything in Primary.
    """
    for label, tab in TABS.items():
        if label in message["labels"]:
            return tab
    if message["bulk"] and "IMPORTANT" not in message["labels"]:
        return NEWSLETTERS
    return PRIMARY


def revoke(kept: dict) -> bool:
    """Take the access back at Google. Say whether that worked."""
    try:
        answer = httpx.post(REVOKE, data={"token": kept["refresh_token"]}, timeout=TIMEOUT)
    except httpx.HTTPError:
        return False
    return answer.status_code == 200


def _ask_token(body: dict) -> dict:
    try:
        response = httpx.post(TOKENS, data=body, timeout=TIMEOUT)
    except httpx.HTTPError as error:
        raise GoogleError(f"Google cannot be reached ({type(error).__name__}).") from None
    data = _object(response)
    if response.status_code == 200 and data.get("access_token"):
        return data
    if data.get("error") == "invalid_grant":
        raise SignInError("Google ended the sign-in.")
    raise GoogleError(f"Google refused the sign-in ({str(data.get('error', 'unknown'))[:60]}).")


def _object(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if type(data) is dict else {}


def _event(event: dict, calendar: dict) -> dict | None:
    if event.get("status") == "cancelled" or event.get("eventType") in ("workingLocation", "birthday"):
        return None
    others = 0
    for guest in event.get("attendees", []):
        if guest.get("self") and guest.get("responseStatus") == "declined":
            return None
        if not guest.get("self") and not guest.get("resource"):
            others += 1
    try:
        start, all_day = _moment(event["start"])
        end, _ = _moment(event["end"])
    except (KeyError, ValueError):
        return None
    return {
        "id": str(event.get("id") or ""),
        "calendar_id": str(calendar.get("id") or ""),
        "title": str(event.get("summary") or "Busy"),
        "calendar": str(calendar.get("summaryOverride") or calendar.get("summary") or ""),
        "start": start,
        "end": end,
        "all_day": all_day,
        "place": str(event.get("location") or ""),
        "guests_count": others,
    }


def _with_breaks(description: object) -> str:
    """Return a description as HTML. Calendar has both kinds, and plain ones have line ends."""
    return str(description or "").replace("\n", "<br>")


def _moment(given: dict) -> tuple[float, bool]:
    if "dateTime" in given:
        return datetime.fromisoformat(given["dateTime"]).timestamp(), False
    # A whole day is that day wherever the person is.
    return datetime.fromisoformat(given["date"]).timestamp(), True


def _written(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
