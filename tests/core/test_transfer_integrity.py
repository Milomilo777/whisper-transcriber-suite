import pytest
from app.services import download_service as ds
from tests.core.test_downloads_keep_user_files import env, _run, _task, _runs


@pytest.mark.parametrize("offset,total,retries,ok", [(10, True, 0, True), (9, True, 1, False),
                                                     (10, False, 1, True), (10, None, 1, False)])
def test_resume_integrity(env, monkeypatch, offset, total, retries, ok):
    svc, folder, log = env
    task = _task(folder, mode="Audio and video", output="mp4")
    size = len(b"video:" + task.url.encode())
    announced = size + (11 if total else 0) + (1 if total is None else 0)
    monkeypatch.setattr(ds, "_remote_version", lambda *_: {
        "Content-Length": ds.hashlib.sha256(str(announced).encode()).hexdigest()})
    monkeypatch.setenv("FAKE_YTDLP_DIRECT", "1")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, task)[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    monkeypatch.setenv("FAKE_YTDLP_OFFSET", str(offset))
    assert (_run(svc, task)[0] == 0) == ok
    assert _runs(log).count("real") == 2 + retries
    assert ("--no-continue" in log.read_text()) == bool(retries)


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize("numbered", [True, False])
def test_resume_after_missing_length(env, monkeypatch, complete, numbered):
    svc, folder, log = env
    if numbered:
        (folder / "Title A.mp4").write_bytes(b"original")
    task = _task(folder, mode="Audio and video", output="mp4")
    size = len(b"video:" + task.url.encode()) + (11 if complete else 0)
    known = {"Content-Length": ds.hashlib.sha256(str(size).encode()).hexdigest()}
    probes = iter([known, {}, known])
    monkeypatch.setattr(ds, "_remote_version", lambda *_: next(probes))
    monkeypatch.setenv("FAKE_YTDLP_DIRECT", "1")
    monkeypatch.setenv("FAKE_YTDLP_DIE_PART", "1")
    assert _run(svc, task)[0] == 1
    monkeypatch.delenv("FAKE_YTDLP_DIE_PART")
    monkeypatch.setenv("FAKE_YTDLP_OFFSET", "10")
    again = _task(folder, mode="Audio and video", output="mp4")
    status, _, _, saved, _ = _run(svc, again)
    assert status == 0
    assert _runs(log).count("real") == (2 if complete else 3)
    assert ds.os.path.getsize(saved) == size
