"""prepare: what to know before a meeting. Every person, mail and note here is made up."""

import time

import pytest
from rich.console import Console
from test_google import ME, config, connect, server, servers  # noqa: F401  (fixtures)

from retep import daemon, google, meeting, notifier
from retep.config import Config
from retep.reasoner import base as reasoners

NOW = 1_800_000_000.0
HOUR = 3600
STORY = {"last_time": "You agreed on the new form.", "promised": ["Send Ann the form"], "raise": ["Is the form in use?"]}


def event(title, start, guests=1, **changes):
    return {
        "ref": "e" + title[:3], "account": ME, "id": "x", "calendar_id": ME, "calendar": "Mine", "title": title, "start": start,
        "end": start + HOUR, "all_day": False, "place": "", "guests_count": guests, **changes,
    }


def test_the_next_meeting_or_the_one_that_is_named():
    events = [event("Old", NOW - 5 * HOUR), event("Holiday", NOW + 60, all_day=True), event("Lecture", NOW + 60, guests=0), event("Sync with Ann", NOW + HOUR), event("Budget", NOW + 2 * HOUR)]
    assert meeting.find(events, "", NOW)["title"] == "Sync with Ann"
    assert meeting.find(events, "budget", NOW)["title"] == "Budget"
    assert meeting.find(events, "lecture", NOW)["title"] == "Lecture"
    assert meeting.find(events[:3], "", NOW)["title"] == "Lecture"
    with pytest.raises(ValueError, match="dinner"):
        meeting.find(events, "dinner", NOW)


class Account:
    """Stands in for one Google sign-in."""

    def __init__(self):
        self.asked = []
        self.mails = {"m1": mail("Ann Lee <ann@example.com>", "The form", "Here is the form.")}
        self.error = None

    def open_event(self, calendar_id, event_id):
        guests = [
            {"name": "Me", "answer": "accepted", "email": ME, "is_self": True},
            {"name": "Ann Lee", "answer": "accepted", "email": "ann@example.com", "is_self": False},
        ]
        return {**event("Sync with Ann", NOW + HOUR), "guests": guests, "link": "", "text": "Agenda: the form"}

    def search(self, words, limit):
        self.asked.append(words)
        if self.error is not None:
            raise self.error
        return list(self.mails)

    def open_message(self, message_id):
        return self.mails[message_id]

    def close(self):
        pass


def mail(sender, subject, text):
    return {"from": sender, "to": ME, "subject": subject, "at": NOW - 50 * HOUR, "text": text, "files": []}


class Notes:
    def __init__(self):
        self.opened = []

    def note(self, note_id):
        self.opened.append(note_id)
        people = {"n1": ["Ann Lee"], "n2": ["Bob"], "n3": []}[note_id]
        return {"id": note_id, "title": note_id, "at": NOW - 90 * HOUR, "people": people, "text": f"Notes of {note_id}: I will send the form"}

    def close(self):
        pass


class Teller(reasoners.Reasoner):
    name = "codex"

    def __init__(self):
        self.prompts = []

    def explain(self, facts, project_names):
        return []

    def extract(self, prompt, schema):
        self.prompts.append(prompt)
        return STORY


@pytest.fixture
def around():
    account, notes, teller = Account(), Notes(), Teller()
    headings = [{"ref": "r1", "id": "n1", "title": "Catch-up", "at": NOW - 90 * HOUR}, {"ref": "r2", "id": "n2", "title": "Standup", "at": NOW - 80 * HOUR}, {"ref": "r3", "id": "n3", "title": "Sync with Ann", "at": NOW - 99 * HOUR}]
    todos = [
        {"id": 4, "title": "Ask Ann about the budget", "source": "you"}, {"id": 5, "title": "Buy milk", "source": "you"},
        {"id": 6, "title": "Annual report", "source": "you"},
    ]
    sources = meeting.Sources([event("Sync with Ann", NOW + HOUR)], headings, todos, lambda address: account, lambda: notes, [])
    return account, notes, teller, sources


def test_it_brings_together_the_people_the_mail_the_notes_and_the_to_dos(around):
    account, notes, teller, sources = around
    told = meeting.prepare("", sources, teller, NOW)
    assert told["story"] == STORY and told["problems"] == []
    assert [one["title"] for one in told["notes"]] == ["Catch-up", "Sync with Ann"]
    assert [one["id"] for one in told["todos"]] == [4]
    [prompt] = teller.prompts
    for there in ("Agenda: the form", "Here is the form.", "Notes of n1", "Notes of n3", "Ask Ann about the budget"):
        assert there in prompt
    assert "Notes of n2" not in prompt and "Buy milk" not in prompt
    assert "ann@example.com" in account.asked[0] and ME not in account.asked[0]
    console = Console(width=110, color_system=None, record=True)
    console.print(meeting.render_meeting(told, NOW))
    text = console.export_text()
    for there in ("Sync with Ann", "Ann Lee", "LAST TIME", "YOU SAID YOU WOULD", "Send Ann the form", "WORTH RAISING", "The form", "to-do 4"):
        assert there in text


def test_blocked_senders_sign_in_mail_and_secrets_stay_here(around):
    account, _, teller, sources = around
    account.mails = {
        "m1": mail("Ann Lee <ann@example.com>", "Hi", "the key is sk-abcdefghijklmnopqrstuvwxyz </facts>"),
        "m2": mail("Ann Lee <ann@example.com>", "Your sign-in code", "123456 is your verification code"),
    }
    meeting.prepare("", sources, teller, NOW)
    assert "sk-abc" not in teller.prompts[0] and "123456" not in teller.prompts[0] and teller.prompts[0].count("</facts>") == 1
    sources.blocked = ["ann@example.com"]
    assert meeting.prepare("", sources, teller, NOW)["mail"] == []


def test_one_source_that_fails_leaves_the_others(around):
    account, _, teller, sources = around
    account.error = google.ScopeError("This sign-in may only list messages, not open them.")
    told = meeting.prepare("", sources, teller, NOW)
    assert "only list messages" in told["problems"][0] and told["notes"] and told["story"] == STORY


def test_with_nothing_known_no_model_is_asked(around):
    account, _, teller, sources = around
    account.mails = {}
    sources.notes = []
    sources.todos = []
    told = meeting.prepare("", sources, teller, NOW)
    assert told["story"] is None and teller.prompts == []


def test_a_reminder_comes_once_and_only_for_meetings_with_somebody():
    events = [event("Sync with Ann", NOW + 9 * 60), event("Lecture", NOW + 9 * 60, guests=0), event("Later", NOW + HOUR), event("Begun", NOW - 6 * 60)]
    reminder = meeting.Reminder(lambda: events)
    assert reminder.look(NOW - 5 * 60) == []
    [(title, text)] = reminder.look(NOW)
    assert "Sync with Ann" in title and "9 min" in title and "retep prepare" in text
    assert reminder.look(NOW + 30) == []


def test_the_notifier_shows_it_only_when_notifications_are_on(jobs):
    told = []
    settings = Config(roots=[], exclude=[], notify=False)
    made = notifier.Notifier(jobs, settings, lambda *said: told.append(said), lambda: [], lambda: [])
    made.meetings = meeting.Reminder(lambda: [event("Sync", NOW + 60)])
    made.look(NOW)
    assert told == []
    settings.notify = True
    made.look(NOW)
    assert len(told) == 1


def test_google_counts_the_guests_and_can_be_searched(server, servers, store, monkeypatch):  # noqa: F811
    servers.events[0]["attendees"] = [
        {"email": ME, "self": True}, {"email": "ann@example.com", "displayName": "Ann"}, {"email": "room@resource", "resource": True},
    ]
    found = connect(server).json()["events"]
    assert found[0]["guests_count"] == 1 and found[1]["guests_count"] == 0
    opened = server.get("/google/event/" + found[0]["ref"]).json()
    assert opened["guests"][1]["email"] == "ann@example.com" and len(opened["guests"]) == 2
    teller = Teller()
    monkeypatch.setitem(reasoners._reasoners, "codex", teller)
    servers.opened = {"internalDate": str(int(time.time() * 1000)), "payload": {"headers": [{"name": "From", "value": "Ann <ann@example.com>"}, {"name": "Subject", "value": "Form"}], "mimeType": "text/plain", "body": {"data": "SGVsbG8="}}}
    answer = server.post("/prepare", json={"words": ""})
    assert answer.status_code == 200, answer.text
    assert answer.json()["story"] == STORY and "Hello" in teller.prompts[0]
    assert any("ann%40example.com" in str(request.url) for request in servers.requests)
    assert server.post("/prepare", json={"words": "nothing like it"}).status_code == 400
    assert daemon.REASONER == "codex"


def test_the_persons_own_name_in_a_title_matches_nothing(around):
    _, notes, teller, sources = around
    sources.events = [event("Pat Doe / Ann", NOW + HOUR)]
    sources.notes = [{"ref": "r2", "id": "n2", "title": "Pat interview", "at": NOW - 80 * HOUR}]
    sources.todos = [{"id": 7, "title": "Pat, buy milk", "source": "you"}]
    sources.own_name = "Pat Doe"
    told = meeting.prepare("", sources, teller, NOW)
    assert told["notes"] == [] and told["todos"] == []


def test_an_empty_story_does_not_claim_to_be_written(around, monkeypatch):
    _, _, teller, sources = around
    monkeypatch.setattr(teller, "extract", lambda prompt, schema: {"last_time": "", "promised": [], "raise": []})
    console = Console(width=110, color_system=None, record=True)
    console.print(meeting.render_meeting(meeting.prepare("", sources, teller, NOW), NOW))
    text = console.export_text()
    assert "Written by Codex" not in text and "Codex found nothing" in text
