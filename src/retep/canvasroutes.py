"""The daemon's routes for Canvas, all JSON.

    GET  /canvas            Canvas
    POST /canvas            body {"site": str, "token": str}; Canvas
                            Tries the token, keeps it in the Keychain, and reads assignments
    POST /canvas/off        Canvas. Removes the token, and what was read
    POST /canvas/refresh    Canvas. Asks Canvas now

    Canvas  {"site": str | null, "error": str | null, "checked_at": float | null,
             "assignments": [the values described in canvas.open_assignments],
             "closed": [str]}
            site is null when it is not connected. closed names courses it cannot read

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. The token is
in no answer, message or log.
"""

import threading

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

from retep import keychain, liveconfig, refresh
from retep.canvas import Canvas, CanvasError, site_of
from retep.collectors.canvas import COLLECTOR, secret_name
from retep.config import Config
from retep.store import Store


class ConnectRequest(BaseModel):
    site: str
    token: SecretStr


def add_canvas_routes(app: FastAPI, store: Store, config: Config) -> None:
    """Add every route above to the daemon's application."""
    # The settings, the Keychain and what was read must come from the same request.
    switching = threading.Lock()

    def state() -> dict:
        assignments = []
        closed = []
        checked_at = None
        for fact in store.facts():
            if fact.kind == "canvas.assignment":
                assignments.append(fact.value)
            elif fact.kind == "canvas.closed":
                closed = fact.value["courses"]
            else:
                continue
            checked_at = fact.observed_at
        error = None
        for problem in store.errors():
            if problem.collector == COLLECTOR.name:
                error = problem.message
        return {
            "site": config.canvas,
            "error": error,
            "checked_at": checked_at,
            "assignments": assignments,
            "closed": closed,
        }

    def switch(site: str | None) -> None:
        def apply(latest: Config) -> None:
            latest.canvas = site

        liveconfig.change(config, apply)

    def read_again() -> None:
        COLLECTOR.forget()
        refresh.run_machine_collector(config, store, COLLECTOR)

    @app.get("/canvas")
    def get_canvas() -> dict:
        return state()

    @app.post("/canvas")
    def connect(body: ConnectRequest):
        token = body.token.get_secret_value().strip()
        with switching:
            try:
                site = site_of(body.site)
                if not token.isascii() or not token.isprintable() or not token:
                    raise ValueError("That is not a token. Copy it again from Canvas.")
                canvas = Canvas(site, token)
                try:
                    canvas.check()
                finally:
                    canvas.close()
                earlier = config.canvas
                keychain.save(secret_name(site), token)
                switch(site)
                if earlier not in (None, site):
                    keychain.delete(secret_name(earlier))
            except (CanvasError, keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(error)
            read_again()
            return state()

    @app.post("/canvas/off")
    def disconnect():
        with switching:
            try:
                if config.canvas is not None:
                    keychain.delete(secret_name(config.canvas))
                switch(None)
            except (keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(error)
            read_again()
            return state()

    @app.post("/canvas/refresh")
    def read_now() -> dict:
        with switching:
            read_again()
            return state()


def _refusal(error: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": " ".join(str(error).split())[:300]})
