"""The only place that runs git."""

import os
import signal
import subprocess
import time
from pathlib import Path

import psutil

from retep.redact import redact

# These would make git look at a repository other than the one at the given path.
REPOSITORY_VARIABLES = ["GIT_COMMON_DIR", "GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"]
# Enough for checking out a large project.
WRITE_SECONDS = 300
# How long git may take to remove its lock files after it was told to end.
END_SECONDS = 5
# A folder with a relative link to its git data could not be moved.
FULL_PATHS = "worktree.useRelativePaths=false"
# Fills a new worktree. Unlike what "git worktree add" does, it replaces no file that is there.
CHECK_OUT = ["checkout", "--quiet", "--no-overwrite-ignore", "--no-recurse-submodules"]
# Every hook that a local command can run.
HOOK_EVENTS = [
    "applypatch-msg",
    "commit-msg",
    "post-applypatch",
    "post-checkout",
    "post-commit",
    "post-index-change",
    "post-merge",
    "post-rewrite",
    "pre-applypatch",
    "pre-auto-gc",
    "pre-commit",
    "pre-merge-commit",
    "pre-rebase",
    "prepare-commit-msg",
    "reference-transaction",
]


class GitError(Exception):
    """A git command failed or timed out. The message is one line, fit to show."""


def run_git(path: Path, args: list[str], timeout: float = 10) -> str:
    """Run a read-only git command in path and return its output unchanged."""
    deadline = time.monotonic() + timeout
    settings = {}
    if args[0] in ("status", "diff"):
        settings = _variables(_filters_off(["-C", str(path)], timeout))
    remaining = max(0.01, deadline - time.monotonic())
    result = _run(["-C", str(path)], args, remaining, settings, "replace")
    if result.returncode != 0:
        raise _failure(args[0], result)
    return result.stdout


def run_git_write(git_dir: Path, work_tree: Path, args: list[str], filters: bool = False) -> str:
    """Run a git command that writes, with this git data and folder whatever .git says.

    No hook or signing program runs, and no filter unless filters says so, to check files out.
    Undecodable bytes in the output become surrogates, so that names can be given back.
    """
    where = ["-C", str(work_tree), "--git-dir", str(git_dir), "--work-tree", str(work_tree)]
    for setting in ["core.hooksPath=/dev/null", "commit.gpgsign=false", "submodule.recurse=false", FULL_PATHS]:
        where.extend(["-c", setting])
    # core.hooksPath does not stop hooks that the configuration defines. Git 2.55 can switch
    # them off by event, also those that only a new worktree sees through a conditional
    # include. Git 2.54 can do it only by name.
    for event in HOOK_EVENTS:
        where.extend(["-c", f"hook.{event}.enabled=false"])
    pairs = []
    for name in _configured_names("hook", where, WRITE_SECONDS):
        pairs.append((f"hook.{name}.enabled", "false"))
    if not filters:
        pairs.extend(_filters_off(where, WRITE_SECONDS))
    result = _run(where, args, WRITE_SECONDS, _variables(pairs), "surrogateescape")
    if result.returncode != 0:
        raise _failure(args[0], result)
    return result.stdout


def is_running_in(git_dir: Path, work_tree: Path) -> bool:
    """Say whether any git is working on this git data or in this folder now.

    One that an earlier Retep started may still be, after that Retep was killed.
    """
    return len(_running_in(git_dir, work_tree)) > 0


def end_worktree_add(places: str) -> None:
    """End a git that an earlier Retep left making or filling a worktree, and wait until it is gone.

    places is what the paths of the job's new worktrees begin with. A large checkout can take
    minutes, for a copy that is thrown away. Any other git in there is only waited for.
    """
    began = time.monotonic()
    while True:
        running = []
        for process in psutil.process_iter():
            try:
                if process.name() != "git":
                    continue
                command = process.cmdline()
                is_ours = any(part.startswith(places) for part in command)
                if is_ours or process.cwd().startswith(places):
                    running.append((process, command, is_ours))
            except (psutil.Error, OSError):
                continue  # It ended, or belongs to another user.
        if not running:
            return
        waited = time.monotonic() - began
        if waited >= WRITE_SECONDS:
            raise GitError("another git is still working in the worktree")
        for process, command, is_ours in running:
            number = signal.SIGKILL if waited >= END_SECONDS else signal.SIGTERM
            if "worktree" in command and number == signal.SIGTERM:
                continue  # It takes a moment, and would delete its folder if it was asked to end.
            try:
                # _run made it the leader of a group, which also has the filters it started.
                is_making = "worktree" in command or CHECK_OUT[2] in command
                if is_ours and is_making and os.getpgid(process.pid) == process.pid:
                    os.killpg(process.pid, number)
            except (psutil.Error, OSError):
                pass  # It has ended.
        time.sleep(0.1)


def _running_in(git_dir: Path, work_tree: Path) -> list[psutil.Process]:
    """Return every git that names this git data in its command or works in this folder."""
    running = []
    for process in psutil.process_iter():
        try:
            if process.name() != "git":
                continue
            if str(git_dir) in process.cmdline():
                running.append(process)
            elif Path(process.cwd()).is_relative_to(work_tree):
                running.append(process)
        except (psutil.Error, OSError):
            continue  # It ended, or belongs to another user.
    return running


def ignored(path: Path, names: list[str], timeout: float = 10) -> set[str]:
    """Return which of names, relative to the checkout at path, its repository ignores."""
    lines = []
    for name in names:
        # Without "./", git would read a name that starts with ":" as a pattern.
        lines.append(f"./{name}\0")
    # A damaged repository must not make git ask the one around it.
    settings = {"GIT_CEILING_DIRECTORIES": str(path.parent)}
    args = ["check-ignore", "--stdin", "-z"]
    result = _run(["-C", str(path)], args, timeout, settings, "surrogateescape", "".join(lines))
    # Exit code 1 means that nothing is ignored.
    if result.returncode not in (0, 1):
        raise _failure("check-ignore", result)
    found = set()
    for line in result.stdout.split("\0"):
        if line:
            found.add(line.removeprefix("./"))
    return found


def _filters_off(where: list[str], timeout: float) -> list[tuple[str, str]]:
    """Return the settings that switch off every filter the repository can use.

    To compare a changed file, git status and git diff run the clean and process commands named in
    the configuration, which a repository brings with it.
    """
    pairs = []
    for name in _configured_names("filter", where, timeout):
        for key, value in [("clean", ""), ("process", ""), ("required", "false")]:
            pairs.append((f"filter.{name}.{key}", value))
    return pairs


def _configured_names(section: str, where: list[str], timeout: float) -> list[str]:
    """Return each name that the configuration has as section.<name>.<key>."""
    # surrogateescape keeps undecodable names exact, so they too are switched off.
    args = ["config", "--name-only", "-z", "--get-regexp", rf"^{section}\."]
    result = _run(where, args, timeout, {}, "surrogateescape")
    # Exit code 1 means that nothing is configured.
    if result.returncode not in (0, 1):
        raise _failure("config", result)
    names = []
    for key in result.stdout.split("\0"):
        # A key without a name, such as hook.jobs, has no second dot. A name can be empty.
        name, dot, _ = key.removeprefix(f"{section}.").rpartition(".")
        if dot and name not in names:
            names.append(name)
    return names


def _variables(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Return environment variables that give git these settings.

    Not "-c", because git splits its argument at the first "=", also inside a name.
    """
    settings = {}
    number = 0
    for key, value in pairs:
        settings[f"GIT_CONFIG_KEY_{number}"] = key
        settings[f"GIT_CONFIG_VALUE_{number}"] = value
        number += 1
    settings["GIT_CONFIG_COUNT"] = str(number)
    return settings


def _run(
    where: list[str],
    args: list[str],
    timeout: float,
    settings: dict[str, str],
    errors: str,
    given: str = "",
) -> subprocess.CompletedProcess:
    """Run git on the repository that the options in where name.

    It gets a process group of its own, so Ctrl-C in the daemon's terminal does not reach it.
    """
    # A repository's own configuration can name a program for git to run as fsmonitor.
    command = ["git", "-c", "core.fsmonitor=false"]
    command.extend(where)
    command.extend(args)
    environment = dict(os.environ)
    for name in REPOSITORY_VARIABLES:
        environment.pop(name, None)
    environment.update(settings)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    # A partial clone would otherwise fetch what it lacks, writing into the project.
    environment["GIT_NO_LAZY_FETCH"] = "1"
    environment["LC_ALL"] = "C"
    try:
        process = subprocess.Popen(
            command,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors=errors,
            process_group=0,
        )
    except OSError as error:
        raise GitError(f"git could not be started: {error}") from error
    with process:
        try:
            output, problems = process.communicate(given, timeout)
        except subprocess.TimeoutExpired as error:
            _end(process)
            raise GitError(f"git {args[0]} timed out after {timeout:.2g} s") from error
        except BaseException:
            _end(process)
            raise
    return subprocess.CompletedProcess(command, process.returncode, output, problems)


def _end(process: subprocess.Popen) -> None:
    """End git and what it started. Killed at once, it would leave its lock files behind.

    One that makes a worktree is killed at once. Asked to end, it would delete the folder.
    """
    numbers = [signal.SIGKILL] if "worktree" in process.args else [signal.SIGTERM, signal.SIGKILL]
    for number in numbers:
        try:
            os.killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            pass  # It has ended.
        try:
            process.communicate(timeout=END_SECONDS)
            return
        except subprocess.TimeoutExpired:
            continue


def _failure(name: str, result: subprocess.CompletedProcess) -> GitError:
    lines = result.stderr.strip().splitlines()
    reason = f"exit code {result.returncode}"
    if lines:
        reason = redact(lines[0])
    return GitError(f"git {name} failed: {reason}")
