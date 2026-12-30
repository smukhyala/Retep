"""Canvas, with a stand-in for its server and for the Keychain."""

import io
import json
import subprocess
import sys
import time
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from typer.testing import CliRunner

from retep import canvas, canvascommands, cli, client, daemon, interface, keychain, paths, render
from retep import config as settings
from retep.collectors.canvas import COLLECTOR
from retep.config import Config
from retep.explain import explain_input
from retep.status import build_status

SITE = "canvas.example.edu"
TOKEN = "1072~AbCdEfGhIjKlMnOp"
REAL_KEYCHAIN = (keychain.save, keychain.load, keychain.delete)
DAY = 86400


def iso(seconds):
    return datetime.fromtimestamp(time.time() + seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def assignment(name, due=DAY, types=("online_upload",), **submission):
    return {
        "id": 1,
        "name": name,
        "due_at": None if due is None else iso(due),
        "html_url": f"https://{SITE}/courses/1/assignments/1",
        "submission_types": list(types),
        "submission": {"workflow_state": "unsubmitted", "submitted_at": None, **submission},
    }


class School:
    """A Canvas server."""

    def __init__(self):
        self.requests = []
        self.down = False
        self.status = None
        self.ticked = []
        self.courses = [{"id": 1, "course_code": "MATH 110"}, {"id": 2, "name": "Closed"}, {"id": 3}]
        self.assignments = [
            [
                assignment("Homework 9"),
                assignment("Turned in", workflow_state="submitted", submitted_at=iso(-DAY)),
                assignment("On paper, graded", types=["on_paper"], workflow_state="graded"),
                assignment("Excused", excused=True),
            ],
            [
                assignment("Forgotten", -DAY, workflow_state="graded", missing=True),
                assignment("On Gradescope", -DAY, types=["external_tool"]),
                assignment("Someday", None),
            ],
        ]

    def __call__(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("no network " + TOKEN)
        if request.headers["Authorization"] != f"Bearer {TOKEN}":
            refusal = {"WWW-Authenticate": 'Bearer realm="canvas-lms"'}
            return httpx.Response(401, json={"errors": []}, headers=refusal)
        if self.status is not None:
            return httpx.Response(self.status, json={})
        if request.url.path == "/api/v1/planner/overrides":
            return httpx.Response(200, json=self.ticked)
        if request.url.path == "/api/v1/courses":
            return httpx.Response(200, json=self.courses)
        if request.url.path == "/api/v1/courses/2/assignments":
            return httpx.Response(403, json={})
        page = int(request.url.params.get("page", "1"))
        headers = {}
        if page < len(self.assignments):
            url = f"https://{SITE}/api/v1/courses/1/assignments?page={page + 1}"
            headers["Link"] = f'<{url}>; rel="next"'
        return httpx.Response(200, json=self.assignments[page - 1], headers=headers)


@pytest.fixture
def school(monkeypatch):
    made = School()
    real = httpx.Client

    def connect(**options):
        if options.get("transport") is None:
            options["transport"] = httpx.MockTransport(made)
        return real(**options)

    monkeypatch.setattr(canvas.httpx, "Client", connect)
    COLLECTOR.forget()
    yield made
    COLLECTOR.forget()


@pytest.fixture
def config(retep_home):
    made = Config(roots=[], exclude=[])
    settings.save(made)
    return made


@pytest.fixture
def server(school, store, config):
    return TestClient(daemon.create_app(store, config))


def connect(server, site=SITE, token=TOKEN):
    return server.post("/canvas", json={"site": site, "token": token})


def names(answer):
    found = []
    for item in answer.json()["assignments"]:
        found.append(item["name"])
    return found


def test_only_what_is_not_done_is_listed(server, school, secrets):
    answer = connect(server)
    assert names(answer) == ["Homework 9", "Forgotten", "On Gradescope", "Someday"]
    assert answer.json()["closed"] == ["Closed"]
    homework, forgotten, elsewhere, someday = answer.json()["assignments"]
    assert homework["course"] == "MATH 110" and abs(homework["due_at"] - time.time() - DAY) < 5
    assert forgotten["missing"] and not forgotten["elsewhere"]
    assert elsewhere["elsewhere"] and someday["due_at"] is None
    assert secrets == {"canvas:" + SITE: TOKEN}
    assert settings.load().canvas == SITE
    for request in school.requests:
        assert request.method == "GET" and request.url.host == SITE and request.url.scheme == "https"


def test_the_token_is_nowhere_but_in_the_keychain(server, school, config, store, caplog):
    texts = [connect(server).text, server.get("/status").text, server.get("/canvas").text]
    school.down = True
    texts.append(server.post("/canvas/refresh").text)
    texts.append(connect(server, token=TOKEN + "x").text)
    texts.append(server.post("/canvas", json={"site": 5, "token": TOKEN}).text)
    texts.append(connect(server, site=TOKEN).text)
    texts.append(caplog.text)
    for text in texts:
        assert TOKEN not in text
    for file in paths.home().iterdir():
        if file.is_file():
            assert TOKEN.encode() not in file.read_bytes(), file


def test_a_wrong_token_changes_nothing(server, secrets):
    answer = connect(server, token="wrong")
    assert answer.status_code == 400 and "refused the token" in answer.json()["detail"]
    assert secrets == {} and settings.load().canvas is None


def test_what_was_ticked_off_in_canvas_is_done(server, school):
    school.assignments[0][0]["id"] = 7
    school.assignments[1][1]["quiz_id"] = 8
    school.ticked = [
        {"plannable_type": "Assignment", "plannable_id": "7", "marked_complete": True},
        {"plannable_type": "Quizzes::Quiz", "plannable_id": 8, "marked_complete": True},
        {"plannable_type": "assignment", "plannable_id": 1, "marked_complete": False},
    ]
    assert names(connect(server)) == ["Forgotten", "Someday"]


@pytest.mark.parametrize(
    "status, reason", [(429, "slow down"), (401, "does not let"), (403, "does not let"), (500, "HTTP 500")]
)
def test_other_refusals_do_not_blame_the_token(server, school, status, reason):
    connect(server)
    school.status = status
    answer = server.post("/canvas/refresh")
    assert reason in answer.json()["error"] and "revoked" not in answer.json()["error"]
    assert len(names(answer)) == 4


def test_what_was_read_stays_when_canvas_is_away(server, school):
    connect(server)
    school.down = True
    answer = server.post("/canvas/refresh")
    assert len(names(answer)) == 4 and "cannot be reached" in answer.json()["error"]
    school.down = False
    assert server.post("/canvas/refresh").json()["error"] is None


def test_refreshes_do_not_ask_canvas_each_time(server, school):
    connect(server)
    asked = len(school.requests)
    server.post("/refresh")
    assert len(school.requests) == asked
    server.post("/canvas/refresh")
    assert len(school.requests) > asked


def test_disconnecting_forgets_everything(server, secrets):
    connect(server)
    answer = server.post("/canvas/off").json()
    assert answer == {"site": None, "error": None, "checked_at": None, "assignments": [], "closed": []}
    assert secrets == {} and settings.load().canvas is None
    assert server.get("/status").json()["assignments"] == []


def test_another_site_is_never_given_the_token(school):
    school.courses = [{"id": 1, "course_code": "X"}]

    def answer(request):
        if request.url.path == "/api/v1/courses":
            return httpx.Response(200, json=[], headers={"Link": '<https://evil.example/x>; rel="next"'})
        raise AssertionError(request.url)

    reader = canvas.Canvas(SITE, TOKEN, httpx.MockTransport(answer))
    with pytest.raises(canvas.CanvasError, match="another site"):
        reader.open_assignments()
    moved = canvas.Canvas(
        SITE,
        TOKEN,
        httpx.MockTransport(lambda request: httpx.Response(302, headers={"Location": "https://evil.example"})),
    )
    with pytest.raises(canvas.CanvasError, match="302"):
        moved.check()


@pytest.mark.parametrize("text", ["http://x.edu", "x", "a@b.edu", "x.edu/path", "x.edu:80", TOKEN, ""])
def test_what_is_no_site_is_refused_without_repeating_it(text):
    with pytest.raises(ValueError) as caught:
        canvas.site_of(text)
    assert text == "" or len(text) < 5 or text not in str(caught.value)
    assert canvas.site_of(" https://Canvas.Example.edu/ ") == SITE


def test_assignments_show_in_status_but_do_not_go_to_codex(server, store, config):
    connect(server)
    view = build_status(store, config, time.time(), False)
    facts, _ = explain_input(view)
    assert facts == []
    output = io.StringIO()
    shown = render.render_status(server.get("/status").json(), time.time())
    Console(file=output, width=120, color_system=None).print(shown)
    text = output.getvalue()
    assert text.index(" late") < text.index("Forgotten") < text.index("Homework 9")
    assert "On Gradescope" not in text and "Someday" not in text


def test_the_list_groups_by_what_to_do(server):
    output = io.StringIO()
    answer = connect(server).json()
    answer["assignments"][0]["name"] = "[red]Homework\x1b[2J"
    Console(file=output, width=120, color_system=None).print(
        canvascommands.render_assignments(answer, time.time())
    )
    text = output.getvalue()
    order = ["OVERDUE (1)", "Forgotten", "DUE (1)", "[red]Homework", "CANNOT TELL", "On Gradescope", "NO DUE DATE", "Someday"]
    place = 0
    for wanted in order:
        place = text.index(wanted, place)
    assert "\x1b" not in text


def test_connecting_asks_for_the_token_without_showing_it(monkeypatch, capsys, server):
    class Direct:
        def get(self, path, timeout=0):
            return server.get(path).json()

        def post(self, path, body=None, timeout=0):
            return server.post(path, json=body).json()

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(canvascommands.getpass, "getpass", lambda message: f" {TOKEN}\n")
    assert canvascommands.run_connect(["canvas", SITE], False) == 0
    printed = capsys.readouterr()
    assert "4 open assignments" in printed.out and TOKEN not in printed.out + printed.err
    assert canvascommands.run_assignments([], False) == 0
    assert canvascommands.run_connect(["canvas", TOKEN], False) == 2
    printed = capsys.readouterr()
    assert TOKEN not in printed.out + printed.err
    assert canvascommands.run_connect(["canvas", "off"], False) == 0
    assert canvascommands.run_assignments([], False) == 1


ADDRESS = "Your school's Canvas address, such as canvas.example.edu:"


@pytest.fixture
def asked(monkeypatch, server):
    """Note what connect asks for, in order. The address that is typed is the last of typed."""
    questions = []
    typed = [SITE]

    class Direct:
        def get(self, path, timeout=0):
            return server.get(path).json()

        def post(self, path, body=None, timeout=0):
            return server.post(path, json=body).json()

    def address(question=""):
        questions.append("address")
        if typed[-1] is None:
            raise EOFError
        return typed[-1]

    def token(message):
        questions.append("token")
        return TOKEN

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", address)
    monkeypatch.setattr(canvascommands.getpass, "getpass", token)
    return questions, typed


def test_the_address_is_asked_before_the_token_unless_it_is_known(asked, capsys):
    questions, _ = asked
    assert canvascommands.run_connect(["canvas"], True) == 0
    printed = capsys.readouterr()
    assert questions == ["address", "token"] and ADDRESS in printed.err
    assert json.loads(printed.out)["site"] == SITE, "with --json, only that is on stdout"
    questions.clear()
    assert canvascommands.run_connect(["canvas"], False) == 0
    assert questions == ["token"] and settings.load().canvas == SITE, "it is connected there already"
    assert canvascommands.run_connect(["canvas", "off"], False) == 0
    questions.clear()
    assert canvascommands.run_connect(["canvas", SITE], False) == 0
    assert questions == ["token"]


@pytest.mark.parametrize("answer, code", [("", 1), (None, 1), (TOKEN, 2)])
def test_without_a_usable_address_no_token_is_asked_for(asked, capsys, answer, code):
    questions, typed = asked
    typed.append(answer)
    assert canvascommands.run_connect(["canvas"], False) == code
    printed = capsys.readouterr()
    assert questions == ["address"] and TOKEN not in printed.out + printed.err
    assert settings.load().canvas is None


def test_without_a_terminal_no_token_is_asked_for():
    result = CliRunner().invoke(cli.app, ["connect", "canvas"])
    assert result.exit_code == 1 and "terminal" in result.output


def test_a_token_typed_on_the_line_is_not_kept(retep_home):
    history = interface._History(str(interface._history_file()))
    for line in (f"/connect canvas {TOKEN}", f"retep connect canvas {TOKEN}", f"connect {TOKEN} x", "/jobs"):
        history.store_string(line)
    kept = (retep_home / "history").read_text()
    assert "/jobs" in kept and TOKEN not in kept


def test_a_line_with_a_password_is_not_kept(retep_home):
    history = interface._History(str(interface._history_file()))
    for line in ("/remember app The password: hunter22", "/run app Fix the parser"):
        history.store_string(line)
    kept = (retep_home / "history").read_text()
    assert "Fix the parser" in kept and "hunter22" not in kept


def test_the_secret_is_not_on_a_command_line(monkeypatch):
    save, load, delete = REAL_KEYCHAIN
    calls = []
    kept = {}

    def run(command, input, **options):
        calls.append(command)
        if command[1] == "-i":
            words = input.split()
            kept[words[words.index("-a") + 1]] = words[words.index("-w") + 1]
            return subprocess.CompletedProcess(command, 0, "", "")
        name = command[command.index("-a") + 1]
        if name not in kept:
            return subprocess.CompletedProcess(command, 44, "", "not found")
        return subprocess.CompletedProcess(command, 0, kept[name] + "\n", "")

    monkeypatch.setattr(keychain.subprocess, "run", run)
    monkeypatch.setattr(keychain, "load", load)
    assert load("canvas:x.edu") is None
    save("canvas:x.edu", TOKEN)
    assert load("canvas:x.edu") == TOKEN
    delete("canvas:y.edu")
    assert TOKEN not in json.dumps(calls)
    for secret in ("a b", 'a"', "a\nadd", "$(x)", ""):
        with pytest.raises(ValueError):
            save("canvas:x.edu", secret)


def test_a_limit_is_not_a_closed_course(server, school, monkeypatch):
    connect(server)
    monkeypatch.setattr(School, "__call__", lambda self, request: httpx.Response(403, text="403 Forbidden (Rate Limit Exceeded)"))
    answer = server.post("/canvas/refresh")
    assert "slow down" in answer.json()["error"] and len(names(answer)) == 4


def test_a_strange_answer_is_told_in_plain_words(server, school):
    school.courses = ["odd"]
    assert connect(server).json()["error"] == "Canvas gave an answer that Retep does not understand."


def test_nothing_left_to_hand_in_is_also_an_answer(server, school):
    school.courses = []
    answer = connect(server).json()
    assert answer["assignments"] == [] and answer["closed"] == []
    assert time.time() - answer["checked_at"] < 60


def test_when_canvas_is_slow_what_is_known_still_shows(monkeypatch):
    class Slow:
        known = {"site": SITE, "error": None, "checked_at": 1.0, "assignments": ["x"], "closed": []}

        def get(self, path, timeout=0):
            return self.known

        def post(self, path, body=None, timeout=0):
            raise client.NoAnswer("no")

    monkeypatch.setattr(client, "Client", Slow)
    answer = canvascommands.fresh_assignments()
    assert answer["assignments"] == ["x"] and "slow" in answer["error"]
