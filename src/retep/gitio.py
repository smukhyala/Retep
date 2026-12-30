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
AS_STORED = "GIT_NO_REPLACE_OBJECTS"
# Enough for checking out a large project.
WRITE_SECONDS = 300
# How long git may take to remove its lock files after it was told to end.
END_SECONDS = 5
# A folder with a relative link to its git data could not be moved.
FULL_PATHS = "worktree.useRelativePaths=false"
# Fills a new worktree. Unlike what "git worktree add" does, it replaces no file that is there.
CHECK_OUT = ["checkout", "--quiet", "--no-overwrite-ignore", "--no-recurse-submodules"]
# Commands that never lock an index or HEAD, and that a person may leave open in a pager. Not
# "diff" and "status", which can write what they learned of the files into the index.
READERS = ["blame", "cat-file", "log", "show"]
# Both are needed for a commit. Without them git refuses, or makes up an address.
PERSON = ["user.name", "user.email"]
UNKNOWN_PERSON = (
    "Git does not know your name and email, so an agent's work cannot be committed, or gets a made-up address."
    ' Run: git config --global user.name "Your Name" && git config --global user.email "Your Email"'
)
# Options of git itself, before the command.
OPTIONS_WITH_VALUE = ["-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"]
PLAIN_OPTIONS = ["-p", "--paginate", "-P", "--no-pager", "--no-optional-locks", "--no-replace-objects"]
# The exit code of git for options that it does not know.
UNKNOWN_OPTION = 129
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


def run_git(path: Path, args: list[str], timeout: float = 10, as_stored: bool = False) -> str:
    """Run a read-only git command in path and return its output unchanged.

    as_stored is for what must not be fooled: git then takes every commit as it is, also one that
    refs/replace has another stand for.
    """
    deadline = time.monotonic() + timeout
    settings = {}
    if args[0] in ("status", "diff"):
        settings = _variables(_filters_off(_configured_names(["filter"], ["-C", str(path)], timeout)["filter"]))
    if as_stored:
        settings[AS_STORED] = "1"
    remaining = max(0.01, deadline - time.monotonic())
    result = _run(["-C", str(path)], args, remaining, settings, "replace")
    if result.returncode != 0:
        raise _failure(args[0], result)
    return result.stdout


def run_git_write(
    git_dir: Path,
    work_tree: Path,
    args: list[str],
    filters: bool = False,
    as_stored: bool = False,
    given: str = "",
    index: Path | None = None,
) -> str:
    """Run a git command that writes, with this git data and folder whatever .git says.

    No hook, signing or merge program runs, and no filter unless filters says so, to check
    files out. Undecodable bytes in the output become surrogates, so that names can be given back.
    as_stored is as for run_git. given is the command's input. index is used in place of the
    folder's own index.
    """
    result = _run_write(git_dir, work_tree, args, filters, as_stored, given, index)
    if result.returncode != 0:
        raise _failure(args[0], result)
    return result.stdout


def merge_trees(git_dir: Path, work_tree: Path, one: str, other: str) -> tuple[str, list[str]]:
    """Merge two commits without touching a branch, an index or a file.

    Returns the tree and the names of the files that clash. Without any, the tree is the result.
    No program runs, as for run_git_write, and commits are taken as they are stored.
    """
    # Without the messages, whose text could be taken for a name.
    args = ["merge-tree", "--write-tree", "-z", "--name-only", "--no-messages", one, other]
    result = _run_write(git_dir, work_tree, args, False, True, "", None)
    if result.returncode == UNKNOWN_OPTION:
        raise GitError("this needs git 2.38 or newer")
    tree, *names = result.stdout.split("\0")
    clashing = []
    for name in names:
        if name:
            clashing.append(name)
    # Exit code 1 means that there is a clash, but git also ends so when a commit is missing.
    if result.returncode != (1 if clashing else 0):
        raise _failure("merge-tree", result)
    return tree, clashing


def _run_write(
    git_dir: Path,
    work_tree: Path,
    args: list[str],
    filters: bool,
    as_stored: bool,
    given: str,
    index: Path | None,
) -> subprocess.CompletedProcess:
    """Run git for run_git_write, and return the result whatever its exit code is."""
    where = ["-C", str(work_tree), "--git-dir", str(git_dir), "--work-tree", str(work_tree)]
    for setting in ["core.hooksPath=/dev/null", "commit.gpgsign=false", "submodule.recurse=false", FULL_PATHS]:
        where.extend(["-c", setting])
    # core.hooksPath does not stop hooks that the configuration defines. Git 2.55 can switch
    # them off by event, also those that only a new worktree sees through a conditional
    # include. Git 2.54 can do it only by name.
    for event in HOOK_EVENTS:
        where.extend(["-c", f"hook.{event}.enabled=false"])
    names = _configured_names(["hook", "merge", "filter"], where, WRITE_SECONDS)
    pairs = []
    for name in names["hook"]:
        pairs.append((f"hook.{name}.enabled", "false"))
    # The program "false" fails, which git takes for a clash. An empty one would drop a side.
    for name in names["merge"]:
        pairs.append((f"merge.{name}.driver", "false"))
    if not filters:
        pairs.extend(_filters_off(names["filter"]))
    settings = _variables(pairs)
    if as_stored:
        settings[AS_STORED] = "1"
    if index is not None:
        settings["GIT_INDEX_FILE"] = str(index)
    return _run(where, args, WRITE_SECONDS, settings, "surrogateescape", given)


def running_git(git_dir: Path, work_tree: Path | None = None) -> str | None:
    """Return the name and process number of a git that may be writing here, or None.

    Every git that Retep starts to write has the copy's git data in its command, and one may
    outlive the Retep that started it. With work_tree, any git in that folder counts as well,
    such as the person's. One that surely only reads does not count. One that cannot be looked at,
    such as that of another user, does, wherever it works.
    """
    for process in psutil.process_iter():
        try:
            if process.name() != "git":
                continue
        except (psutil.Error, OSError, SystemError):
            continue
        name = None
        try:
            command = process.cmdline()
            name = _git_command(command)
            is_here = str(git_dir) in command
            if not is_here and work_tree is not None:
                is_here = Path(process.cwd()).is_relative_to(work_tree)
        except (psutil.NoSuchProcess, ProcessLookupError):
            continue  # It ended.
        except (psutil.Error, OSError, SystemError):
            is_here = True
        if is_here and name not in READERS:
            return f"git {name or ''}".strip() + f" (process {process.pid})"
    return None


def _git_command(words: list[str]) -> str | None:
    """Return what a git is to do, such as "log", or None if its options leave that unsure."""
    position = 1
    while position < len(words):
        word = words[position]
        if not word.startswith("-"):
            return word
        if word in OPTIONS_WITH_VALUE:
            position += 2
        elif word in PLAIN_OPTIONS or (word.startswith("--") and "=" in word):
            position += 1
        else:
            return None
    return None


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
            except (psutil.Error, OSError, SystemError):
                # It ended, or belongs to another user. psutil raises SystemError for some that
                # end during the call.
                continue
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


def knows_person(path: Path = Path("/"), timeout: float = 10) -> bool:
    """Say whether git has a name and an email for commits in a repository, or else in any.

    What they are is not told to anybody. If git cannot say, that is no reason to warn.
    """
    args = ["config", "-z", "--get-regexp", rf"^({'|'.join(PERSON)})$"]
    try:
        result = _run(["-C", str(path)], args, timeout, {}, "replace")
    except GitError:
        return True
    # Exit code 1 means that neither is configured.
    if result.returncode not in (0, 1):
        return True
    values = {}
    for entry in result.stdout.split("\0"):
        # The last one counts, and git takes an empty one for none.
        key, _, value = entry.partition("\n")
        values[key] = value.strip()
    for key in PERSON:
        if not values.get(key):
            return False
    return True


def _filters_off(names: list[str]) -> list[tuple[str, str]]:
    """Return the settings that switch off the filters with these names.

    To compare a changed file, git status and git diff run the clean and process commands named in
    the configuration, which a repository brings with it. To write one, git runs smudge.
    """
    pairs = []
    for name in names:
        for key, value in [("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")]:
            pairs.append((f"filter.{name}.{key}", value))
    return pairs


def _configured_names(sections: list[str], where: list[str], timeout: float) -> dict[str, list[str]]:
    """Return, for each section, every name that the configuration has as <section>.<name>.<key>."""
    # surrogateescape keeps undecodable names exact, so they too are switched off.
    args = ["config", "--name-only", "-z", "--get-regexp", rf"^({'|'.join(sections)})\."]
    result = _run(where, args, timeout, {}, "surrogateescape")
    # Exit code 1 means that nothing is configured.
    if result.returncode not in (0, 1):
        raise _failure("config", result)
    names = {}
    for section in sections:
        names[section] = []
    for entry in result.stdout.split("\0"):
        section, _, key = entry.partition(".")
        # A key without a name, such as hook.jobs, has no second dot. A name can be empty.
        name, dot, _ = key.rpartition(".")
        if dot and name not in names[section]:
            names[section].append(name)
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
            process_group=0,
        )
    except OSError as error:
        raise GitError(f"git could not be started: {error}") from error
    with process:
        try:
            # As bytes: Python's own text mode would turn a carriage return in a name into a line end.
            sent = given.encode("utf-8", "surrogateescape")
            output, problems = process.communicate(sent, timeout)
        except subprocess.TimeoutExpired as error:
            _end(process)
            raise GitError(f"git {args[0]} timed out after {timeout:.2g} s") from error
        except BaseException:
            _end(process)
            raise
    return subprocess.CompletedProcess(
        command, process.returncode, output.decode("utf-8", errors), problems.decode("utf-8", errors)
    )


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
    # A warning that comes first is not why it failed.
    lines.sort(key=lambda line: line.startswith("warning:"))
    if lines:
        reason = redact(lines[0])
    return GitError(f"git {name} failed: {reason}")
