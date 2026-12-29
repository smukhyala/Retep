"""Which Python uv should use. An Intel uv on Apple Silicon picks Intel Python by itself."""

import functools
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

# How a 64-bit Mac program for an Intel processor begins: its magic number, then the processor.
INTEL_PROGRAM = bytes.fromhex("cffaedfe07000001")
ANY_VERSION = "cpython-macos-aarch64"
# What a project says of its Python goes into the environment, so nothing but these passes.
# Not \d, which also matches the digits of other scripts.
VERSION = r"[0-9]+(\.[0-9]+){0,2}"
CLAUSE = rf"(~=|==|!=|<=|>=|<|>) *{VERSION}(\.\*|(a|b|rc)[0-9]+)?"
# Without ".*" this is one release, 3.13.0, but a request to uv would take it for all of 3.13.
ONE_SHORT = r"== *[0-9]+(\.[0-9]+)?"
REQUIREMENT = rf" *{CLAUSE}( *, *{CLAUSE})* *"
MAX_PIN = 100  # characters of .python-version that are read
MAX_REQUIREMENT = 100  # characters
MAX_PROJECT_FILE = 1_000_000  # bytes of pyproject.toml. A larger one is not read


def is_intel_only(program: Path) -> bool:
    """Say whether this program runs on Intel processors and no others."""
    try:
        with program.open("rb") as opened:
            return opened.read(len(INTEL_PROGRAM)) == INTEL_PROGRAM
    except OSError:
        return False


@functools.cache
def _is_apple_silicon() -> bool:
    """Ask the system. Under an Intel Python, platform.machine() names the wrong processor."""
    try:
        answer = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return answer.stdout.strip() == "1"


def intel_uv() -> Path | None:
    """Return uv if it is an Intel program on a Mac with Apple Silicon."""
    found = shutil.which("uv")
    if found is None or not is_intel_only(Path(found)) or not _is_apple_silicon():
        return None
    return Path(found)


def uv_python(folder: Path) -> str | None:
    """Return what UV_PYTHON should be for the project in folder, or None to leave uv alone."""
    if intel_uv() is None:
        return None
    pin = folder / ".python-version"
    # UV_PYTHON overrides what the project says, so the version it wants must be part of it.
    if not pin.is_file():
        return _by_requirement(folder / "pyproject.toml")
    try:
        with pin.open(encoding="utf-8") as opened:
            version = opened.read(MAX_PIN).strip()
    except (OSError, UnicodeDecodeError):
        return None
    # Another Python than CPython, or several versions: uv knows best what was meant.
    if re.fullmatch(VERSION, version) is None:
        return None
    return f"cpython-{version}-macos-aarch64"


def _by_requirement(file: Path) -> str | None:
    """Return a request for the versions that requires-python allows, or None to leave uv alone.

    Without them, uv would take the first Apple Silicon Python there is, and then refuse it.
    """
    if not file.is_file():
        return ANY_VERSION
    try:
        with file.open("rb") as opened:
            content = opened.read(MAX_PROJECT_FILE + 1)
        if len(content) > MAX_PROJECT_FILE:
            return None
        project = tomllib.loads(content.decode("utf-8")).get("project", {})
    # A file can also be nested too deeply.
    except (OSError, ValueError, RecursionError):
        return None
    if type(project) is not dict:
        return None
    if "requires-python" not in project:
        return ANY_VERSION
    required = project["requires-python"]
    if type(required) is not str or len(required) > MAX_REQUIREMENT:
        return None
    if re.fullmatch(REQUIREMENT, required) is None:
        return None
    for clause in required.split(","):
        if re.fullmatch(ONE_SHORT, clause.strip()) is not None:
            return None
    return f"cpython-{required.replace(' ', '')}-macos-aarch64"
