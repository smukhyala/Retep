"""The commands about phone access. Each takes (args, as_json), prints, and returns an exit code.

commands imports this module to build its table, so this module imports commands only
inside functions.
"""


def run_inbox(args: list[str], as_json: bool) -> int:
    """inbox [on [folder] | off]: show or change whether phone jobs are taken."""
    raise NotImplementedError


def run_awake(args: list[str], as_json: bool) -> int:
    """awake [on | off]: show or change whether the Mac is kept awake."""
    raise NotImplementedError
