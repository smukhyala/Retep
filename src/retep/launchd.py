"""Installs and removes the launchd user service."""


def plist() -> bytes:
    """Return the service definition."""
    raise NotImplementedError


def install() -> None:
    """Write the service definition and start the service."""
    raise NotImplementedError


def uninstall() -> None:
    """Stop the service and remove its definition."""
    raise NotImplementedError
