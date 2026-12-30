"""The commands, over a real application with stand-ins for Inbox and KeepAwake."""

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from phone_stand_ins import StandInAwake, StandInInbox
from typer.testing import CliRunner

from retep import agentcheck, cli, client, config, daemon
from retep.client import _read
from retep.config import Config


class AppClient:
    """A client.Client that calls the application without a socket."""

    app = None
    posts = []

    def get(self, path):
        return _read(self.app.get(path))

    def post(self, path, body=None, timeout=120):
        self.posts.append((path, body))
        return _read(self.app.post(path, json=body))


@pytest.fixture
def inbox(store, monkeypatch):
    settings = Config(roots=[], exclude=[])
    config.save(settings)
    made = StandInInbox(config=settings)
    made.awake = StandInAwake(config=settings)
    app = daemon.create_app(store, settings, inbox=made, awake=made.awake)
    monkeypatch.setattr(AppClient, "app", TestClient(app))
    monkeypatch.setattr(AppClient, "posts", [])
    monkeypatch.setattr(client, "Client", AppClient)
    return made


def shell(*words, typed=None):
    return CliRunner().invoke(cli.app, list(words), input=typed)


def test_inbox_on_asks_and_applies_without_restart(inbox):
    result = shell("inbox", "on", typed="y\n")
    folder = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Retep"
    assert result.exit_code == 0
    question = result.output.index("[y/N]")
    assert result.output.index(str(folder)) < question
    assert result.output.index("Anyone with access to the iCloud account") < question
    assert result.output.index("Only one Mac") < question
    assert inbox.folder == folder
    assert config.load().inbox == folder
    assert not folder.exists()  # only the daemon may create it
    assert f"The inbox is on: {folder}" in shell("inbox").output


def test_inbox_on_takes_a_folder_and_leaves_links_to_the_daemon(inbox, tmp_path, monkeypatch):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    monkeypatch.chdir(tmp_path)
    assert shell("inbox", "on", "link", typed="yes\n").exit_code == 0
    assert inbox.folder == Path(os.getcwd()) / "link"
    result = shell("inbox", "on", str(tmp_path / "other"), typed="n\n")
    assert f"In use now: {inbox.folder}" in result.output


def test_inbox_on_with_the_home_of_nobody_does_not_break(inbox, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = shell("inbox", "on", "~nosuchuser/x", typed="n\n")
    assert result.exit_code == 0
    assert "~nosuchuser/x" in result.output


def test_inbox_on_saves_nothing_when_the_folder_fails(inbox, tmp_path):
    inbox.broken[str(tmp_path)] = "iCloud Drive cannot be reached."
    result = shell("inbox", "on", str(tmp_path), typed="y\n")
    assert result.exit_code == 1
    assert "iCloud Drive cannot be reached." in result.output
    assert "The inbox is on" not in result.output
    assert config.load().inbox is None
    assert "The inbox is off" in shell("inbox").output


@pytest.mark.parametrize("typed, code", [("\n", 0), ("n\n", 0), ("maybe\n", 0), (None, 1)])
def test_no_answer_means_no(inbox, typed, code):
    result = shell("inbox", "on", typed=typed)
    assert result.exit_code == code
    assert "Nothing was changed." in result.output
    assert AppClient.posts == []
    assert inbox.folder is None


def test_off_keeps_files(inbox, tmp_path):
    waiting = tmp_path / "inbox" / "a.json"
    waiting.parent.mkdir()
    waiting.write_text("{}")
    shell("inbox", "on", str(tmp_path), typed="y\n")
    result = shell("inbox", "off")
    assert result.exit_code == 0
    assert "The inbox is off" in result.output and "left as they are" in result.output
    assert "Jobs already taken go on" in result.output and "retep jobs" in result.output
    assert inbox.folder is None
    assert config.load().inbox is None
    assert waiting.read_text() == "{}"


def test_awake_on_off(inbox):
    assert "Staying awake is off" in shell("awake").output
    result = shell("awake", "on")
    assert result.exit_code == 0
    assert "Closing the lid still" in result.output
    assert config.load().keep_awake is True
    assert "Now: holding off sleep." in shell("awake").output
    inbox.awake.error = "caffeinate is missing."
    assert "Problem: caffeinate is missing." in shell("awake").output
    assert "Staying awake is off" in shell("awake", "off").output
    assert config.load().keep_awake is False


def test_json_answers_are_only_json(inbox, tmp_path):
    result = shell("inbox", "on", str(tmp_path), "--json", typed="y\n")
    assert json.loads(result.stdout) == {"on": True, "folder": str(tmp_path), "error": None}
    result = shell("inbox", "on", "--json", typed="n\n")
    assert json.loads(result.stdout) == {"changed": False}
    assert json.loads(shell("inbox", "off", "--json").stdout)["on"] is False
    assert json.loads(shell("awake", "on", "--json").stdout)["on"] is True
    assert json.loads(shell("awake", "--json").stdout)["holding"] is True


@pytest.mark.parametrize(
    "words",
    [
        ["inbox", "onn"],
        ["inbox", "on", "a", "b"],
        ["inbox", "on", ""],
        ["inbox", "off", "x"],
        ["awake", "maybe"],
        ["awake", "on", "x"],
    ],
)
def test_wrong_words_show_the_usage(inbox, words):
    result = shell(*words)
    assert result.exit_code == 2
    assert f"Usage: retep {words[0]}" in result.output
    assert AppClient.posts == []


def doctor():
    result = shell("doctor", "--json")
    found = {}
    for check in json.loads(result.stdout)["checks"]:
        found[check["name"]] = check
    return result.exit_code, found


def test_doctor_names_an_unreachable_inbox(inbox, monkeypatch, tmp_path):
    ready = agentcheck.Standing("codex", "ready", "signed in")
    monkeypatch.setattr(agentcheck, "check_all", lambda: [ready])
    code, found = doctor()
    assert code == 0
    assert "inbox" not in found and "awake" not in found
    shell("inbox", "on", str(tmp_path), typed="y\n")
    shell("awake", "on")
    code, found = doctor()
    assert code == 0
    assert found["inbox"]["ok"] is True and str(tmp_path) in found["inbox"]["detail"]
    assert found["awake"]["ok"] is True
    inbox.error = "iCloud Drive\nis away."
    code, found = doctor()
    assert code == 1
    assert found["inbox"]["ok"] is False
    assert "iCloud Drive is away." in found["inbox"]["detail"]


def test_status_shows_an_unreachable_inbox_under_problems(inbox):
    inbox.error = "iCloud Drive is away."
    output = shell("status").output
    assert "inbox: iCloud Drive is away." in output[output.index("PROBLEMS") :]


def test_eli5_off_and_on(inbox):
    on = "Results are explained simply. The technical version first: retep eli5 off\n"
    off = "Results start with the technical version. Simple first: retep eli5 on\n"
    assert shell("eli5").output == on

    result = shell("eli5", "off")

    assert (result.exit_code, result.output) == (0, off)
    assert config.load().eli5 is False
    assert inbox.config.eli5 is False  # applied to the running daemon
    assert shell("eli5").output == off
    assert json.loads(shell("eli5", "--json").output) == {"on": False}
    assert shell("eli5", "on").output == on
    assert config.load().eli5 is True and inbox.config.eli5 is True
    assert AppClient.posts == [("/eli5", {"on": False}), ("/eli5", {"on": True})]


@pytest.mark.parametrize("words", [["maybe"], ["on", "off"], ["OFF!"]])
def test_eli5_refuses_anything_else(inbox, words):
    result = shell("eli5", *words)

    assert result.exit_code == 2
    assert "eli5 [on | off]" in result.output
    assert AppClient.posts == []
