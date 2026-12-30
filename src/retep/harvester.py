"""Keeps the to-do list current: from Canvas, and from mail and meeting notes if turned on.

What a mail or note says goes to the reasoner once, and is neither stored nor logged. Only
to-dos that the person typed can ever start a job, because anyone can write a mail.
"""

import logging
import threading
import time
from collections.abc import Callable

from retep import granola, isolation, jobwork, keychain, liveconfig, todo, triage, usage
from retep.collectors.google import secret_name, unpack
from retep.collectors.granola import SECRET as GRANOLA_SECRET
from retep.config import Config
from retep.google import Google, GoogleError, explain
from retep.jobstore import JobStore
from retep.models import JobRequest, Project
from retep.reasoner import base as reasoners
from retep.redact import redact
from retep.render import clean, primary
from retep.runner import Runner
from retep.store import Store
from retep.todostore import TodoStore

LOOK_SECONDS = 60.0
READ_SECONDS = 900.0  # between two looks at mail and notes
CLOSE_SECONDS = 2.0
MAX_TEXTS = 8  # given to the reasoner at once
FIRST_DAYS = 7  # older mail and notes are never looked through by themselves
LATE_DAYS = 7  # Canvas work that was due longer ago is not added any more
GONE_DAYS = 30  # for so long, a mail or note cannot bring back what was finished, in other words
JOBS_A_DAY = 3
JOB_LEFT = 40  # percent of a plan that must be left before a job starts by itself
# Which known titles go along with a text, by its kind. What others worded must not go where
# the person asked for something else, nor beside typed work, whose tasks may start a job.
KNOWN_BESIDE = {"you": ("you",), "paste": ("you", "paste")}
RESEARCH = (
    "Look into this item of the person's to-do list, by reading only: {title}\n"
    "Report what you found, which files matter, and a short plan. Change nothing."
)

log = logging.getLogger(__name__)


SETTING_OF = {"mail": "todo_mail", "granola": "todo_granola"}


class _NoLongerAllowed(Exception):
    """The person turned it off before the texts were sent."""


class Harvester:
    """Finds to-dos in the background."""

    def __init__(
        self, todos: TodoStore, store: Store, config: Config, runner: Runner, jobs: JobStore,
        reasoner: str, plans: Callable[[], list[usage.Plan]] = usage.read_plans,
    ):
        self.todos = todos
        self._store = store
        self._config = config
        self._runner = runner
        self._jobs = jobs
        self._reasoner = reasoner
        self._plans = plans
        self._reading = threading.Lock()
        self._since: dict[str, int] = {}  # by kind, liveconfig.times_off when its texts were read
        self.sending: str | None = None  # "mail" or "granola", while the model has such a batch
        self._next_read = 0.0
        self._held: dict[str, float] = {}  # by project ID, when to look again whether a job can start
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None

    def start(self) -> None:
        """Begin looking, in the background."""
        self._thread = threading.Thread(target=self._loop, name="retep-harvester", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop looking. A slow look is left to end with the process."""
        self._closing.set()
        if self._thread is not None:
            self._thread.join(CLOSE_SECONDS)

    def _loop(self) -> None:
        while not self._closing.wait(LOOK_SECONDS):
            now = time.time()
            try:
                self.follow_canvas(now)
                if now >= self._next_read:
                    self._next_read = now + READ_SECONDS
                    self.read_new(now)
                    self.start_jobs(now)
            except Exception:
                log.exception("looking for to-dos failed")

    def follow_canvas(self, now: float) -> None:
        """Add what is open on Canvas with a due date, and finish what no longer is.

        Work without a date is mostly practice, or left over from a course that ended.
        What was finished this way opens again if Canvas shows it again. What the person decided stays.
        """
        if self._config.canvas is None:
            return
        for problem in self._store.errors():
            if problem.collector == "canvas":
                return  # Not knowing is no change.
        open_now = {}
        answered = False
        closed = ()
        for fact in self._store.facts():
            if fact.kind == "canvas.assignment":
                open_now[fact.value["url"]] = fact.value
            elif fact.kind == "canvas.closed" and "addresses" in fact.value:
                answered = True
                closed = tuple(fact.value["addresses"])
        dated = set()
        for url, work in open_now.items():
            if work["due_at"] is not None:
                dated.add(url)
        known = {}
        for item in self.todos.items(None):
            if item["source"] != "canvas":
                continue
            if item["state"] == "done" and item["moved_by"] == "canvas" and item["source_key"] in dated:
                item = self.todos.move(item["id"], "open", now, "canvas")
            if item["state"] == "open":
                known[item["source_key"]] = item
        for url, work in open_now.items():
            title = todo.tidy_title(f"{work['name']} ({work['course']})")
            due = work["due_at"]
            if url not in known:
                if due is not None and due > now - LATE_DAYS * 86400:
                    self.todos.add(title, todo.SCHOOL, now, due, "canvas", url, work["course"])
            elif known[url]["found_due"] != due:
                # A day the person chose stays.
                chosen = known[url]["due"] != known[url]["found_due"]
                self.todos.change(known[url]["id"], found_due=due, due=known[url]["due"] if chosen else due)
        if not open_now and not answered:
            return  # Such as in the first moments after connecting.
        for url, item in known.items():
            # A course that Canvas does not show says nothing about its work.
            gone = url not in open_now and not url.startswith(closed)
            undated = url in open_now and url not in dated and item["due"] is None
            if (gone or undated) and item["moved_by"] != "you":
                self.todos.move(item["id"], "done", now, "canvas")

    def to_sort(self, now: float) -> list[dict]:
        """Return the to-dos that need a decision, as triage.queue has them."""
        return triage.queue(
            [*self.todos.items(None), *self.todos.items("deleted")], self.todos.kept(), self._on_canvas(), now
        )

    def decide_canvas(self, url: str, state: str, due: float | None, now: float) -> dict:
        """Do what the person decided about Canvas work without a due date, and return its to-do."""
        work = None
        for assignment in self._on_canvas():
            if assignment["url"] == url:
                work = assignment
        if work is None:
            raise ValueError("Canvas does not list that any more.")
        title = todo.tidy_title(f"{work['name']} ({work['course']})")
        return self.todos.decide_canvas(title, url, work["course"], now, state, due)

    def _on_canvas(self) -> list[dict]:
        found = []
        if self._config.canvas is not None:
            for fact in self._store.facts():
                if fact.kind == "canvas.assignment":
                    found.append(fact.value)
        return found

    def read_new(self, now: float) -> list[dict]:
        """Look through mail and notes that were not looked through before."""
        added = []
        problem = None
        with self._reading:
            for kind, read in (("mail", self._new_mail), ("granola", self._new_notes)):
                # A yes that is given while they are looked through is not for these texts. They
                # may be of another account.
                self._since[kind] = liveconfig.times_off(SETTING_OF[kind])
                if not self._may_send({"kind": kind}):
                    continue
                try:
                    texts, skipped = read(now)
                    self.todos.note_looked_through(skipped, now)
                    while texts:
                        part = texts[:MAX_TEXTS]
                        try:
                            added += self.harvest(part, now, begin=self._begin)
                        except _NoLongerAllowed:
                            # The rest is dropped, not noted as looked through.
                            allowed = []
                            for text in texts:
                                if self._may_send(text):
                                    allowed.append(text)
                            texts = allowed
                            continue
                        texts = texts[MAX_TEXTS:]
                        keys = []
                        for text in part:
                            keys.append(text["id"])
                        self.todos.note_looked_through(keys, now)
                except (GoogleError, granola.GranolaError, keychain.KeychainError, reasoners.ReasonerError) as error:
                    problem = str(error)
                except (KeyError, TypeError, ValueError, AttributeError):
                    log.exception("a mail or note could not be read")
                    problem = "A mail or note could not be understood."
        self.error = problem
        return added

    def _may_send(self, text: dict) -> bool:
        """Say whether the settings allow to send a mail or note by itself, or its kind at all."""
        config = self._config
        if liveconfig.times_off(SETTING_OF[text["kind"]]) != self._since[text["kind"]]:
            return False
        if text["kind"] == "granola":
            return config.todo_granola and config.granola
        if not config.todo_mail or not config.google:
            return False
        if "account" not in text:
            return True
        return text["account"] in config.google and not self.is_blocked(text["from"])

    def _begin(self, texts: list[dict]) -> None:
        """Note that a batch begins, or raise _NoLongerAllowed.

        The settings cannot change between the check and the note. So once "off", a disconnection
        or a blocked sender is confirmed, no batch with that begins any more, and sending names
        one that had begun before. That one cannot be taken back. The lock is not held while the
        model works, so nobody who turns something off waits for it.
        """
        with liveconfig.unchanged():
            for text in texts:
                if not self._may_send(text):
                    raise _NoLongerAllowed
            self.sending = texts[0]["kind"]

    def harvest(
        self, texts: list[dict], now: float, source: str | None = None, begin: Callable[[list[dict]], None] | None = None
    ) -> list[dict]:
        """Ask the reasoner for the tasks in the texts, and add those that are new.

        A text is {"id", "kind", "about", "text"}. kind is a source of TodoStore. begin is called
        right before they are sent, and can raise to prevent it.
        """
        known = []
        for item in self.todos.items():
            wanted = True
            for text in texts:
                if item["source"] not in KNOWN_BESIDE.get(text["kind"], (item["source"],)):
                    wanted = False
            if wanted:
                known.append(item["title"])
        for text in texts:
            if text["kind"] not in ("you", "paste"):
                known += self.todos.gone_titles(now - GONE_DAYS * 86400)
                break
        projects = []
        for project in self._store.projects():
            if not project.hidden and not project.missing:
                projects.append(project.name)
        lists = self._config.lists or []
        prompt = todo.build_prompt(texts, known, projects, lists, now)
        schema = todo.answer_schema(lists)
        reasoner = reasoners.get_reasoner(self._reasoner)
        if begin is None:
            answer = reasoner.extract(prompt, schema)
        else:
            begin(texts)
            try:
                answer = reasoner.extract(prompt, schema)
            finally:
                self.sending = None
        try:
            items = todo.read_items(answer, texts, projects, lists)
        except (KeyError, TypeError) as error:
            raise reasoners.ReasonerError("The answer could not be read.") from error
        kinds = {}
        for text in texts:
            kinds[text["id"]] = text
        added = []
        for item in items:
            text = kinds[item["source"]]
            kind = source or text["kind"]
            made = self.todos.add(
                item["title"], item["category"], now, item["due"], kind,
                None if kind in ("you", "paste") else text["id"], redact(clean(text["about"]))[:120], item["project"],
                kind == "you" and item["agent_can_research"],
            )
            if made is not None:
                added.append(made)
        return added

    def harvest_long(self, kind: str, about: str, text: str, now: float) -> list[dict]:
        """Harvest a text of the person's choice, in parts, so that nothing is left out unseen."""
        added = []
        text_id = "typed" if kind == "you" else kind
        # Masked before it is split, which could leave part of a key that no longer looks like one.
        for part in todo.in_parts(redact(text)):
            try:
                added += self.harvest([{"id": text_id, "kind": kind, "about": about, "text": part}], now)
            except reasoners.ReasonerError as error:
                if not added:
                    raise
                raise reasoners.ReasonerError(
                    f"{error} {len(added)} were added before that. Try again for the rest."
                ) from error
        return added

    def start_jobs(self, now: float) -> list[str]:
        """Start read-only jobs for to-dos the person typed, a few a day, if turned on."""
        if not self._config.todo_jobs:
            return []
        started_today = 0
        for job in self._jobs.jobs():
            if job.origin == "todo" and job.created_at > now - 86400:
                started_today += 1
        if started_today >= JOBS_A_DAY:
            return []
        allowed = {}
        for project in self._store.projects():
            if self._jobs.permission(project.id)[0]:
                allowed[project.name] = project
        waiting = []
        for item in self.todos.items():
            if item["category"] == todo.SCHOOL or item["project"] not in allowed:
                continue  # No agent does coursework, and a project can still be allowed later.
            # The source is asked again here: nothing from a mail may start an agent.
            if item["source"] == "you" and item["can_research"] and not item["job_id"]:
                waiting.append(item)
        # Left unmarked, those start once the project is on the person's own commit again.
        held = {}
        ready = []
        for item in waiting:
            name = item["project"]
            if name not in held:
                held[name] = self._is_held(allowed[name], now)
            if not held[name]:
                ready.append(item)
        waiting = ready[: JOBS_A_DAY - started_today]
        if not waiting or not self._has_room():
            return []
        started = []
        for item in waiting:
            request = JobRequest(
                project=item["project"], prompt=RESEARCH.format(title=item["title"]), profile="read",
                origin="todo", submission_id=f"todo-{item['id']}",
            )
            try:
                job, _ = self._runner.submit(request)
            except ValueError as error:
                log.info("no job for to-do %s: %s", item["id"], error)
                self.todos.change(item["id"], job_id="refused")
                continue
            self.todos.change(item["id"], job_id=job.id)
            started.append(job.id)
        return started

    def _is_held(self, project: Project, now: float) -> bool:
        """Say whether a job here would be refused now for where it starts, but maybe not later.

        A project that is held is looked at again only after READ_SECONDS: git may need long.
        """
        if self._jobs.permission(project.id)[1] is None or project.kind == "folder":
            return False
        if now < self._held.get(project.id, 0):
            return True
        self._held.pop(project.id, None)
        try:
            commit = isolation.start_commit(project, None)
        except isolation.IsolationError:
            return False  # The refusal of the job names the reason.
        if not jobwork.waits_for_own_start(project.path, commit):
            return False
        log.info("no job starts in %s yet: it is not known to be on a commit of the person's own", project.name)
        self._held[project.id] = now + READ_SECONDS
        return True

    def _has_room(self) -> bool:
        """Say whether the default agent's plan has enough left. Not knowing means no."""
        for plan in self._plans():
            if plan.agent == self._config.default_agent and plan.error is None and plan.windows:
                for window in plan.windows:
                    if window.general and 100 - window.used < JOB_LEFT:
                        return False
                return True
        return False

    def _new_mail(self, now: float) -> tuple[list[dict], list[str]]:
        """Return the new Primary mail with its text, and the keys of what is never sent."""
        waiting = {}
        skipped = []
        mails = []
        for fact in self._store.facts():
            if fact.kind == "google.mail":
                mails.append(fact.value)
        for mail in primary(mails):
            key = "mail:" + mail["ref"]
            if mail["at"] < now - FIRST_DAYS * 86400 or self.todos.looked_through(key):
                continue
            if self.is_blocked(mail["from"]) or todo.is_sign_in(mail["subject"]):
                skipped.append(key)
                continue
            waiting.setdefault(mail["account"], []).append(mail)
        texts = []
        for address, some in waiting.items():
            kept = keychain.load(secret_name(address))
            if kept is None:
                raise GoogleError("There is no sign-in in the Keychain. Run: retep connect google")
            try:
                account = Google(unpack(kept))
                try:
                    for mail in some:
                        message = account.open_message(mail["id"])
                        if todo.is_sign_in(message["subject"], message["text"]):
                            skipped.append("mail:" + mail["ref"])
                            continue
                        texts.append(mail_text(mail["ref"], message, address))
                finally:
                    account.close()
            except GoogleError as error:
                raise GoogleError(explain(error, address)) from None
        return texts, skipped

    def is_blocked(self, sender: str) -> bool:
        """Say whether the person keeps this sender's mail from the reasoner."""
        return todo.is_blocked(sender, self._config.todo_block)

    def _new_notes(self, now: float) -> tuple[list[dict], list[str]]:
        """Return the meeting notes that are new."""
        waiting = []
        for fact in self._store.facts():
            if fact.kind == "granola.note" and fact.value["at"] > now - FIRST_DAYS * 86400:
                if not self.todos.looked_through("granola:" + fact.value["ref"]):
                    waiting.append(fact.value)
        if not waiting:
            return [], []
        key = keychain.load(GRANOLA_SECRET)
        if key is None:
            raise granola.GranolaError("There is no key in the Keychain. Run: retep connect granola")
        notes = granola.Granola(key)
        texts = []
        try:
            for known in waiting:
                texts.append(note_text(known["ref"], notes.note(known["id"])))
        finally:
            notes.close()
        return texts, []


def mail_text(ref: str, message: dict, account: str) -> dict:
    """Return a mail in the form that harvest takes."""
    return {
        "id": "mail:" + ref, "kind": "mail", "about": f"{message['subject']} · {message['from']}",
        "text": message["text"], "account": account, "from": message["from"],
    }


def note_text(ref: str, note: dict) -> dict:
    """Return a meeting note in the form that harvest takes."""
    return {"id": "granola:" + ref, "kind": "granola", "about": note["title"], "text": note["text"]}
