import pytest

from retep.reasoner import base
from retep.reasoner.base import Reasoner, Statement


class ExampleReasoner(Reasoner):
    name = "example"

    def explain(self, facts, project_names):
        return [Statement("All quiet.", ["f1"])]


def test_codex_is_registered():
    assert base.get_reasoner("codex").name == "codex"


def test_registered_reasoner_is_returned():
    base.register(ExampleReasoner())
    statement = base.get_reasoner("example").explain([], {})[0]
    assert statement == Statement(text="All quiet.", fact_ids=["f1"])


def test_duplicate_name_is_refused():
    base.register(ExampleReasoner())
    with pytest.raises(ValueError):
        base.register(ExampleReasoner())


def test_unknown_reasoner_is_an_error():
    with pytest.raises(ValueError, match="nope"):
        base.get_reasoner("nope")


def test_reasoner_must_implement_explain():
    with pytest.raises(TypeError):
        Reasoner()
