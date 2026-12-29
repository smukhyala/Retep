from retep import client, runhelp


def project(name, path, kind="git", missing=False):
    return {"name": name, "path": path, "kind": kind, "missing": missing}


class NoDaemon:
    """Every question ends in the same trouble."""

    def __init__(self, trouble):
        self.trouble = trouble

    def get(self, path, timeout=10):
        raise self.trouble


def test_the_repositories_inside_a_folder_are_listed_by_name():
    projects = [
        project("Orchard", "/p/Backyard/orchard"),
        project("gardens", "/p/Backyard/deep/gardens"),
        project("gone", "/p/Backyard/gone", missing=True),
        project("notes", "/p/Backyard/notes", kind="folder"),
        project("beside", "/p/Backyard2/beside"),
        project("other", "/p/other"),
        project("Backyard", "/p/Backyard", kind="folder"),
    ]
    found = runhelp.repositories_in("/p/Backyard", projects)
    assert found == [projects[1], projects[0]]


def test_what_cannot_be_looked_up_is_left_to_the_daemon():
    for trouble in [client.RequestFailed("There is no project named app."), client.NoAnswer("slow")]:
        assert runhelp.settle(NoDaemon(trouble), "app", "edit") == ("app", "edit")


def test_a_profile_that_does_not_exist_is_not_asked_about():
    assert runhelp.settle(NoDaemon(AssertionError("asked")), "app", "admin") == ("app", "admin")
