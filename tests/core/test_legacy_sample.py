import os
from core import _checkpoint as cp, media_audio


def test_legacy_sample(tmp_path):
    path = tmp_path / "درس‌اول.wav"
    path.write_bytes(b"a" * 5000000)
    st = path.stat()
    data = dict(source_path=str(path), source_size=st.st_size, source_file_stamp=cp._source_file_stamp(st),
                source_sample=media_audio.content_sample(path))
    os.utime(path, (100, 100))
    with cp.resume_reads(lambda: False):
        assert cp.matching_resume_source(data, str(path))
        assert not cp.matching_resume_source(dict(data, source_full_digest=True), str(path))
        with path.open("r+b") as stream:
            stream.write(b"b")
        os.utime(path, (200, 200))
        assert not cp.matching_resume_source(data, str(path))
