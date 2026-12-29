"""Sets aside the copies of projects that finished jobs left, once all in them is elsewhere too.

Nothing is deleted here: see isolation.set_aside. The checks are for the person, who deletes the
folder later and should not have to look through it.
"""

import importlib.util
import os
import re
import stat
from dataclasses import replace
from pathlib import Path, PurePosixPath

import psutil

from retep import isolation, jobinput, jobwork, landing, metadata, paths, waiting
from retep.gitio import GitError, run_git, run_git_write
from retep.jobinput import JobError
from retep.jobstore import JobStore
from retep.models import Job, Project
from retep.store import Store

FINISHED = ["succeeded", "failed", "cancelled"]
BLOCK = 512  # what st_blocks counts in, whatever the disk uses
MOST_COMMITS = 100  # how far back squashed work is looked for

PROJECT_GONE = "its project was moved or is missing"
LINK = "it is now a link"
IN_USE = "a program is working in it"
OTHER_BRANCH = "another branch or commit is checked out in it"
UNCOMMITTED = "it has changes that are not committed"
SUBMODULES = "its project has submodules"
NOT_MERGED = "its work is not merged"
NOT_PULLED = "not all its work is in your folder yet; git pull there may help"
PLAN = "it can go on once its plan has reset"
UNREADABLE = "it cannot be read"
NOT_GITS = "its .git is not the file that git made"
OF_AGENTS = "only copies of its agents are left"
NOT_COMBINED = "work of its agents is not in it: "
# In the note of an agent's job.
ONLY_HERE = "Only its copy has these, because git ignores them: "
UNREAD = "Retep could not look in its copy for files that git ignores."
# How what a team says of one worker's copy begins, as a pattern.
OF_WORKER = rf"Worker[^:.]*: (?:{re.escape(ONLY_HERE)}|{re.escape(UNREAD.removesuffix('.'))})"
IGNORED = "git ignores files in it that your own folder does not have, or not the same: "

METADATA = "it has Finder tags, permissions or other details that your own folder does not have, on "
MAX_NAMED = 3
SHORT = 12  # characters of a commit in one line with others
MAX_FOLDERS = 5  # of tools, named in one line
# What a tool writes into a folder of its own, by the folder's name. Without it, the name says nothing.
MARKS = {
    "node_modules": [".package-lock.json", ".yarn-integrity", ".modules.yaml"],
    ".next": ["BUILD_ID", "build-manifest.json"],
}
CACHE_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"  # see bford.info/cachedir
EXAMPLES = (".example", ".sample", ".template")
OF_PYTEST = re.compile(r"(.+)\.[a-z]+-\d+-pytest-[^/]+\.pyc")
CHUNK = 1 << 20  # bytes compared at once


def left_copies(jobs: JobStore, store: Store) -> list[dict]:
    """Return the copies that finished jobs left, as GET /copies has them, oldest first."""
    projects = {}
    for project in store.projects():
        projects[project.id] = project
    busy = _places_in_use()
    result = []
    for job in jobs.own_jobs_in(FINISHED):
        folders = []
        for one in [job, *jobs.all_children(job.id)]:
            if one.worktree is not None and one.worktree.is_dir():
                folders.append(one.worktree)
        if not folders:
            continue
        project = projects.get(job.project_id)
        if job.worktree not in folders:
            kept, made, only = OF_AGENTS, [], []
        else:
            kept, made = _look_through(job, project, busy)
            kept = kept or _why_team_kept(jobs, job, project)
            only = []
            if kept is None and job.is_team:
                only, of_agents = _only_in_agents(jobs, job, project)
                made = sorted({*made, *of_agents})
        size = 0
        for folder in folders:
            size += size_of(folder)
        result.append(
            {
                "id": job.id,
                "project_name": job.project_name,
                "prompt": job.prompt,
                "state": job.state,
                "count": len(folders),
                "size": size,
                "merged": kept is None and _tip(project.path, job) != job.base_commit,
                "kept": kept,
                "not_looked_into": made if kept is None else [],
                "only_in_agents": only,
            }
        )
    return result


def _only_in_agents(jobs: JobStore, job: Job, project: Project) -> tuple[list[str], set[str]]:
    """Say what only the copies of a team's workers have, because git ignores it.

    The second value has the folders of tools in them that were not looked into.
    """
    names = worker_names(jobs, job)
    told = []
    made = set()
    for child in jobs.all_children(job.id):
        if child.id not in names or child.worktree is None or not child.worktree.is_dir():
            continue
        try:
            own, folders = _only_here(child, project.path)
        except (GitError, OSError):
            told.append(f"{names[child.id]}: {UNREAD}")
            continue
        made.update(folders)
        if own:
            told.append(f"{names[child.id]}: {_told_only_here(own)}")
    return told, made


def check_team(jobs: JobStore, store: Store, job: Job) -> None:
    """Raise JobError if a job's copy has to stay because of the team that it has or belongs to."""
    if job.parent_id is not None:
        raise JobError(f"Job {job.id} belongs to the team of job {job.parent_id}. Clear that one.")
    if job.worktree is None or job.state not in FINISHED:
        return  # set_aside says so.
    for project in store.projects():
        if project.id == job.project_id:
            reason = _why_team_kept(jobs, job, project)
            if reason is not None:
                raise JobError(f"The copy of job {job.id} stays: {reason}.")


def _why_team_kept(jobs: JobStore, job: Job, project: Project) -> str | None:
    """Return why a team's copy has to stay, or None.

    Without it the team cannot go on, and nothing would lead the person to what its agents left.
    """
    if job.is_team and job.state == "failed" and job.ending == "plan_used_up":
        return PLAN
    places = []
    for entry in not_combined(jobs, job, project):
        places.append(entry["branch"] or entry["commit"][:SHORT])
    if not places:
        return None
    more = " and more" if len(places) > MAX_NAMED else ""
    return NOT_COMBINED + ", ".join(places[:MAX_NAMED]) + more


def not_combined(jobs: JobStore, job: Job, project: Project | None) -> list[dict]:
    """Return the workers of a team, of all its plans, with work that is not in the team's.

    Each is {"id", "name", "branch", "commit", "place", "can_merge"}. place says where the work is, to follow "It
    is". One of branch and commit names it, and the other is None. A worker can have both kinds.
    can_merge says that all of it is committed there.
    What the person has on a branch of their own does not count. Where git cannot tell, the worker
    is named too, because work must not be denied.
    """
    if not job.is_team:
        return []
    names = worker_names(jobs, job)
    found = []
    for child in jobs.all_children(job.id):
        # What a tester changes is dropped anyway.
        if child.id not in names or child.branch is None:
            continue
        name = names[child.id]
        unknown = [(child.branch, None, f"maybe on the branch {child.branch}, which could not be read")]
        try:
            places = _places_of_work(job, child, project.path) if project is not None else unknown
        except (GitError, OSError, isolation.IsolationError):
            places = unknown
        for branch, commit, place in places:
            sure = (f"on the branch {branch}", f"in the commit {commit}")
            found.append({"id": child.id, "name": name, "branch": branch, "commit": commit, "place": place, "can_merge": place in sure})
    return found


def worker_names(jobs: JobStore, job: Job) -> dict[str, str]:
    """Return what to call each worker of a team, of all its plans, by the ID of its job."""
    workers = []
    count = {}
    for child in jobs.all_children(job.id):
        if child.role == "worker":
            workers.append(child)
            count[child.plan_number] = count.get(child.plan_number, 0) + 1
    names = {}
    for worker in workers:
        name = f"Worker {worker.piece}" if count[worker.plan_number] > 1 else "Worker"
        if worker.plan_number != job.plan_number:
            name += " of an earlier plan"
        names[worker.id] = name
    return names


def ignored_by_git(jobs: JobStore, job: Job) -> list[str]:
    """Say of a team what only the copies of its workers have, from when they were put away, and where."""
    names = worker_names(jobs, job)
    told = []
    for child in jobs.all_children(job.id):
        if child.id not in names:
            continue
        for start in (ONLY_HERE, UNREAD):
            _, found, rest = (child.note or "").partition(start)
            if found:
                told.append(f"{names[child.id]}: {found}{rest}")
    return told


def taken_out(child: Job) -> list[tuple[str, str]]:
    """Return a worker's work that clashed and is missing in the result: where each began, and its commit.

    Nothing else in this module, snapshot or jobrender reads how that is stored.
    """
    works = []
    for work in child.work_taken_out(is_older=False):
        works.append((work["base"], work["commit"]))
    return works


def _places_of_work(job: Job, child: Job, main: Path) -> list[tuple[str | None, str | None, str]]:
    """Return the branch or commit, and the place, of each work that a worker's team does not have."""
    combined = job.base_commit
    if job.branch is not None and _is_branch(main, job.branch):
        combined = _tip(main, job)
    places = []
    named = [combined]
    # The person may have deleted the branch.
    if _is_branch(main, child.branch):
        ours = f"refs/heads/{child.branch}"
        if _has_more(main, ours, [combined]) and not _is_merged(main, child):
            places.append((child.branch, None, f"on the branch {child.branch}"))
            named.append(ours)
    for base, commit in taken_out(child):
        # What clashed last can be on the branch still.
        if _has_more(main, commit, named) and not _is_taken_over(main, base, commit):
            places.append((None, commit, f"in the commit {commit}"))
    if not places and _has_unsaved(child):
        place = f"in its copy, not committed: {child.worktree}"
        if job.state == "cancelled":
            place = f"in its copy, and Retep saves it on the branch {child.branch}"
        places.append((child.branch, None, place))
    return places


def _has_unsaved(child: Job) -> bool:
    """Say whether a worker's copy has changes that are not committed, but for what setup made."""
    if child.worktree is None or not child.worktree.is_dir() or child.git_dir is None:
        return False
    status = ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"]
    changed = set()
    for entry in run_git_write(child.git_dir, child.worktree, status).split("\0"):
        if entry:
            changed.add(entry[3:])  # after two letters and a space
    if not changed:
        return False
    names, _ = isolation.left_as_made(jobwork.workspace_of(child), jobinput.made_by_setup(child.id))
    return not changed.issubset(names)


def _is_branch(main: Path, name: str) -> bool:
    return bool(run_git(main, ["for-each-ref", "--format=%(objectname)", f"refs/heads/{name}"]).strip())


def _has_more(main: Path, commit: str, others: list[str]) -> bool:
    """Say whether a commit leads to any that none of the others does."""
    return bool(run_git(main, ["rev-list", "--max-count=1", commit, "--not", *others]).strip())


def only_here(job: Job, project: Project) -> str | None:
    """Say what a job's copy has that git ignores and that is nowhere else, or return None.

    It is for the note of an agent's job, right before its copy is put away. Raises GitError or
    OSError if the copy cannot be read.
    """
    own, made = _only_here(job, project.path)
    parts = []
    if own:
        parts.append(_told_only_here(own))
    if made:
        parts.append(told_not_looked_into(sorted(made)))
    return " ".join(parts) or None


def _told_only_here(own: list[str]) -> str:
    more = " and more" if len(own) > MAX_NAMED else ""
    return f"{ONLY_HERE}{', '.join(own[:MAX_NAMED])}{more}."


def told_before(note: str | None) -> str | None:
    """Return what the note of an agent's job says that only its copy had, or None."""
    note = note or ""
    for begin in (ONLY_HERE, UNREAD):
        if begin in note:
            told = begin + note.rpartition(begin)[2]
            return told.partition(" " + jobwork.ASIDE.partition("{}")[0])[0]
    return None


def not_looked_into(job: Job, project: Project) -> list[str]:
    """Return the folders in a job's copy that only a tool's mark was read of, or [] if it cannot be read."""
    try:
        return sorted(_only_here(job, project.path)[1])
    except (GitError, OSError):
        return []


def told_not_looked_into(folders: list[str]) -> str:
    """Name folders of tools, whose other files may be of a person or an agent."""
    more = f" and {len(folders) - MAX_FOLDERS} more" if len(folders) > MAX_FOLDERS else ""
    return f"Not looked into: {', '.join(folders[:MAX_FOLDERS])}{more}."


def set_aside(job: Job, project: Project) -> tuple[Path, str | None]:
    """Move a finished job's worktree away, or raise JobError if it has to stay.

    Returns its new place and, if something came into it at the last moment, what to look for.
    """
    if job.state not in FINISHED:
        raise JobError(f"Job {job.id} is {job.state}, so its copy stays.")
    if job.worktree is None or not job.worktree.exists():
        raise JobError(f"Job {job.id} has no copy to clear.")
    reason, _ = _look_through(job, project, _places_in_use())
    if reason is not None:
        raise JobError(f"The copy of job {job.id} stays: {reason}.")
    try:
        target = isolation.set_aside(jobwork.workspace_of(job), project.path)
    except isolation.IsolationError as error:
        raise JobError(f"The copy of job {job.id} stays: {error}") from error
    doubt, _ = _look_through(replace(job, worktree=target), project, _places_in_use())
    return target, doubt


def folders_set_aside(jobs: JobStore) -> dict:
    """Return where the folders are that were set aside, how many, and their size.

    "jobs" has them by the person's own job, the largest first: {"id", "project_name", "count",
    "size"}. project_name is None if no such job is known.
    """
    root = paths.set_aside_root()
    names = []
    if root.is_dir():
        names = sorted(os.listdir(root))
    groups = {}
    total = 0
    for name in names:
        if (root / name).is_symlink() or not (root / name).is_dir():
            continue  # Such as .DS_Store.
        job_id = name.partition(".")[0]  # See paths.new_set_aside_folder.
        project_name = None
        try:
            job = jobs.job(job_id)
        except ValueError:
            job = None
        if job is not None and job.id == job_id:
            project_name = job.project_name
            job_id = job.parent_id or job.id
        group = groups.setdefault(job_id, {"id": job_id, "project_name": project_name, "count": 0, "size": 0})
        size = size_of(root / name)
        group["count"] += 1
        group["size"] += size
        total += size
    listed = sorted(groups.values(), key=lambda group: group["size"], reverse=True)
    count = 0
    for group in listed:
        count += group["count"]
    return {"folder": str(root), "count": count, "size": total, "jobs": listed}


def size_of(folder: Path) -> int:
    """Return the bytes a folder takes on the disk. What cannot be read counts as nothing."""
    total = 0
    linked = set()
    waiting = [folder]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as entries:
                for entry in entries:
                    about = entry.stat(follow_symlinks=False)
                    if entry.is_dir(follow_symlinks=False):
                        waiting.append(entry.path)
                    elif about.st_nlink > 1:
                        if (about.st_dev, about.st_ino) in linked:
                            continue
                        linked.add((about.st_dev, about.st_ino))
                    total += about.st_blocks * BLOCK
        except OSError:
            continue
    return total


def _look_through(job: Job, project: Project | None, busy: list[str]) -> tuple[str | None, list[str]]:
    """Return why a job's copy has to stay, or None, and the folders of tools it did not look into."""
    made = set()
    reason = _why_kept(job, project, busy, made)
    return reason, sorted(made)


def _why_kept(job: Job, project: Project | None, busy: list[str], made: set[str]) -> str | None:
    """Return why a job's copy has to stay, or None if nothing in it could be lost.

    Folders of tools are added to made. What else is in them may be lost.
    """
    copy = job.worktree
    if copy.is_symlink():
        return LINK
    if project is None or project.missing or not job.git_dir.is_dir() or not project.path.is_dir():
        return PROJECT_GONE
    if waiting.told(job) is not None:
        return PLAN
    for name in {str(copy), str(copy.resolve())}:
        for place in busy:
            # An argument can have something before the path, as in --folder=/path.
            if place.endswith(name) or name + "/" in place:
                return IN_USE
    try:
        # By the job's own git data, because the agent may have changed what .git names.
        head = run_git_write(job.git_dir, copy, ["rev-parse", "--symbolic-full-name", "HEAD"])
        if head.strip() != f"refs/heads/{job.branch}":
            return OTHER_BRANCH
        for entry in run_git_write(job.git_dir, copy, ["ls-files", "--stage", "-z"]).split("\0"):
            if entry.startswith(isolation.GITLINK_MODE):
                return SUBMODULES
        status = ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames"]
        if run_git_write(job.git_dir, copy, status):
            return UNCOMMITTED
        if not _is_merged(project.path, job):
            # Such as a pull request that was merged on GitHub.
            return NOT_PULLED if job.has_landed() else NOT_MERGED
        link = copy / ".git"
        if link.is_symlink() or not link.is_file() or not _leads_to(link, job.git_dir):
            return NOT_GITS
        own, folders = _only_here(job, project.path)
        made.update(folders)
        if own:
            more = " and more" if len(own) > MAX_NAMED else ""
            return IGNORED + ", ".join(own[:MAX_NAMED]) + more
        marked = _own_metadata(copy, project.path, made)
        if marked is not None:
            return METADATA + marked
    except (GitError, OSError):
        return UNREADABLE
    return None


def _leads_to(link: Path, git_dir: Path) -> bool:
    """Say whether a worktree's .git file has only what git wrote there."""
    kind, _, place = link.read_text(encoding="utf-8", errors="replace").rstrip("\n").partition(": ")
    return kind == "gitdir" and (link.parent / place).resolve() == git_dir.resolve()


def _own_metadata(copy: Path, main: Path, made: set[str]) -> str | None:
    """Return the first file or folder with metadata that git does not keep and the project lacks.

    That is also for files that are committed, and for the copy's own folder, but not
    for the folders in made, which belong to a tool. Times are not looked at. Raises OSError if
    any cannot be read.
    """
    left = [copy]
    while left:
        here = left.pop()
        name = here.relative_to(copy)
        if str(name) in made:
            continue
        if here.is_dir() and not here.is_symlink():
            for inside in sorted(os.listdir(here), reverse=True):
                left.append(here / inside)
        found = metadata.of(here)
        if not found and metadata.has_usual_mode(here):
            continue
        there = main / name
        try:
            is_same = (
                (here == copy or _is_in_place(main, there))
                and here.lstat().st_mode == there.lstat().st_mode
                and found == metadata.of(there)
            )
        except (FileNotFoundError, NotADirectoryError):
            is_same = False
        if not is_same:
            return "the folder itself" if here == copy else str(name)
    return None


def _only_here(job: Job, main: Path) -> tuple[list[str], set[str]]:
    """Return files that git ignores in a job's copy and that could not be had back.

    No name says that a tool can make a file again: people also keep notes in .cache. So only the
    contents count, and the mark that a tool leaves in a folder of its own. The second value has
    those folders. It stops once there are more than are named.
    """
    # A folder that is ignored as a whole comes as one name, ending in "/".
    ask = ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"]
    left = []
    for name in run_git_write(job.git_dir, job.worktree, ask).split("\0"):
        if name:
            left.append(name.rstrip("/"))
    left.reverse()
    found = []
    made = set()
    others = set()  # folders that are no tool's
    while left and len(found) <= MAX_NAMED:
        name = left.pop()
        here = job.worktree / name
        try:
            folder = _folder_of_tool(job, name, made, others)
            if folder is not None:
                if folder not in made:
                    made.add(folder)
                    found.extend(_not_the_tools(job.worktree, main, folder))
                continue
            if here.is_dir() and not here.is_symlink():
                for inside in sorted(os.listdir(here), reverse=True):
                    left.append(f"{name}/{inside}")
            elif not _is_elsewhere(job.worktree, main, name) and not _is_compiled(here):
                found.append(name)
        except OSError:
            found.append(name)  # What cannot be read may be anything.
    return found, made


def _folder_of_tool(job: Job, name: str, made: set[str], others: set[str]) -> str | None:
    """Return the outermost folder of a tool that an ignored name is, or is in, or None.

    Many tools put a .gitignore into their folder that ignores all of it. git then gives the names
    in it, and not its own. One with a file that git tracks is not the tool's alone.
    """
    parents = list(PurePosixPath(name).parents)[:-1]  # without the copy itself
    for place in [*reversed(parents), PurePosixPath(name)]:
        folder = str(place)
        if folder in made:
            return folder
        if folder in others:
            continue
        here = job.worktree / folder
        if here.is_dir() and not here.is_symlink() and _is_made(here):
            if not run_git_write(job.git_dir, job.worktree, ["ls-files", "-z", "--", f":(top,literal){folder}"]):
                return folder
        others.add(folder)
    return None


def _is_made(folder: Path) -> bool:
    """Say whether a tool marked a folder as its own, which it can make again.

    A virtual environment, the packages of npm, Yarn or pnpm, a build of Next.js, an egg-info
    folder, and any folder with a CACHEDIR.TAG, such as those of Cargo, pytest, Ruff and mypy.
    """
    if _starts_with(folder / "CACHEDIR.TAG", CACHE_TAG) or _starts_with(folder / "pyvenv.cfg", b"home = "):
        return True
    if folder.name.endswith(".egg-info") and _starts_with(folder / "PKG-INFO", b""):
        return True
    for mark in MARKS.get(folder.name, []):
        if _starts_with(folder / mark, b""):
            return True
    return False


def _starts_with(file: Path, start: bytes) -> bool:
    """Say whether a plain file, no link, is there and starts with this."""
    if file.is_symlink() or not file.is_file():
        return False
    with open(file, "rb") as opened:
        return opened.read(len(start)) == start


def _not_the_tools(copy: Path, main: Path, folder: str) -> list[str]:
    """Return what somebody surely misses in a folder of a tool: .env files, and what has its own git."""

    def fail(error: OSError) -> None:
        raise error

    found = []
    for place, folders, files in os.walk(copy / folder, onerror=fail):
        for name in sorted([*folders, *files]):
            lower = name.lower()
            is_env = lower == ".envrc" or lower.endswith(".env")
            is_env = is_env or (lower.startswith(".env.") and not lower.endswith(EXAMPLES))
            inside = str((Path(place) / name).relative_to(copy))
            if name == ".git" or (is_env and not _is_elsewhere(copy, main, inside)):
                found.append(inside)
    return found


def _is_elsewhere(copy: Path, main: Path, name: str) -> bool:
    """Say whether the project's own folder surely has the same at the same place. Any doubt means no.

    A link counts only if it leads to the same from both places. Raises OSError if either
    cannot be read. _own_metadata compares what is not in the bytes.
    """
    here = copy / name
    there = main / name
    try:
        if not _is_in_place(main, there):
            return False
        ours = here.lstat()
        theirs = there.lstat()
        if stat.S_ISREG(ours.st_mode):
            return _is_same_file(here, there)
        if not stat.S_ISLNK(ours.st_mode) or not stat.S_ISLNK(theirs.st_mode):
            return False
        if os.readlink(here) != os.readlink(there):
            return False
        ours_leads_to = here.resolve(strict=True)
        theirs_leads_to = there.resolve(strict=True)
        root = copy.resolve()
        if not ours_leads_to.is_relative_to(root):
            return ours_leads_to == theirs_leads_to
        # Within the copy, as in node_modules/.bin. The project needs its own of the same.
        if theirs_leads_to != main.resolve() / ours_leads_to.relative_to(root):
            return False
        return _is_same_file(ours_leads_to, theirs_leads_to)
    except (FileNotFoundError, NotADirectoryError, RuntimeError):
        return False  # Such as a link that leads nowhere, or in a circle.


def _is_in_place(main: Path, there: Path) -> bool:
    """Say whether a path is in the project itself, and not behind a folder that is a link."""
    return there.parent.resolve(strict=True) == main.resolve() / there.parent.relative_to(main)


def _is_same_file(one: Path, other: Path) -> bool:
    """Say whether two are plain files, no links, with the same permissions and the same bytes."""
    about = one.lstat()
    about_other = other.lstat()
    if not stat.S_ISREG(about.st_mode) or about.st_mode != about_other.st_mode or about.st_size != about_other.st_size:
        return False
    # Not by filecmp, which remembers answers for as long as the daemon runs.
    with open(one, "rb") as first, open(other, "rb") as second:
        while True:
            part = first.read(CHUNK)
            if part != second.read(CHUNK):
                return False
            if not part:
                return True


def _is_compiled(file: Path) -> bool:
    """Say whether Python made this file from a source beside it, which is as it was then."""
    if file.is_symlink() or file.suffix != ".pyc" or file.parent.name != "__pycache__":
        return False
    by_pytest = OF_PYTEST.fullmatch(file.name)  # which Python does not know
    try:
        if by_pytest is not None:
            source = file.parent.parent / f"{by_pytest.group(1)}.py"
        else:
            source = Path(importlib.util.source_from_cache(str(file)))
        about = source.stat()
    except (ValueError, OSError):
        return False
    with open(file, "rb") as compiled:
        head = compiled.read(16)
    # Four bytes each: Python's version, how it is checked, and the source's time and size.
    made_from = (int(about.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little") + (about.st_size & 0xFFFFFFFF).to_bytes(4, "little")
    return head[4:] == bytes(4) + made_from


def _tip(main: Path, job: Job) -> str:
    """Return the last commit on a job's branch."""
    return run_git(main, ["rev-parse", "--verify", f"refs/heads/{job.branch}^{{commit}}"]).strip()


def _is_merged(main: Path, job: Job) -> bool:
    """Say whether all that is on a job's branch is on a branch of the person's own.

    Job.landed_at is no proof of it: somebody may have committed to the branch since.
    """
    tip = _tip(main, job)
    if tip == job.base_commit:
        return True  # Nothing was committed on it.
    return _is_taken_over(main, job.base_commit, tip)


def _is_taken_over(main: Path, base: str, tip: str) -> bool:
    """Say whether the changes from base to tip are on a branch of the person's own, in any commits."""
    if landing.is_on_own_branch(main, tip):
        return True
    compare = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z"]
    names = []
    for name in run_git(main, [*compare, base, tip]).split("\0"):
        if "\ufffd" in name:
            return False  # git could not find a name that is not text by what is left of it.
        if name:
            names.append(":(top,literal)" + name)
    if not names:
        return False
    refs = ["origin/HEAD"]
    # The person may have checked out the job's own commit, only to look at it.
    if landing.is_on_own_branch(main, "HEAD"):
        refs.insert(0, "HEAD")
    # After a squash, the same files may have been changed again.
    for ref in refs:
        try:
            if not run_git(main, [*compare, ref, tip, "--", *names]):
                return True
            since = ["rev-list", f"--max-count={MOST_COMMITS}", ref, "--not", base, "--", *names]
            for commit in run_git(main, since).split():
                if not run_git(main, [*compare, commit, tip, "--", *names]):
                    return True
        except GitError:
            continue  # Such as a project without a remote.
    return False


def _places_in_use() -> list[str]:
    """Return the folders the person's programs work in, the files they have open, and their arguments.

    An editor often works elsewhere, but was started with the folder's name or has a file open.
    """
    found = []
    for process in psutil.process_iter():
        for ask in (_folder_of, _words_of, _files_of):
            try:
                found += ask(process)
            except (psutil.Error, OSError, SystemError):
                continue  # It ended, or belongs to somebody else.
    return found


def _folder_of(process: psutil.Process) -> list[str]:
    return [process.cwd()]


def _words_of(process: psutil.Process) -> list[str]:
    return process.cmdline()


def _files_of(process: psutil.Process) -> list[str]:
    paths = []
    for file in process.open_files():
        paths.append(file.path)
    return paths
