"""The agent that tries whether the work of the others holds."""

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
    texts_in,
)

VERDICTS = ["pass", "fail", "could_not_test"]
MOST_COMMANDS = 20
SCHEMA = {
    "commands": {"type": "array", "items": {"type": "string"}},
    "problems": PROBLEMS_SCHEMA,
    "why": {"type": ["string", "null"]},
}

OPENING = """You are the tester in a team. Other agents did the task below, and this copy of the project holds
their combined work. Find out whether it holds."""
HOW_TO_TEST = """Try to break it. Run the project's own tests, and try what the task asks for.
List every test command exactly as you ran it. Say "could_not_test" rather than guess.
- Run each test command in a call of its own. Retep compares your list with what it saw you run. It takes
  a pass only if the last run of every listed test ended well, and one of them runs the project's code:
  checks of types or form alone are not enough.
- Retep cannot see how a test ended before "|", "||", ";" or "&", in a call of several lines, or in a
  here-document. Put such code into a test file, and run that file.
- What is meant to fail belongs in a test that expects it. Or run and list it as "! command", which is
  no proof, but does not count against a pass either.
- List only what tests the project. What just looks at files, such as grep, cat or ls, is no test command.
- If a wrapper such as make cannot start for a reason of this machine, and not of the project, run what it
  would run. List that in its place, and say in summary that you did so and why.
- You may write tests and scratch files, but your changes are not kept. So do not repair anything, and
  tell each problem in words that are enough without your files."""
COMMANDS_WORDS = f"commands: the test commands you ran, at most {MOST_COMMANDS}."
WHY_WORDS = 'why: for "could_not_test", what kept you from testing. Otherwise null.'
RULES = f"""{HOW_TO_TEST}
- {TOGETHER}

Return in result:
- verdict: "pass" if it holds, "fail" if you found problems, or "could_not_test", also if no test covers
  the change and you could not try it yourself.
- {COMMANDS_WORDS}
- {PROBLEM_WORDS}
  With "fail" there is at least one, and with "pass" none.
- {WHY_WORDS}"""


class Tester(Role):
    """Runs the tests and tries the change, in a copy that is dropped."""

    name = "tester"
    title = "Tester"
    only_reads = False
    needs_setup = True
    keeps_changes = False

    def result_schema(self) -> dict:
        """Return the schema of what the tests showed."""
        return strict_object({"verdict": {"type": "string", "enum": VERDICTS}, **SCHEMA})

    def read(self, result: dict | None, pieces: int = MOST_PIECES) -> dict | None:
        """Return what the tests showed. A pass with problems is no pass."""
        tests = read_tests(result, "verdict", pieces)
        if tests is None or (tests["verdict"] == "pass" and tests["problems"]):
            return None
        return tests

    def instructions(self, brief: Brief) -> str:
        """Return how to test the work."""
        rules = RULES
        if brief.problems:
            rules = AGAIN + "\n" + RULES
        return compose(self, brief, OPENING, rules)


def read_tests(result: dict | None, name: str, pieces: int) -> dict | None:
    """Return the fields about tests, or None if they are unusable. name is the verdict's field."""
    if type(result) is not dict or result.get(name) not in VERDICTS:
        return None
    commands = texts_in(result, "commands")
    problems = problems_in(result, pieces)
    if commands is None or problems is None or not is_optional_text(result, "why"):
        return None
    # Leaving some out could hide one that failed.
    if len(commands) > MOST_COMMANDS:
        return None
    if result[name] == "fail" and not problems:
        return None
    why = text_in(result, "why") or None
    return {name: result[name], "commands": commands, "problems": problems, "why": why}


register(Tester())
