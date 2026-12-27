"""Mail headers and calendar events of the connected Google accounts.

What a message says is never a fact: it is asked for when the person opens it, and not kept.
"""

import base64
import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from email.utils import parseaddr

from retep import keychain
from retep.collectors.base import Context, MachineCollector, register
from retep.google import MAX_UNREAD, OWN, GoneError, Google, GoogleError, explain, group_of
from retep.models import Fact

# Refreshes are more frequent than a person looks at mail.
KEEP_SECONDS = 600
MAX_RECENT = 100
COURSE_MAIL_DAYS = 30
# Course sites with no way in for students. What they mail is the only thing Retep may read.
COURSE_SENDERS = ("gradescope.com", "pensieve.co", "pensive.com")


def secret_name(address: str) -> str:
    """Return the name an account's sign-in has in the Keychain."""
    return "google:" + address


def pack(kept: dict) -> str:
    """Write a sign-in as the plain characters the Keychain takes."""
    return base64.urlsafe_b64encode(json.dumps(kept).encode()).decode()


def unpack(text: str) -> dict:
    """Read what pack wrote."""
    return json.loads(base64.urlsafe_b64decode(text))


class _Account:
    """What was last read of one account."""

    def __init__(self):
        self.read_at: float | None = None
        self.error: str | None = None
        self.events: list[tuple[str, dict]] = []
        self.mail: list[tuple[str, dict]] = []
        self.capped = False
        self.mail_only = False  # its calendar is not read
        self.messages: dict[str, dict] = {}  # by ID; a message's headers never change


class GoogleCollector(MachineCollector):
    """Collects these facts, each with the "account" it is from:

    google.account      error, read_at, capped: whether there is more unread mail than is looked at,
                        mail_only: whether its calendar is left alone
    google.event        ref, and what google.Google.events has, but uid. Each event once, also if
                        several accounts have it
    google.mail         ref, id, from, subject, at, important, group: unread in the inbox;
                        group is what google.group_of returns
    google.course_mail  ref, id, from, subject, at: mail of COURSE_SENDERS, read or not

    ref is a few characters that the person types to open it.
    """

    name = "google"

    def __init__(self):
        self._lock = threading.Lock()
        self._accounts: dict[str, _Account] = {}
        self._fresh = False

    def forget(self) -> None:
        """Ask Google again the next time."""
        with self._lock:
            self._fresh = False

    def collect(self, context: Context) -> list[Fact]:
        """Return the facts of the last ten minutes, or ask Google."""
        with self._lock:
            now = time.time()
            facts = []
            failed = []
            for address in list(self._accounts):
                if address not in context.config.google:
                    del self._accounts[address]
            with ThreadPoolExecutor(max_workers=4) as pool:
                for address in context.config.google:
                    account = self._accounts.setdefault(address, _Account())
                    recent = account.read_at is not None and now - account.read_at < KEEP_SECONDS
                    if not (self._fresh and recent and account.error is None):
                        pool.submit(self._read, address, account, now)
            seen = set()
            for address in context.config.google:
                account = self._accounts[address]
                if account.error is not None:
                    failed.append(f"{address}: {account.error}")
                state = {
                    "error": account.error, "read_at": account.read_at, "capped": account.capped,
                    "mail_only": account.mail_only,
                }
                for kind, value in [("google.account", state), *account.events, *account.mail]:
                    value = {"account": address, **value}
                    if kind == "google.event":
                        same = (value.pop("uid"), value["start"])
                        if same in seen:
                            continue
                        seen.add(same)
                    facts.append(
                        Fact(f"{kind}:machine:{len(facts)}", None, self.name, kind, value, address, now)
                    )
            self._fresh = True
            if failed and len(failed) == len(context.config.google):
                nothing_known = True
                for account in self._accounts.values():
                    nothing_known = nothing_known and not (account.read_at or account.events or account.mail)
                if nothing_known:
                    # As after a start without a network: what is stored is better than nothing.
                    raise GoogleError(" ".join(failed))
            return facts

    def _read(self, address: str, account: _Account, now: float) -> None:
        try:
            text = keychain.load(secret_name(address))
            if text is None:
                raise GoogleError("There is no sign-in in the Keychain. Run: retep connect google")
            kept = unpack(text)
            account.mail_only = bool(kept.get("mail_only"))
            google = Google(kept)
            problem = None
            try:
                try:
                    # Sign-ins from before there was a choice have both.
                    account.events = [] if account.mail_only else self._events(google, address, now)
                except GoogleError as error:
                    # Such as when only the Gmail API is turned on. The mail still counts.
                    problem = error
                account.mail = self._mail(google, address, account, now)
            finally:
                google.close()
            if problem is not None:
                raise problem
        except (GoogleError, keychain.KeychainError) as error:
            account.error = explain(error, address)
        except (KeyError, TypeError, ValueError, AttributeError):
            account.error = "Google gave an answer that Retep does not understand."
        else:
            account.error = None
            account.read_at = now

    def _events(self, google: Google, address: str, now: float) -> list[tuple[str, dict]]:
        found = []
        for event in google.events(now):
            ref = _ref(address, event["calendar_id"], event["id"])
            found.append(("google.event", {"ref": ref, **event}))
        return found

    def _mail(
        self, google: Google, address: str, account: _Account, now: float
    ) -> list[tuple[str, dict]]:
        unread = google.message_ids(["INBOX", "UNREAD"], MAX_UNREAD)
        recent = google.message_ids([], MAX_RECENT)
        messages = {}
        for message_id in dict.fromkeys([*unread, *recent]):
            if message_id not in account.messages:
                try:
                    # Kept at once, so that after a failure the next look goes on from here.
                    account.messages[message_id] = google.message(message_id)
                except GoneError:
                    continue  # Deleted since it was listed.
            messages[message_id] = account.messages[message_id]
        account.messages = messages
        account.capped = len(unread) >= MAX_UNREAD
        found = []
        for message_id, message in messages.items():
            value = {"ref": _ref(address, message_id), "id": message_id}
            for name in ("from", "subject", "at"):
                value[name] = message[name]
            if message_id in unread and not OWN & set(message["labels"]):
                important = "IMPORTANT" in message["labels"]
                sorted_as = {"important": important, "group": group_of(message)}
                found.append(("google.mail", {**value, **sorted_as}))
            if is_course_mail(message["from"]) and now - message["at"] < COURSE_MAIL_DAYS * 86400:
                found.append(("google.course_mail", value))
        return found


def _ref(*names: str) -> str:
    return hashlib.sha256("\n".join(names).encode()).hexdigest()[:6]


def is_course_mail(sender: str) -> bool:
    """Say whether a From header names one of COURSE_SENDERS."""
    domain = parseaddr(sender)[1].lower().rpartition("@")[2]
    for known in COURSE_SENDERS:
        if domain == known or domain.endswith("." + known):
            return True
    return False


def confirmation(assignment: str, mails: list[dict]) -> dict | None:
    """Return the newest mail that says an assignment of this name was submitted."""
    wanted = _words(assignment)
    best = None
    for mail in mails:
        subject = _words(mail["subject"])
        if "submitted" not in subject and "submission" not in subject:
            continue
        # Whole words in the same order, so "Homework 1" is not found in "Homework 10".
        if wanted and f" {' '.join(wanted)} " in f" {' '.join(subject)} ":
            if best is None or mail["at"] > best["at"]:
                best = mail
    return best


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+|\d+", text.lower())


COLLECTOR = GoogleCollector()
register(COLLECTOR)
