"""The daemon's routes for the phone inbox, for staying awake and for how results are shown.

Routes, all JSON. This is the contract between daemon and commands:

    GET  /inbox    Inbox
    POST /inbox    body {"folder": str | null}; Inbox
                   A folder is a full path. The daemon prepares it, which can take 60 seconds,
                   then saves it to config.toml and uses it at once. null turns the inbox off
                   and leaves the files
    GET  /awake    Awake
    POST /awake    body {"on": bool}; Awake
                   Saved to config.toml and applied at once, but holding may follow a
                   moment later
    GET  /eli5     {"on": bool}: whether results are shown in simple words first
    POST /eli5     body {"on": bool}; the same. Saved to config.toml and applied at once

    Inbox    {"on": bool, "folder": str | null, "error": str | null}
             folder is null when it is off. error is why the folder cannot be reached now
    Awake    {"on": bool, "holding": bool, "error": str | null}
             holding is whether sleep is held off now. error is why it could not be

An error is one line to show. A request that cannot be done answers 400 with
{"detail": "<one line to show>"}, and then nothing was saved or changed.
"""

import asyncio
import logging
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, StrictBool

from retep import config as settings
from retep import liveconfig
from retep.awake import KeepAwake
from retep.channel.base import ChannelError
from retep.config import Config
from retep.inbox import Inbox
from retep.jobroutes import _refusal

log = logging.getLogger(__name__)


class InboxRequest(BaseModel):
    folder: str | None


class AwakeRequest(BaseModel):
    on: StrictBool


class Eli5Request(BaseModel):
    on: StrictBool


class NotSaved(Exception):
    """config.toml cannot be used. The message is one line to show."""


def add_phone_routes(app: FastAPI, inbox: Inbox, awake: KeepAwake, config: Config) -> None:
    """Add every route above to the daemon's application."""
    # What is saved and what is in use must come from the same request.
    switching = threading.Lock()

    @app.get("/inbox")
    def get_inbox() -> dict:
        return inbox.state()

    @app.post("/inbox")
    async def post_inbox(body: InboxRequest):
        def work() -> dict:
            with switching:
                if body.folder is None:
                    _turn_off(inbox, config)
                else:
                    _turn_on(inbox, config, body.folder)
                return inbox.state()

        return await _in_own_thread(work)

    @app.get("/awake")
    def get_awake() -> dict:
        return awake.state()

    @app.post("/awake")
    def post_awake(body: AwakeRequest):
        def switch(latest: Config) -> None:
            latest.keep_awake = body.on

        def work() -> dict:
            _save(config, switch)
            awake.wake()
            return awake.state()

        return _answer(work)

    @app.get("/eli5")
    def get_eli5() -> dict:
        return {"on": config.eli5}

    @app.post("/eli5")
    def post_eli5(body: Eli5Request):
        def switch(latest: Config) -> None:
            latest.eli5 = body.on

        def work() -> dict:
            _save(config, switch)
            return {"on": config.eli5}

        return _answer(work)


def _turn_on(inbox: Inbox, config: Config, given: str) -> None:
    folder = Path(given).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"{given} is not a full path.")

    def switch(latest: Config) -> None:
        latest.inbox = folder

    # Broken settings are found before any job is taken from the new folder.
    try:
        settings.load()
    except ValueError as error:
        raise _not_saved(error) from error
    inbox.use(folder)
    try:
        _save(config, switch)
    except NotSaved:
        # The settings still say what they said before. If that folder is away now, the
        # inbox goes on trying it.
        if config.inbox is None:
            inbox.use(None)
        else:
            inbox.start()
        raise


def _turn_off(inbox: Inbox, config: Config) -> None:
    def switch(latest: Config) -> None:
        latest.inbox = None

    # Saved first: a failure then leaves the inbox as it was.
    _save(config, switch)
    inbox.use(None)


def _save(config: Config, switch: Callable[[Config], None]) -> None:
    try:
        liveconfig.change(config, switch)
    except (ValueError, TypeError, OSError) as error:
        raise _not_saved(error) from error


def _not_saved(error: Exception) -> NotSaved:
    return NotSaved(f"config.toml could not be read or saved: {error}")


async def _in_own_thread(work: Callable[[], dict]):
    """Answer with what work returns, without holding up shutdown.

    A folder in iCloud Drive can hang. The server waits for the threads it lends to routes,
    but not for this one.
    """
    loop = asyncio.get_running_loop()
    answered = loop.create_future()

    def finish(answer) -> None:
        if not answered.done():
            answered.set_result(answer)

    def run() -> None:
        answer = _answer(work)
        try:
            loop.call_soon_threadsafe(finish, answer)
        except RuntimeError:
            log.info("the daemon stopped before a request about the inbox was done")

    threading.Thread(target=run, daemon=True).start()
    return await answered


def _answer(work: Callable[[], dict]):
    """Return what work returns, or a 400 with one line when it cannot be done."""
    try:
        return work()
    except (ValueError, ChannelError, NotSaved) as error:
        return _refusal(error)
    except Exception as error:
        log.exception("a request about phone access failed")
        return _refusal(error)
