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
from retep.render import add_section, age, ago, clean, first_line, grid

SECONDS = 40
AT_ONCE = 10  # repositories in one query
PULL_FIELDS = """number title isDraft updatedAt reviewDecision headRefName author { login }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }"""
REVIEWS = "PULL REQUESTS TO REVIEW"
ISSUES = "ISSUES ASSIGNED TO YOU"
MOST = 20  # of each kind of the person's own work
ON_PULLS = "... on PullRequest { repository { nameWithOwner } " + PULL_FIELDS + " }"
ON_ISSUES = "... on Issue { repository { nameWithOwner } number title updatedAt author { login } }"
SEARCHES = {
    "pulls": ("is:pr author:@me", ON_PULLS),
    "reviews": ("is:pr review-requested:@me -author:@me", ON_PULLS),
    "issues": ("is:issue assignee:@me", ON_ISSUES),
}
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


def my_work(repository: str | None = None) -> dict[str, list[dict]]:
    """Return the person's open "pulls", the "reviews" asked of them and the "issues" assigned to them.

    They come from any repository, or from the one named, newest first.
    """
    asked = []
    for name, (words, fields) in SEARCHES.items():
        if repository is not None:
            words += f" repo:{repository}"
        asked.append(
            f"""{name}: search(type: ISSUE, first: {MOST},
      query: "{words} is:open archived:false sort:updated-desc") {{ nodes {{ {fields} }} }}"""
        )
    done = _gh(["-f", "query=query { " + " ".join(asked) + " }"])
    try:
        data = json.loads(done.stdout)["data"]
        found = {}
        for name in SEARCHES:
            found[name] = []
            for given in data[name]["nodes"]:
                if given is None:
                    continue  # GitHub does not show this one.
                tidy = _tidy_issue(given) if name == "issues" else _tidy_pull(given)
                found[name].append({"repository": given["repository"]["nameWithOwner"], **tidy})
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


def _tidy_issue(issue: dict) -> dict:
    return {
        "number": issue["number"], "title": issue["title"],
        "updated_at": _time(issue["updatedAt"]), "author": _login(issue),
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


def review_rows(pulls: list[dict], now: float) -> list[tuple]:
    """Return a row for each pull request that waits for the person's review."""
    rows = []
    for pull in pulls:
        state = "by " + clean(pull["author"])
        if state_of(pull) != "open":
            state += ", " + state_of(pull)
        rows.append((name_of(pull), state, f"{first_line(pull['title'], 70)} · {ago(pull['updated_at'], now)}"))
    return rows


def issue_rows(issues: list[dict], now: float) -> list[tuple]:
    """Return a row for each issue."""
    rows = []
    for issue in issues:
        rows.append((name_of(issue), f"{first_line(issue['title'], 70)} · {ago(issue['updated_at'], now)}"))
    return rows


def name_of(work: dict) -> str:
    """Name a pull request or issue by its repository and number."""
    return f"{clean(work['repository'])} #{work['number']}"


def _add_waiting(parts: list, work: dict, now: float) -> None:
    """Add what others ask of the person, if anything."""
    reviews = review_rows(work["reviews"], now)
    issues = issue_rows(work["issues"], now)
    for title, rows, place in ((REVIEWS, reviews, "pull"), (ISSUES, issues, "issues")):
        if rows:
            add_section(parts, title, grid(rows))
            if len(rows) == MOST:
                parts.append(Text(f"  Only the latest {MOST} are shown.", style="dim"))
            parts.append(Text(f"  Open one: https://github.com/<repository>/{place}/<number>", style="dim"))


def render_overview(projects: list[dict], now: float, work: dict) -> Group:
    """Lay out what waits for the person, and a line for each project, those with open pull requests first."""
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
    _add_waiting(parts, work, now)
    if waiting:
        add_section(parts, "OPEN PULL REQUESTS", grid(waiting))
    if others:
        add_section(parts, "NO OPEN PULL REQUESTS", grid(others))
    if unseen:
        parts.append(Text("\nGitHub does not show: " + ", ".join(unseen), style="dim"))
    if projects:
        parts.append(Text("\nMore about one: retep github <project>", style="dim"))
    return Group(*parts)


def render_project(project: dict, now: float, work: dict) -> Group:
    """Lay out one project's pull requests, what waits for the person in it, and its latest commits."""
    found = project["github"]
    at, what = last_work(found)
    parts = [Text(f"\n{clean(project['name'])}  {clean(found['repository'])}", style="bold")]
    if at:
        parts.append(Text(f"Last worked on {age(at, now)}: {first_line(what, 100)}"))
    _add_waiting(parts, work, now)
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
    """github [<project>]: list what waits for the person and every project's pull requests, or show one project."""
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
    if args and not chosen:
        commands._complain(f"{args[0]} is not on GitHub." if known else f"There is no project named {args[0]}.")
        return 1
    try:
        answers = read(repositories)
        if args and answers[0] is not None:
            # GitHub's own name for it, because a search does not follow one that has changed.
            work = my_work(answers[0]["repository"])
        elif args:
            work = {"reviews": [], "issues": []}
        else:
            work = my_work()
    except GitHubError as error:
        commands._complain(str(error))
        return 1
    for project, found in zip(chosen, answers, strict=True):
        project["github"] = found
    if not chosen and not work["reviews"] and not work["issues"]:
        commands._complain("No project is on GitHub.")
        return 1
    if as_json:
        commands._print_json({"projects": chosen, "reviews": work["reviews"], "issues": work["issues"]})
        return 0
    if not args:
        Console().print(render_overview(chosen, time.time(), work))
    elif chosen[0]["github"] is None:
        commands._complain(f"GitHub does not show {args[0]} to the account gh is signed in with.")
        return 1
    else:
        Console().print(render_project(chosen[0], time.time(), work))
    return 0
