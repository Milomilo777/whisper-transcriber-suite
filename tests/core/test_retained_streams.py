from app.services.folder_scan import scan


def test_retained_streams(tmp_path):
    audio, video, merged = [tmp_path / ("درس‌اول" + suffix) for suffix in (".f140.m4a", ".f137.mp4", ".mp4")]
    audio.write_bytes(b"sound")
    assert list(scan([str(tmp_path)]).files) == [str(audio)]
    video.write_bytes(b"picture")
    merged.write_bytes(b"both")
    assert list(scan([str(tmp_path)]).files) == [str(merged)]
    assert list(scan([], files=[str(audio)]).files) == [str(audio)]


def test_independent_recordings(tmp_path):
    for name in ("درس‌اول", "中文"):
        for suffix in (".mp4", ".temp.wav", ".final.wav", ".f1.wav"):
            (tmp_path / (name + suffix)).write_bytes(b"recording")
    assert set(scan([str(tmp_path)]).files) == {str(p) for p in tmp_path.iterdir()}
