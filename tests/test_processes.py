import json
import os
import subprocess
import sys

import psutil
from conftest import make_context, make_project

from retep import paths
from retep.collectors import processes
from retep.config import Config
from retep.models import Checkout


class FakeProcess:
    """A process that offers only what the collector may read."""

    def __init__(self, pid, name, created, folder, error=None, command=(), children=()):
        self.pid = pid
        self._name = name
        self._created = created
        self._folder = folder
        self._error = error
        self._command = list(command)
        self._children = list(children)

    def name(self):
        return self._name

    def create_time(self):
        return self._created

    def cwd(self):
        if self._error is not None:
            raise self._error
        return str(self._folder)

    def cmdline(self):
        return self._command

    def children(self, recursive=False):
        found = []
        for child in self._children:
            found.append(child)
            if recursive:
                found.extend(child.children(recursive=True))
        return found


def collect_from(monkeypatch, fakes, projects, now):
    monkeypatch.setattr(psutil, "process_iter", lambda: iter(fakes))
    return processes.ProcessesCollector().collect(make_context(projects, now=now))


def names_of(facts):
    result = []
    for fact in facts:
        result.append(fact.value["name"])
    return result


def pids_of(facts):
    result = []
    for fact in facts:
        result.append(fact.value["pid"])
    return result


def start_sleeper(folder):
    command = [sys.executable, "-c", "import time; time.sleep(30)", "--password", "hunter2"]
    return subprocess.Popen(command, cwd=folder)


def test_process_arguments_are_never_stored(tmp_path, monkeypatch):
    project = make_project(tmp_path.resolve())
    child = start_sleeper(project.path)
    try:
        monkeypatch.setattr(processes, "_own_pids", lambda: set())
        monkeypatch.setattr(psutil, "process_iter", lambda: iter([psutil.Process(child.pid)]))
        context = make_context([project], now=psutil.Process(child.pid).create_time() + 120)
        facts = processes.ProcessesCollector().collect(context)
    finally:
        child.kill()
        child.wait()
    assert len(facts) == 1
    assert facts[0].value["pid"] == child.pid
    assert facts[0].value["folder"] == str(project.path)
    assert "hunter2" not in json.dumps([facts[0].value, facts[0].source, facts[0].id])


def test_arguments_appended_to_a_long_name_are_not_stored(tmp_path, monkeypatch):
    # psutil's name() returns basename(argv[0]) when the kernel name is 15 characters or longer.
    fakes = [FakeProcess(11, "long-server-program --password hunter2", 0.0, tmp_path)]
    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)
    assert facts[0].value["name"] == "long-server-pro"
    assert "hunter2" not in json.dumps([facts[0].value, facts[0].source, facts[0].id])


def test_short_processes_are_ignored_but_agents_are_not(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    fakes = [
        FakeProcess(11, "python3.13", 990.0, tmp_path),
        FakeProcess(12, "node", 940.0, tmp_path),
        FakeProcess(13, "codex", 999.0, tmp_path),
        FakeProcess(14, "claude", 999.0, tmp_path),
    ]
    facts = collect_from(monkeypatch, fakes, [project], 1000.0)
    assert names_of(facts) == ["node", "codex", "claude"]
    assert facts[0].value["agent"] is None
    assert facts[1].value["agent"] == "codex"
    assert facts[2].value["agent"] == "claude"


def test_claude_named_after_its_version_is_an_agent(tmp_path, monkeypatch):
    fakes = [FakeProcess(11, "2.1.354", 999.0, tmp_path)]
    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)
    assert facts[0].value["agent"] == "claude"


def test_shells_helpers_and_retep_are_excluded(tmp_path, monkeypatch):
    fakes = []
    excluded = ["zsh", "-bash", "fish", "login", "Code Helper (Plugin)", "Cursor Helper", "retep"]
    excluded.extend(["caffeinate", "sleep"])
    for number, name in enumerate(excluded):
        fakes.append(FakeProcess(100 + number, name, 0.0, tmp_path))
    fakes.append(FakeProcess(os.getpid(), "python3.13", 0.0, tmp_path))
    assert collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0) == []


def test_descendants_of_retep_are_skipped(tmp_path, monkeypatch):
    project = make_project(tmp_path.resolve())
    child = start_sleeper(project.path)
    try:
        monkeypatch.setattr(psutil, "process_iter", lambda: iter([psutil.Process(child.pid)]))
        context = make_context([project], now=psutil.Process(child.pid).create_time() + 120)
        facts = processes.ProcessesCollector().collect(context)
    finally:
        child.kill()
        child.wait()
    assert facts == []


def test_denied_vanished_and_outside_processes_are_skipped(tmp_path, monkeypatch):
    inside = tmp_path / "project"
    fakes = [
        FakeProcess(11, "codex", 0.0, inside, psutil.AccessDenied(11)),
        FakeProcess(12, "codex", 0.0, inside, psutil.NoSuchProcess(12)),
        FakeProcess(13, "codex", 0.0, inside, PermissionError()),
        FakeProcess(14, "codex", 0.0, tmp_path / "elsewhere"),
        FakeProcess(15, "codex", 0.0, ""),
        FakeProcess(16, "codex", 0.0, inside / "src"),
    ]
    facts = collect_from(monkeypatch, fakes, [make_project(inside)], 1000.0)
    assert len(facts) == 1
    assert facts[0].value["pid"] == 16


def test_facts_have_the_agreed_shape(tmp_path, monkeypatch):
    fakes = [FakeProcess(11, "codex", 500.0, tmp_path), FakeProcess(12, "node", 500.0, tmp_path)]
    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)
    assert facts[0].id == "process.running:project-1:1"
    assert facts[1].id == "process.running:project-1:2"
    assert facts[0].kind == "process.running"
    assert facts[0].collector == "processes"
    assert facts[0].project_id == "project-1"
    assert facts[0].observed_at == 1000.0
    assert facts[0].value == {
        "name": "codex",
        "pid": 11,
        "started_at": 500.0,
        "folder": str(tmp_path),
        "agent": "codex",
    }


def test_process_in_an_excluded_folder_is_ignored(tmp_path, monkeypatch):
    fakes = [FakeProcess(11, "codex", 0.0, tmp_path / "old" / "deep")]
    monkeypatch.setattr(psutil, "process_iter", lambda: iter(fakes))
    config = Config(roots=[], exclude=[tmp_path / "old"])
    context = make_context([make_project(tmp_path)], now=1000.0, config=config)
    assert processes.ProcessesCollector().collect(context) == []


def test_other_retep_processes_and_their_launcher_are_skipped(tmp_path, monkeypatch):
    prompt = ["/x/.venv/bin/python3", "/x/.venv/bin/retep"]
    other = ["/x/.venv/bin/python3", "train.py", "retep"]
    retep = FakeProcess(11, "python3.13", 0.0, tmp_path, command=prompt)
    training = FakeProcess(12, "python3.13", 0.0, tmp_path, command=other)
    fakes = [
        retep,
        training,
        FakeProcess(13, "uv", 0.0, tmp_path, children=[retep]),
        FakeProcess(14, "uv", 0.0, tmp_path, children=[training]),
    ]
    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)
    pids = []
    for fact in facts:
        pids.append(fact.value["pid"])
    assert pids == [12, 14]


def test_a_real_retep_script_is_recognised(tmp_path, monkeypatch):
    project = make_project(tmp_path.resolve())
    script = tmp_path / "retep"
    script.write_text("import time\nprint('ready', flush=True)\ntime.sleep(30)\n")
    child = subprocess.Popen(
        [sys.executable, str(script)], cwd=project.path, stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout.readline() == "ready\n"
        monkeypatch.setattr(processes, "_own_pids", lambda: set())
        monkeypatch.setattr(psutil, "process_iter", lambda: iter([psutil.Process(child.pid)]))
        context = make_context([project], now=psutil.Process(child.pid).create_time() + 120)
        facts = processes.ProcessesCollector().collect(context)
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
    assert facts == []


def test_job_processes_are_not_listed_twice(tmp_path, monkeypatch):
    # A folder project's job runs in the project itself, under a supervisor that
    # is no longer a child of the daemon once the daemon has restarted.
    # The command is the one start_supervisor in retep.processes runs.
    command = ["/x/python3", "-P", "-m", "retep.supervisor", "/r/jobs/7f3a01/attempts/1"]
    build = FakeProcess(23, "node", 0.0, tmp_path)
    agent = FakeProcess(22, "codex", 0.0, tmp_path, children=[build])
    supervisor = FakeProcess(21, "Python", 0.0, tmp_path, command=command, children=[agent])
    own = FakeProcess(24, "codex", 0.0, tmp_path)
    fakes = [build, agent, supervisor, own]

    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)

    assert pids_of(facts) == [24]


def test_processes_in_a_job_worktree_are_not_listed(tmp_path, monkeypatch):
    # RETEP_HOME may be reached through a link; the system names the real folder.
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("RETEP_HOME", str(link))
    worktree = paths.true_path(real) / "worktrees" / "7f3a01"
    project_folder = tmp_path / "app"
    checkouts = [
        Checkout(path=project_folder, is_main=True, last_active=0.0),
        Checkout(path=worktree, is_main=False, last_active=0.0),
    ]
    project = make_project(project_folder, checkouts=checkouts)
    fakes = [
        FakeProcess(11, "node", 0.0, worktree / "web"),
        FakeProcess(12, "node", 0.0, project_folder),
    ]

    facts = collect_from(monkeypatch, fakes, [project], 1000.0)

    assert pids_of(facts) == [12]


def test_only_the_interpreter_running_the_supervisor_marks_a_job(tmp_path, monkeypatch):
    plain = ["/x/python3", "-m", "retep.supervisor", "/r/attempts/1"]
    script = ["/x/python3", "train.py", "-m", "retep.supervisor"]
    other = ["/x/python3", "-P", "-m", "http.server"]
    fakes = [
        FakeProcess(31, "python3.13", 0.0, tmp_path, command=plain),
        FakeProcess(32, "python3.13", 0.0, tmp_path, command=script),
        FakeProcess(33, "python3.13", 0.0, tmp_path, command=other),
    ]

    facts = collect_from(monkeypatch, fakes, [make_project(tmp_path)], 1000.0)

    assert pids_of(facts) == [32, 33]
