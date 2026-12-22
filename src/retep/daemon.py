"""The background service: routes, private socket and refresh loop.

Routes, all JSON. This is the contract between daemon, client and commands:

    GET  /health            {"ok": true, "pid": int}
    GET  /status            status.to_dict(StatusView)
    POST /refresh           waits, joining a run in progress; returns the same as GET /status
    GET  /projects          {"projects": [{"id", "name", "kind", "path", "missing", "checkouts"}]}
                            where checkouts is a count
    POST /projects          body {"path"}; saves it to Config.extra, refreshes, returns GET /projects
    POST /projects/relink   body {"name", "path"}; returns GET /projects
    POST /explain           {"statements": [{"text", "fact_ids"}], "error": str | null}

A request that cannot be done answers 400 with {"detail": "<one line to show>"}.
"""

from fastapi import FastAPI

from retep.config import Config
from retep.store import Store


def create_app(store: Store, config: Config) -> FastAPI:
    """Build the application around an open store."""
    raise NotImplementedError


def serve() -> None:
    """Run the daemon on the private socket until it is stopped."""
    raise NotImplementedError
