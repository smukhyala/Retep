"""Tests for the docs collector."""

import os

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


def collect(project, others=()):
    projects = [project]
    projects.extend(others)
    context = Context(config=Config(roots=[], exclude=[]), projects=projects, now=NOW)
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


def test_docs_returns_only_unchecked_items_with_line_numbers(tmp_path):
    project = make_project(tmp_path / "app")
    (project.path / "TASKS.md").write_text(
        "# Tasks\n\n- [x] done\n- [ ] write docs\n  - [ ] nested item\r\n- [X] also done\n- plain\n"
    )
    tasks = of_kind(collect(project), "docs.task")
    assert [fact.value for fact in tasks] == [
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
    assert [fact.value for fact in headings] == [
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
    assert len(of_kind(facts, "docs.task")) == 10
    assert len(of_kind(facts, "docs.heading")) == 20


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
