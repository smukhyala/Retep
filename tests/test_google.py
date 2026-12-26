"""Google, with a stand-in for its servers and for the Keychain."""

import base64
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

from retep import client, daemon, google, googlecommands, home, paths, plaintext, render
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


def coded(text, charset="utf-8"):
    return base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")


def event(title, start, end, **more):
    made = {"iCalUID": title, "id": title.replace(" ", "-"), "summary": title, "start": {"dateTime": iso(start)}, "end": {"dateTime": iso(end)}}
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
        self.paged = False
        self.broken = {}  # by a part of the address, the answer it gets
        self.address = "Me@Example.com"
        self.mail = {
            "m1": ("Ann <ann@example.com>", "[red]Lunch?\x1b[2J", ["INBOX", "UNREAD", "IMPORTANT"]),
            "m2": ("Shop <x@shop.example>", "Sale", ["INBOX", "UNREAD", "CATEGORY_PROMOTIONS"]),
            "m3": ("Gradescope <no-reply@gradescope.com>", "Successfully submitted to Homework 1", ["INBOX"]),
            "m4": ("Bob <bob@example.com>", "Notes", ["INBOX", "UNREAD"]),
        }
        page = "<style>x{}</style><p>See you&nbsp;at <b>noon</b></p><ul><li>one</li></ul>"
        self.opened = {
            "internalDate": "1000",
            "payload": {
                "mimeType": "multipart/mixed",
                "headers": [{"name": "From", "value": "Ann <ann@example.com>"}, {"name": "To", "value": ME}],
                "parts": [
                    {"mimeType": "text/html", "body": {"data": coded(page)}},
                    {"mimeType": "text/plain", "filename": "notes.txt", "body": {"attachmentId": "a"}},
                ],
            },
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
        for part, answer in self.broken.items():
            if part in str(request.url):
                return answer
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
            if request.url.params["format"] == "full":
                return httpx.Response(200, json=self.opened)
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
        for one in self.events:
            if url.endswith("/events/" + one["id"]):
                return httpx.Response(200, json=one)
        if self.paged and "pageToken" not in request.url.params:
            return httpx.Response(200, json={"items": [], "nextPageToken": "more"})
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
    assert titles(answer, "mail", "id") == ["m1", "m2", "m4"]
    assert titles(answer, "mail", "group") == ["primary", "promotions", "primary"]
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
    del secrets["google:" + ME]
    servers.address = "two@example.com"
    for one in servers.events:
        one["iCalUID"] += " of two"
    answer = connect(server).json()
    assert settings.load().google == [ME, "two@example.com"]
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


def browser(answer, scopes=None):
    """Return a stand-in for webbrowser.open that comes back as Google's page would.

    It adds the scopes it was asked for to the list.
    """
    scopes = [] if scopes is None else scopes
    real = httpx.Client

    def visit(url):
        given = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        back = given["redirect_uri"]
        assert re.fullmatch(r"http://127\.0\.0\.1:\d+", back)
        assert given["code_challenge_method"] == "S256" 
        scopes.append(given["scope"].split())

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
    scopes = []
    visit = browser({"code": "good"}, scopes)
    server = request.getfixturevalue("server")
    servers = request.getfixturevalue("servers")

    class Direct:
        def get(self, path, timeout=0):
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
    # Another account brings its own client: Google refuses the first one's.
    school = {"client_id": "school-client", "client_secret": "CLIENT-SECRET"}
    person.write_text(json.dumps({"installed": school}))
    servers.address = "school@example.edu"
    before = len(servers.requests)
    capsys.readouterr()
    # Its calendar is neither asked for nor read.
    servers.scope = google.MAIL_SCOPE
    assert googlecommands.run_connect_google(["add", "--mail-only"], False) == 0
    printed = capsys.readouterr().err
    assert "its own Google client" in printed and "skip the calendar page" in printed
    assert scopes == [google.SCOPES, [google.MAIL_SCOPE]]
    assert unpack(secrets["google:school@example.edu"])["mail_only"] is True
    answer = server.get("/google").json()
    assert titles(answer, "accounts", "mail_only") == [False, True]
    assert titles(answer, "events", "account") and "school@example.edu" not in titles(answer, "events", "account")
    assert "school@example.edu" in titles(answer, "mail", "account")
    exchange = parse_qs(servers.requests[before].content.decode())
    assert exchange["client_id"] == ["school-client"]
    # Signing in again needs no file.
    person.unlink()
    assert settings.load().google == [ME, "school@example.edu"]
    # Signing in again keeps to the mail.
    assert googlecommands.run_connect_google(["school@example.edu"], False) == 0
    assert scopes[-1] == [google.MAIL_SCOPE]
    servers.scope = " ".join(google.SCOPES)
    assert googlecommands.run_connect_google(["off", "school@example.edu"], False) == 0
    servers.address = ME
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


def test_a_message_is_opened_and_not_kept(server, servers, store, caplog):
    ref = connect(server).json()["mail"][0]["ref"]
    message = server.get("/google/mail/" + ref).json()
    assert message["text"] == "See you at noon\n\n- one" and message["files"] == ["notes.txt"]
    text = show(googlecommands.render_message(message, time.time()))
    assert "See you at noon" in text and "notes.txt" in text and "#all/m1" in text
    for request in servers.requests:
        assert request.method == "GET" or str(request.url) == google.TOKENS
    kept = server.get("/google").text + server.get("/status").text + caplog.text
    for fact in store.facts():
        kept += json.dumps(fact.value)
    for file in paths.home().iterdir():
        if file.is_file():
            kept += file.read_bytes().decode(errors="replace")
    assert "at noon" not in kept


@pytest.mark.parametrize(
    "error",
    [
        {"errors": [{"reason": "insufficientPermissions"}]},
        {"message": "Metadata scope doesn't allow format FULL", "errors": [{"reason": "forbidden"}]},
    ],
)
def test_an_older_sign_in_lists_but_says_how_to_open(server, servers, error):
    ref = connect(server).json()["mail"][0]["ref"]
    servers.refusal = httpx.Response(403, json={"error": error})
    answer = server.get("/google/mail/" + ref)
    assert answer.status_code == 400
    assert answer.json()["detail"].endswith("retep connect google " + ME)


def test_an_event_is_shown_with_its_guests(server, servers):
    servers.events[0]["description"] = "Bring:\nyour <b>laptop</b>\x1b[2J"
    servers.events[0]["attendees"] = [
        {"email": ME, "self": True, "responseStatus": "accepted"},
        {"displayName": "Ann", "responseStatus": "needsAction"},
    ]
    ref = connect(server).json()["events"][0]["ref"]
    text = show(googlecommands.render_event(server.get("/google/event/" + ref).json(), time.time()))
    assert "Bring:\nyour laptop" in text and "Ann (no answer yet)" in text and f"{ME} (yes)" in text
    assert "Dwinelle 155" in text and "\x1b" not in text


@pytest.mark.parametrize("path", ["/google/mail/nope", "/google/event/nope"])
def test_an_unknown_id_is_refused(server, path):
    connect(server)
    answer = server.get(path)
    assert answer.status_code == 400 and "nope" in answer.json()["detail"]


def test_plain_text_comes_first_in_its_own_charset():
    plain = {
        "mimeType": "text/plain",
        "headers": [{"name": "Content-Type", "value": 'text/plain; charset="iso-8859-1"'}],
        "body": {"data": coded("caf\u00e9\r\n\r\n\r\n\r\nbye\x1b[31m", "iso-8859-1")},
    }
    page = {"mimeType": "text/html", "body": {"data": coded("<p>other</p>")}}
    assert plaintext.of_message({"mimeType": "multipart/alternative", "parts": [plain, page]}) == (
        "caf\u00e9\n\nbye[31m",
        [],
    )
    broken = {"mimeType": "text/plain", "body": {"data": "\u00e9"}}
    assert plaintext.of_message(broken) == ("", [])
    assert len(plaintext.tidy("x" * 50_000)) < 21_000


def test_what_silent_tags_hold_is_left_out():
    text = plaintext.from_html("<head><title>t</title><meta></head><body>a<script>b</script>c")
    assert text == "ac"


def mail(ref, account, group="primary", important=False):
    return {
        "ref": ref, "id": ref, "account": account, "from": f"{ref} <x@example.com>",
        "subject": "About " + ref, "at": 1000.0, "important": important, "group": group,
    }


@pytest.mark.parametrize(
    "labels, bulk, group",
    [
        (["INBOX"], False, "primary"),
        (["CATEGORY_PERSONAL"], False, "primary"),
        (["INBOX"], True, "newsletters"),
        (["INBOX", "IMPORTANT"], True, "primary"),
        (["CATEGORY_UPDATES", "IMPORTANT"], False, "updates"),
        (["CATEGORY_PROMOTIONS"], True, "promotions"),
    ],
)
def test_mail_is_sorted_as_gmail_sorts_it(labels, bulk, group):
    assert google.group_of({"labels": labels, "bulk": bulk}) == group


def test_mail_of_all_inboxes_is_summed_up_without_the_noise():
    accounts = []
    for address in ("one@example.com", "two@example.edu"):
        accounts.append({"account": address, "error": None, "read_at": 1000.0})
    mails = [
        mail("aaa", "one@example.com", important=True),
        mail("bbb", "two@example.edu"),
        mail("ccc", "one@example.com", "updates"),
        mail("ddd", "two@example.edu", "newsletters"),
    ]
    answer = {"accounts": accounts, "mail": mails, "course_mail": []}
    text = show(googlecommands.render_mail(answer, 2000.0))
    assert "2 unread in Primary, across 2 inboxes" in text
    assert "IMPORTANT (1)" in text and "OTHER (1)" in text
    assert "About ccc" not in text and "About ddd" not in text
    assert "1 updates, 1 newsletters" in text
    text = show(googlecommands.render_all_mail(answer, 2000.0))
    assert "UPDATES (1)" in text and "About ccc" in text and "About ddd" in text
    assert text.count("About aaa") == 1


def test_the_calendar_recaps_the_day_and_the_week():
    now = time.mktime((2026, 12, 21, 8, 0, 0, 0, 0, -1))

    def on(title, start, hours):
        return {
            "ref": "3f9a1c", "title": title, "place": "", "all_day": False,
            "start": now + start * HOUR, "end": now + (start + hours) * HOUR,
        }

    events = [on("Standup", 1, 1), on("Overlap", 1.5, 1), on("Exam", 50, 2), on("Far", 9 * 24, 1)]
    answer = {"events": events}
    day = show(googlecommands.render_day(answer, now))
    assert "Next 24 hours: 2 events · 1 h 30 min booked" in day and "Exam" not in day
    week = show(googlecommands.render_week(answer, now))
    assert "3 events · 3 h 30 min booked · busiest: Monday, 21 Dec (2)" in week and "Far" not in week
    recap = show(googlecommands.render_recap(answer, now))
    for title in ("Standup", "Overlap", "Exam"):
        assert recap.count(title) == 1
    assert "Far" in show(googlecommands.render_calendar(answer, now))
    nothing = show(googlecommands.render_recap({"events": []}, now))
    assert "Nothing in the next 24 hours." in nothing and "Nothing else in the next 7 days." in nothing


def test_an_ended_sign_in_names_the_command_that_needs_no_new_client(server, servers):
    ref = connect(server).json()["mail"][0]["ref"]
    servers.ended = True
    for error in (server.post("/google/refresh").json()["accounts"][0]["error"], server.get("/google/mail/" + ref).json()["detail"]):
        assert "ended the sign-in" in error and error.endswith("retep connect google " + ME)


def test_a_message_or_calendar_that_is_gone_does_not_hide_the_rest(server, servers):
    servers.broken = {"/messages/m1": httpx.Response(404, json={}), "group/events": httpx.Response(404, json={})}
    answer = connect(server).json()
    assert answer["accounts"][0]["error"] is None
    assert titles(answer, "mail", "id") == ["m2", "m4"] and titles(answer, "events", "title") == ["Lecture", "Later"]


def test_mail_is_read_when_the_calendar_cannot_be(server, servers):
    off = httpx.Response(403, json={"error": {"details": [{"reason": "SERVICE_DISABLED"}]}})
    servers.broken = {"/calendar/": off}
    answer = connect(server).json()
    assert "Calendar API is not turned on" in answer["accounts"][0]["error"]
    assert titles(answer, "mail", "id") == ["m1", "m2", "m4"] and answer["events"] == []
    servers.broken = {"/gmail/": httpx.Response(500)}
    answer = server.post("/google/refresh").json()
    assert "HTTP 500" in answer["accounts"][0]["error"] and "not turned on" not in answer["accounts"][0]["error"]
    assert len(answer["mail"]) == 3 and len(answer["events"]) == 2


def test_after_a_limit_the_messages_already_read_are_not_asked_for_again(server, servers):
    limit = {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}
    servers.broken = {"/messages/m4": httpx.Response(403, json=limit)}
    assert "slow down" in connect(server).json()["accounts"][0]["error"]
    servers.broken = {}
    servers.requests.clear()
    assert len(server.post("/google/refresh").json()["mail"]) == 3
    asked = [str(request.url) for request in servers.requests if "/messages/" in str(request.url)]
    assert len(asked) == 2 and "/m1" not in asked[0] + asked[1]


def test_an_event_in_two_accounts_shows_once(server, servers):
    connect(server)
    servers.address = "two@example.com"
    answer = connect(server).json()
    assert titles(answer, "events", "title") == ["Lecture", "Later"]
    assert "uid" not in answer["events"][0]


def test_events_on_further_pages_are_read(server, servers):
    servers.paged = True
    assert titles(connect(server).json(), "events", "title") == ["Lecture", "Later"]


def test_a_long_event_says_on_which_day_it_ends():
    now = time.mktime((2026, 12, 21, 8, 0, 0, 0, 0, -1))
    camp = {
        "ref": "a", "title": "Camp", "place": "", "all_day": False, "calendar": "Mine", "link": "",
        "guests": [], "text": "", "start": now - HOUR, "end": now + 50 * HOUR,
    }
    night = {**camp, "title": "Night", "start": now + 14 * HOUR, "end": now + 18 * HOUR}
    text = show(googlecommands.render_calendar({"events": [camp, night]}, now))
    assert "now, until Wed 10:00" in text and "22:00–02:00" in text
    text = show(googlecommands.render_event(camp, now))
    assert "Monday, 21 Dec 07:00 to Wednesday, 23 Dec 10:00" in text


def test_an_opened_mail_has_no_source_indentation_or_invisible_padding():
    page = (
        "<body>\r\n  <div>\r\n    Preview &zwnj;&nbsp;&#847; &zwnj;&nbsp;&#847;</div>\r\n    <p>\r\n      It comes on <b>Friday</b>,\r\n"
        "      before  noon.\r\n    </p>\r\n  <pre>one\r\ntwo</pre>\r\n</body>"
    )
    payload = {"mimeType": "text/html", "body": {"data": coded(page)}}
    text, _ = plaintext.of_message(payload)
    assert text == "Preview\n\nIt comes on Friday, before noon.\n\none\ntwo"


def test_a_sender_that_is_not_written_by_the_rules_is_still_named():
    for sender, name in (("Doe, Jane <jane@x.example>", "Doe, Jane"), ("a@b.example <a@b.example>", "a@b.example")):
        rows = render.mail_rows([{**mail("aaa", ME), "from": sender}], 2000.0)
        assert rows[0][1] == name


def test_two_inboxes_leave_room_for_the_subject():
    accounts = []
    for address in ("a.long.name@example.com", "another_name@school.example.edu"):
        accounts.append({"account": address, "error": None, "read_at": 1000.0, "capped": address.startswith("a.")})
    mails = [mail("aaa", accounts[0]["account"]), mail("bbb", accounts[1]["account"])]
    answer = {"accounts": accounts, "mail": mails, "course_mail": []}
    text = show(googlecommands.render_mail(answer, 2000.0))
    assert "aaa  a.long.name  " in text and "bbb  another_name  " in text
    assert "newest 100 unread messages of a.long.name@example.com" in text and text.count("newest 100") == 1
    accounts[1]["account"] = mails[1]["account"] = "a.long.name@example.edu"
    assert "aaa  a.long.name@example.com" in show(googlecommands.render_mail(answer, 2000.0))


def test_a_full_inbox_is_marked(server, servers, monkeypatch):
    monkeypatch.setattr(collecting, "MAX_UNREAD", 3)
    assert connect(server).json()["accounts"][0]["capped"] is True
    del servers.mail["m4"]
    assert server.post("/google/refresh").json()["accounts"][0]["capped"] is False


def test_when_google_is_slow_what_is_known_still_shows(monkeypatch):
    class Slow:
        known = {"accounts": [{"account": ME, "error": None, "read_at": 1.0}], "events": ["x"]}

        def get(self, path, timeout=0):
            return self.known

        def post(self, path, body=None, timeout=0):
            raise client.NoAnswer("no")

    monkeypatch.setattr(client, "Client", Slow)
    answer = googlecommands.fresh_google(60)
    assert answer["events"] == ["x"] and "slow" in answer["accounts"][0]["error"]
    Slow.known = {"accounts": [], "events": []}
    with pytest.raises(client.NoAnswer):
        googlecommands.fresh_google(60)


def test_opening_waits_as_long_as_google_may_take(monkeypatch, capsys):
    asked = []

    class Daemon:
        def get(self, path, timeout=client.GET_TIMEOUT):
            asked.append(timeout)
            if path == "/google":
                return {"accounts": []}
            return {"account": ME, "id": "m1", "from": "a", "to": "", "subject": "s", "at": 1.0, "text": "", "files": []}

    monkeypatch.setattr(client, "Client", Daemon)
    assert googlecommands.run_mail(["abc"], False) == 0
    assert asked[0] > 2 * google.TIMEOUT
    assert googlecommands.run_connect_google(["off"], False) == 0
    assert "not connected" in capsys.readouterr().out
