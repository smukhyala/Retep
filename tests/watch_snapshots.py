"""Made-up snapshots of jobs, in the form that snapshot.build returns."""


def agent(number, state="working", **fields):
    """Return one agent of a snapshot. Its ID is its number."""
    values = {
        "id": f"a{number}",
        "name": "Agent",
        "role": None,
        "piece": None,
        "agent": "codex",
        "state": state,
        "word": {"needs_you": "needs you"}.get(state, state),
        "label": "",
        "doing": False,
        "about": "",
        "decisions": [],
        "summary": "",
        "eli5": "",
        "new_tokens": None,
        "cached_tokens": None,
        "fix": 0,
    }
    values.update(fields)
    values.setdefault("programs", [values["agent"]])
    return values


def snapshot(agents, links=(), **fields):
    """Return a snapshot of these agents, with their tokens added up."""
    by_agent = {}
    complete = True
    for member in agents:
        if member["new_tokens"] is not None:
            by_agent[member["agent"]] = by_agent.get(member["agent"], 0) + member["new_tokens"]
        elif member["state"] != "waiting":
            complete = False
    values = {
        "id": "7f3a01",
        "project_name": "gardens",
        "state": "working",
        "headline": "gardens · running for 12 minutes",
        "recap": "",
        "recap_parts": [{"text": "The agent is working on it.", "by": None}],
        "started_at": 0.0,
        "finished_at": None,
        "agents": agents,
        "links": list(links),
        "tokens": {
            "new": sum(by_agent.values()), "by_agent": by_agent, "limit": None, "complete": complete,
        },
        "next": None,
    }
    values.update(fields)
    return values


def team(workers=2, **fields):
    """Return a team at work: the first worker is busy, the others are done."""
    agents = [
        agent(
            0, "done", name="Orchestrator", role="orchestrator", agent="claude",
            label="split the job in two", new_tokens=22_000,
        )
    ]
    links = []
    for number in range(1, workers + 1):
        worker = agent(
            number, "done", name=f"Worker {number}", role="worker", piece=number,
            label="rewrote the notes", new_tokens=27_000,
        )
        if number == 1:
            worker.update(
                state="working", word="working", label="fixing the export", doing=True, new_tokens=64_000,
                about="The export button forgets to save the last picture, like leaving before the "
                "printer finishes. It's teaching the button to wait.",
            )
        agents.append(worker)
        links.append(["a0", f"a{number}"])
        links.append([f"a{number}", "a8"])
    agents.append(agent(8, "waiting", name="Tester", role="tester"))
    agents.append(agent(9, "waiting", name="Reviewer", role="reviewer", agent="claude"))
    links.append(["a8", "a9"])
    values = {
        "recap_parts": [
            {
                "text": "One worker is still fixing the export. The other has finished your notes. "
                "Next, the tester checks both.",
                "by": None,
            }
        ],
    }
    values.update(fields)
    return snapshot(agents, links, **values)
