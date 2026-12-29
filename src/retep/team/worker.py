"""The agent that does a piece of the work."""

from retep.team.base import MOST_PIECES, TOGETHER, Brief, Role, compose, register

ALONE = "You are the worker of a small team. You do the task below, and another agent checks it."
AS_PLANNED = " your_piece says how the task was understood."
PIECE = """You are a worker in a team. You do one piece of a task: the one in your_piece below, as far as it
serves the task. Others do the other pieces in copies of their own, and test and review the whole."""
GO_ON = """You go on in the same copy, which now holds the combined work of the team. Fix the problems below,
and nothing else. tried says what was done about a problem before: if that did not help, find out why
before you try something new."""
BEFORE_YOU = """diff below is work that is in this copy already: that of other agents, or of one who began your piece
and had to stop. Read it first, keep what it does, and build on it. If changes that you made before are
missing from this copy, make them again so that both hold."""
ROUND = "This is round {round} of fixes."
KEEP_TO_PIECE = (
    "- Leave files outside your piece alone, unless it cannot work otherwise. Then say so in your report."
)
KEEP_TO_TASK = "- Change only what the task needs."
RULES = f"""- Run the project's tests that cover what you changed. Say plainly what you could not check.
- {TOGETHER}"""


class Worker(Role):
    """Changes the project. Its report is all it returns."""

    name = "worker"
    title = "Worker"
    only_reads = False
    needs_setup = True
    keeps_changes = True

    def result_schema(self) -> None:
        """Return None: its changes are its result."""
        return None

    def read(self, result: dict | None, pieces: int = MOST_PIECES) -> dict:
        """Return an empty result, because there is nothing that could be unusable."""
        return {}

    def instructions(self, brief: Brief) -> str:
        """Return the piece to do, or the problems to fix in it."""
        opening = ALONE
        rules = KEEP_TO_TASK + "\n" + RULES
        if len(brief.pieces) > 1:
            opening = PIECE
            rules = KEEP_TO_PIECE + "\n" + RULES
        elif brief.piece is not None:
            opening = ALONE + AS_PLANNED
        if brief.diff:
            rules = BEFORE_YOU + "\n" + rules
        if brief.problems or brief.round > 0:
            rules = GO_ON + "\n" + rules
        if brief.round > 0:
            rules = ROUND.format(round=brief.round) + "\n" + rules
        return compose(self, brief, opening, rules)


register(Worker())
