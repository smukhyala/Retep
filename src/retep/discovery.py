"""Finds projects and their checkouts.

Repositories are recognised by reading git's own files, so no git process is started.
"""

import configparser
import os
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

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
        search.walk(root)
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


def project_for(path: Path, projects: list[Project]) -> Project | None:
    """Return the project whose checkout most closely contains path, or None."""
    path = path.resolve()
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
    for path in config.exclude:
        excluded = _resolve(path.expanduser())
        if excluded is None or project.path.is_relative_to(excluded):
            continue
        if folder.is_relative_to(excluded):
            return True
    return False


@dataclass
class _GitDirs:
    """Where one working folder keeps its git data."""

    own: Path
    common: Path  # shared by every checkout of the repository
    is_linked: bool


@dataclass
class _Repository:
    """The checkouts found so far for one git common directory."""

    main: Path | None = None
    worktrees: dict[Path, Path] = field(default_factory=dict)  # folder to its git directory


class _Search:
    def __init__(self, config: Config):
        self.roots = _resolve_all(config.roots)
        self.excluded = _resolve_all(config.exclude)
        self.extra = _resolve_all(config.extra)
        self.user_home = Path.home().resolve()
        self.repositories: dict[Path, _Repository] = {}
        self.folders: set[Path] = set()
        self.visited: set[Path] = set()

    def is_excluded(self, path: Path) -> bool:
        for excluded in self.excluded:
            if path.is_relative_to(excluded):
                return True
        return False

    def walk(self, root: Path) -> None:
        """Find the repositories and marked folders under one root."""
        # Each entry is a folder, its depth below a root, and whether a project contains it.
        waiting = [(root, 0, False)]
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
                git_dirs = self.git_dirs(folder)
                if git_dirs is not None:
                    self.add_repository(folder, git_dirs)
                    if git_dirs.is_linked:
                        continue
                    is_project = True
                elif not inside and _has_marker(entries):
                    self.folders.add(folder)
                    is_project = True

            if depth == MAX_DEPTH:
                continue
            for entry in entries:
                if entry.name not in SKIP_DIRS and entry.is_dir(follow_symlinks=False):
                    waiting.append((Path(entry.path), depth + 1, inside or is_project))

    def git_dirs(self, folder: Path) -> _GitDirs | None:
        """Read folder/.git. None means folder is not the top of a usable repository."""
        if folder == self.user_home:
            return None
        dot_git = folder / ".git"
        try:
            if dot_git.is_dir():
                if not (dot_git / "HEAD").is_file():
                    return None
                return _GitDirs(dot_git.resolve(), dot_git.resolve(), False)
            if not dot_git.is_file():
                return None
            text = dot_git.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir:"):
                return None
            own = (folder / text.removeprefix("gitdir:").strip()).resolve()
            if not (own / "HEAD").is_file():
                return None
            if own.parent.name != "worktrees":
                return _GitDirs(own, own, False)
            common = own.parent.parent
            if (own / "commondir").is_file():
                common = (own / (own / "commondir").read_text(encoding="utf-8").strip()).resolve()
        except (OSError, ValueError):
            return None
        # The home folder's repository does not make the folders under it repositories.
        if common == self.user_home / ".git":
            return None
        return _GitDirs(own, common, True)

    def add_repository(self, folder: Path, git_dirs: _GitDirs) -> None:
        repository = self.repositories.setdefault(git_dirs.common, _Repository())
        if not git_dirs.is_linked:
            repository.main = folder
            return
        repository.worktrees[folder] = git_dirs.own
        if repository.main is None:
            repository.main = _main_checkout(git_dirs.common)

    def add_extra(self, path: Path) -> None:
        """Add a path the user named. It is always a project."""
        if not _is_dir(path):
            return
        git_dirs = self.git_dirs(path)
        if git_dirs is None:
            self.folders.add(path)
        else:
            self.add_repository(path, git_dirs)

    def add_session_folder(self, folder: Path) -> None:
        """Add the project an agent session ran in, when the walk did not find it."""
        if folder in self.roots:
            return
        root = None
        for candidate in self.roots:
            if folder.is_relative_to(candidate):
                if root is None or candidate.is_relative_to(root):
                    root = candidate
        if root is None or self.is_excluded(folder) or not _is_dir(folder):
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

    def kept_repositories(self) -> dict[Path, _Repository]:
        """Return the repositories that count as projects."""
        kept = {}
        for common, repository in self.repositories.items():
            named = repository.main in self.extra
            for worktree in repository.worktrees:
                if worktree in self.extra:
                    named = True
            main = repository.main
            # The main checkout can lie outside the walk: excluded, or itself a root.
            if main is not None and not named:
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

    def results(self) -> list[FoundProject]:
        projects = []
        for common, repository in self.kept_repositories().items():
            checkouts = []
            if repository.main is not None:
                active = _git_activity(_main_git_dir(repository.main, common))
                checkouts.append(Checkout(repository.main, True, active))
            for folder in sorted(repository.worktrees):
                if folder != repository.main:
                    active = _git_activity(repository.worktrees[folder])
                    checkouts.append(Checkout(folder, False, active))
            # A bare repository has no main checkout, so its first worktree stands for it.
            path = checkouts[0].path
            projects.append(
                FoundProject(str(common), "git", path, _remote_hint(common), checkouts)
            )
        for folder in self.folders:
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
    """Resolve a path, or return None when it cannot be one, such as with a NUL byte."""
    try:
        return path.resolve()
    except (OSError, ValueError):
        return None


def _is_dir(path: Path) -> bool:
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


def _git_config(common: Path) -> configparser.ConfigParser:
    """Read a repository's config file. An unreadable one counts as empty."""
    parser = configparser.ConfigParser(
        strict=False, interpolation=None, allow_no_value=True, inline_comment_prefixes=("#", ";")
    )
    try:
        lines = (common / "config").read_text(encoding="utf-8").splitlines()
        stripped = []
        for line in lines:
            # configparser would read git's indented lines as continuations.
            stripped.append(line.strip())
        parser.read_string("\n".join(stripped))
    except (OSError, ValueError, configparser.Error):
        parser.clear()
    return parser


def _main_checkout(common: Path) -> Path | None:
    """Find the main checkout of a repository reached through one of its worktrees."""
    if common.name == ".git":
        main = common.parent
    else:
        # A submodule records its working folder; a bare repository has none.
        worktree = _git_config(common).get("core", "worktree", fallback=None)
        if not worktree:
            return None
        main = _resolve(common / worktree)
    if main is None or not _is_dir(main):
        return None
    return main


def _main_git_dir(main: Path, common: Path) -> Path:
    if _is_dir(main / ".git"):
        return main / ".git"
    return common


def _remote_hint(common: Path) -> str | None:
    """Return origin's address, or the first remote's, without any user name or password."""
    parser = _git_config(common)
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


def _git_activity(git_dir: Path) -> float:
    newest = 0.0
    for name in ["HEAD", "index", "logs/HEAD"]:
        newest = max(newest, _modified(git_dir / name))
    return newest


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
