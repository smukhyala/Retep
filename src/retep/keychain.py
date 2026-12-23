"""Keeps secrets in the Mac's login Keychain, and nowhere else.

Agents cannot get at them: their sandbox cannot read the Keychain's file. A setup command
has no sandbox and could, like any program the person runs.
"""

import re
import subprocess

SERVICE = "Retep"
TIMEOUT = 30
NOT_FOUND = 44  # what `security` exits with


class KeychainError(Exception):
    """The Keychain cannot be used. The message is one line, and never holds the secret."""


def save(name: str, secret: str) -> None:
    """Store a secret under a name, replacing an earlier one."""
    # Both go into a line that `security` parses, so nothing in them may have a meaning there.
    if re.fullmatch(r"[\w.:@+-]+", name, re.ASCII) is None:
        raise ValueError(f"{name} cannot name a secret.")
    if re.fullmatch(r"[\w~.+/=-]+", secret, re.ASCII) is None:
        raise ValueError("The token has characters that no token has. Copy it again.")
    # Through stdin: every program on the Mac can see another's command line.
    _run(["-i"], f"add-generic-password -U -s {SERVICE} -a {name} -w {secret}\n")
    # In this mode `security` does not say that a command failed.
    if load(name) != secret:
        raise KeychainError("The Keychain did not keep the token. Is it locked?")


def load(name: str) -> str | None:
    """Return a secret, or None when there is none."""
    result = _run(["find-generic-password", "-s", SERVICE, "-a", name, "-w"])
    if result.returncode == NOT_FOUND:
        return None
    if result.returncode != 0:
        raise KeychainError("The Keychain cannot be read. Is it locked?")
    return result.stdout.strip()


def delete(name: str) -> None:
    """Remove a secret, if it is there."""
    result = _run(["delete-generic-password", "-s", SERVICE, "-a", name])
    if result.returncode not in (0, NOT_FOUND):
        raise KeychainError("The Keychain would not remove the token. Is it locked?")


def _run(args: list[str], text: str = "") -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["/usr/bin/security", *args],
            input=text,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        # The error's own text could hold what was sent.
        raise KeychainError("The Keychain did not answer.") from None
