"""The daemon's routes for jobs.

Routes, all JSON. This is the contract between daemon and commands:

    GET  /projects/setup?name=    {"name", "path", "kind": "git" | "folder", "allowed": bool,
                                   "setup_command": str | null,
                                   "proposed": str | null}
                                  setup_command is the saved one, proposed the one that
                                  setup_commands.propose suggests now
    POST /projects/allow          body {"name", "setup_command": str | null}
                                  {"name", "path", "allowed": true, "setup_command"}
    POST /projects/disallow       body {"name"}
                                  {"name", "path", "allowed": false, "setup_command": null}
    POST /jobs                    body {"project", "prompt", "profile" = "edit",
                                        "agent" = null, "from_ref" = null, "origin" = "cli",
                                        "submission_id" = null}, as models.JobRequest
                                  {"job": Job, "created": bool}
    GET  /jobs                    {"jobs": [Job]}, newest first, at most 50
    GET  /jobs/{id}               {"job": Job, "attempts": [Attempt], "folder": str}
                                  folder is the job's folder, for reading raw output in
                                  attempts/<number>/output.jsonl
    GET  /jobs/{id}/events?after=0
                                  {"events": [Event], "state": str}, oldest first, only
                                  those with a number above after. state is the job's, read
                                  before the events: once it is neither "queued" nor
                                  "running", no more events come until the job is resumed
    GET  /jobs/{id}/diff          {"diff": str, "files": [str]}, empty before there is one
    POST /jobs/{id}/stop          no body; {"job": Job}
    POST /jobs/{id}/resume        body {"message": str | null, "agent": str | null}
                                  {"job": Job}
    POST /jobs/{id}/approve       no body; {"job": Job}
    POST /jobs/{id}/refuse        no body; {"job": Job}

{id} is a job's ID or the start of it, if no other job's ID starts that way.

    Job       {"id", "project_id", "project_name", "prompt", "agent", "profile", "origin",
               "machine", "state", "created_at": float, "finished_at": float | null,
               "base_ref", "base_commit", "branch", "worktree", "error", "note",
               "from_ref": each str | null,
               "report": {"outcome", "summary", "requested_profile": str | null,
                          "reason": str | null} | null,
               "uncommitted": int, "changed_files": [str]}
    Attempt   {"job_id", "number": int, "agent", "profile", "prompt",
               "session_id": str | null, "state", "started_at": float,
               "finished_at": float | null}
    Event     {"number": int, "attempt": int, "at": float, "kind", "text", "data": {}}

The fields mean what they mean in models.Job, Attempt and JobEvent, and paths are strings.
Job may carry more fields, which readers must ignore. "jobs" in GET /status holds the same Job,
and "job_attempts" there {job ID: {"agent", "started_at": float}} for each running one.

A request that cannot be done answers 400 with {"detail": "<one line to show>"}. So does one
about an unknown project or job.
"""

from fastapi import FastAPI

from retep.jobstore import JobStore
from retep.runner import Runner
from retep.store import Store


def add_routes(app: FastAPI, runner: Runner, jobs: JobStore, store: Store) -> None:
    """Add every route above to the daemon's application."""
    raise NotImplementedError
