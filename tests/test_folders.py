"""Choosing folders, through the daemon's routes and with the real discovery."""

from pathlib import Path

import pytest
from conftest import make_repo
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from retep import cli, client, daemon, paths
from retep import config as settings
from retep.config import Config


@pytest.fixture
def places(tmp_path):
    base = paths.true_path(tmp_path)
    make_repo(base / "work" / "app")
    make_repo(base / "school" / "essay")
    make_repo(base / "school" / "old" / "notes")
    return base


@pytest.fixture
def config(retep_home, places):
    made = Config(roots=[places / "work"], exclude=[])
    settings.save(made)
    return made


@pytest.fixture
def server(store, config):
    return TestClient(daemon.create_app(store, config))


def change(server, action, path):
    return server.post("/folders", json={"action": action, "path": str(path)})


def names(server):
    found = []
    for project in server.get("/projects").json()["projects"]:
        found.append(project["name"])
    return sorted(found)


def test_folders_are_added_skipped_and_removed(server, config, places):
    school = places / "school"
    answer = change(server, "add", school).json()
    assert answer["roots"][1] == {"path": str(school), "projects": 2, "problem": None}
    assert names(server) == ["app", "essay", "notes"]

    answer = change(server, "skip", school / "old").json()
    assert answer["exclude"] == [str(school / "old")]
    assert names(server) == ["app", "essay"]
    assert settings.load() == config

    assert change(server, "remove", school / "old").json()["exclude"] == []
    assert names(server) == ["app", "essay", "notes"]

    change(server, "remove", school)
    assert names(server) == ["app"]
    assert settings.load().roots == [places / "work"]
    assert (school / "essay" / "README.md").is_file()
    assert server.get("/folders").json() == {
        "roots": [{"path": str(places / "work"), "projects": 1, "problem": None}],
        "exclude": [],
        "extra": [],
    }


@pytest.mark.parametrize(
    "action, path, reason",
    [
        ("add", "work", "already looks there"),
        ("add", "work/app", "already looks there"),
        ("add", "nowhere", "is not a folder"),
        ("add", "school/essay/README.md", "is not a folder"),
        ("skip", "work", "retep folders remove"),
        ("skip", ".", "retep folders remove"),
        ("skip", "school", "does not look in"),
        ("remove", "school", "none of the lists"),
        ("remove", "work/app", "none of the lists"),
        ("burn", "work", "no action"),
    ],
)
def test_what_makes_no_sense_is_refused(server, places, action, path, reason):
    before = settings.file().read_text()
    answer = change(server, action, places / path)
    assert answer.status_code == 400 and reason in answer.json()["detail"]
    assert settings.file().read_text() == before


@pytest.mark.parametrize("path", ["/folders", "/projects"])
def test_what_cannot_be_looked_at_is_refused(server, places, path):
    (places / "locked" / "inside").mkdir(parents=True)
    (places / "locked").chmod(0)
    try:
        for folder in (places / "locked" / "inside", places / ("x" * 300)):
            answer = server.post(path, json={"action": "add", "path": str(folder)})
            assert answer.status_code == 400 and "cannot be read" in answer.json()["detail"]
    finally:
        (places / "locked").chmod(0o700)


def test_the_whole_device_is_never_added(server):
    user = Path.home()
    (user / "Library" / "Mail").mkdir(parents=True)
    (user / "notes").mkdir()
    (user / "link").symlink_to(user)
    for folder in (user, user.parent, "/", "~", user / "link", user / "Library" / "Mail", paths.home()):
        answer = change(server, "add", folder)
        assert answer.status_code == 400, folder
    assert change(server, "add", "relative").status_code == 400
    assert change(server, "add", "~/notes").status_code == 200


def test_a_skipped_folder_is_not_added_without_a_word(server, places):
    change(server, "skip", places / "work" / "app")
    answer = change(server, "add", places / "work" / "app")
    assert "is skipped" in answer.json()["detail"]


def test_a_folder_that_is_gone_is_said_so_and_can_be_removed(server, config, places):
    config.roots = [places / "gone"]
    settings.save(config)
    assert server.get("/folders").json()["roots"][0]["problem"] == "it is not there"
    assert change(server, "remove", places / "GONE").json()["roots"] == []


def test_the_command_shows_and_sends(monkeypatch, server, places):
    class Direct:
        def get(self, path):
            return server.get(path).json()

        def post(self, path, body=None, timeout=0):
            return server.post(path, json=body).json()

    monkeypatch.setattr(client, "Client", Direct)
    monkeypatch.chdir(places)
    result = CliRunner().invoke(cli.app, ["folders", "add", "school"])
    assert result.exit_code == 0
    assert f"{places / 'school'}  (2 projects)" in result.output
    assert f"{places / 'work'}  (1 project)" in result.output
    for words in (["add"], ["nope", "x"], ["add", " "]):
        assert CliRunner().invoke(cli.app, ["folders", *words]).exit_code == 2


def test_a_project_added_by_itself_is_shown_and_can_be_taken_off(server, config, places):
    essay = places / "school" / "essay"
    server.post("/projects", json={"path": str(essay)})
    assert names(server) == ["app", "essay"]
    assert server.get("/folders").json()["extra"] == [str(essay)]

    assert change(server, "remove", essay).json()["extra"] == []
    assert names(server) == ["app"] and settings.load().extra == []
    assert (essay / "README.md").is_file()


def test_adding_a_project_as_a_folder_to_look_in_says_what_to_do(server, places):
    essay = places / "school" / "essay"
    root = change(server, "add", essay).json()["roots"][1]
    assert root["projects"] == 0 and "retep projects add" in root["problem"]
    server.post("/projects", json={"path": str(essay)})
    assert server.get("/folders").json()["roots"][1]["problem"] is None
