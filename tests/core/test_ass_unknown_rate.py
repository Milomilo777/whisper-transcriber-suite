from core.writers import ass


def test_unknown_video_rate_keeps_frame_four():
    cue = dict(start=0, end=4004 / 24000, text="می‌روم")
    assert ",0:00:00.00,0:00:00.17," in ass.write([cue])
