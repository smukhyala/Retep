"""The agent that tests and reviews a small job in one run."""

from retep.agents.base import strict_object
from retep.team import reviewer, tester
from retep.team.base import (
    AGAIN,
    MOST_PIECES,
    PROBLEM_WORDS,
    TOGETHER,
    Brief,
    Role,
    compose,
    register,
)

OPENING = """You are the checker in a small team. Another agent did the task below, and this copy of the project
holds its work. You test it, and then decide whether it goes to the person."""
RULES = f"""{tester.HOW_TO_TEST}
- {TOGETHER}

{reviewer.HOW_TO_REVIEW}

Return in result:
- tests: "pass" if it held, "fail" if a test showed a problem, or "could_not_test", also if no test covers
  the change and you could not try it yourself.
- {tester.COMMANDS_WORDS}
- {tester.WHY_WORDS}
- {reviewer.VERDICT_WORDS}
- {PROBLEM_WORDS}
  With "fail" or "fix" there is at least one, and with "approve" none.
- {reviewer.QUESTION_WORDS}
- {reviewer.RECAP_WORDS}"""


class Checker(Role):
    """Does the work of the tester and of the reviewer."""

    name = "checker"
    title = "Checker"
    only_reads = False
    needs_setup = True
    keeps_changes = False

    def result_schema(self) -> dict:
        """Return the schema of a test and a review in one."""
        tests = {"type": "string", "enum": tester.VERDICTS}
        return strict_object({"tests": tests, **tester.SCHEMA, **reviewer.SCHEMA})

    def read(self, result: dict | None, pieces: int = MOST_PIECES) -> dict | None:
        """Return the test and the review. Tests may pass while the review finds problems."""
        tests = tester.read_tests(result, "tests", pieces)
        review = reviewer.read_review(result, pieces)
        if tests is None or review is None:
            return None
        return {**tests, **review}

    def instructions(self, brief: Brief) -> str:
        """Return how to test and review the work."""
        rules = RULES
        if brief.problems:
            rules = AGAIN + "\n" + RULES
        return compose(self, brief, OPENING, rules)


register(Checker())
