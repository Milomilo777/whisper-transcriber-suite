from app.services import download_service as ds
from tests.core.test_stream_integrity import timed


def test_silent_outro(monkeypatch):
    def probe(command, **kwargs):
        kwargs["stdout"].write(timed(b"audio,0,0.1\n" * 40 + b"video,1,0.1\n" * 57 + b"video,1,0.3\n"))
        return ds.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ds.subprocess, "run", probe)
    assert ds._packet_check("中文.ts", 6) == 0
    assert ds._packet_check("中文.ts", 8) == 1
