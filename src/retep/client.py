"""The only way the CLI reaches the daemon."""


class DaemonUnavailable(Exception):
    """The daemon is not running or does not answer."""


class RequestFailed(Exception):
    """The daemon answered with an error. The message is its "detail" line."""


class Client:
    """Sends requests over the socket at paths.socket_path()."""

    def get(self, path: str) -> dict:
        """Send a GET request and return the JSON answer."""
        raise NotImplementedError

    def post(self, path: str, body: dict | None = None, timeout: float = 120) -> dict:
        """Send a POST request and return the JSON answer."""
        raise NotImplementedError
