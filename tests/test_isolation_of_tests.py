"""The tests themselves must not touch the real ~/.retep."""

import os

from conftest import AFTER_TESTS


def test_nothing_falls_back_to_the_real_folder(monkeypatch):
    monkeypatch.undo()  # As for a thread that goes on after its test.
    assert os.environ["RETEP_HOME"] == AFTER_TESTS
