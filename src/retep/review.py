"""review: look at what a job did, test it, and then make a pull request, ask for more or drop it.

Tests run code that an agent wrote, outside its sandbox, so they run only after the person says
so. The same goes for sending the branch to GitHub and for removing the work.
"""

import subprocess
import sys
import time
from pathlib import Path

from rich.console import Console, Group
from rich.text import Text

from retep import client, github, jobcommands
from retep.agents.base import base_environment
from retep.redact import is_secret_name, redact
from retep.render import add_section, ago, clean, first_line, grid, state_name

USAGE = "review <id> [--diff] [--json]"
MAX_FILES = 30
GIT_SECONDS = 120
DISCARD_TIMEOUT = 300
ENDED = ("succeeded", "failed", "needs_approval", "interrupted", "cancelled")
# In each list the first file found wins.
TEST_RULES = [
    ("uv.lock", "uv run pytest -q"),
    ("poetry.lock", "poetry run pytest -q"),
    ("pytest.ini", "python3 -m pytest -q"),
    ("Cargo.toml", "cargo test"),
    ("go.mod", "go test ./..."),
]


class ReviewError(Exception):
    """A step cannot be done. The message is one line."""


def file_changes(diff: str) -> list[tuple[str, int, int]]:
    """Return each file of a git diff with its added and removed lines."""
    found = []
    name = None
    added = removed = 0
    in_hunk = False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            if name is not None:
                found.append((name, added, removed))
            name = line.rpartition(" b/")[2]
            added = removed = 0
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            removed += 1
    if name is not None:
        found.append((name, added, removed))
    return found


def warnings(job: dict, diff: str) -> list[str]:
    """Return what to look at closely before using the work."""
    found = []
    secret = []
    for name in job["changed_files"]:
        if is_secret_name(name.rpartition("/")[2]):
            secret.append(clean(name))
    if secret:
        found.append("These files may hold secrets: " + ", ".join(secret[:5]))
    for line in diff.split("\n"):
        if line.startswith("+") and redact(line) != line:
            found.append("An added line looks like it holds a password or key.")
            break
    if job["note"]:
        found.append(clean(job["note"]))
    return found


def propose_tests(folder: Path) -> str | None:
    """Return the command that probably runs the project's tests, or None."""
    for name, command in TEST_RULES:
        if (folder / name).is_file():
            return command
    try:
        if '"test"' in (folder / "package.json").read_text(encoding="utf-8", errors="replace"):
            return "npm test"
    except OSError:
        pass
    return None


def render_review(job: dict, diff: str, now: float) -> Group:
    """Lay out a job's outcome and changes."""
    title = f"\nReview {clean(job['id'])} · {clean(job['project_name'])} · {state_name(job['state'])}"
    if job["finished_at"] is not None:
        title += f" · {ago(job['finished_at'], now)}"
    parts = [Text(title, style="bold"), Text(first_line(job["prompt"], 200))]
    report = job["report"]
    if report is not None:
        # Indented, so that the agent's words cannot pass for Retep's.
        lines = []
        for line in report["summary"].strip().split("\n"):
            lines.append("  " + clean(line))
        add_section(parts, f"WHAT {clean(job['agent']).upper()} SAYS", Text("\n".join(lines)))
    if job["error"]:
        parts.append(Text("\n" + clean(job["error"]), style="yellow"))
    changes = file_changes(diff)
    if changes:
        rows = []
        for name, added, removed in changes[:MAX_FILES]:
            rows.append((f"+{added} -{removed}", clean(name)))
        add_section(parts, f"CHANGED FILES ({len(changes)})", grid(rows))
        if len(changes) > MAX_FILES:
            parts.append(Text(f"  and {len(changes) - MAX_FILES} more", style="dim"))
    else:
        parts.append(Text("\nNo files were changed."))
    for warning in warnings(job, diff):
        parts.append(Text("\nLook closely: " + warning, style="yellow"))
    if job.get("pull_request"):
        parts.append(Text("\nPull request: " + clean(job["pull_request"])))
    return Group(*parts)


def print_diff(diff: str) -> None:
    """Print a diff in color, with nothing in it that could steer the terminal."""
    console = Console()
    for line in diff.rstrip("\n").split("\n"):
        style = ""
        if line.startswith("diff --git "):
            style = "bold"
        elif line.startswith("@@"):
            style = "cyan"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        console.print(Text(clean(line.replace("\t", "    ")), style=style), soft_wrap=True)


def run_review(args: list[str], as_json: bool) -> int:
    """review <id>: show a job's work, then do what the person chooses."""
    words, options = jobcommands._parse(args, [], ["--diff"], USAGE)
    if len(words) != 1:
        raise jobcommands._usage(USAGE)
    daemon = client.Client()
    job = daemon.get(jobcommands._job_path(words[0]))["job"]
    path = jobcommands._job_path(job["id"])
    if job["state"] not in ENDED:
        print(f"Job {clean(job['id'])} is {state_name(job['state'])}. Watch it: retep logs {clean(job['id'])} --follow", file=sys.stderr)
        return 1
    diff = daemon.get(path + "/diff")["diff"]
    if as_json:
        jobcommands._print_json({"job": job, "diff": diff, "warnings": warnings(job, diff)})
        return 0
    Console().print(render_review(job, diff, time.time()))
    if "--diff" in options:
        print_diff(diff)
    if not jobcommands._has_terminal():
        return 0
    return _choose(daemon, path, job, diff)


def _choose(daemon: client.Client, path: str, job: dict, diff: str) -> int:
    """Ask what to do until the person is done."""
    tested = None
    while True:
        choices = []
        if diff and job["worktree"]:
            choices = [("diff", "read the changes"), ("test", "run the project's tests"), ("pr", "open a pull request")]
            if job.get("pull_request"):
                choices[2] = ("pr", "send the latest changes to the pull request")
        if job["state"] == "needs_approval":
            choices.append(("approve", "answer what it asks for"))
        elif job["state"] != "cancelled":
            choices.append(("fix <what>", "ask the agent for a change"))
        if job["worktree"]:
            choices.append(("discard", "remove its branch and copy"))
        if not choices:
            return 0
        print()
        Console().print(grid(choices))
        try:
            answer = input("What next? Enter leaves it as it is: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        action, _, rest = answer.partition(" ")
        action = action.lower()
        names = []
        for name, _ in choices:
            names.append(name.split()[0])
        if not answer:
            return 0
        if action not in names or (rest and action != "fix"):
            print("Type one of: " + ", ".join(names))
            continue
        try:
            if action == "diff":
                print_diff(diff)
            elif action == "test":
                tested = _test(Path(job["worktree"])) or tested
            elif action == "pr":
                job = _pull(daemon, path, job, diff, tested) or job
            elif action == "approve":
                return jobcommands.run_approve([job["id"]], False)
            elif action == "fix":
                if not rest.strip():
                    print("Say what to change, such as: fix Use a loop instead")
                    continue
                again = daemon.post(path + "/resume", {"message": rest.strip(), "agent": None})["job"]
                print(f"Job {clean(again['id'])} is {state_name(again['state'])}. Review it again once it ends.")
                return 0
            elif _discard(daemon, path, job):
                return 0
        except (ReviewError, client.RequestFailed) as error:
            print(clean(error), file=sys.stderr)


def _test(folder: Path) -> str | None:
    """Run the tests in the job's copy. Return one line for the pull request, or None."""
    if not folder.is_dir() or folder.is_symlink():
        raise ReviewError("The job's copy of the project is gone.")
    command = propose_tests(folder)
    if command is None:
        command = _line("Retep does not know how this project is tested. Command: ")
    else:
        command = _line(f"Command, or Enter for `{command}`: ") or command
    if not command:
        return None
    print(f"This runs in {clean(folder)}, outside the agent's limits: what the agent wrote can do")
    print("anything you can. Read the changes first.")
    if not jobcommands._commands()._ask_yes("Run it?", sys.stdout):
        print("Nothing was run.")
        return None
    sys.stdout.flush()
    try:
        code = subprocess.run(
            ["/bin/sh", "-c", command], cwd=folder, env=base_environment(), stdin=subprocess.DEVNULL, check=False
        ).returncode
    except KeyboardInterrupt:
        print("\nStopped.")
        return None
    result = "passed" if code == 0 else f"failed (exit {code})"
    print(f"\n{clean(command)}: {result}")
    return f"`{command}` {result}."


def _pull(daemon: client.Client, path: str, job: dict, diff: str, tested: str | None) -> dict | None:
    """Send the branch to GitHub, and open a pull request if there is none yet."""
    folder = None
    repository = None
    for project in daemon.get("/projects")["projects"]:
        if project["id"] == job["project_id"]:
            folder = project["path"]
            repository = github.repository_of(project["remote"])
    if repository is None:
        raise ReviewError("This project is not on GitHub.")
    name = "/".join(repository)
    # What the branch is sent to must be what the person is told.
    # A remote can have other addresses for sending than for reading.
    for address in _run(["git", "remote", "get-url", "--push", "--all", "origin"], folder).split("\n"):
        if github.repository_of(address) != repository:
            raise ReviewError(f"The remote \"origin\" of this project is not {name}. Push the branch yourself.")
    about = _run([_gh(), "repo", "view", name, "--json", "visibility,defaultBranchRef",
                  "--jq", ".visibility + \" \" + .defaultBranchRef.name"], folder)
    visibility, _, base = about.partition(" ")
    wanted = (job["base_ref"] or "").removeprefix("origin/")
    if wanted and _run(["git", "ls-remote", "--heads", "origin", "refs/heads/" + wanted], folder):
        base = wanted
    ref = "refs/heads/" + job["branch"]
    own = int(_run(["git", "rev-list", "--count", job["base_commit"], "--not", "--remotes=origin"], folder))
    print(f"\nTo:     {clean(name)}, which is {clean(visibility.lower())}")
    print(f"Branch: {clean(job['branch'])}, into {clean(base)}")
    if own:
        print(f"Look closely: {own} of your own commits, not on GitHub yet, go along.")
    for warning in warnings(job, diff):
        print("Look closely: " + warning)
    existing = job.get("pull_request")
    question = "Send the latest changes?" if existing else "Send it and open the pull request?"
    if not jobcommands._commands()._ask_yes(question, sys.stdout):
        print("Nothing was sent.")
        return None
    _run(["git", "push", "origin", f"{ref}:{ref}"], folder)
    if existing:
        print("Sent. " + clean(existing))
        return job
    title = first_line(job["prompt"], 70)
    body = job["report"]["summary"] if job["report"] is not None else job["prompt"]
    body = f"{redact(body)}\n\nTests: {tested or 'not run by Retep.'}\n\nMade by {job['agent']} through Retep, job {job['id']}.\n"
    command = [_gh(), "pr", "create", "--repo", name, "--head", job["branch"], "--base", base]
    try:
        url = _run([*command, "--title", title, "--body-file", "-"], folder, body).split("\n")[-1]
    except ReviewError as error:
        raise ReviewError(f"The branch is on GitHub, but there is no pull request: {error}") from error
    print("Opened: " + clean(url))
    return daemon.post(path + "/pull", {"url": url})["job"]


def _discard(daemon: client.Client, path: str, job: dict) -> bool:
    print(f"This removes the branch {clean(job['branch'])} and the job's copy of the project.")
    print("The job stays in the list, with a copy of its changes in diff.patch.")
    if job.get("pull_request"):
        print("The pull request on GitHub stays open.")
    if not jobcommands._commands()._ask_yes("Discard this work?", sys.stdout):
        print("Nothing was removed.")
        return False
    daemon.post(path + "/discard", timeout=DISCARD_TIMEOUT)
    folder = daemon.get(path)["folder"]
    print(f"Discarded. The changes are kept in {clean(folder)}/diff.patch")
    return True


def _gh() -> str:
    try:
        return github.find_gh()
    except github.GitHubError as error:
        raise ReviewError(str(error)) from error


def _run(command: list[str], folder: str, given: str | None = None) -> str:
    """Run git or gh in the project's folder. Return its output, or raise ReviewError."""
    try:
        done = subprocess.run(
            command, cwd=folder, input=given or "", capture_output=True, text=True, timeout=GIT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ReviewError(f"{Path(command[0]).name} did not answer.") from error
    if done.returncode != 0:
        lines = redact(done.stderr).strip().split("\n")
        raise ReviewError(f"{Path(command[0]).name} failed: {first_line(lines[-1], 250)}")
    return done.stdout.strip()


def _line(question: str) -> str:
    try:
        return input(question).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
