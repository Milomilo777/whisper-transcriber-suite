from app.services.folder_scan import scan


def test_retained_streams(tmp_path):
    audio, video, merged = [tmp_path / ("درس‌اول" + suffix) for suffix in (".f140.m4a", ".f137.mp4", ".mp4")]
    audio.touch()
    assert list(scan([str(tmp_path)]).files) == [str(audio)]
    video.touch()
    merged.touch()
    assert list(scan([str(tmp_path)]).files) == [str(merged)]
    assert list(scan([], files=[str(audio)]).files) == [str(audio)]
