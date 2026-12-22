"""The daemon's routes for the phone inbox and for staying awake.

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

    Inbox    {"on": bool, "folder": str | null, "error": str | null}
             folder is null when it is off. error is why the folder cannot be reached now
    Awake    {"on": bool, "holding": bool, "error": str | null}
             holding is whether sleep is held off now. error is why it could not be

An error is one line to show. A request that cannot be done answers 400 with
{"detail": "<one line to show>"}, and then nothing was saved or changed.
"""

from fastapi import FastAPI

from retep.awake import KeepAwake
from retep.config import Config
from retep.inbox import Inbox


def add_phone_routes(app: FastAPI, inbox: Inbox, awake: KeepAwake, config: Config) -> None:
    """Add every route above to the daemon's application."""
    raise NotImplementedError
