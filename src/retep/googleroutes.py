"""The daemon's routes for Google, all JSON.

    GET  /google            Google
    POST /google            body {"kept": str}, a sign-in as collectors.google.pack writes it;
                            Google. Tries it, keeps it in the Keychain, and reads the account
    POST /google/off        body {"account": str}; Google. Removes the sign-in and what was read
    POST /google/refresh    Google. Asks Google now

    Google  {"accounts": [{"account", "error", "read_at"}], "error": str | null,
             "events": [...], "mail": [...], "course_mail": [...]}
            the values are those of the facts in collectors.google

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. The sign-in
is in no answer, message or log.
"""

import threading

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr

from retep import google, keychain, liveconfig, refresh
from retep.collectors.google import COLLECTOR, pack, secret_name, unpack
from retep.config import Config
from retep.store import Store


class SignInRequest(BaseModel):
    kept: SecretStr


class AccountRequest(BaseModel):
    account: str


def add_google_routes(app: FastAPI, store: Store, config: Config) -> None:
    """Add every route above to the daemon's application."""
    # The settings, the Keychain and what was read must come from the same request.
    switching = threading.Lock()

    def state() -> dict:
        found = {"google.account": [], "google.event": [], "google.mail": [], "google.course_mail": []}
        for fact in store.facts():
            if fact.kind in found:
                found[fact.kind].append(fact.value)
        error = None
        for problem in store.errors():
            if problem.collector == COLLECTOR.name:
                error = problem.message
        return {
            "accounts": found["google.account"],
            "error": error,
            "events": found["google.event"],
            "mail": found["google.mail"],
            "course_mail": found["google.course_mail"],
        }

    def switch(address: str, on: bool) -> None:
        def apply(latest: Config) -> None:
            accounts = []
            for existing in latest.google:
                if existing != address:
                    accounts.append(existing)
            if on:
                accounts.append(address)
            latest.google = accounts

        liveconfig.change(config, apply)

    def read_again() -> None:
        COLLECTOR.forget()
        refresh.run_machine_collector(config, store, COLLECTOR)

    @app.get("/google")
    def get_google() -> dict:
        return state()

    @app.post("/google")
    def connect(body: SignInRequest):
        with switching:
            try:
                kept = unpack(body.kept.get_secret_value())
                account = google.Google(kept)
                try:
                    address = account.address()
                finally:
                    account.close()
                keychain.save(secret_name(address), pack(kept))
                switch(address, True)
            except (KeyError, AttributeError):
                return _refusal("That is not a sign-in.")
            except (google.GoogleError, keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(str(error))
            read_again()
            return state()

    @app.post("/google/off")
    def disconnect(body: AccountRequest):
        address = body.account.strip().lower()
        with switching:
            if address not in config.google:
                return _refusal(f"{address} is not connected.")
            try:
                kept = keychain.load(secret_name(address))
                switch(address, False)
                if kept is not None:
                    google.revoke(unpack(kept))
                keychain.delete(secret_name(address))
            except (keychain.KeychainError, ValueError, TypeError, OSError) as error:
                return _refusal(str(error))
            read_again()
            return state()

    @app.post("/google/refresh")
    def read_now() -> dict:
        with switching:
            read_again()
            return state()


def _refusal(detail: str) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": " ".join(detail.split())[:300]})
