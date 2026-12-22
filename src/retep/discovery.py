"""Finds projects and their checkouts.

Repositories are recognised by reading git's own files. Git itself is started only to ask
a repository whether it ignores the repositories inside its checkouts.
"""

import configparser
import os
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from retep import gitio, paths
from retep.config import Config
from retep.models import Checkout, FoundProject, Project
from retep.redact import redact

SKIP_DIRS = frozenset(
    [
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "site-packages",
        ".next",
        "build",
        "dist",
        "target",
        "Pods",
    ]
)
MARKERS = [
    "README*",
    "AGENTS.md",
    "CLAUDE.md",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
]
MAX_DEPTH = 7


def discover(config: Config, session_dirs: list[Path]) -> list[FoundProject]:
    """Return every project under the roots, plus config.extra paths and session folders."""
    search = _Search(config)
    for root in sorted(search.roots):
        search.walk(root, 0, False)
    search.walk_moved()
    for path in sorted(search.extra):
        search.add_extra(path)
    resolved = []
    for folder in session_dirs:
        path = _resolve(folder)
        if path is not None:
            resolved.append(path)
    # Parents come first, so a session folder inside another is not a second project.
    for folder in sorted(resolved):
        search.add_session_folder(folder)
    return search.results()


def unreadable_roots(config: Config) -> list[Path]:
    """Return the approved roots that cannot be listed, or are not there."""
    result = []
    for root in sorted(_resolve_all(config.roots)):
        if _entries(root) is None:
            result.append(root)
    return result


def unreadable_folder(path: Path, config: Config) -> Path | None:
    """Return the topmost folder that keeps discovery from looking at a project's path.

    None means that nothing does, that the path is gone, or that it is no longer approved.
    """
    if _is_absent(path):
        return None
    path = paths.true_path(path)
    top = None
    for root in _resolve_all(config.roots):
        if path.is_relative_to(root):
            if top is None or root.is_relative_to(top):
                top = root
    for excluded in _resolve_all(config.exclude):
        if path.is_relative_to(excluded):
            top = None
    if top is None:
        if path not in _resolve_all(config.extra):
            return None
        top = path
    result = None
    for folder in [path, *path.parents]:
        if _entries(folder) is None:
            result = folder
        if folder == top:
            break
    return result


def project_for(path: Path, projects: list[Project]) -> Project | None:
    """Return the project whose checkout most closely contains path, or None."""
    path = paths.true_path(path)
    best = None
    best_depth = 0
    for project in projects:
        for checkout in project.checkouts:
            depth = len(checkout.path.parts)
            if depth > best_depth and path.is_relative_to(checkout.path):
                best = project
                best_depth = depth
    return best


def is_excluded(folder: Path, project: Project, config: Config) -> bool:
    """Say whether folder is in an excluded part of its project.

    An exclusion around the whole project does not count: the user added that project by name.
    """
    folder = paths.true_path(folder)
    for path in config.exclude:
        excluded = _resolve(path.expanduser())
        if excluded is None or paths.is_inside(project.path, excluded):
            continue
        # A deleted folder has no spelling on disk to compare.
        if paths.is_inside(folder, excluded):
            return True
    return False


@dataclass
class _GitDirs:
    """Where one working folder keeps its git data."""

    own: Path
    common: Path  # shared by every checkout of the repository
    is_linked: bool
    is_bare: bool = False  # a bare repository's folder holds worktrees but is not one
    is_moved: bool = False  # the repository has it on record at a place that is gone


@dataclass
class _Repository:
    """The checkouts found so far for one git common directory."""

    main: Path | None = None
    worktrees: dict[Path, Path] = field(default_factory=dict)  # folder to its git directory

    def location(self, common: Path) -> Path:
        """Return the main checkout, or else the folder that holds the git data."""
        if self.main is not None:
            return self.main
        if common.name == ".git":
            return common.parent
        return common

    def is_within(self, folder: Path) -> bool:
        """Say whether every known worktree lies in folder. One elsewhere is in use there."""
        for worktree in self.worktrees:
            if not worktree.is_relative_to(folder):
                return False
        return True

    def has_checkout(self) -> bool:
        """A bare repository without worktrees has none."""
        return self.main is not None or bool(self.worktrees)


class _Search:
    def __init__(self, config: Config):
        self.roots = _resolve_all(config.roots)
        self.excluded = _resolve_all(config.exclude)
        self.extra = _resolve_all(config.extra)
        self.user_home = paths.true_path(Path.home())
        self.repositories: dict[Path, _Repository] = {}
        self.folders: set[Path] = set()
        self.visited: set[Path] = set()
        self.walked: set[Path] = set()  # approved common directories the walk came to
        # Moved worktrees whose repository the walk has not come to, as arguments of walk.
        self.moved: list[tuple[Path, int, bool]] = []
        self.settled: set[Path] = set()  # moved worktrees that need not wait any longer

    def is_excluded(self, path: Path) -> bool:
        for excluded in self.excluded:
            if path.is_relative_to(excluded):
                return True
        return False

    def is_approved(self, path: Path) -> bool:
        """Say whether path is under a root and not excluded."""
        for root in self.roots:
            if path.is_relative_to(root):
                return not self.is_excluded(path)
        return False

    def has_root_between(self, folder: Path, path: Path) -> bool:
        """Say whether path is under a root that lies below folder."""
        for root in self.roots:
            if root != folder and root.is_relative_to(folder) and path.is_relative_to(root):
                return True
        return False

    def walk(self, start: Path, start_depth: int, start_inside: bool) -> None:
        """Find the repositories and marked folders in a folder."""
        # Each entry is a folder, its depth below a root, and whether a project contains it.
        waiting = [(start, start_depth, start_inside)]
        while waiting:
            folder, depth, inside = waiting.pop()
            if folder in self.roots:
                depth = 0
            if folder in self.visited or self.is_excluded(folder):
                continue
            entries = _entries(folder)
            if entries is None:
                continue
            self.visited.add(folder)

            is_project = folder in self.extra and folder not in self.roots
            # A root is never a project, so its own .git and markers are not looked at.
            if folder not in self.roots:
                git_dirs = self.read_git_dirs(folder)
                if git_dirs is not None and not self.is_accepted(git_dirs):
                    if folder not in self.settled:
                        self.moved.append((folder, depth, inside))
                        continue
                    git_dirs = None
                if git_dirs is not None:
                    self.add_repository(folder, git_dirs)
                    if git_dirs.is_linked:
                        continue
                    if self.is_approved(git_dirs.common):
                        self.walked.add(git_dirs.common)
                    is_project = not git_dirs.is_bare
                elif not inside and _has_marker(entries):
                    self.folders.add(folder)
                    is_project = True

            if depth == MAX_DEPTH:
                continue
            for entry in entries:
                if entry.name not in SKIP_DIRS and entry.is_dir(follow_symlinks=False):
                    waiting.append((Path(entry.path), depth + 1, inside or is_project))

    def walk_moved(self) -> None:
        """Settle the moved worktrees, now that every repository under the roots is known."""
        while self.moved:
            waiting = self.moved
            self.moved = []
            for folder, depth, inside in waiting:
                self.settled.add(folder)
                self.visited.discard(folder)
                self.walk(folder, depth, inside)

    def is_accepted(self, git_dirs: _GitDirs) -> bool:
        """A moved worktree has only its own word, so its repository must be approved too."""
        return not git_dirs.is_moved or git_dirs.common in self.walked

    def git_dirs(self, folder: Path) -> _GitDirs | None:
        """Read folder/.git. None means folder is not the top of a usable repository."""
        git_dirs = self.read_git_dirs(folder)
        if git_dirs is None or not self.is_accepted(git_dirs):
            return None
        return git_dirs

    def read_git_dirs(self, folder: Path) -> _GitDirs | None:
        """Like git_dirs, but also return a moved worktree that is not accepted."""
        if folder == self.user_home:
            return None
        dot_git = folder / ".git"
        try:
            if dot_git.is_dir():
                own = paths.true_path(dot_git)
            elif dot_git.is_file():
                text = dot_git.read_text(encoding="utf-8").strip()
                if not text.startswith("gitdir:"):
                    return None
                own = paths.true_path(folder / text.removeprefix("gitdir:").strip())
            else:
                return None
            if not (own / "HEAD").is_file():
                return None
            common = own
            is_moved = False
            is_linked = os.path.lexists(own / "commondir")
            if is_linked:
                text = (own / "commondir").read_text(encoding="utf-8").strip()
                common = paths.true_path(own / text)
                recorded = _recorded_folder(own, common)
                if recorded is None:
                    return None
                if not is_same(recorded, folder):
                    if not _is_absent(recorded):
                        return None
                    is_moved = True
        except (OSError, ValueError):
            return None
        # The home folder's repository does not make the folders under it repositories.
        if is_same(common, self.user_home / ".git"):
            return None
        return _GitDirs(own, common, is_linked, not is_linked and _is_bare(common), is_moved)

    def add_repository(self, folder: Path, git_dirs: _GitDirs) -> None:
        repository = self.repositories.setdefault(git_dirs.common, _Repository())
        if git_dirs.is_bare:
            return
        if not git_dirs.is_linked:
            repository.main = folder
            return
        repository.worktrees[folder] = git_dirs.own
        if repository.main is None:
            repository.main = self.main_checkout(git_dirs.common)

    def main_checkout(self, common: Path) -> Path | None:
        """Find the main checkout of a repository reached through one of its worktrees."""
        if _is_bare(common):
            return None
        if common.name == ".git":
            main = common.parent
        else:
            # A submodule records its working folder.
            worktree = _git_config(common / "config").get("core", "worktree", fallback=None)
            if not worktree:
                return None
            main = _resolve(common / worktree)
        # The record may be wrong or made up, so the folder must name this repository too.
        if main is None or self.user_home.is_relative_to(main):
            return None
        git_dirs = self.git_dirs(main)
        if git_dirs is None or git_dirs.common != common:
            return None
        return main

    def add_extra(self, path: Path) -> None:
        """Add a path the user named. It is always a project."""
        if not is_dir(path):
            return
        git_dirs = self.git_dirs(path)
        if git_dirs is not None:
            self.add_repository(path, git_dirs)
            if self.repositories[git_dirs.common].has_checkout():
                return
        self.folders.add(path)

    def add_session_folder(self, folder: Path) -> None:
        """Add the project an agent session ran in, when the walk did not find it."""
        if folder in self.roots:
            return
        root = None
        for candidate in self.roots:
            if folder.is_relative_to(candidate):
                if root is None or candidate.is_relative_to(root):
                    root = candidate
        if root is None or self.is_excluded(folder) or not is_dir(folder):
            return
        if not SKIP_DIRS.isdisjoint(folder.relative_to(root).parts):
            return

        # The repository may lie deeper than the walk goes.
        current = folder
        while current != root:
            git_dirs = self.git_dirs(current)
            if git_dirs is not None:
                self.add_repository(current, git_dirs)
                return
            current = current.parent

        known = self.project_folders()
        for path in known:
            if folder.is_relative_to(path) or path.is_relative_to(folder):
                return
        self.folders.add(folder)

    def is_named(self, common: Path, repository: _Repository) -> bool:
        """Say whether the user added this repository by name."""
        if repository.location(common) in self.extra:
            return True
        return not self.extra.isdisjoint(repository.worktrees)

    def named_repositories(self) -> set[Path]:
        """Return the places of bare repositories that are projects through their worktrees.

        The user may add such a place by name before one of its worktrees is found. It is
        not a folder project too.
        """
        result = set()
        for common, repository in self.kept_repositories().items():
            if repository.main is None:
                result.add(repository.location(common))
        return result

    def kept_repositories(self) -> dict[Path, _Repository]:
        """Return the repositories that may be projects, including downloads."""
        kept = {}
        for common, repository in self.repositories.items():
            if not repository.has_checkout():
                continue
            main = repository.main
            # The main checkout can lie outside the walk: excluded, or itself a root.
            if main is not None and not self.is_named(common, repository):
                if main in self.roots or self.is_excluded(main):
                    continue
            kept[common] = repository
        return kept

    def project_folders(self) -> list[Path]:
        """Return every working folder that belongs to a project."""
        result = list(self.folders)
        for repository in self.kept_repositories().values():
            if repository.main is not None:
                result.append(repository.main)
            result.extend(repository.worktrees)
        return result

    def without_downloads(
        self, repositories: dict[Path, _Repository]
    ) -> dict[Path, _Repository]:
        """Leave out each repository that lies in another one's checkout and is ignored there."""
        owners = {}  # checkout folder to the repository it belongs to
        for common, repository in repositories.items():
            if repository.main is not None:
                owners[repository.main] = common
            for folder in repository.worktrees:
                owners[folder] = common

        outer = {}  # nested repository to the one around it
        nested = {}  # checkout folder to the repositories in it, by relative path
        for common, repository in repositories.items():
            if self.is_named(common, repository):
                continue
            location = repository.location(common)
            for parent in location.parents:
                # The user approved this root by name, whatever is ignored above it.
                if self.has_root_between(parent, location):
                    break
                if owners.get(parent, common) != common:
                    outer[common] = owners[parent]
                    name = str(location.relative_to(parent))
                    nested.setdefault(parent, {})[name] = common
                    break

        downloads = {}  # repository to the checkout that ignores it
        for folder, names in nested.items():
            try:
                ignored = gitio.ignored(folder, list(names))
            except gitio.GitError:
                # Showing a download is better than hiding a project.
                continue
            for name in ignored:
                common = names.get(name)
                if common is not None and repositories[common].is_within(folder):
                    downloads[common] = folder
        # What lies in a download came with it.
        before = -1
        while len(downloads) != before:
            before = len(downloads)
            for common, around in outer.items():
                if common not in downloads and around in downloads:
                    if repositories[common].is_within(downloads[around]):
                        downloads[common] = downloads[around]

        kept = {}
        for common, repository in repositories.items():
            if common not in downloads:
                kept[common] = repository
        return kept

    def results(self) -> list[FoundProject]:
        projects = []
        for common, repository in self.without_downloads(self.kept_repositories()).items():
            checkouts = []
            if repository.main is not None:
                checkouts.append(_git_checkout(repository.main, True, common))
            for folder in sorted(repository.worktrees):
                if folder != repository.main:
                    checkouts.append(_git_checkout(folder, False, repository.worktrees[folder]))
            # A bare repository has no main checkout, so its first worktree stands for it.
            path = checkouts[0].path
            projects.append(
                FoundProject(str(common), "git", path, _remote_hint(common), checkouts)
            )
        for folder in self.folders - self.named_repositories():
            checkout = Checkout(folder, True, _folder_activity(folder))
            projects.append(FoundProject(str(folder), "folder", folder, None, [checkout]))
        projects.sort(key=lambda project: project.path)
        return projects


def _resolve_all(paths: list[Path]) -> set[Path]:
    result = set()
    for path in paths:
        resolved = _resolve(path.expanduser())
        if resolved is not None:
            result.add(resolved)
    return result


def _resolve(path: Path) -> Path | None:
    """Return a path's true path, or None when it cannot be one, such as with a NUL byte."""
    try:
        return paths.true_path(path)
    except (OSError, ValueError):
        return None


def is_dir(path: Path) -> bool:
    """Like Path.is_dir, but a path that may not be looked at is not a folder."""
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def _entries(folder: Path) -> list[os.DirEntry] | None:
    """List a folder, or return None when it is missing or may not be read."""
    try:
        with os.scandir(folder) as listing:
            return list(listing)
    except OSError:
        return None


def _has_marker(entries: list[os.DirEntry]) -> bool:
    for entry in entries:
        if entry.is_dir(follow_symlinks=False):
            continue
        for marker in MARKERS:
            if fnmatchcase(entry.name, marker):
                return True
    return False


def is_same(first: Path, second: Path) -> bool:
    """Say whether two paths lead to one place, whatever links or letter case they use."""
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def _is_absent(path: Path) -> bool:
    """Say whether nothing is at path. One that may not be looked at is not absent."""
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    return False


def _recorded_folder(own: Path, common: Path) -> Path | None:
    """Return where the repository at common has the linked worktree of own on record.

    A .git file can name any place, so the repository's own record must agree with it.
    """
    if not (common / "HEAD").is_file() or not (common / "objects").is_dir():
        return None
    if not is_same(own.parent, common / "worktrees"):
        return None
    recorded = own / (own / "gitdir").read_text(encoding="utf-8").strip()
    if recorded.name != ".git":
        return None
    return recorded.parent


def _git_config(file: Path) -> configparser.ConfigParser:
    """Read a git configuration file. An unreadable one counts as empty."""
    parser = configparser.ConfigParser(
        strict=False, interpolation=None, allow_no_value=True, inline_comment_prefixes=("#", ";")
    )
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
        stripped = []
        for line in lines:
            # configparser would read git's indented lines as continuations.
            stripped.append(line.strip())
        parser.read_string("\n".join(stripped))
    except (OSError, ValueError, configparser.Error):
        parser.clear()
    return parser


def _is_bare(common: Path) -> bool:
    # Git moves the setting to the second file when worktrees have settings of their own.
    for name in ["config", "config.worktree"]:
        parser = _git_config(common / name)
        if parser.has_option("core", "bare"):
            value = parser.get("core", "bare")
            # A name without a value means true.
            if value is None or value.lower() in ("true", "yes", "on", "1"):
                return True
    return False


def _remote_hint(common: Path) -> str | None:
    """Return origin's address, or the first remote's, without any user name or password."""
    parser = _git_config(common / "config")
    url = parser.get('remote "origin"', "url", fallback=None)
    if not url:
        for section in parser.sections():
            if section.startswith("remote "):
                url = parser.get(section, "url", fallback=None)
                break
    if not url:
        return None
    scheme, separator, rest = url.partition("://")
    if separator and scheme in ("http", "https"):
        host, slash, path = rest.partition("/")
        url = scheme + separator + host.rpartition("@")[2] + slash + path
    return redact(url)


def _modified(path: Path) -> float:
    try:
        return path.lstat().st_mtime
    except OSError:
        return 0.0


def _git_checkout(folder: Path, is_main: bool, git_dir: Path) -> Checkout:
    """Describe a checkout. Commits and branch changes are work.

    A changed index is only activity, because git status alone can rewrite it.
    """
    work = max(_modified(git_dir / "HEAD"), _modified(git_dir / "logs" / "HEAD"))
    return Checkout(folder, is_main, max(work, _modified(git_dir / "index")), work)


def _folder_activity(folder: Path) -> float:
    """A folder was last active when it, or a file directly in it, last changed."""
    newest = _modified(folder)
    entries = _entries(folder)
    if entries is None:
        return newest
    for entry in entries:
        if entry.name != ".DS_Store" and entry.is_file(follow_symlinks=False):
            newest = max(newest, _modified(Path(entry.path)))
    return newest
