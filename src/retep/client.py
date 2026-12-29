"""The only way the CLI reaches the daemon."""

import httpx

from retep import paths

GET_TIMEOUT = 10.0
OPEN_TIMEOUT = 45.0  # for what the daemon has to ask an account for: a sign-in, then the thing itself


class DaemonUnavailable(Exception):
    """The daemon is not running or does not answer."""


class NoAnswer(DaemonUnavailable):
    """The daemon got the request, or may have, but no answer came. It may have done the work."""


class RequestFailed(Exception):
    """The daemon answered with an error. The message is its "detail" line."""


class NoRoute(RequestFailed):
    """The daemon does not know what it was asked for, so it runs an older version of Retep."""


class Client:
    """Sends requests over the socket at paths.socket_path()."""

    def get(self, path: str, timeout: float = GET_TIMEOUT) -> dict:
        """Send a GET request and return the JSON answer."""
        return self._send("GET", path, None, timeout)

    def post(self, path: str, body: dict | None = None, timeout: float = 120) -> dict:
        """Send a POST request and return the JSON answer."""
        return self._send("POST", path, body, timeout)

    def _send(self, method: str, path: str, body: dict | None, timeout: float) -> dict:
        transport = httpx.HTTPTransport(uds=str(paths.socket_path()))
        # The host name is never looked up: the transport only opens the socket.
        with httpx.Client(transport=transport, base_url="http://retep") as connection:
            try:
                response = connection.request(method, path, json=body, timeout=timeout)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                raise DaemonUnavailable("The Retep daemon is not running.") from error
            except httpx.TransportError as error:
                raise NoAnswer("The Retep daemon did not answer.") from error
        return _read(response)


def _read(response: httpx.Response) -> dict:
    """Return the JSON object of a successful answer, or raise RequestFailed."""
    try:
        data = response.json()
    except ValueError:
        data = None
    # Retep's own routes never answer so.
    failure = NoRoute if response.status_code == 404 else RequestFailed
    if type(data) is dict:
        if response.is_success:
            return data
        detail = data.get("detail")
        if type(detail) is str:
            raise failure(detail)
    raise failure(
        f"The Retep daemon gave an unexpected answer (HTTP {response.status_code})."
    )
