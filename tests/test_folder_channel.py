import os

import pytest

from retep.channel.base import ChannelError, EntryError
from retep.channel.folder import FolderChannel


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "cloud").mkdir()
    return tmp_path / "cloud" / "Retep"


@pytest.fixture
def channel(folder):
    opened = FolderChannel(folder)
    opened.prepare()
    return opened


def put(folder, name: str, text: str):
    path = folder / "inbox" / name
    path.write_text(text, encoding="utf-8")
    return path


def names(path) -> list[str]:
    return sorted(os.listdir(path))


def test_nothing_is_touched_before_the_first_call(folder):
    FolderChannel(folder)
    assert not folder.exists()


def test_prepare_creates_the_folders_and_leaves_no_probe(folder, channel):
    channel.prepare()
    assert names(folder) == ["inbox", "results"]
    assert names(folder / "inbox") == ["unreadable"]
    assert names(folder / "results") == []


def test_prepare_fails_when_the_folder_cannot_be_written(folder, channel):
    (folder / "results").chmod(0o500)
    try:
        with pytest.raises(ChannelError):
            channel.prepare()
    finally:
        (folder / "results").chmod(0o700)


@pytest.mark.parametrize("part", ["", "inbox", "results"])
def test_a_link_in_place_of_a_folder_is_refused(folder, tmp_path, part):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = folder / part
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(elsewhere)
    with pytest.raises(ChannelError, match="is a link"):
        FolderChannel(folder).prepare()
    assert names(elsewhere) == []


def test_a_folder_swapped_for_a_link_later_is_not_used(folder, channel, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (folder / "results").rmdir()
    (folder / "results").symlink_to(elsewhere)
    with pytest.raises(ChannelError):
        channel.publish("a.md", "text")
    assert names(elsewhere) == []


def test_messages_are_sorted_and_skip_hidden_files_and_folders(folder, channel):
    put(folder, "b.json", "two")
    put(folder, "a.json", "one")
    put(folder, ".hidden.json", "no")
    (folder / "inbox" / "sub").mkdir()
    found = []
    for message in channel.messages():
        found.append((message.name, message.text, message.problem))
    assert found == [("a.json", "one", None), ("b.json", "two", None)]


def test_link_and_huge_file_are_not_read(folder, channel, tmp_path):
    secret = tmp_path / "outside"
    secret.write_text("private")
    (folder / "inbox" / "a.json").symlink_to(secret)
    put(folder, "b.json", "x" * (64 * 1024 + 1))
    os.mkfifo(folder / "inbox" / "c.json")
    (folder / "inbox" / "d.json").write_bytes(b"\xff\xfe\x00")
    put(folder, "e.json", "x" * (64 * 1024))
    messages = channel.messages()
    for message in messages[:4]:
        assert message.text is None
        assert message.problem
    assert len(messages[4].text) == 64 * 1024


def test_a_file_that_may_not_be_read_has_a_problem(folder, channel):
    put(folder, "a.json", "one").chmod(0)
    put(folder, "b.json", "two")
    first, second = channel.messages()
    assert first.text is None
    assert first.problem
    assert second.text == "two"


def test_remove_deletes_an_unchanged_file(folder, channel):
    put(folder, "a.json", "one")
    [message] = channel.messages()
    channel.remove(message)
    channel.remove(message)
    assert channel.messages() == []


def test_remove_keeps_a_changed_file(folder, channel):
    path = put(folder, "a.json", "one")
    [message] = channel.messages()
    path.write_text("longer")
    channel.remove(message)
    channel.set_aside(message)
    assert path.read_text() == "longer"


def test_remove_keeps_a_file_that_replaced_the_one_read(folder, channel):
    path = put(folder, "a.json", "one")
    [message] = channel.messages()
    before = path.stat()
    other = put(folder, ".new", "two")
    os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
    other.rename(path)
    channel.remove(message)
    assert path.read_text() == "two"


def test_set_aside_never_replaces_a_file(folder, channel):
    aside = folder / "inbox" / "unreadable"
    for text in ["one", "two", "three"]:
        put(folder, "a.json", text)
        [message] = channel.messages()
        channel.set_aside(message)
    assert channel.messages() == []
    texts = []
    for name in names(aside):
        texts.append((aside / name).read_text())
    assert sorted(texts) == ["one", "three", "two"]


def test_set_aside_moves_a_link_itself(folder, channel, tmp_path):
    target = tmp_path / "outside"
    target.write_text("private")
    (folder / "inbox" / "a.json").symlink_to(target)
    (folder / "inbox" / "unreadable").rmdir()
    [message] = channel.messages()
    channel.set_aside(message)
    assert (folder / "inbox" / "unreadable" / "a.json").is_symlink()
    assert target.read_text() == "private"


def test_publish_replaces_the_whole_result(folder, channel, tmp_path):
    target = tmp_path / "outside"
    target.write_text("private")
    (folder / "results" / "a.md").symlink_to(target)
    channel.publish("a.md", "first")
    channel.publish("a.md", "second \ud800")
    assert (folder / "results" / "a.md").read_text() == "second ?"
    assert names(folder / "results") == ["a.md"]
    assert target.read_text() == "private"


def test_publish_that_fails_leaves_no_temporary_file(folder, channel):
    (folder / "results" / "a.md").mkdir()
    # Only this name is in trouble, not the channel.
    with pytest.raises(EntryError, match="a.md"):
        channel.publish("a.md", "text")
    assert names(folder / "results") == ["a.md"]


def test_a_result_is_on_the_disk_before_it_gets_its_name(folder, channel, monkeypatch):
    synced = []
    fsync = os.fsync

    def noted(descriptor):
        fsync(descriptor)
        synced.append(os.fstat(descriptor).st_size)
        assert not (folder / "results" / "a.md").exists()

    monkeypatch.setattr(os, "fsync", noted)
    channel.publish("a.md", "text")
    assert synced == [4]


def test_publish_projects(folder, channel):
    channel.publish_projects(["app", "site"])
    assert (folder / "projects.txt").read_text() == "app\nsite"
    # Neither line would name a project.
    channel.publish_projects(["app", "two\nlines", "", "site"])
    assert (folder / "projects.txt").read_text() == "app\nsite"
    channel.publish_projects([])
    assert (folder / "projects.txt").read_text() == ""


def test_a_missing_parent_is_not_created(folder):
    folder.parent.rmdir()
    with pytest.raises(ChannelError, match="iCloud Drive"):
        FolderChannel(folder).prepare()
    assert not folder.parent.exists()


def test_an_unreachable_folder_raises_channel_error(folder):
    channel = FolderChannel(folder)
    with pytest.raises(ChannelError) as caught:
        channel.messages()
    assert "\n" not in str(caught.value)
    with pytest.raises(ChannelError):
        channel.publish("a.md", "text")
    with pytest.raises(ChannelError):
        channel.publish_projects([])
