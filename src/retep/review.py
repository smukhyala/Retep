"""review: look at what a job did, test it, and then make a pull request, ask for more or drop it.

Tests run code that an agent wrote, outside its sandbox, so they run only after the person says
so. The same goes for sending the branch to GitHub and for removing the work.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

from rich.console import Console, Group
from rich.text import Text

from retep import client, github, gitio, jobcommands, jobrender, last
from retep.agents.base import base_environment
from retep.models import PULL_REFS, pull_number
from retep.redact import is_secret_name, redact
from retep.render import add_section, ago, clean, first_line, grid, job_state, said_state, state_name, telling_ending

USAGE = "review [<id> [--diff]] [--json]"
MAX_FILES = 30
MAX_UNSAVED = 5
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
            name = _name_in(line.removeprefix("diff --git "))
            added = removed = 0
            in_hunk = False
        elif not in_hunk and line.startswith("rename to "):
            name = _unquoted(line.removeprefix("rename to "))
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added += 1
        elif in_hunk and line.startswith("-"):
            removed += 1
    if name is not None:
        found.append((name, added, removed))
    return found


def _name_in(names: str) -> str:
    """Return the file in the "a/<name> b/<name>" of a diff. A name may itself hold " b/"."""
    if names.endswith('"'):
        return _unquoted('"' + names.rpartition(' "b/')[2])
    middle = len(names) // 2
    if names[2:middle] == names[middle + 3 :]:
        return names[2:middle]
    return names.rpartition(" b/")[2]


def _unquoted(name: str) -> str:
    """Undo git's quoting of a name with accents, quotation marks or control characters."""
    if not (name.startswith('"') and name.endswith('"')):
        return name
    plain = name[1:-1].encode("utf-8").decode("unicode_escape")
    return plain.encode("latin-1", "replace").decode("utf-8", "replace")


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
        script = json.loads((folder / "package.json").read_text(encoding="utf-8"))["scripts"]["test"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    # What "npm init" writes only says that there are no tests.
    if "no test specified" in str(script):
        return None
    return "npm test"


def render_review(job: dict, diff: str, now: float) -> Group:
    """Lay out a job's outcome and changes. Print it with crop=False, as jobrender.render_job."""
    title = f"\nReview {clean(job['id'])} · {clean(job['project_name'])} · {job_state(job, now)}"
    if job["finished_at"] is not None:
        title += f" · {ago(job['finished_at'], now)}"
    parts = [Text(title, style="bold"), Text(first_line(job["prompt"], 200))]
    author = "the team" if job.get("is_team") else clean(job["agent"])
    report = job["report"]
    blocks = []
    is_earlier = job.get("report_is_earlier", False)
    if report is not None:
        simple = job.get("simple", True)
        blocks = jobrender.report_blocks(report, simple)
    if blocks and not is_earlier:
        heading, lines = blocks.pop(0)
        title = heading.upper()
        if heading == "Report":
            title = f"WHAT {author.upper()} SAYS"
        elif simple:
            title += f", FROM {author.upper()}"
        # A report without a simple explanation is shown as it always was.
        if blocks and report["outcome"] != "done":
            title += f" ({state_name(report['outcome']).upper()})"
        _add_words(parts, title, lines)
    error = jobrender.shown_error(job)
    if error:
        # It can be the agent's reason.
        parts.extend([Text(""), jobrender.indented(clean(error), "yellow")])
    if job["state"] == "needs_approval" and report is not None:
        wanted = clean(report["requested_profile"] or "something only you can do")
        asks = f"Asks for: {wanted}"
        if telling_ending(job["state"], job.get("ending")) == "question":
            asks = "Asks you:"
        parts.append(Text(f"\n{asks}", style="yellow"))
        parts.append(jobrender.indented(clean(report["reason"] or "no reason given"), "yellow"))
    # The rest of the report comes after what went wrong or is asked, which follows its start.
    for number, (heading, lines) in enumerate(blocks):
        if is_earlier:
            # Another agent than the job's may have written it, so none is named.
            heading = jobrender.EARLIER + heading
            if number == 0 and report["outcome"] != "done":
                heading += f" ({state_name(report['outcome'])})"
        _add_words(parts, heading.upper(), lines)
    settled = jobrender.what_settled(job)
    if settled:
        parts.append(Text(f"\n{settled}"))
    changes = file_changes(diff)
    if changes:
        rows = []
        for name, added, removed in changes[:MAX_FILES]:
            # A file that is not text, was only renamed, or got other permissions has no lines.
            count = f"+{added} -{removed}" if added or removed else "changed"
            rows.append((count, clean(name)))
        add_section(parts, f"CHANGED FILES ({len(changes)})", grid(rows))
        if len(changes) > MAX_FILES:
            parts.append(Text(f"  and {len(changes) - MAX_FILES} more", style="dim"))
    elif not job.get("not_combined"):
        parts.append(Text("\nNo files were changed."))
    if job.get("not_combined"):
        add_section(parts, "NOT IN THE RESULT", jobrender.with_commands(jobrender.not_combined_lines(job)))
    if job.get("ignored_by_git"):
        _add_words(parts, "IGNORED BY GIT", jobrender.ignored_lines(job))
    for warning in warnings(job, diff):
        parts.append(Text("\nLook closely: " + warning, style="yellow"))
    if job.get("pull_request"):
        parts.append(Text("\nPull request: " + clean(job["pull_request"])))
    return Group(*parts)


def _add_words(parts: list, title: str, lines: list[str]) -> None:
    """Add a part of the agent's report, indented."""
    body = []
    for line in lines:
        body.append(jobrender.indented(line))
    add_section(parts, title, Group(*body))


def print_diff(diff: str) -> None:
    """Print a diff in color, with nothing in it that could steer the terminal."""
    console = Console()
    in_binary = False
    for line in diff.rstrip("\n").split("\n"):
        style = ""
        if line.startswith("diff --git "):
            in_binary = False
            style = "bold"
        elif in_binary:
            continue
        elif line == "GIT binary patch":
            # What follows is the file in a code that nobody can read.
            in_binary = True
            line = "(not text, so its content is not shown)"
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
    if len(words) > 1 or (options and not words):
        raise jobcommands._usage(USAGE)
    daemon = client.Client()
    if not words:
        return _waiting(daemon, as_json)
    job = daemon.get(jobcommands._job_path(words[0]))["job"]
    path = jobcommands._job_path(job["id"])
    if job.get("parent_id"):
        whole = clean(job["parent_id"])
        message = f"Job {clean(job['id'])} is part of job {whole}, which has the work of all its agents. Look at that: retep review {whole}"
        print(message, file=sys.stderr)
        return 1
    if job["state"] not in ENDED:
        print(f"Job {clean(job['id'])} {said_state(job, time.time())}. Watch it: retep watch {clean(job['id'])}", file=sys.stderr)
        return 1
    diff = daemon.get(path + "/diff")["diff"]
    if as_json:
        jobcommands._print_json({"job": job, "diff": diff, "warnings": warnings(job, diff)})
        return 0
    last.note_job(job["id"])
    Console().print(render_review(job, diff, time.time()), crop=False)
    if "--diff" in options:
        print_diff(diff)
    if not jobcommands._has_terminal():
        return 0
    return _choose(daemon, path, job, diff)


def _waiting(daemon: client.Client, as_json: bool) -> int:
    """List the jobs that ended with changes nobody has sent on or discarded.

    Those are also the changes of a team's agents that the team did not take.
    """
    jobs = []
    left = []
    for job in daemon.get("/jobs")["jobs"]:
        if job["state"] not in ENDED or not job["branch"]:
            continue
        if job["changed_files"] and not job["pull_request"] and not jobrender.has_landed(job):
            jobs.append(job)
        # Only the job by itself says what its agents left. A cleared one has nothing left.
        elif job.get("is_team") and not jobrender.is_cleared(job):
            if daemon.get(jobcommands._job_path(job["id"]))["job"].get("not_combined"):
                jobs.append(job)
                left.append(clean(job["id"]))
    if as_json:
        jobcommands._print_json({"jobs": jobs})
    elif jobs:
        Console().print(jobrender.render_jobs(jobs, time.time()))
        if left:
            print()
        for job_id in left:
            print(f"{job_id} has work of its agents that is not in the result.")
        print("\nLook at one: retep review <id>")
    else:
        print("No job has changes that wait for a review. All jobs: retep jobs")
    return 0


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
        elif job["state"] != "cancelled" and not jobrender.is_cleared(job):
            choices.append(("fix <what>", "ask the agent for a change"))
        if job["worktree"]:
            choices.append(("discard", "set its branch and copy aside"))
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
            elif action in ("test", "pr") and _has_changed(daemon, path, job, diff):
                print(f"The job has changed since it was shown. Look again: retep review {clean(job['id'])}", file=sys.stderr)
                return 1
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


def _has_changed(daemon: client.Client, path: str, job: dict, diff: str) -> bool:
    """Say whether the job went on elsewhere, so that its work is not what the person has seen."""
    latest = daemon.get(path)["job"]
    if (latest["state"], latest["finished_at"]) != (job["state"], job["finished_at"]):
        return True
    return daemon.get(path + "/diff")["diff"] != diff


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
        environment = base_environment(folder)
        code = subprocess.run(
            ["/bin/sh", "-c", command], cwd=folder, env=environment, stdin=subprocess.DEVNULL, check=False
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
    if folder is None or not Path(folder).is_dir():
        raise ReviewError("The project's folder is gone. If it moved: retep projects relink <name> <new path>")
    if repository is None:
        raise ReviewError(
            "This project is not on GitHub, so there is nowhere to send it. To take the work over"
            f" yourself, in the project's folder: git merge {job['branch']}"
        )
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
    number = pull_number(job["base_ref"])
    if number is not None:
        try:
            wanted = github.pull_details(name, number)["branch"]
        except github.GitHubError as error:
            raise ReviewError(str(error)) from error
    if wanted and _run(["git", "ls-remote", "--heads", "origin", "refs/heads/" + wanted], folder):
        base = wanted
    if not base:
        # The first branch that arrives there would become its main one.
        raise ReviewError(f"{name} has no branch on GitHub yet. Push your own first.")
    ref = "refs/heads/" + job["branch"]
    on_github = ["--remotes=origin", f"--glob={PULL_REFS}*"]
    own = int(_run(["git", "rev-list", "--count", job["base_commit"], "--not", *on_github], folder))
    print(f"\nTo:     {clean(name)}, which is {clean(visibility.lower())}")
    print(f"Branch: {clean(job['branch'])}, into {clean(base)}")
    if own:
        print(f"Look closely: {own} of your own commits, not on GitHub yet, go along.")
    for warning in warnings(job, diff):
        print("Look closely: " + warning)
    unsaved = _unsaved(job)
    if unsaved is None:
        print("Look closely: the job's copy cannot be read, so changes made there later would be missed.")
    elif unsaved:
        shown = ", ".join(unsaved[:MAX_UNSAVED])
        if len(unsaved) > MAX_UNSAVED:
            shown += f" and {len(unsaved) - MAX_UNSAVED} more"
        print(f"Look closely: changed after the agent ended, and not sent: {shown}")
        print(f"To send that too, commit it first in {clean(job['worktree'])}")
    # GitHub is asked, because a pull request may have been merged, or made without Retep.
    existing = _run([_gh(), "pr", "list", "--repo", name, "--head", job["branch"], "--state", "open",
                     "--json", "url", "--jq", ".[0].url // \"\""], folder)
    if existing:
        sent = _run(["git", "ls-remote", "--heads", "origin", ref], folder).split()
        if sent[:1] == [_run(["git", "rev-parse", "--verify", ref], folder)]:
            print("The pull request has all of this already: " + clean(existing))
            return _note_pull(daemon, path, job, existing)
    elif job.get("pull_request"):
        print("The earlier pull request is no longer open, so this makes a new one.")
    title = first_line(redact(job["prompt"]), 70)
    if not existing:
        print(f"Title:  {title}")
    question = "Send the latest changes?" if existing else "Send it and open the pull request?"
    if not jobcommands._commands()._ask_yes(question, sys.stdout):
        print("Nothing was sent.")
        return None
    _run(["git", "push", "origin", f"{ref}:{ref}"], folder)
    if existing:
        print("Sent. " + clean(existing))
        return _note_pull(daemon, path, job, existing)
    body = job["report"]["summary"] if job["report"] is not None else job["prompt"].removesuffix(jobcommands.AWAY)
    author = "a team of agents" if job.get("is_team") else job["agent"]
    body = f"{redact(body)}\n\nTests: {tested or 'not run by Retep.'}\n\nMade by {author} through Retep, job {job['id']}.\n"
    command = [_gh(), "pr", "create", "--repo", name, "--head", job["branch"], "--base", base]
    try:
        url = _run([*command, "--title", title, "--body-file", "-"], folder, body).split("\n")[-1]
    except ReviewError as error:
        raise ReviewError(f"The branch is on GitHub, but there is no pull request: {error}") from error
    print("Opened: " + clean(url))
    return _note_pull(daemon, path, job, url)


def _note_pull(daemon: client.Client, path: str, job: dict, url: str) -> dict:
    """Keep the pull request's address with the job, unless it is there already."""
    if job.get("pull_request") == url:
        return job
    return daemon.post(path + "/pull", {"url": url})["job"]


def _unsaved(job: dict) -> list[str] | None:
    """Return the files in the job's copy that were changed after its work was committed.

    None means that git cannot say, as after the project was moved.
    """
    if not Path(job["worktree"]).is_dir():
        return []
    args = ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--ignore-submodules=dirty"]
    try:
        # By the job's own git data, because the agent may have changed what .git names.
        listing = gitio.run_git_write(Path(job["git_dir"]), Path(job["worktree"]), args)
    except gitio.GitError:
        return None
    names = []
    for entry in listing.split("\0"):
        # A name that ends with "/" is a repository inside the copy, which never goes along.
        if entry and not entry.endswith("/"):
            names.append(clean(entry[3:]))
    return names


def _discard(daemon: client.Client, path: str, job: dict) -> bool:
    print(f"This sets aside the branch {clean(job['branch'])} and the job's copy of the project, and ends the job.")
    print("Nothing is deleted. The job stays in the list, with a copy of its changes in diff.patch.")
    if job.get("pull_request"):
        print("The pull request on GitHub stays open.")
    if not jobcommands._commands()._ask_yes("Discard this work?", sys.stdout):
        print("Nothing was changed.")
        return False
    daemon.post(path + "/discard", timeout=DISCARD_TIMEOUT)
    told = daemon.get(path)
    print(f"Discarded. The changes are kept in {clean(told['folder'])}/diff.patch")
    if told["job"]["note"]:
        print(clean(told["job"]["note"]))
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
