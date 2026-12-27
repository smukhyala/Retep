"""The daemon's routes for the school folder and Granola, all JSON.

    GET  /school             School
    POST /school             body {"path": str | null}; School. null forgets the folder
    GET  /granola            Granola
    POST /granola            body {"key": str}; Granola with "auto_ended": bool. Tries the key and keeps it
                             in the Keychain. Another key than before ends looking for to-dos in notes
    POST /granola/off        Granola. Removes the key and what was read, and stops looking for to-dos in notes
    POST /granola/refresh    Granola. Asks Granola now
    GET  /granola/note/{ref}    what granola.Granola.note returns

    School   {"folder": str | null, "error": str | null, "courses": [...], "files": [...]}
    Granola  {"connected": bool, "error": str | null, "notes": [...]}
             the values are those of the facts in collectors.school and collectors.granola

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. The key is in
no answer, message or log, and what a note says is neither stored nor logged.
"""

import threading
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

from retep import config as settings
from retep import granola, keychain, liveconfig, paths, refresh
from retep.collectors import base as collectors
from retep.collectors.granola import COLLECTOR, SECRET
from retep.collectors.school import terms
from retep.config import Config
from retep.store import Store


class SchoolRequest(BaseModel):
    path: str | None


ENDED = "Looking for to-dos in your notes was turned off before that."


class KeyRequest(BaseModel):
    key: SecretStr


def _saved_consent() -> bool:
    """Say whether config.toml has the yes, which the person may have edited by hand."""
    latest = settings.load()
    return latest is not None and latest.todo_granola


def _is_known(key: str, config: Config) -> bool:
    """Say whether this is surely the key of the connection there is now."""
    if not config.granola:
        return False
    try:
        return keychain.load(SECRET) == key
    except keychain.KeychainError:
        return False


def add_connect_routes(app: FastAPI, store: Store, config: Config) -> None:
    """Add every route above to the daemon's application."""
    switching = threading.Lock()

    def values(kind: str) -> list[dict]:
        found = []
        for fact in store.facts():
            if fact.kind == kind:
                found.append(fact.value)
        return found

    def error_of(name: str) -> str | None:
        for problem in store.errors():
            if problem.collector == name:
                return problem.message
        return None

    def school_state() -> dict:
        return {
            "folder": None if config.school is None else str(config.school),
            "error": error_of("school"),
            "courses": values("school.course"),
            "files": values("school.file"),
        }

    def granola_state() -> dict:
        return {"connected": config.granola, "error": error_of("granola"), "notes": values("granola.note")}

    def switch(name: str, value: object) -> None:
        liveconfig.change(config, lambda latest: setattr(latest, name, value))

    def read_granola() -> None:
        COLLECTOR.forget()
        refresh.run_machine_collector(config, store, COLLECTOR)

    def read_school() -> None:
        for collector in collectors.machine_collectors():
            if collector.name == "school":
                refresh.run_machine_collector(config, store, collector)

    @app.get("/school")
    def get_school() -> dict:
        if config.school is not None:
            read_school()
        return school_state()

    @app.post("/school")
    def choose_school(body: SchoolRequest):
        try:
            folder = None
            if body.path is not None:
                folder = paths.true_path(Path(body.path))
                if not folder.is_dir():
                    raise ValueError(f"{body.path} is not a folder.")
                if not terms(folder):
                    raise ValueError(f"{body.path} has no folder for a term in it, such as Fall2026.")
            switch("school", folder)
        except (ValueError, TypeError, OSError) as error:
            return _refusal(error)
        read_school()
        return school_state()

    @app.get("/granola")
    def get_granola() -> dict:
        return granola_state()

    @app.post("/granola")
    def connect(body: KeyRequest):
        key = body.key.get_secret_value().strip()
        ended = False
        with switching:
            try:
                if not key or not key.isascii() or not key.isprintable():
                    raise ValueError("That is not a key. Copy it again from Granola.")
                notes = granola.Granola(key)
                try:
                    notes.notes(0.0)
                finally:
                    notes.close()
                # A yes was given for one account. Granola does not say whose a key is, so only the
                # very same key keeps it. It ends before the new key is there for anyone to use.
                if (config.todo_granola or _saved_consent()) and not _is_known(key, config):
                    switch("todo_granola", False)
                    ended = True
                keychain.save(SECRET, key)
                switch("granola", True)
            except (KeyError, AttributeError):
                return _refusal("Granola gave an answer that Retep does not understand.")
            except (granola.GranolaError, keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(f"{error} {ENDED}" if ended else error)
            read_granola()
            return {**granola_state(), "auto_ended": ended}

    @app.post("/granola/off")
    def disconnect():
        with switching:
            try:
                # First, so that no note goes to a model even if the rest fails.
                switch("todo_granola", False)
                keychain.delete(SECRET)
                switch("granola", False)
            except (keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(error)
            read_granola()
            return granola_state()

    @app.post("/granola/refresh")
    def read_now() -> dict:
        with switching:
            read_granola()
            return granola_state()

    @app.get("/granola/note/{ref}")
    def open_note(ref: str):
        try:
            known = None
            for value in values("granola.note"):
                if value["ref"] == ref:
                    known = value
            if known is None:
                raise granola.GranolaError(f"No note in the list has the ID {ref}.")
            key = keychain.load(SECRET)
            if key is None:
                raise granola.GranolaError("There is no key in the Keychain. Run: retep connect granola")
            notes = granola.Granola(key)
            try:
                return notes.note(known["id"])
            finally:
                notes.close()
        except (granola.GranolaError, keychain.KeychainError) as error:
            return _refusal(error)
        except (KeyError, TypeError, ValueError, AttributeError):
            return _refusal("Granola gave an answer that Retep does not understand.")


def _refusal(detail: object) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": " ".join(str(detail).split())[:300]})
