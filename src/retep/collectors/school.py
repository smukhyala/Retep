"""Courses and recent documents in the person's school folder. Only names and dates are read.

The folder holds one folder per term, such as Fall2026, with a folder per course in it. What
else is there, such as applications or health records, is not a term and is never looked at.
"""

import os
import re
import stat
from pathlib import Path

from retep.collectors.base import Context, MachineCollector, register
from retep.models import Fact

TERM = re.compile(r"(winter|spring|summer|fall)[ _-]?(20\d\d)", re.IGNORECASE)
SEASONS = ("winter", "spring", "summer", "fall")
DOCUMENTS = {
    ".pdf", ".doc", ".docx", ".pages", ".ppt", ".pptx", ".key", ".xls", ".xlsx", ".numbers",
    ".csv", ".txt", ".md", ".tex", ".rtf", ".ipynb", ".py", ".java", ".c", ".r", ".sql", ".scm",
}
SKIPPED = {"node_modules", "venv", "env", "__pycache__", "build", "dist", "target", "out", "lib"}
FILE_TERMS = 2  # of so many terms, the newest, documents are listed
MAX_FILES = 100
MAX_ENTRIES = 20_000


def terms(folder: Path) -> list[Path]:
    """Return the term folders in the school folder, newest first."""

    def order(path: Path) -> tuple[int, int]:
        season, year = TERM.fullmatch(path.name).groups()
        return int(year), SEASONS.index(season.lower())

    found = []
    for path in folder.iterdir():
        if TERM.fullmatch(path.name) and path.is_dir() and not path.is_symlink():
            found.append(path)
    return sorted(found, key=order, reverse=True)


class SchoolCollector(MachineCollector):
    """Collects these facts:

    school.course  term, course, files, last_changed; course is "" for files beside the courses
    school.file    term, course, path below the school folder, at: the newest documents
    """

    name = "school"

    def collect(self, context: Context) -> list[Fact]:
        """Walk the term folders."""
        folder = context.config.school
        if folder is None:
            return []
        try:
            return self._read(folder, context.now)
        except OSError as error:
            raise ValueError(
                f"{folder} cannot be read ({error.strerror}). If it moved: retep connect school <folder>"
            ) from None

    def _read(self, folder: Path, now: float) -> list[Fact]:
        self._left = MAX_ENTRIES
        courses = []
        files = []
        terms_with_files = 0
        for term in terms(folder):
            by_course = {}
            self._walk(term, term, by_course)
            terms_with_files += bool(by_course)
            for course in sorted(by_course):
                documents = by_course[course]
                newest = max(documents)[0]
                courses.append(
                    {"term": term.name, "course": course, "files": len(documents), "last_changed": newest}
                )
                if terms_with_files <= FILE_TERMS:
                    for at, path in documents:
                        where = str(path.relative_to(folder))
                        files.append({"term": term.name, "course": course, "path": where, "at": at})

        def when(file: dict) -> float:
            return file["at"]

        files.sort(key=when, reverse=True)
        facts = []
        for kind, values in (("school.course", courses), ("school.file", files[:MAX_FILES])):
            for number, value in enumerate(values):
                fact_id = f"{kind}:machine:{number}"
                facts.append(Fact(fact_id, None, self.name, kind, value, str(folder), now))
        return facts

    def _walk(self, folder: Path, term: Path, by_course: dict[str, list[tuple[float, Path]]]) -> None:
        with os.scandir(folder) as entries:
            for entry in entries:
                self._left -= 1
                if self._left < 0:
                    return
                if entry.name.startswith((".", "~$")):
                    continue
                path = Path(entry.path)
                # A document of Pages and the like can be a folder.
                is_document = path.suffix.lower() in DOCUMENTS
                try:
                    status = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(status.st_mode) and not is_document:
                        if entry.name.lower() not in SKIPPED:
                            self._walk(path, term, by_course)
                    elif is_document and not stat.S_ISLNK(status.st_mode):
                        parts = path.relative_to(term).parts
                        course = parts[0] if len(parts) > 1 else ""
                        by_course.setdefault(course, []).append((status.st_mtime, path))
                except OSError:
                    continue  # It went away, or may not be read. The rest still counts.


register(SchoolCollector())
