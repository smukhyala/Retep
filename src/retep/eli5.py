"""The explanation every agent gives in words that need no engineer."""

RULES = """Explain your work twice. summary is for an engineer. did, eli5 and decisions are for the person who
asked, as if they were five years old:
- did: at most five words that say what you did, such as "Fixed the export".
- eli5: one to four short sentences. Say what was wrong or missing, what is different now, and why it
  matters to them. Use everyday words. Compare it with something from daily life where that helps.
  Name no files or functions unless they need them to do something.
- decisions: at most five choices you made that they might have made differently, each with what and
  why, in the same words. Leave the list empty if there were none.
Say what is broken, risky or untested as plainly as what works. Never leave out a problem to keep it
simple.
"""


def told(report: dict, simple: bool) -> str:
    """Return the text of a report to show first: the simple one if asked for and there is one."""
    explanation = report.get("eli5") or ""
    if simple and explanation.strip():
        return explanation
    return report["summary"]
