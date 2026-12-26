"""Pull requests and issues of the projects on GitHub, read through GitHub's own program, gh.

gh keeps the sign-in, and Retep only sends queries, which cannot change anything. Titles are
written by others: they are shown, and neither stored nor given to an agent.
"""

import json
import re
import shutil
import subprocess
import time
from datetime import datetime

from rich.console import Console, Group
from rich.text import Text

from retep import client
from retep.render import add_section, age, clean, first_line, grid

SECONDS = 40
AT_ONCE = 10  # repositories in one query
PULL_FIELDS = """number title isDraft updatedAt reviewDecision headRefName author { login }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }"""
FIELDS = """
  nameWithOwner url
  issues(states: OPEN) { totalCount }
  open: pullRequests(states: OPEN, first: 20, orderBy: {field: UPDATED_AT, direction: DESC}) {
    totalCount
    nodes { """ + PULL_FIELDS + """ }
  }
  merged: pullRequests(states: MERGED, first: 5, orderBy: {field: UPDATED_AT, direction: DESC}) {
    nodes { number title mergedAt author { login } }
  }
  defaultBranchRef { name target { ... on Commit {
    history(first: 5) { nodes { messageHeadline committedDate author { name } } } } } }
"""


class GitHubError(Exception):
    """GitHub cannot be read. The message is one line."""


class NoGitHub(GitHubError):
    """GitHub's program is not installed."""


def repository_of(remote: str | None) -> tuple[str, str] | None:
    """Return the owner and name in a GitHub remote, or None."""
    found = re.fullmatch(
        r"(?:https://(?:[^/@]*@)?|ssh://git@|git@)?github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?",
        remote or "",
        re.IGNORECASE,
    )
    return None if found is None else (found[1], found[2])


def read(repositories: list[tuple[str, str]]) -> list[dict | None]:
    """Return what GitHub has for each repository, or None for one it does not show."""
    answers = []
    for start in range(0, len(repositories), AT_ONCE):
        answers.extend(_read_some(repositories[start : start + AT_ONCE]))
    return answers


def my_pulls() -> list[dict]:
    """Return the open pull requests the person made, in any repository, newest first."""
    query = f"""query {{ search(type: ISSUE, first: 20,
      query: "is:pr is:open archived:false author:@me sort:updated-desc") {{
      nodes {{ ... on PullRequest {{ repository {{ nameWithOwner }} {PULL_FIELDS} }} }} }} }}"""
    done = _gh(["-f", "query=" + query])
    try:
        found = []
        for given in json.loads(done.stdout)["data"]["search"]["nodes"]:
            found.append({"repository": given["repository"]["nameWithOwner"], **_tidy_pull(given)})
        return found
    except (KeyError, TypeError, ValueError, AttributeError):
        raise _not_understood(done) from None


def find_gh() -> str:
    """Return GitHub's program, or raise GitHubError."""
    gh = shutil.which("gh", path=None) or shutil.which("gh", path="/opt/homebrew/bin:/usr/local/bin")
    if gh is None:
        raise NoGitHub("This needs GitHub's program, gh: https://cli.github.com")
    return gh


def pull_details(repository: str, number: int) -> dict:
    """Return where a pull request comes from, its failing checks and the changes asked for."""
    fields = "headRefName,isCrossRepository,statusCheckRollup,reviews"
    command = [find_gh(), "pr", "view", str(number), "--repo", repository, "--json", fields]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubError("GitHub did not answer.") from None
    try:
        given = json.loads(done.stdout)
        failing = []
        for check in given["statusCheckRollup"] or []:
            if (check.get("conclusion") or check.get("state")) in ("FAILURE", "ERROR", "TIMED_OUT"):
                failing.append(str(check.get("name") or check.get("context")))
        asked = []
        for review in given["reviews"] or []:
            if review["state"] == "CHANGES_REQUESTED" and review["body"].strip():
                asked.append(review["body"].strip())
        return {
            "branch": given["headRefName"], "from_fork": given["isCrossRepository"],
            "failing": failing, "asked": asked,
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        raise _not_understood(done) from None


def is_merged(url: str) -> bool:
    """Say whether the pull request at an address was merged."""
    command = [find_gh(), "pr", "view", url, "--json", "state"]
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubError("GitHub did not answer.") from None
    try:
        return json.loads(done.stdout)["state"] == "MERGED"
    except (KeyError, TypeError, ValueError):
        raise _not_understood(done) from None


def _gh(arguments: list[str]) -> subprocess.CompletedProcess:
    command = [find_gh(), "api", "graphql", *arguments]
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubError("GitHub did not answer.") from None


def _not_understood(done: subprocess.CompletedProcess) -> GitHubError:
    if done.returncode == 4 or "auth login" in done.stderr:
        return GitHubError("You are not signed in to GitHub. Run: gh auth login")
    if "error connecting" in done.stderr:
        return GitHubError("GitHub cannot be reached. Is this Mac online?")
    return GitHubError("GitHub did not give an answer that Retep understands.")


def _read_some(repositories: list[tuple[str, str]]) -> list[dict | None]:
    declared = []
    asked = []
    arguments = []
    for number, (owner, name) in enumerate(repositories):
        declared.append(f"$o{number}: String!, $n{number}: String!")
        asked.append(f"r{number}: repository(owner: $o{number}, name: $n{number}) {{ ...Work }}")
        arguments += ["-f", f"o{number}={owner}", "-f", f"n{number}={name}"]
    query = f"query({', '.join(declared)}) {{ {' '.join(asked)} }} fragment Work on Repository {{ {FIELDS} }}"
    done = _gh([*arguments, "-f", "query=" + query])
    # One repository that is gone makes gh fail, but the others are still in the answer.
    try:
        data = json.loads(done.stdout)["data"]
        found = []
        for number in range(len(repositories)):
            given = data[f"r{number}"]
            found.append(None if given is None else _tidy(given))
        return found
    except (KeyError, TypeError, ValueError, AttributeError):
        raise _not_understood(done) from None


def _tidy_pull(pull: dict) -> dict:
    checks = None
    for commit in pull["commits"]["nodes"]:
        checks = (commit["commit"]["statusCheckRollup"] or {}).get("state")
    return {
        "number": pull["number"], "title": pull["title"], "draft": pull["isDraft"],
        "updated_at": _time(pull["updatedAt"]), "review": pull["reviewDecision"],
        "branch": pull["headRefName"], "author": _login(pull), "checks": checks,
    }


def _tidy(given: dict) -> dict:
    pulls = []
    for pull in given["open"]["nodes"]:
        pulls.append(_tidy_pull(pull))
    merged = []
    for pull in given["merged"]["nodes"]:
        merged.append(
            {
                "number": pull["number"], "title": pull["title"],
                "merged_at": _time(pull["mergedAt"]), "author": _login(pull),
            }
        )
    merged.sort(key=_merged_at, reverse=True)
    branch = given["defaultBranchRef"]
    commits = []
    if branch is not None:
        for commit in branch["target"]["history"]["nodes"]:
            author = (commit["author"] or {}).get("name") or ""
            commits.append(
                {"subject": commit["messageHeadline"], "at": _time(commit["committedDate"]), "author": author}
            )
    return {
        "repository": given["nameWithOwner"], "url": given["url"],
        "issues": given["issues"]["totalCount"], "open_count": given["open"]["totalCount"],
        "open": pulls, "merged": merged, "commits": commits,
        "branch": None if branch is None else branch["name"],
    }


def _time(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _login(pull: dict) -> str:
    return (pull["author"] or {}).get("login") or "someone"


def _merged_at(pull: dict) -> float:
    return pull["merged_at"]


def last_work(found: dict) -> tuple[float, str]:
    """Return when and what was last worked on, among pull requests and the main branch."""
    latest = (0.0, "nothing yet")
    for pull in found["open"]:
        latest = max(latest, (pull["updated_at"], f"open #{pull['number']} {pull['title']}"))
    for pull in found["merged"]:
        latest = max(latest, (pull["merged_at"], f"merged #{pull['number']} {pull['title']}"))
    for commit in found["commits"][:1]:
        # Merging also makes a commit, which says less than the pull request.
        if commit["at"] > latest[0] + 60:
            latest = (commit["at"], commit["subject"])
    return latest


def state_of(pull: dict) -> str:
    """Say what an open pull request is waiting for."""
    states = []
    if pull["draft"]:
        states.append("draft")
    if pull["checks"] in ("FAILURE", "ERROR"):
        states.append("checks failing")
    elif pull["checks"] in ("PENDING", "EXPECTED"):
        states.append("checks running")
    if pull["review"] == "CHANGES_REQUESTED":
        states.append("changes requested")
    elif pull["review"] == "APPROVED":
        states.append("approved")
    return ", ".join(states) or "open"


def render_overview(projects: list[dict], now: float) -> Group:
    """Lay out one line for each project, those with open pull requests first."""
    waiting = []
    others = []
    unseen = []

    def when(project: dict) -> float:
        return last_work(project["github"])[0] if project["github"] else 0.0

    for project in sorted(projects, key=when, reverse=True):
        found = project["github"]
        if found is None:
            unseen.append(clean(project["name"]))
            continue
        at, what = last_work(found)
        text = first_line(what, 70)
        if at:
            text += f" · {age(at, now)}"
        if found["open_count"]:
            failing = 0
            for pull in found["open"]:
                failing += pull["checks"] in ("FAILURE", "ERROR")
            counts = f"{found['open_count']} open"
            if failing:
                counts += f", {failing} failing"
            waiting.append((clean(project["name"]), counts, text))
        else:
            others.append((clean(project["name"]), text))
    parts = []
    if waiting:
        add_section(parts, "OPEN PULL REQUESTS", grid(waiting))
    if others:
        add_section(parts, "NO OPEN PULL REQUESTS", grid(others))
    if unseen:
        parts.append(Text("\nGitHub does not show: " + ", ".join(unseen), style="dim"))
    parts.append(Text("\nMore about one: retep github <project>", style="dim"))
    return Group(*parts)


def render_project(project: dict, now: float) -> Group:
    """Lay out one project's pull requests and latest commits."""
    found = project["github"]
    at, what = last_work(found)
    parts = [Text(f"\n{clean(project['name'])}  {clean(found['repository'])}", style="bold")]
    if at:
        parts.append(Text(f"Last worked on {age(at, now)}: {first_line(what, 100)}"))
    if found["open"]:
        rows = []
        for pull in found["open"]:
            details = f"{first_line(pull['title'], 80)} · {clean(pull['author'])} · {age(pull['updated_at'], now)}"
            rows.append((f"#{pull['number']}", state_of(pull), details))
        add_section(parts, f"OPEN PULL REQUESTS ({found['open_count']})", grid(rows))
        if found["open_count"] > len(rows):
            parts.append(Text(f"  and {found['open_count'] - len(rows)} older", style="dim"))
    else:
        parts.append(Text("\nNo open pull requests."))
    if found["merged"]:
        rows = []
        for pull in found["merged"]:
            rows.append((f"#{pull['number']}", f"{first_line(pull['title'], 80)} · {age(pull['merged_at'], now)}"))
        add_section(parts, "LAST MERGED", grid(rows))
    if found["commits"]:
        rows = []
        for commit in found["commits"]:
            rows.append((age(commit["at"], now), first_line(commit["subject"], 80)))
        add_section(parts, f"LATEST ON {clean(found['branch']).upper()}", grid(rows))
    parts.append(Text(f"\n{found['issues']} open issues · {clean(found['url'])}", style="dim"))
    return Group(*parts)


def run_github(args: list[str], as_json: bool) -> int:
    """github [<project>]: list pull requests of every project, or show one project."""
    from retep import commands

    if len(args) > 1 or (args and args[0].startswith("-")):
        raise commands.UsageError("github [<project>] [--json]")
    chosen = []
    repositories = []
    known = False
    for project in client.Client().get("/projects")["projects"]:
        if args and project["name"].casefold() != args[0].casefold():
            continue
        known = True
        repository = repository_of(project.get("remote"))
        if repository is not None and not project["missing"]:
            chosen.append({"name": project["name"], "github": None})
            repositories.append(repository)
    if not chosen:
        reason = "No project is on GitHub."
        if args:
            reason = f"{args[0]} is not on GitHub." if known else f"There is no project named {args[0]}."
        commands._complain(reason)
        return 1
    try:
        answers = read(repositories)
    except GitHubError as error:
        commands._complain(str(error))
        return 1
    for project, found in zip(chosen, answers, strict=True):
        project["github"] = found
    if as_json:
        commands._print_json({"projects": chosen})
        return 0
    if not args:
        Console().print(render_overview(chosen, time.time()))
    elif chosen[0]["github"] is None:
        commands._complain(f"GitHub does not show {args[0]} to the account gh is signed in with.")
        return 1
    else:
        Console().print(render_project(chosen[0], time.time()))
    return 0
