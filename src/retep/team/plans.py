"""Which agent takes a role, by who is installed and how much is left of each plan."""

import logging
import threading
import time
from collections.abc import Sequence

from retep import attemptfiles, usage, waiting
from retep.agents import base
from retep.config import Config
from retep.models import Attempt

log = logging.getLogger(__name__)

KEPT = 600.0  # seconds for which what was read counts
CANNOT_START = "Retep cannot start {usual}, so {other} took its place."
NEARLY_USED_UP = "The {usual} plan has less than {low}% left, so {other} took its place."
WENT_ON = "The {usual} plan was used up, so {other} went on in its place."


class BeingRead(Exception):
    """It is not known yet what is left. Ask again soon."""


class Plans:
    """Knows what is left of each agent's plan. Safe to share between threads.

    Asking a program takes seconds, so each is asked in a thread of its own, which holds no lock
    meanwhile. Nothing else of the answer is kept, above all not whose plan it is.
    """

    def __init__(self):
        self._lock = threading.Lock()
        # By agent: when it was read, whether it can be started, and the percent left, if known.
        self._known: dict[str, tuple[float, bool, float | None]] = {}
        self._asking: set[str] = set()
        self._empty_until: dict[str, float] = {}  # by agent, as its own runs have shown

    def left(self, agents: Sequence[str]) -> dict[str, float | None]:
        """Return the percent left for each of these agents, None if that cannot be read.

        One that cannot be started is not in it. Raises BeingRead, and has the programs asked, if
        that was not done in the last ten minutes. This never waits.
        """
        now = time.time()
        found = {}
        is_known = True
        with self._lock:
            for agent in agents:
                read_at, can_start, left = self._known.get(agent, (0.0, False, None))
                if not 0 <= now - read_at < KEPT:
                    is_known = False
                    self._begin_asking(agent)
                elif can_start:
                    found[agent] = 0.0 if self._empty_until.get(agent, 0.0) > now else left
        if not is_known:
            raise BeingRead
        return found

    def note_used_up(self, agent: str, resets_at: float | None) -> None:
        """Take it that nothing is left for the next minutes, unless the plan resets before."""
        until = time.time() + KEPT
        if resets_at is not None:
            until = min(until, resets_at)
        with self._lock:
            self._empty_until[agent] = until

    def _begin_asking(self, agent: str) -> None:
        if agent not in self._asking:
            self._asking.add(agent)
            # Python does not wait for it before it ends.
            threading.Thread(target=self._ask, args=(agent,), name=f"retep-plan-{agent}", daemon=True).start()

    def _ask(self, agent: str) -> None:
        is_there = True
        left = None
        try:
            is_there = can_start(agent)
            for reader in usage.READERS:
                if is_there and reader.agent == agent:
                    left = usage.left(reader.read())
        except Exception as error:
            # Its words may be about the account.
            log.warning("what is left of the %s plan cannot be read: %s", agent, type(error).__name__)
        with self._lock:
            self._known[agent] = (time.time(), is_there, left)
            self._asking.discard(agent)


def candidates(config: Config) -> list[str]:
    """Return the agents that the settings give a role in a team. Nobody else ever takes one."""
    found = []
    for agent in config.team.values():
        if agent not in found:
            found.append(agent)
    return found


def with_enough(config: Config, left: dict[str, float | None]) -> list[str]:
    """Return the candidates that can start and whose plan is not nearly used up."""
    found = []
    for agent in candidates(config):
        if agent in left and (left[agent] is None or left[agent] >= usage.LOW):
            found.append(agent)
    return found


def used_up(attempts: list[Attempt]) -> dict[str, float | None]:
    """Return the agents whose plan a team's attempts found used up, and when each plan resets.

    Without those that cannot be started now, since nobody waits for them, unless that is all.
    """
    found = attemptfiles.plans_used_up(attempts)
    result = {}
    for agent, resets_at in found.items():
        if can_start(agent):
            result[agent] = resets_at
    return result or found


def can_start(agent: str) -> bool:
    return base.get_agent(agent).available() is None


def who_goes_on(role: str, config: Config, used_up: dict[str, float | None], now: float) -> str:
    """Return the agent for a role once all those that could have it have found their plan used up.

    That is one whose plan has reset by now, if there is one, or else the one that is back first.
    used_up is as the function above returns it, and not empty.
    """
    for agent in (config.team[role], *used_up):
        resets_at = used_up.get(agent)
        if resets_at is not None and resets_at <= now:
            return agent
    return waiting.back_first(used_up)


def went_on(before: str, after: str, told: str | None) -> str:
    """Return the sentences on a child's agents, with one on this change if there is none yet."""
    text = WENT_ON.format(usual=waiting.title(before), other=waiting.title(after))
    if told is None:
        return text
    return told if text in told else f"{told} {text}"


def agent_for(
    role: str, only: str | None, config: Config, left: dict[str, float | None]
) -> tuple[str, str | None]:
    """Return the agent for a role, and a sentence if it is not the usual one.

    only is the agent that the person asked for, which then has every role. left is as
    Plans.left returns it.
    """
    if only is not None:
        return only, None
    usual = config.team[role]
    others = with_enough(config, left)
    if usual in others:
        return usual, None
    if usual not in left and not others:
        # Better one with little left than one that cannot start.
        others = list(left)
    if not others:
        return usual, None
    text = CANNOT_START if usual not in left else NEARLY_USED_UP
    return others[0], text.format(usual=waiting.title(usual), other=waiting.title(others[0]), low=usage.LOW)
