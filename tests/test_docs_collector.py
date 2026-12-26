"""Tests for the docs collector."""

import os
import time

import pytest

from retep.collectors.base import Context
from retep.collectors.docs import DocsCollector
from retep.config import Config
from retep.models import Project

NOW = 1_800_000_000.0


def make_project(path, project_id="p1"):
    path.mkdir(parents=True, exist_ok=True)
    return Project(
        id=project_id,
        name=path.name,
        kind="folder",
        path=path,
        remote_hint=None,
        checkouts=[],
        missing=False,
    )


def collect(project, others=(), exclude=()):
    projects = [project]
    projects.extend(others)
    context = Context(config=Config(roots=[], exclude=list(exclude)), projects=projects, now=NOW)
    return DocsCollector().collect(project, context)


def of_kind(facts, kind):
    found = []
    for fact in facts:
        if fact.kind == kind:
            found.append(fact)
    return found


def texts(facts, kind):
    found = []
    for fact in of_kind(facts, kind):
        found.append(fact.value["text"])
    return found


def values(facts):
    found = []
    for fact in facts:
        found.append(fact.value)
    return found


def test_docs_returns_only_unchecked_items_with_line_numbers(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "TASKS.md").write_text(
        "# Tasks\n\n- [x] done\n- [ ] write docs\n  - [ ] nested item\r\n- [X] also done\n- plain\n"
    )
    tasks = of_kind(collect(project), "docs.task")
    assert values(tasks) == [
        {"text": "write docs", "file": "TASKS.md", "line": 4},
        {"text": "nested item", "file": "TASKS.md", "line": 5},
    ]
    first = tasks[0]
    assert first.id == "docs.task:p1:1"
    assert first.project_id == "p1"
    assert first.collector == "docs"
    assert first.source == str(project.path / "TASKS.md")
    assert first.observed_at == NOW


def test_docs_reads_only_known_files_in_project_and_docs_folder(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "docs").mkdir()
    (project.path / "src").mkdir()
    for name in ["AGENTS.md", "README.md", "STATUS.md", "docs/DECISIONS.md"]:
        (project.path / name).write_text(f"# In {name}\n")
    (project.path / "NOTES.md").write_text("# no\n- [ ] no\n")
    (project.path / "src" / "README.md").write_text("# no\n")
    headings = of_kind(collect(project), "docs.heading")
    assert values(headings) == [
        {"text": "In AGENTS.md", "file": "AGENTS.md"},
        {"text": "In README.md", "file": "README.md"},
        {"text": "In STATUS.md", "file": "STATUS.md"},
        {"text": "In docs/DECISIONS.md", "file": "docs/DECISIONS.md"},
    ]
    assert headings[3].id == "docs.heading:p1:4"


def test_docs_limits_tasks_in_total_and_headings_per_file(tmp_path):
    project = make_project(tmp_path / "app")
    for name in ["README.md", "TASKS.md"]:
        lines = []
        for number in range(12):
            lines.append(f"## {name} {number}")
            lines.append(f"- [ ] {name} task {number}")
        (project.path / name).write_text("\n".join(lines))
    facts = collect(project)
    tasks = texts(facts, "docs.task")
    assert len(tasks) == 10
    assert tasks[0] == "README.md task 0"
    assert tasks[9] == "README.md task 9"
    headings = texts(facts, "docs.heading")
    assert len(headings) == 20
    assert headings[0] == "README.md 0"
    assert headings[9] == "README.md 9"
    assert headings[10] == "TASKS.md 0"
    assert headings[19] == "TASKS.md 9"


def test_docs_skips_fenced_code_blocks(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "README.md").write_text(
        "# Real\n```sh\n# comment\n- [ ] example\n```\n~~~~\n```\n# inner\n~~~~\n## After ##\n#hashtag\n"
    )
    facts = collect(project)
    assert texts(facts, "docs.heading") == ["Real", "After"]
    assert texts(facts, "docs.task") == []


def test_docs_redacts_text(tmp_path):
    project = make_project(tmp_path / "app")
    secret = "sk-" + "a" * 40
    (project.path / "README.md").write_text(f"# Key {secret}\n- [ ] rotate {secret}\n")
    facts = collect(project)
    assert len(facts) == 2
    for fact in facts:
        assert secret not in fact.value["text"]
        assert "[redacted]" in fact.value["text"]


def test_docs_reads_at_most_200_kilobytes(tmp_path):
    project = make_project(tmp_path / "app")
    filler = "x" * 199_980 + "\n"
    (project.path / "README.md").write_text(filler + "- [ ] cut off in the middle\n# beyond\n")
    assert collect(project) == []


def test_docs_ignores_symlink_leading_outside_project(tmp_path):
    project = make_project(tmp_path / "app")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "README.md").write_text("# outside\n- [ ] outside\n")
    (project.path / "README.md").symlink_to(outside / "README.md")
    (project.path / "docs").symlink_to(outside)
    assert collect(project) == []


def test_docs_ignores_symlink_to_another_file_in_the_project(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / ".env").write_text("# PASSWORD\n")
    (project.path / "README.md").symlink_to(project.path / ".env")
    assert collect(project) == []


def test_docs_skips_a_pipe_named_like_a_document(tmp_path):
    project = make_project(tmp_path / "app")
    os.mkfifo(project.path / "README.md")
    assert collect(project) == []


def test_docs_leaves_a_nested_project_to_itself(tmp_path):
    project = make_project(tmp_path / "app")
    nested = make_project(project.path / "docs", "p2")
    (nested.path / "README.md").write_text("# nested\n")
    assert collect(project, [nested]) == []


def test_docs_inline_backticks_do_not_open_a_block(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "README.md").write_text("```make test``` runs it\n# Next\n- [ ] ship\n")
    facts = collect(project)
    assert texts(facts, "docs.heading") == ["Next"]
    assert texts(facts, "docs.task") == ["ship"]


def test_docs_skips_blocks_inside_list_items(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "README.md").write_text(
        "10. Example:\n\n     ```md\n     - [ ] example\n     ```\n- [ ] real\n"
    )
    assert texts(collect(project), "docs.task") == ["real"]


def test_docs_heading_keeps_hashes_that_belong_to_it(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "README.md").write_text("# C#\n# F# notes #\n# ##\n")
    assert texts(collect(project), "docs.heading") == ["C#", "F# notes"]


def test_docs_is_fast_on_long_runs_of_spaces(tmp_path):
    project = make_project(tmp_path / "app")
    gap = " " * 90_000
    (project.path / "README.md").write_text(f"# a{gap}b\n- [ ]{gap}\n")
    started = time.monotonic()
    assert len(collect(project)) == 1
    assert time.monotonic() - started < 2


def test_docs_reads_a_linked_document_once(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "docs").mkdir()
    (project.path / "docs" / "README.md").write_text("- [ ] once\n")
    (project.path / "README.md").symlink_to(project.path / "docs" / "README.md")
    assert texts(collect(project), "docs.task") == ["once"]


def test_docs_unreadable_document_does_not_hide_the_others(tmp_path):
    project = make_project(tmp_path / "app")
    locked = project.path / "AGENTS.md"
    locked.write_text("# locked\n")
    locked.chmod(0)
    with pytest.raises(PermissionError):
        collect(project)
    (project.path / "TASKS.md").write_text("- [ ] open\n")
    assert texts(collect(project), "docs.task") == ["open"]


def test_docs_leaves_excluded_paths_alone(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "docs").mkdir()
    (project.path / "docs" / "README.md").write_text("# private\n")
    (project.path / "STATUS.md").symlink_to(project.path / "docs" / "README.md")
    (project.path / "README.md").write_text("# public\n")
    facts = collect(project, exclude=[project.path / "docs"])
    assert texts(facts, "docs.heading") == ["public"]


@pytest.mark.parametrize("typed", ["Docs", "docs", "DOCS"])
def test_docs_exclusion_typed_in_another_letter_case_is_respected(tmp_path, typed):
    project = make_project(tmp_path.resolve() / "app")
    (project.path / "Docs").mkdir()
    if not (project.path / "docs").exists():
        pytest.skip("this disk tells letter case apart")
    (project.path / "Docs" / "TASKS.md").write_text("- [ ] private\n")
    assert texts(collect(project), "docs.task") == ["private"]

    assert collect(project, exclude=[project.path / typed]) == []


def test_every_bullet_that_markdown_has_makes_a_task(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "TASKS.md").write_text("* [ ] star\n+ [ ] plus\n- [ ] dash\n* [x] done\n")
    assert texts(collect(project), "docs.task") == ["star", "plus", "dash"]
