"""Google, with a stand-in for its servers and for the Keychain."""

import io
import json
import re
import threading
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from retep import client, daemon, google, googlecommands, home, paths
from retep import config as settings
from retep.collectors import google as collecting
from retep.collectors.google import COLLECTOR, confirmation, is_course_mail, pack, unpack
from retep.config import Config
from retep.explain import explain_input
from retep.status import build_status

ME = "me@example.com"
KEPT = {"client": {"id": "the-client", "secret": "CLIENT-SECRET"}, "refresh_token": "1//REFRESH-SECRET"}
SECRETS = ("CLIENT-SECRET", "REFRESH-SECRET", "ACCESS-SECRET", pack(KEPT))
HOUR = 3600


def iso(seconds):
    return datetime.fromtimestamp(time.time() + seconds, UTC).isoformat()


def event(title, start, end, **more):
    made = {"iCalUID": title, "summary": title, "start": {"dateTime": iso(start)}, "end": {"dateTime": iso(end)}}
    made.update(more)
    return made


class Servers:
    """Google's servers."""

    def __init__(self):
        self.requests = []
        self.down = False
        self.ended = False
        self.refusal = None
        self.scope = " ".join(google.SCOPES)
        self.address = "Me@Example.com"
        self.mail = {
            "m1": ("Ann <ann@example.com>", "[red]Lunch?\x1b[2J", ["INBOX", "UNREAD", "IMPORTANT"]),
            "m2": ("Shop <x@shop.example>", "Sale", ["INBOX", "UNREAD", "CATEGORY_PROMOTIONS"]),
            "m3": ("Gradescope <no-reply@gradescope.com>", "Successfully submitted to Homework 1", ["INBOX"]),
            "m4": ("Bob <bob@example.com>", "Notes", ["INBOX", "UNREAD"]),
        }
        declined = [{"self": True, "responseStatus": "declined"}]
        self.events = [
            event("Lecture", HOUR, 2 * HOUR, location="Dwinelle 155"),
            event("Not going", HOUR, 2 * HOUR, attendees=declined),
            event("Cancelled", HOUR, 2 * HOUR, status="cancelled"),
            event("At home", HOUR, 2 * HOUR, eventType="workingLocation"),
            event("Later", 5 * 24 * HOUR, 5 * 24 * HOUR + 60),
        ]

    def __call__(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("no network")
        url = str(request.url).split("?")[0]
        if url == google.TOKENS:
            if self.ended:
                return httpx.Response(400, json={"error": "invalid_grant"})
            answer = {"access_token": "ACCESS-SECRET", "scope": self.scope}
            if b"authorization_code" in request.content:
                answer["refresh_token"] = KEPT["refresh_token"]
            return httpx.Response(200, json=answer)
        if url == google.REVOKE:
            return httpx.Response(200)
        assert request.headers["Authorization"] == "Bearer ACCESS-SECRET"
        assert request.method == "GET"
        if self.refusal is not None:
            return self.refusal
        if url.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": self.address})
        if url.endswith("/messages"):
            labels = set(request.url.params.get_list("labelIds"))
            found = []
            for message_id, (_, _, has) in self.mail.items():
                if labels <= set(has):
                    found.append({"id": message_id, "threadId": "t"})
            return httpx.Response(200, json={"messages": found})
        if "/messages/" in url:
            assert request.url.params["format"] == "metadata"
            sender, subject, labels = self.mail[url.rpartition("/")[2]]
            headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}]
            at = str(int((time.time() - HOUR) * 1000))
            return httpx.Response(200, json={"internalDate": at, "labelIds": labels, "payload": {"headers": headers}})
        if url.endswith("/calendarList"):
            items = [
                {"id": ME, "summary": "Mine", "primary": True},
                {"id": "a#b@group", "summary": "Shared", "selected": True},
                {"id": "hidden", "summary": "Hidden"},
            ]
            return httpx.Response(200, json={"items": items})
        assert "hidden" not in url
        return httpx.Response(200, json={"items": self.events})


@pytest.fixture
def servers(monkeypatch):
    made = Servers()
    real = httpx.Client

    def connect(**options):
        return real(**{**options, "transport": httpx.MockTransport(made)})

    def post(url, **options):
        with connect() as connection:
            return connection.post(url, **options)

    monkeypatch.setattr(google.httpx, "Client", connect)
    monkeypatch.setattr(google.httpx, "post", post)
    COLLECTOR._accounts.clear()
    COLLECTOR.forget()
    yield made
    COLLECTOR._accounts.clear()


@pytest.fixture
def config(retep_home):
    made = Config(roots=[], exclude=[])
    settings.save(made)
    return made


@pytest.fixture
def server(servers, store, config):
    # Made before the stand-in would catch it.
    return TestClient(daemon.create_app(store, config))


def connect(server):
    return server.post("/google", json={"kept": pack(KEPT)})


def show(renderable):
    output = io.StringIO()
    Console(file=output, width=140, color_system=None).print(renderable)
    return output.getvalue()


def titles(answer, key, name):
    found = []
    for item in answer[key]:
        found.append(item[name])
    return found


def test_mail_and_events_are_read(server, secrets):
    answer = connect(server).json()
    assert titles(answer, "accounts", "account") == [ME]
    assert titles(answer, "events", "title") == ["Lecture", "Later"]
    assert titles(answer, "mail", "from") == ["Ann <ann@example.com>", "Bob <bob@example.com>"]
    assert titles(answer, "course_mail", "subject") == ["Successfully submitted to Homework 1"]
    assert unpack(secrets["google:" + ME]) == KEPT
    assert settings.load().google == [ME]


def test_the_sign_in_is_nowhere_but_in_the_keychain(server, servers, caplog):
    texts = [connect(server).text, server.get("/google").text, server.get("/status").text]
    servers.ended = True
    texts.append(server.post("/google/refresh").text)
    texts.append(connect(server).text)
    texts.append(server.post("/google", json={"kept": 5}).text)
    texts.append(caplog.text)
    for file in paths.home().iterdir():
        if file.is_file():
            texts.append(file.read_bytes().decode(errors="replace"))
    for text in texts:
        for secret in SECRETS:
            assert secret not in text


def test_known_messages_are_not_asked_for_again(server, servers):
    connect(server)
    servers.requests.clear()
    server.post("/refresh")
    assert servers.requests == []
    server.post("/google/refresh")
    for request in servers.requests:
        assert "/messages/" not in str(request.url)


def test_one_failing_account_does_not_hide_the_other(server, servers, store, config, secrets):
    connect(server)
    servers.address = "two@example.com"
    connect(server)
    assert settings.load().google == [ME, "two@example.com"]
    del secrets["google:" + ME]
    answer = server.post("/google/refresh").json()
    assert "no sign-in" in answer["accounts"][0]["error"] and answer["accounts"][1]["error"] is None
    # What was known of the first stays.
    assert len(answer["events"]) == 4
    problems = build_status(store, config, time.time(), False).errors
    assert len(problems) == 1 and problems[0].message.startswith(ME)


def test_after_a_start_without_network_the_stored_facts_stay(server, servers):
    connect(server)
    COLLECTOR._accounts.clear()
    servers.down = True
    answer = server.post("/google/refresh").json()
    assert "cannot be reached" in answer["error"] and len(answer["events"]) == 2


@pytest.mark.parametrize(
    "status, body, reason",
    [
        (403, {"error": {"details": [{"reason": "SERVICE_DISABLED"}]}}, "not turned on"),
        (429, {}, "slow down"),
        (500, {}, "HTTP 500"),
        (200, {"strange": 1}, "not a sign-in"),
    ],
)
def test_refusals_are_told_and_nothing_is_kept(server, servers, secrets, status, body, reason):
    servers.refusal = httpx.Response(status, json=body)
    answer = connect(server)
    assert answer.status_code == 400 and reason in answer.json()["detail"]
    assert secrets == {} and settings.load().google == []


def test_disconnecting_forgets_and_revokes(server, servers, secrets):
    connect(server)
    assert server.post("/google/off", json={"account": "x@example.com"}).status_code == 400
    answer = server.post("/google/off", json={"account": ME}).json()
    assert answer == {"accounts": [], "error": None, "events": [], "mail": [], "course_mail": []}
    assert secrets == {} and settings.load().google == []
    assert str(servers.requests[-1].url) == google.REVOKE


def test_what_is_shown_is_clean_and_does_not_go_to_codex(server, store, config):
    connect(server)
    now = time.time()
    facts, _ = explain_input(build_status(store, config, now, False))
    assert facts == []
    text = show(home.render_home(server.get("/status").json(), [], now))
    assert "Lecture · Dwinelle 155" in text and "Later" not in text
    assert "UNREAD MAIL (2, 1 important)" in text and "[red]Lunch?" in text and "Notes" not in text
    answer = server.get("/google").json()
    text += show(googlecommands.render_calendar(answer, now)) + show(googlecommands.render_mail(answer, now))
    assert "Later" in text and "Bob" in text and "Successfully submitted" in text
    assert "\x1b" not in text


def test_all_day_events_are_whole_local_days():
    event_day = {"summary": "Trip", "start": {"date": "2026-12-24"}, "end": {"date": "2026-12-26"}}
    found = google._event(event_day, {})
    assert time.localtime(found["start"])[:4] == (2026, 12, 24, 0) and found["all_day"]


def test_confirmations_match_whole_names():
    def mail(subject, at=1):
        return {"subject": subject, "at": at, "from": ""}

    mails = [mail("Successfully submitted to Homework 10"), mail("Homework 1 was graded")]
    assert confirmation("Homework 1", mails) is None
    mails += [mail("[Gradescope] Submitted: HOMEWORK 1!", 2), mail("Submission to Homework 1", 1)]
    assert confirmation("Homework 1", mails)["at"] == 2
    assert confirmation("", mails) is None
    assert is_course_mail("Gradescope <no-reply@gradescope.com>")
    assert not is_course_mail('"no-reply@gradescope.com" <x@evil.example>')
    assert not is_course_mail("x@notgradescope.com")


def browser(answer):
    """Return a stand-in for webbrowser.open that comes back as Google's page would."""
    real = httpx.Client

    def visit(url):
        given = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        back = given["redirect_uri"]
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+", back)
        assert given["code_challenge_method"] == "S256" and given["scope"].split() == google.SCOPES

        def follow():
            with real() as page:
                assert page.get(back + "/favicon.ico").status_code == 404
                assert page.get(back, params={"code": "forged", "state": "x"}).status_code == 404
                page.get(back, params={**answer, "state": given["state"]})

        threading.Thread(target=follow, daemon=True).start()

    return visit


@pytest.fixture
def person(monkeypatch, tmp_path):
    file = tmp_path / "client secret.json"
    installed = {"client_id": "the-client", "client_secret": "CLIENT-SECRET"}
    file.write_text(json.dumps({"installed": installed}))
    monkeypatch.setattr(googlecommands.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda message="": str(file).replace(" ", "\\ ") + " ")
    return file


def test_signing_in_from_the_file_to_the_calendar(monkeypatch, capsys, person, request, secrets):
    visit = browser({"code": "good"})
    server = request.getfixturevalue("server")
    servers = request.getfixturevalue("servers")

    class Direct:
        def get(self, path):
            return server.get(path).json()

        def post(self, path, body=None, timeout=0):
            return server.post(path, json=body).json()

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(googlecommands.webbrowser, "open", visit)
    assert googlecommands.run_connect_google([], False) == 0
    printed = capsys.readouterr()
    assert f"connected to {ME}" in printed.out and str(person) in printed.out
    for secret in SECRETS:
        assert secret not in printed.out + printed.err
    exchange = parse_qs(servers.requests[0].content.decode())
    assert exchange["code"] == ["good"] and len(exchange["code_verifier"][0]) >= 43
    assert googlecommands.run_calendar([], False) == 0 and googlecommands.run_mail(["--refresh"], False) == 0
    # Signing in again needs no file.
    person.unlink()
    assert googlecommands.run_connect_google([ME], False) == 0
    assert googlecommands.run_connect_google(["off"], False) == 0
    assert googlecommands.run_mail([], False) == 1


@pytest.mark.parametrize(
    "answer, scope, reason",
    [
        ({"error": "access_denied"}, None, "did not allow"),
        ({"error": "admin_policy_enforced"}, None, "administrator"),
        ({"code": "good"}, google.MAIL_SCOPE, "every box"),
    ],
)
def test_a_sign_in_that_fails_says_why(monkeypatch, capsys, person, request, answer, scope, reason):
    visit = browser(answer)
    servers = request.getfixturevalue("servers")
    servers.scope = scope
    monkeypatch.setattr(googlecommands.webbrowser, "open", visit)
    assert googlecommands.run_connect_google([str(person)], False) == 1
    assert reason in capsys.readouterr().err


def test_nobody_signs_in(monkeypatch):
    monkeypatch.setattr(google, "SIGN_IN_SECONDS", 0.2)
    with pytest.raises(google.GoogleError, match="Nobody"):
        google.SignIn(KEPT["client"]).wait()


@pytest.mark.parametrize("text", ["", "[]", '{"web": {}}', '{"installed": {"client_id": 5, "client_secret": "x"}}'])
def test_a_wrong_file_is_refused(tmp_path, text):
    file = tmp_path / "x.json"
    file.write_text(text)
    with pytest.raises(google.GoogleError):
        google.read_client(file)
    with pytest.raises(google.GoogleError):
        google.read_client(tmp_path / "none.json")


def test_the_course_senders_are_domains():
    for sender in collecting.COURSE_SENDERS:
        assert is_course_mail("x@mail." + sender)
