import json

from retep.models import CollectorError, Fact
from retep.status import ProjectView, StatusView, to_dict


def test_to_dict_is_json_ready():
    head = Fact("git.head:p1:0", "p1", "git", "git.head", {"branch": "main"}, "git", 1.0)
    running = Fact("process.running:p1:0", "p1", "processes", "process.running", {"pid": 4}, "ps", 1.0)
    view = StatusView(
        generated_at=3.0,
        refreshed_at=None,
        refreshing=True,
        active=[ProjectView("app", "git", "/p/app", 2.0, [head])],
        quiet=["old"],
        missing=["gone"],
        running=[running],
        errors=[CollectorError("git", "p1", "timed out", 2.0)],
        project_names={"p1": "app"},
    )
    data = json.loads(json.dumps(to_dict(view)))
    assert data["refreshed_at"] is None
    assert data["active"][0]["facts"][0]["value"] == {"branch": "main"}
    assert data["running"][0]["project_id"] == "p1"
    assert data["errors"][0]["message"] == "timed out"
    assert data["project_names"] == {"p1": "app"}
