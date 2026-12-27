from core.watcher import _Contents


def test_latest_media_snapshot_only():
    content = _Contents()
    for i in range(500):
        content.add({("a.wav", i, i), ("b.wav", 1, i), ("log.tmp", i, i), (f"{i}.wav", i, i)})
    assert len(content._times) == 3
    assert not content.unknown({("a.wav", 499, 499 + 900 * 10**9)})
    assert content.unknown({("b.wav", 1, 0)}) == {"b.wav"}
