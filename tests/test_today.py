import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from retep import askcommand, client, commands, connectcommands, daemon, docommand, github, granola, keychain, paths, render, repl, today
from retep.collectors import granola as notes_collector
from retep.collectors.base import Context
from retep.collectors.school import SchoolCollector
from retep.config import Config
from retep.explain import ask_input
from retep.models import Fact, Job, Report
from retep.reasoner import base as reasoners
from retep.status import StatusView
from retep.store import Store

NOW = 1_780_000_000.0
DAY = 86400
KEY = "grn_SECRET-KEY"


def show(renderable):
    console = Console(width=140, color_system=None, record=True)
    console.print(renderable)
    return console.export_text()


def event(title, start, hours=1.0, all_day=False):
    return {"ref": "aaaaaa", "title": title, "start": start, "end": start + hours * 3600, "all_day": all_day, "place": ""}


def assignment(name, due_at, missing=False):
    return {"name": name, "course": "MATH 1", "due_at": due_at, "missing": missing, "elsewhere": False}


def pull(number, **changes):
    return {
        "repository": "me/app", "number": number, "title": "A change", "draft": False, "updated_at": NOW - 60,
        "review": None, "branch": "x", "author": "me", "checks": None, **changes,
    }


def issue(number, **changes):
    return {"repository": "me/app", "number": number, "title": "A wish", "updated_at": NOW - 60, "author": "ann", **changes}


def work(pulls=(), reviews=(), issues=()):
    return {"pulls": list(pulls), "reviews": list(reviews), "issues": list(issues)}


def test_today_puts_what_presses_most_first():
    hour = 3600
    found = {
        "jobs": [
            {"id": "7f3a01", "project_name": "app", "state": "needs_approval", "prompt": "Install it", "report": None},
            {"id": "b", "project_name": "app", "state": "running", "prompt": "Other"},
        ],
        "google": {
            "events": [event("Interview", NOW + 1800), event("Yesterday", NOW - 30 * hour), event("Next week", NOW + 90 * hour)],
            "mail": [
                {"ref": "1", "account": "a", "from": "Ann <ann@example.com>", "subject": "Lunch", "at": NOW, "important": True, "group": "primary"},
                {"ref": "2", "account": "a", "from": "Shop", "subject": "Sale", "at": NOW, "important": True, "group": "promotions"},
                {"ref": "3", "account": "a", "from": "Bob", "subject": "Hello", "at": NOW, "important": False, "group": "primary"},
            ],
        },
        "canvas": {"assignments": [
            assignment("Essay", NOW + 50 * hour), assignment("Problem set", NOW + 5 * hour),
            assignment("Old quiz", NOW - 24 * hour, missing=True), assignment("Open quiz", NOW - 24 * hour),
            assignment("Far away", NOW + 500 * hour), assignment("Undated", None),
        ]},
        "github": work([pull(4, checks="FAILURE"), pull(5)]),
        "projects": {"active": [{"name": "app", "last_active": NOW - 60}]},
    }
    chosen = today.pick(found, NOW)
    things = today.first_things(chosen, NOW)
    assert len(things) == 3
    assert "Interview, in 30 min" in things[0] and "Problem set" in things[1]
    assert things[2] == "Answer job 7f3a01 in app: Install it"
    text = show(today.render_today(chosen, {"github": "GitHub did not answer."}, NOW))
    for there in ("DO FIRST", "Interview", "Essay", "Old quiz", "Open quiz", "Lunch", "#4", "checks failing", "Problem with github"):
        assert there in text
    for absent in ("Yesterday", "Next week", "Sale", "Hello", "Far away", "Undated"):
        assert absent not in text
    quiet = today.pick({"jobs": [], "projects": found["projects"]}, NOW)
    assert today.first_things(quiet, NOW) == ["Go on with app, where you worked last"]
    assert today.first_things(today.pick({"jobs": []}, NOW), NOW) == []


def todo_item(number, title, due, **changes):
    return {
        "id": number, "title": title, "category": "Projects", "due": due, "source": "you", "source_key": None, "job_id": None,
        "is_new": 0, "project": None, "created_at": NOW, **changes,
    }


def test_what_is_long_late_does_not_push_today_out():
    items = []
    for number in range(8):
        items.append(todo_item(number, f"Ancient {number}", NOW - (20 + number) * DAY))
    items.append(todo_item(8, "Send the form", NOW + 3600))
    stale = pull(4, checks="FAILURE", updated_at=NOW - 300 * DAY)
    chosen = today.pick({"jobs": [], "todos": items, "github": work([stale, pull(5, checks="FAILURE")])}, NOW)
    things = today.first_things(chosen, NOW)
    assert "Send the form" in things[0] and "#5" in things[1] and "Ancient 0" in things[2]
    text = show(today.render_today(chosen, {}, NOW))
    assert text.index("Send the form") < text.index("DUE THIS WEEK") < text.rindex("Send the form") < text.rindex("Ancient 0")


def test_a_review_that_somebody_waits_for_comes_first_and_an_issue_is_only_shown():
    reviews = [
        pull(6, author="ann", title="Add\x1b[2J login"), pull(7, author="ann", draft=True),
        pull(8, author="bob", updated_at=NOW - 90 * DAY),
    ]
    issues = []
    for number in range(20, 28):
        issues.append(issue(number))
    todos = [todo_item(1, "Send the form", NOW + 2 * DAY)]
    chosen = today.pick({"jobs": [], "todos": todos, "github": work([], reviews, issues)}, NOW)
    items = today.first_items(chosen, NOW)
    assert [item["kind"] for item in items] == ["review", "todo", "review"]
    assert items[0]["text"] == "Review me/app #6 for ann" and items[2]["about"]["number"] == 8
    text = show(today.render_today(chosen, {}, NOW))
    assert "PULL REQUESTS TO REVIEW" in text and "by ann, draft" in text and "YOUR OPEN PULL REQUESTS" not in text
    assert "ISSUES ASSIGNED TO YOU" in text and "me/app #25" in text and "me/app #26" not in text
    assert "and 2 more: retep github" in text and "\x1b" not in text


def test_do_says_where_to_review(capsys):
    paths.home().mkdir(parents=True, exist_ok=True)
    docommand.keep([{"text": "Review me/app #6 for ann", "kind": "review", "about": pull(6)}], time.time())
    assert docommand.run_do(["1"], False) == 0
    assert "https://github.com/me/app/pull/6" in capsys.readouterr().out


def test_an_event_in_two_accounts_shows_once():
    one = event("Standup", NOW + 1800)
    chosen = today.pick({"jobs": [], "google": {"events": [one, {**one, "ref": "bbbbbb"}], "mail": []}}, NOW)
    assert len(chosen["events"]) == 1 and len(today.first_things(chosen, NOW)) == 1


def test_work_that_seems_done_is_shown_but_not_put_first():
    ticked = {**assignment("Essay", NOW + 3600), "url": "https://c/1"}
    mailed = {**assignment("Homework 5", NOW + 3600), "url": "https://c/5", "elsewhere": True}
    due = {**assignment("Quiz", NOW + 7200), "url": "https://c/9"}
    mails = [{"subject": "Successfully submitted to Homework 5", "at": NOW - 60}]
    found = {
        "jobs": [], "google": {"events": [], "mail": [], "course_mail": mails},
        "canvas": {"assignments": [ticked, mailed, due]}, "off_list": ["https://c/1"],
    }
    chosen = today.pick(found, NOW)
    things = today.first_things(chosen, NOW)
    assert "Finish Quiz" in things[0] and "Check that Homework 5" in things[1] and len(things) == 2
    text = show(today.render_today(chosen, {}, NOW))
    assert "Essay (MATH 1) · off your to-do list" in text and "Homework 5 (MATH 1) · mail says submitted" in text


def test_what_is_due_is_one_list_in_which_everything_is_once():
    work = {**assignment("Problem set", NOW + 5 * 3600), "url": "https://c/1"}
    essay = {**assignment("Essay", NOW + 3 * DAY), "url": "https://c/2", "elsewhere": True}
    told = {**assignment("Told", NOW - DAY), "url": "https://c/3", "elsewhere": True}
    known = {"category": "School", "source": "canvas"}
    todos = [
        todo_item(4, "Problem set (MATH 1)", work["due_at"], found_due=work["due_at"], source_key="https://c/1", **known),
        todo_item(5, "Essay (MATH 1)", NOW + 3600, found_due=essay["due_at"], source_key="https://c/2", **known),
        todo_item(6, "Told (MATH 1)", told["due_at"], found_due=told["due_at"], source_key="https://c/3", **known),
        todo_item(7, "Send the form", NOW + 2 * DAY),
    ]
    items = render.due_items(todos, [work, essay, told], NOW)
    assert [item["id"] for item in items] == [5, 4, 7], "told is past, and Canvas cannot tell if it was done"
    clock = time.strftime("%H:%M", time.localtime(work["due_at"]))
    assert [item["when"] for item in items] == ["today", f"today {clock}", "Saturday"]
    chosen = today.pick({"jobs": [], "todos": todos, "canvas": {"assignments": [work, essay, told]}}, NOW)
    assert today.first_things(chosen, NOW)[0] == "Do Essay for MATH 1 (your day: today)"
    text = show(today.render_today(chosen, {}, NOW))
    assert text.count("Essay (MATH 1) · hand in elsewhere") == 1 and "Told" not in text


def test_finished_work_waits_for_a_review_under_its_own_name():
    done = {"id": "a1b2c3", "project_name": "app", "state": "succeeded", "prompt": "Fix the parser", "finished_at": NOW - 3600}
    many = [{**done, "id": f"a{number}"} for number in range(6)]
    chosen = today.pick({"jobs": [], "projects": {"active": [], "to_review": [done]}}, NOW)
    assert today.first_things(chosen, NOW) == ["Review job a1b2c3 in app: Fix the parser"]
    text = show(today.render_today(chosen, {}, NOW))
    assert "READY TO REVIEW" in text and "NEEDS YOU" not in text and "retep review <id>" in text
    chosen["jobs"] = many
    assert "and 2 more: retep review" in show(today.render_today(chosen, {}, NOW))


def test_jobs_that_ended_overnight_are_shown_but_not_put_first():
    job = {"id": "a1b2c3", "project_name": "app", "state": "succeeded", "prompt": "Compare the libraries", "finished_at": NOW - 3600}
    ended = [job, {**job, "id": "d4e5f6", "state": "failed", "used_up": {"agent": "codex", "resets_at": None}}]
    ended += [{**job, "id": f"a{number}", "state": "failed"} for number in range(4)]
    chosen = today.pick({"jobs": [], "projects": {"active": [], "to_review": [], "ended": ended}}, NOW)
    assert today.first_things(chosen, NOW) == []
    text = show(today.render_today(chosen, {}, NOW))
    assert "ENDED IN THE LAST DAY" in text and "a1b2c3" in text and "Compare the libraries · 1 hour ago" in text
    assert "plan used up" in text and "and 2 more: retep jobs · Read one: retep jobs <id>" in text


def test_a_project_without_activity_has_no_age():
    kept = {"name": "app", "last_active": 0, "facts": []}
    chosen = today.pick({"jobs": [], "projects": {"active": [kept]}}, NOW)
    assert today.first_things(chosen, NOW) == []
    text = show(today.render_today(chosen, {}, NOW))
    assert "Nothing presses" in text and "no activity seen" in text and "years" not in text
    assert render.project_lines(kept, {}, NOW) == ["no activity seen"]


def test_do_knows_when_a_to_do_is_done(monkeypatch, capsys):
    item = todo_item(5, "Send the form", time.time(), source="mail", source_key="mail:a1b2c3")
    left = [item]

    class Daemon:
        def get(self, path):
            return {"items": left}

    monkeypatch.setattr(client, "Client", Daemon)
    paths.home().mkdir(parents=True, exist_ok=True)
    docommand.keep([{"text": "Send the form", "kind": "todo", "about": item}], time.time())
    assert docommand.run_do(["1"], False) == 0
    text = capsys.readouterr().out
    assert "retep mail a1b2c3" in text and "retep todo complete 5" in text
    left.clear()
    assert docommand.run_do(["1"], False) == 0
    text = capsys.readouterr().out
    assert "off your to-do list already" in text and "complete" not in text


def test_today_shows_the_rest_when_a_source_fails(monkeypatch, capsys):
    class Daemon:
        def get(self, path):
            answers = {
                "jobs": {"jobs": []}, "todos": {"items": []}, "status": {"active": [], "refreshed_at": None},
                "google": {"accounts": []},
            }
            return answers[path.strip("/")]

        def post(self, path, body=None, timeout=0):
            raise client.NoAnswer("It did not answer.")

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(today.canvascommands, "fresh_assignments", lambda: {"assignments": [], "error": "no token"})
    monkeypatch.setattr(github, "my_work", lambda: work([pull(9)], [pull(10)], [issue(11)]))
    assert today.run_today([], True) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["problems"] == {"google": "It did not answer.", "canvas": "no token"}
    assert answer["pulls"][0]["number"] == 9
    assert answer["reviews"][0]["number"] == 10 and answer["issues"][0]["number"] == 11


def test_today_is_calm_without_githubs_program(monkeypatch, capsys):
    class Daemon:
        def get(self, path):
            return {"jobs": [], "items": [], "active": [], "refreshed_at": None, "accounts": [], "site": None, "checked_at": None}

        def post(self, path, body=None, timeout=0):
            return self.get(path)

    def missing():
        raise github.NoGitHub("This needs GitHub's program.")

    monkeypatch.setattr(client, "Client", Daemon)
    monkeypatch.setattr(github, "my_work", missing)
    assert today.run_today([], False) == 0
    assert "Problem" not in capsys.readouterr().out


def test_facts_older_than_a_minute_are_looked_up_again():
    class Daemon:
        def __init__(self, at, fails=False):
            self.at, self.fails, self.posts = at, fails, 0

        def get(self, path):
            return {"refreshed_at": self.at, "from": "store"}

        def post(self, path, body=None, timeout=0):
            self.posts += 1
            if self.fails:
                raise client.NoAnswer()
            return {"from": "refresh"}

    assert commands.fresh_status(Daemon(time.time()))["from"] == "store"
    assert commands.fresh_status(Daemon(None))["from"] == "store"
    assert commands.fresh_status(Daemon(time.time() - 300))["from"] == "refresh"
    failing = Daemon(time.time() - 300, fails=True)
    assert commands.fresh_status(failing)["from"] == "store" and failing.posts == 1


def fact(kind, project_id=None, number=0, **value):
    return Fact(f"{kind}:{project_id or 'machine'}:{number}", project_id, "x", kind, value, "x", 1.0)


def test_a_question_takes_personal_facts_along_only_when_told():
    view = StatusView(active=[], quiet=["app", "ap"], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={"p1": "app", "p2": "ap"})
    stored = [
        fact("git.commit", "p1", subject="work"), fact("git.commit", "p2", subject="other"),
        fact("google.mail", subject="Lunch"), fact("canvas.assignment", name="Essay"), fact("google.account", account="a@example.com"),
    ]
    job = Job("7f3a01", "p2", "ap", "Fix it", "codex", "edit", "cli", "local", "succeeded", 5.0, report=Report("done", "Fixed.", None, None))
    facts, names = ask_input("What about App?", view, stored, [job], False)
    kinds = [found.kind for found in facts]
    assert kinds == ["git.commit", "retep.job"] and names == {"p1": "app"}
    assert facts[1].value["report"] == "Fixed."
    facts, _ = ask_input("What about App?", view, stored, [job], True)
    assert [found.kind for found in facts] == ["git.commit", "google.mail", "canvas.assignment", "retep.job"]


def test_a_personal_question_knows_the_to_dos_and_only_mail_that_matters():
    view = StatusView(active=[], quiet=[], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={})
    stored = []
    for number in range(70):
        stored.append(fact("google.mail", number=number, subject="Sale", group="promotions"))
    stored.append(fact("google.mail", number=70, subject="Lunch", group="primary"))
    todos = [todo_item(3, "Send the form", NOW)]
    facts, _ = ask_input("What now?", view, stored, [], True, None, todos)
    assert [found.id for found in facts] == ["google.mail:machine:70", "retep.todo:3"]
    assert facts[1].value["title"] == "Send the form"
    assert ask_input("What now?", view, stored, [], False, None, todos)[0] == []


def test_a_question_is_still_asked_when_an_account_does_not_answer(monkeypatch, capsys):
    class Daemon:
        def get(self, path):
            return {"refreshed_at": None}

        def post(self, path, body=None, timeout=0):
            if path == "/google/refresh":
                raise client.NoAnswer("It did not answer.")
            job = {"id": "retep.job:7f3a01", "project_id": None, "kind": "retep.job"}
            return {"statements": [{"text": "Go.", "fact_ids": [job["id"]]}], "facts": [job], "project_names": {}, "error": None}

    monkeypatch.setattr(client, "Client", Daemon)
    assert askcommand.run_ask(["What", "now?", "--personal"], False) == 0
    printed = capsys.readouterr()
    assert "based on: job 7f3a01" in printed.out and "No news from Google" in printed.err


@pytest.fixture
def store(tmp_path):
    opened = Store(tmp_path / "retep.db")
    yield opened
    opened.close()


def test_ask_route_answers_with_sources_and_fails_in_one_line(store, monkeypatch):
    class Asked(reasoners.Reasoner):
        name = "codex"

        def explain(self, facts, project_names):
            return []

        def ask(self, question, facts, project_names):
            self.got = (question, [found.id for found in facts])
            return [reasoners.Statement("Go.", ["google.mail:machine:0", "invented"]), reasoners.Statement("No source.", [])]

    asked = Asked()
    monkeypatch.setitem(reasoners._reasoners, "codex", asked)
    monkeypatch.setattr(store, "facts", lambda: [fact("google.mail", subject="Lunch")])
    server = TestClient(daemon.create_app(store, Config(roots=[], exclude=[])))
    assert server.post("/ask", json={"question": "What now?"}).json()["statements"] == []
    assert not hasattr(asked, "got")
    answer = server.post("/ask", json={"question": "What now?", "personal": True}).json()
    assert answer["statements"] == [{"text": "Go.", "fact_ids": ["google.mail:machine:0"]}]
    text = show(askcommand.render_answer(answer, True))
    assert "Go." in text and "based on: google.mail" in text
    monkeypatch.setattr(asked, "ask", lambda *given: reasoners.Reasoner.ask(asked, *given))
    failed = server.post("/ask", json={"question": "What now?", "personal": True}).json()
    assert failed["error"] == "codex cannot answer questions."


def test_a_question_is_kept_whole():
    assert repl.split_line("/ask what's left? --personal") == ["/ask", "--personal", "what's left?"]
    assert repl.split_line('ask "what is left?"') == ["ask", "what is left?"]
    assert repl.split_line("/skydive don't stop") == ["/skydive", "don't stop"]
    assert repl.split_line("/ask") == ["/ask"]
    with pytest.raises(commands.UsageError):
        askcommand.run_ask(["--personal"], False)


def test_school_reads_only_terms(tmp_path):
    for path in ("Fall2026/CS1/hw/one.pdf", "Spring2026/ART2/essay.docx", "Fall2025/loose.pdf", "Fall2026/CS1/node_modules/x.py",
                 "Registration/health.pdf", "Fall2026/CS1/.git/a.txt", "Fall2026/CS1/movie.mov"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("PRIVATE TEXT")
    (tmp_path / "Fall2026/CS1/link.pdf").symlink_to(tmp_path / "Registration/health.pdf")
    config = Config(roots=[], exclude=[])
    context = Context(config=config, projects=[], now=NOW)
    assert SchoolCollector().collect(context) == []
    config.school = tmp_path
    facts = SchoolCollector().collect(context)
    courses = [(found.value["term"], found.value["course"], found.value["files"]) for found in facts if found.kind == "school.course"]
    assert courses == [("Fall2026", "CS1", 1), ("Spring2026", "ART2", 1), ("Fall2025", "", 1)]
    files = sorted(found.value["path"] for found in facts if found.kind == "school.file")
    assert files == ["Fall2026/CS1/hw/one.pdf", "Spring2026/ART2/essay.docx"]
    assert "health" not in str(facts) and "PRIVATE" not in str(facts)


def test_school_folder_is_chosen_and_forgotten(store, tmp_path):
    (tmp_path / "school/Fall2026/CS1").mkdir(parents=True)
    (tmp_path / "school/Fall2026/CS1/a.pdf").write_text("x")
    config = Config(roots=[], exclude=[])
    from retep import config as settings

    settings.save(config)
    server = TestClient(daemon.create_app(store, config))
    assert server.post("/school", json={"path": str(tmp_path)}).status_code == 400
    answer = server.post("/school", json={"path": str(tmp_path / "school")}).json()
    assert answer["courses"][0]["course"] == "CS1" and settings.load().school is not None
    assert "CS1" in show(connectcommands.render_school(answer, time.time()))
    (tmp_path / "school").rename(tmp_path / "moved")
    moved = server.get("/school").json()
    assert "Errno" not in moved["error"] and "retep connect school <folder>" in moved["error"]
    assert moved["courses"] == answer["courses"]
    assert server.post("/school", json={"path": None}).json() == {"folder": None, "error": None, "courses": [], "files": []}
    assert settings.load().school is None


@pytest.fixture
def notes_api(monkeypatch):
    """Stands in for Granola, with two pages of made-up notes."""
    seen = []

    def answer(request):
        seen.append(request)
        if request.headers["Authorization"] != f"Bearer {KEY}":
            return httpx.Response(401)
        if request.url.path.endswith("/notes"):
            second = "cursor" in request.url.params
            note = {"id": "not_2" if second else "not_1", "title": None if second else "Planning", "created_at": "2026-12-20T15:30:00Z"}
            return httpx.Response(200, json={"notes": [note], "hasMore": not second, "cursor": None if second else "next"})
        return httpx.Response(200, json={
            "id": "not_1", "title": "Planning", "created_at": "2026-12-20T15:30:00Z", "summary_markdown": "We **agreed**.",
            "attendees": [{"name": "Ann", "email": "ann@example.com"}],
        })

    original = httpx.Client
    monkeypatch.setattr(granola.httpx, "Client", lambda **given: original(transport=httpx.MockTransport(answer), **given))
    notes_collector.COLLECTOR.forget()
    return seen


def test_granola_is_connected_read_and_forgotten(store, notes_api):
    config = Config(roots=[], exclude=[])
    from retep import config as settings

    settings.save(config)
    server = TestClient(daemon.create_app(store, config))
    refused = server.post("/granola", json={"key": "wrong"})
    assert refused.status_code == 400 and "does not accept" in refused.text and not config.granola
    texts = []
    connected = server.post("/granola", json={"key": KEY})
    texts.append(connected.text)
    answer = connected.json()
    assert [note["title"] for note in answer["notes"]] == ["Planning", "(no title)"]
    opened = server.get(f"/granola/note/{answer['notes'][0]['ref']}")
    texts.append(opened.text)
    assert "agreed" in opened.json()["text"] and opened.json()["people"] == ["Ann"]
    assert "agreed" in show(connectcommands.render_note(opened.json()))
    assert server.get("/granola/note/nope").status_code == 400
    assert "agreed" not in str(store.facts())
    for request in notes_api:
        assert request.method == "GET" and "transcript" not in str(request.url)
    for text in [*texts, str(store.facts())]:
        assert KEY not in text
    assert server.post("/granola/off").json() == {"connected": False, "error": None, "notes": []}
    assert keychain.load("granola") is None and not settings.load().granola


def test_a_listed_session_without_a_process_says_so(monkeypatch):
    from retep import agentsview

    class Done:
        returncode = 1
        stdout = ""
        stderr = "couldn't confirm"

    monkeypatch.setattr(agentsview.subprocess, "run", lambda *args, **given: Done())
    listed = json.dumps([{"id": "bf", "kind": "background", "state": "blocked", "cwd": "/p/mint", "startedAt": 1}])
    Done.returncode, Done.stdout = 0, listed
    sessions = agentsview.claude_sessions()
    assert "not running" in str(sessions)


def test_mail_of_blocked_senders_and_sign_in_codes_stay_here_with_personal_too():
    view = StatusView(active=[], quiet=[], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={})
    stored = [
        fact("google.mail", number=1, subject="Lunch", **{"from": "Sam <sam@example.com>"}),
        fact("google.mail", number=2, subject="Results", **{"from": "Lab <LAB@example.com>"}),
        fact("google.mail", number=3, subject="482913 is your code", **{"from": "Shop <shop@example.com>"}),
    ]
    facts, _ = ask_input("What now?", view, stored, [], True, blocked=["lab@example.com"])
    assert [found.id for found in facts] == ["google.mail:machine:1"]


def test_a_secret_in_a_task_is_masked_before_the_task_is_cut():
    view = StatusView(active=[], quiet=[], missing=[], running=[], errors=[], generated_at=1.0, refreshed_at=1.0, refreshing=False, moved={}, project_names={})
    task = "x" * 485 + " ghp_" + "a" * 36
    job = Job("7f3a01", "p2", "ap", task, "codex", "edit", "cli", "local", "succeeded", 5.0)
    facts, _ = ask_input("What now?", view, [], [job], False)
    assert "ghp_" not in facts[0].value["task"]
