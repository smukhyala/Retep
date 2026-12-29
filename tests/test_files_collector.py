import os
import time
from pathlib import Path

import pytest
from conftest import make_context, make_project, make_repo

from retep.collectors import files
from retep.collectors.files import FilesCollector
from retep.config import Config
from retep.discovery import discover
from retep.models import Checkout

NOW = time.time()
DAY = 24 * 60 * 60


def write(path: Path, age: float = 60, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (NOW - age, NOW - age))
    return path


def collect(project, others=None, config=None):
    projects = [project]
    if others is not None:
        projects.extend(others)
    return FilesCollector().collect(project, make_context(projects, now=NOW, config=config))


def of_kind(facts, kind):
    result = []
    for fact in facts:
        if fact.kind == kind:
            result.append(fact)
    return result


def paths_of(facts, kind):
    result = []
    for fact in of_kind(facts, kind):
        result.append(fact.value["path"])
    return result


def test_files_skip_secret_names_dependencies_and_nested_projects(tmp_path):
    root = tmp_path / "app"
    write(root / "src" / "main.py")
    for name in [".env", ".env.local", "server.pem", "tls.key", "id_rsa", "API_TOKEN.txt"]:
        write(root / name)
    write(root / "my-credentials" / "plain.txt")
    write(root / "secrets" / "run.log")
    write(root / "node_modules" / "pkg" / "index.js")
    write(root / ".venv" / "lib" / "thing.py")
    write(root / ".git" / "index")
    write(root / "known" / "a.py")
    write(root / "linked-tree" / "b.py")
    write(root / "vendor" / ".git" / "HEAD")
    write(root / "vendor" / "c.py")
    write(root / "private" / "d.py")

    other = make_project(root / "known", project_id="project-2", kind="folder")
    other.checkouts.append(Checkout(path=root / "linked-tree", is_main=False, last_active=NOW))
    config = Config(roots=[tmp_path], exclude=[root / "private"])

    facts = collect(make_project(root), others=[other], config=config)

    assert paths_of(facts, "files.recent") == ["src/main.py"]
    assert of_kind(facts, "files.output") == []


def test_symlinks_are_not_followed(tmp_path):
    root = tmp_path / "app"
    outside = write(tmp_path / "outside" / "far.log")
    write(root / "near.py")
    (root / "folder-link").symlink_to(outside.parent)
    (root / "file-link.log").symlink_to(outside)

    facts = collect(make_project(root))

    assert paths_of(facts, "files.recent") == ["near.py"]
    assert of_kind(facts, "files.output") == []


def test_recent_files_are_the_newest_twenty_of_the_last_week(tmp_path):
    root = tmp_path / "app"
    for number in range(25):
        write(root / f"f{number:02}.py", age=(number + 1) * 60)
    write(root / "old.py", age=8 * DAY)

    recent = of_kind(collect(make_project(root)), "files.recent")

    assert len(recent) == 20
    assert recent[0].value == {"path": "f00.py", "at": pytest.approx(NOW - 60)}
    assert recent[19].value["path"] == "f19.py"
    assert recent[0].id == "files.recent:project-1:0"
    assert recent[19].id == "files.recent:project-1:19"
    assert recent[0].project_id == "project-1"
    assert recent[0].collector == "files"
    assert recent[0].source == str(root / "f00.py")
    assert recent[0].observed_at == NOW


def test_file_older_than_a_week_is_not_recent(tmp_path):
    root = tmp_path / "app"
    write(root / "old.py", age=8 * DAY)
    write(root / "new.py", age=6 * DAY)

    assert paths_of(collect(make_project(root)), "files.recent") == ["new.py"]


def test_outputs_are_logs_csvs_and_files_in_output_folders(tmp_path):
    root = tmp_path / "runs"  # the project's own name does not make its files outputs
    write(root / "train.log", age=1, text="12345")
    write(root / "table.CSV", age=2)
    write(root / "logs" / "a.txt", age=3)
    write(root / "results" / "deep" / "b.json", age=4)
    write(root / "exp" / "outputs" / "c.bin", age=5)
    write(root / "runs" / "d", age=30 * DAY)
    write(root / "notes.txt")

    facts = collect(make_project(root))
    outputs = of_kind(facts, "files.output")

    assert paths_of(facts, "files.output") == [
        "train.log",
        "table.CSV",
        "logs/a.txt",
        "results/deep/b.json",
        "exp/outputs/c.bin",
        "runs/d",
    ]
    assert outputs[0].value == {"path": "train.log", "at": pytest.approx(NOW - 1), "size": 5}
    assert outputs[0].id == "files.output:project-1:0"


def test_only_the_newest_ten_outputs_are_kept(tmp_path):
    root = tmp_path / "app"
    for number in range(12):
        write(root / f"r{number:02}.log", age=number + 1)

    outputs = paths_of(collect(make_project(root)), "files.output")

    assert len(outputs) == 10
    assert outputs[0] == "r00.log"
    assert outputs[9] == "r09.log"


def test_scan_that_stops_early_says_so(tmp_path, monkeypatch):
    root = tmp_path / "app"
    for number in range(4):
        write(root / f"f{number}.py")
    monkeypatch.setattr(files, "MAX_ENTRIES", 3)

    facts = collect(make_project(root))
    truncated = of_kind(facts, "files.truncated")

    # Which three is up to the file system.
    assert len(of_kind(facts, "files.recent")) == 3
    assert len(truncated) == 1
    assert truncated[0].value == {"limit": 3}
    assert truncated[0].id == "files.truncated:project-1:0"


def test_scan_of_exactly_the_limit_is_not_truncated(tmp_path, monkeypatch):
    root = tmp_path / "app"
    for number in range(3):
        write(root / f"f{number}.py")
    monkeypatch.setattr(files, "MAX_ENTRIES", 3)

    assert of_kind(collect(make_project(root)), "files.truncated") == []


def test_limit_is_twenty_thousand():
    assert files.MAX_ENTRIES == 20_000


def test_secrets_in_file_names_are_redacted(tmp_path):
    root = tmp_path / "app"
    key = "ghp_" + "a" * 36
    write(root / (key + ".log"))

    facts = collect(make_project(root))

    assert len(facts) == 2
    for fact in facts:
        assert key not in fact.value["path"]
        assert key not in fact.source


def test_missing_project_folder_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        collect(make_project(tmp_path / "gone"))


def test_tool_caches_and_finder_files_are_skipped(tmp_path):
    root = tmp_path / "app"
    write(root / "main.py")
    write(root / ".DS_Store")
    for name in [".mypy_cache", ".pytest_cache", ".ruff_cache"]:
        write(root / name / "entry.json")

    assert paths_of(collect(make_project(root)), "files.recent") == ["main.py"]


def test_exclusions_cover_single_files_and_are_resolved(tmp_path):
    root = tmp_path / "app"
    write(root / "open.py")
    write(root / "closed.py")
    write(root / "closed" / "a.py")
    link = tmp_path / "link"
    link.symlink_to(root)
    config = Config(roots=[], exclude=[link / "closed.py", link / "closed"])

    facts = collect(make_project(root), config=config)

    assert paths_of(facts, "files.recent") == ["open.py"]


def test_unreadable_subfolder_does_not_hide_the_rest(tmp_path):
    root = tmp_path / "app"
    write(root / "main.py")
    locked = write(root / "locked" / "a.py").parent
    locked.chmod(0)
    try:
        facts = collect(make_project(root))
    finally:
        locked.chmod(0o700)
    assert paths_of(facts, "files.recent") == ["main.py"]


def test_shallow_files_come_first_when_the_scan_stops(tmp_path, monkeypatch):
    root = tmp_path / "app"
    write(root / "a" / "deep1.py")
    write(root / "a" / "deep2.py")
    write(root / "z.py")
    monkeypatch.setattr(files, "MAX_ENTRIES", 2)

    facts = collect(make_project(root))

    assert paths_of(facts, "files.recent") == ["z.py"]
    assert len(of_kind(facts, "files.truncated")) == 1


def test_files_dated_in_the_future_are_ignored(tmp_path):
    write(tmp_path / "future.log", age=-400 * 86400)
    write(tmp_path / "real.log", age=60)
    facts = collect(make_project(tmp_path))
    assert paths_of(facts, "files.recent") == ["real.log"]
    assert paths_of(facts, "files.output") == ["real.log"]


def test_ignored_nested_repository_is_skipped(tmp_path):
    root = tmp_path.resolve()
    outer = make_repo(root / "outer")
    # NOW is from when the tests were loaded, which can be long before this one runs.
    os.utime(outer / "README.md", (NOW - 60, NOW - 60))
    write(outer / ".gitignore", text="vendor/\n")
    write(make_repo(outer / "vendor" / "lib") / "a.log")
    config = Config(roots=[root], exclude=[])
    found = discover(config, [])
    assert len(found) == 1

    facts = collect(make_project(found[0].path), config=config)

    assert sorted(paths_of(facts, "files.recent")) == [".gitignore", "README.md"]
    assert of_kind(facts, "files.output") == []


def test_exclusion_typed_in_another_letter_case_is_respected(tmp_path):
    root = tmp_path.resolve() / "app"
    write(root / "open.py")
    write(root / "Closed" / "a.py")
    if not (root / "closed").exists():
        pytest.skip("this disk tells letter case apart")
    config = Config(roots=[], exclude=[root / "closed"])

    assert paths_of(collect(make_project(root), config=config), "files.recent") == ["open.py"]


def test_the_newest_change_is_known_at_any_age(tmp_path):
    root = tmp_path / "app"
    write(root / "chapters" / "one.tex", age=40 * DAY)
    write(root / "chapters" / "two.tex", age=30 * DAY)

    recent = of_kind(collect(make_project(root)), "files.recent")

    assert len(recent) == 1
    assert recent[0].value == {"path": "chapters/two.tex", "at": pytest.approx(NOW - 30 * DAY)}
