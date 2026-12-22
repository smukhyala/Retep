"""Runs one attempt: its setup command, then its agent. Started as its own program.

    python -m retep.supervisor <attempt folder>

It reads two files from the attempt folder, which the runner writes before starting it:

    prompt.txt     given to the agent on stdin
    launch.json    {"setup": {"command": [str], "environment": {}} | null,
                    "agent": {"command": [str], "environment": {}},
                    "folder": str}    the folder both run in

and writes these:

    process.json   {"supervisor": ProcessRecord, "agent": ProcessRecord | null,
                    "stage": "setup" | "agent"}    replaced in one step at each stage
    setup.log      all output of the setup command
    output.jsonl   the agent's stdout
    errors.log     the agent's stderr
    result.json    {"stage": "setup" | "agent", "exit_code": int | null, "stopped": bool,
                    "error": str | null, "finished_at": float}    written once, in one step

A ProcessRecord is {"pid": int, "started_at": float}. "agent" is the program that is
running now, so in the setup stage it is the setup command. SIGTERM stops the attempt.
"""

import sys
from pathlib import Path


def run(attempt_folder: Path) -> None:
    """Run the attempt described in the folder and record its result there."""
    raise NotImplementedError


def main() -> None:
    """Run the attempt whose folder is the program's only argument."""
    run(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
