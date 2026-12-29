"""The client against a small stand-in server on a real Unix socket."""

import json
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

from retep import client, paths
from retep.client import Client, DaemonUnavailable, NoAnswer, RequestFailed


class FakeServer(socketserver.ThreadingUnixStreamServer):
    """Answers every request with one prepared reply and records the requests."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(str(paths.socket_path()), Handler)
        self.status = 200
        self.reply = b'{"ok": true}'
        self.delay = 0.0
        self.requests = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.answer()

    def do_POST(self) -> None:
        self.answer()

    def answer(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append((self.command, self.path, body))
        time.sleep(self.server.delay)
        self.send_response(self.server.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(self.server.reply)))
        self.end_headers()
        self.wfile.write(self.server.reply)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server(short_home):
    running = FakeServer()
    thread = threading.Thread(target=running.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield running
    running.shutdown()
    running.server_close()


def test_client_without_daemon_raises_unavailable(short_home):
    with pytest.raises(DaemonUnavailable):
        Client().get("/health")
    with pytest.raises(DaemonUnavailable):
        Client().post("/refresh")


def test_stale_socket_raises_unavailable(short_home):
    left_behind = socket.socket(socket.AF_UNIX)
    left_behind.bind(str(paths.socket_path()))
    left_behind.close()
    assert paths.socket_path().exists()

    with pytest.raises(DaemonUnavailable):
        Client().get("/health")
    with pytest.raises(DaemonUnavailable):
        Client().post("/refresh")


def test_a_route_the_daemon_does_not_have_is_told_from_a_refusal(server):
    server.reply = b'{"detail": "Not Found"}'
    server.status = 404
    with pytest.raises(client.NoRoute):
        Client().get("/projects/start?name=app")
    server.status = 400
    with pytest.raises(RequestFailed) as refused:
        Client().get("/projects/start?name=app")
    assert type(refused.value) is RequestFailed


def test_get_returns_the_answer(server):
    assert Client().get("/health") == {"ok": True}
    assert server.requests == [("GET", "/health", b"")]


def test_post_sends_the_body_as_json(server):
    Client().post("/projects", {"path": "/tmp/x"})
    Client().post("/refresh")

    method, path, body = server.requests[0]
    assert (method, path) == ("POST", "/projects")
    assert json.loads(body) == {"path": "/tmp/x"}
    assert server.requests[1] == ("POST", "/refresh", b"")


def test_server_error_response_carries_the_detail_line(server):
    server.status = 400
    server.reply = b'{"detail": "No project is named x."}'

    with pytest.raises(RequestFailed) as caught:
        Client().post("/projects/relink", {"name": "x", "path": "/tmp/x"})

    assert str(caught.value) == "No project is named x."


@pytest.mark.parametrize(
    "status, reply",
    [
        (500, b"Internal Server Error"),
        (422, b'{"detail": [{"msg": "Field required"}]}'),
        (404, b"[]"),
        (200, b"not json"),
    ],
)
def test_unexpected_answer_is_a_one_line_failure(server, status, reply):
    server.status = status
    server.reply = reply

    with pytest.raises(RequestFailed) as caught:
        Client().get("/status")

    message = str(caught.value)
    assert str(status) in message
    assert "\n" not in message


def test_daemon_that_does_not_answer_in_time_is_unavailable(server):
    server.delay = 0.5

    with pytest.raises(DaemonUnavailable):
        Client().post("/refresh", timeout=0.05)


def test_no_answer_is_told_from_no_daemon(server, short_home):
    server.delay = 0.5
    with pytest.raises(NoAnswer):
        Client().post("/jobs", timeout=0.05)
    paths.socket_path().unlink()
    with pytest.raises(DaemonUnavailable) as caught:
        Client().post("/jobs")
    assert type(caught.value) is DaemonUnavailable
