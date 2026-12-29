"""The agent that judges the work before the person sees it."""

from retep.agents.base import strict_object
from retep.team.base import (
    AGAIN,
    MOST_PIECES,
    PROBLEM_WORDS,
    PROBLEMS_SCHEMA,
    TOGETHER,
    Brief,
    Role,
    compose,
    is_optional_text,
    problems_in,
    register,
    text_in,
)

VERDICTS = ["approve", "fix", "ask"]
SCHEMA = {
    "verdict": {"type": "string", "enum": VERDICTS},
    "problems": PROBLEMS_SCHEMA,
    "question": {"type": ["string", "null"]},
    "recap": {"type": "string"},
}

OPENING = """You are the reviewer in a team. Other agents did the task below, and this copy of the project holds
their combined work. You decide whether it goes to the person. You may only read."""
HOW_TO_REVIEW = """Judge the change against the task and done_when. Ask for a fix only for what is wrong, not for taste.
Look at the files themselves, and do not trust a report that says something works."""
VERDICT_WORDS = """verdict: "approve" if it can go to the person, "fix" if a worker has to repair something, or "ask"
  if only the person can decide how it should be."""
QUESTION_WORDS = 'question: for "ask", the one question for the person, in simple words. Otherwise null.'
RECAP_WORDS = """recap: recap is what the person reads first when they come back. Say in one to four short sentences
  what is different now, in the simple words described above. Say plainly what is untested, risky or
  missing."""
RULES = f"""{HOW_TO_REVIEW}
{TOGETHER}

Return in result:
- {VERDICT_WORDS}
- {PROBLEM_WORDS}
  With "fix" there is at least one, and with "approve" none.
- {QUESTION_WORDS}
- {RECAP_WORDS}"""


class Reviewer(Role):
    """Reads the change and decides whether it is done."""

    name = "reviewer"
    title = "Reviewer"
    only_reads = True
    needs_setup = False
    keeps_changes = False

    def result_schema(self) -> dict:
        """Return the schema of a review."""
        return strict_object(SCHEMA)

    def read(self, result: dict | None, pieces: int = MOST_PIECES) -> dict | None:
        """Return the review, or None if what it says does not fit its verdict."""
        return read_review(result, pieces)

    def instructions(self, brief: Brief) -> str:
        """Return how to review the work."""
        rules = RULES
        if brief.problems:
            rules = AGAIN + "\n" + RULES
        return compose(self, brief, OPENING, rules)


def read_review(result: dict | None, pieces: int) -> dict | None:
    """Return the fields of a review, or None if they are unusable."""
    if type(result) is not dict or result.get("verdict") not in VERDICTS:
        return None
    problems = problems_in(result, pieces)
    recap = text_in(result, "recap")
    if problems is None or recap is None or not is_optional_text(result, "question"):
        return None
    verdict = result["verdict"]
    question = text_in(result, "question") or None
    if verdict == "approve" and problems:
        return None
    if verdict == "fix" and not problems:
        return None
    if verdict == "ask" and question is None:
        return None
    return {"verdict": verdict, "problems": problems, "question": question, "recap": recap}


register(Reviewer())
