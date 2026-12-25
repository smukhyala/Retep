import pytest
from conftest import make_context

from retep.collectors import base
from retep.collectors.base import MachineCollector, ProjectCollector


class ExampleProjectCollector(ProjectCollector):
    name = "example-project"

    def collect(self, project, context):
        return []


class ExampleMachineCollector(MachineCollector):
    name = "example-machine"

    def collect(self, context):
        return []


def names(collectors):
    result = []
    for collector in collectors:
        result.append(collector.name)
    return result


def test_built_in_collectors_are_registered():
    assert names(base.project_collectors()) == ["docs", "files", "git"]
    assert names(base.machine_collectors()) == ["canvas", "google", "granola", "processes", "school", "sessions"]


def test_registered_collectors_are_listed_by_scope():
    base.register(ExampleProjectCollector())
    base.register(ExampleMachineCollector())
    assert "example-project" in names(base.project_collectors())
    assert "example-project" not in names(base.machine_collectors())
    assert "example-machine" in names(base.machine_collectors())


def test_duplicate_name_is_refused():
    base.register(ExampleProjectCollector())
    with pytest.raises(ValueError):
        base.register(ExampleProjectCollector())


def test_collector_must_implement_collect():
    with pytest.raises(TypeError):
        ProjectCollector()


def test_context_holds_shared_inputs():
    context = make_context([], now=5.0)
    assert context.now == 5.0
    assert context.projects == []
