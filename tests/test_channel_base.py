import threading

import pytest
from memory_channel import MemoryChannel

from retep.channel.base import Channel, ChannelError


def names(channel) -> list[str]:
    result = []
    for message in channel.messages():
        result.append(message.name)
    return result


def test_channel_must_implement_every_method():
    with pytest.raises(TypeError):
        Channel()


def test_memory_channel_keeps_a_file_that_changed_since_it_was_read():
    channel = MemoryChannel()
    channel.put("b.json", "two")
    channel.put("a.json", "one")
    channel.put("c.json", None, "It is a link.")
    assert names(channel) == ["a.json", "b.json", "c.json"]
    first, second, third = channel.messages()

    channel.put("a.json", "one")
    channel.remove(first)
    channel.remove(second)
    channel.set_aside(third)

    assert names(channel) == ["a.json"]
    assert channel.aside == {"c.json": third}


def test_memory_channel_can_be_unreachable():
    channel = MemoryChannel()
    channel.error = "iCloud is away."
    with pytest.raises(ChannelError, match="iCloud is away."):
        channel.messages()
    channel.error = None
    channel.publish("x.md", "text")
    assert channel.results == {"x.md": "text"}


def test_memory_channel_can_hang():
    channel = MemoryChannel()
    channel.hold()
    thread = threading.Thread(target=channel.prepare, daemon=True)
    thread.start()
    assert channel.held.wait(5)
    assert channel.prepared == 0
    channel.release()
    thread.join(5)
    assert channel.prepared == 1
