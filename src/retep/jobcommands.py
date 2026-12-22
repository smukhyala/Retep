"""The commands about jobs. Each takes (args, as_json), prints, and returns an exit code.

commands.COMMANDS lists them. `projects allow` and `projects disallow` are reached through
commands.run_projects, which passes on the arguments after that word.
"""


def run_allow(args: list[str], as_json: bool) -> int:
    """projects allow <name> [--setup CMD | --no-setup]: ask, then let agents run there."""
    raise NotImplementedError


def run_disallow(args: list[str], as_json: bool) -> int:
    """projects disallow <name>: refuse future jobs there."""
    raise NotImplementedError


def run_run(args: list[str], as_json: bool) -> int:
    """run <project> <task> [--profile P] [--from REF] [--agent A] [--follow]: start a job."""
    raise NotImplementedError


def run_jobs(args: list[str], as_json: bool) -> int:
    """jobs [<id>]: list jobs, or show one."""
    raise NotImplementedError


def run_logs(args: list[str], as_json: bool) -> int:
    """logs <id> [--follow] [--raw]: show what happened in a job."""
    raise NotImplementedError


def run_stop(args: list[str], as_json: bool) -> int:
    """stop <id>: stop a job."""
    raise NotImplementedError


def run_resume(args: list[str], as_json: bool) -> int:
    """resume <id> [message] [--agent A]: give a job another attempt."""
    raise NotImplementedError


def run_approve(args: list[str], as_json: bool) -> int:
    """approve <id>: show what a job asks for, then approve or refuse it."""
    raise NotImplementedError
