"""Kirinki files, selection and streaming, without a runtime, network or real recording."""
import hashlib
import io
import json
from unittest.mock import MagicMock

import pytest

from core import distribution, language_models as lm, offline
from core.backends import availability, get_backend


def test_small_defaults():
    codes = set("en es fr de it pt pl ja ko".split())
    assert set(lm.KIRINKI_MODELS) == codes
    for code in codes:
        cfg = {}
        row = lm.KIRINKI_MODELS[code]
        assert ("offer", row) in lm.suggestions(cfg, code)
        assert not cfg
        assert ("offer", row) not in lm.suggestions({lm.DISMISSED_KEY: [row.model]}, code)
        lm.apply_language_model(cfg, row)
        assert lm.active(cfg) == row and lm.startup_language(cfg) != "Auto"
        assert lm.restore_previous(cfg)["transcribe_backend"] == "faster_whisper"
        old = {"transcribe_backend": "tinyasr", "tinyasr_language": code}
        assert lm.active(old) == lm.TINY_MODELS[code]
        assert ("offer", row) not in lm.suggestions(old, code)
    for code in ["fa", "ar", "vi", "zh", None]:
        assert not any(r.engine == "kirinki" for _, r in lm.suggestions({}, code))


def test_store(monkeypatch):
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    assert not lm.suggestions({}, "en")
    assert all(v != "kirinki" for _, v in availability.engine_choices(True))
    with pytest.raises(distribution.StoreFeatureUnavailable):
        get_backend("kirinki")
    from core.backends import kirinki_be
    with pytest.raises(distribution.StoreFeatureUnavailable):
        kirinki_be.install("ja")


@pytest.fixture
def model(tmp_path, monkeypatch):
    from core.backends import kirinki_be as k
    monkeypatch.setattr(k, "folder", lambda: tmp_path / "模型, name")
    monkeypatch.setattr(k, "find_deno", lambda: "deno")
    return k


def test_pin_and_offline(model, monkeypatch):
    assert model.SIZE == 133233274
    assert model.SHA256 == "ac0e9efac7337aac28cd6973a9b3bb8741a36a7e578417e9153ed451063d39e9"
    calls = []
    monkeypatch.setattr(offline, "is_offline", lambda *args: True)
    monkeypatch.setattr(model.downloads._opener, "open", lambda *a, **kw: pytest.fail("network"))
    with pytest.raises(offline.OfflineModeError):
        model.install("en")
    monkeypatch.setattr(model.downloads, "download_verified", lambda *a, **kw: calls.append((a, kw)))
    model.install("ja")
    assert calls[-1] == (("https://huggingface.co/FeanorLabs/Kirinki-Global/resolve/"
                          "89ee3f888432076d31830bc5373405cdd62b317a/portable/kirinki-global-v1.zip",
                          model.folder() / "kirinki-global-v1.zip"),
                         dict(size=model.SIZE, sha256=model.SHA256, what="Kirinki"))


def test_readiness_and_safe_removal(model, monkeypatch):
    monkeypatch.setattr(model, "ENGINE", model.folder().parent / "engine")
    path = model.folder() / model.FILE
    path.parent.mkdir()
    path.write_bytes(b"abc")
    monkeypatch.setattr(model, "SHA256", hashlib.sha256(b"abc").hexdigest())
    monkeypatch.setattr(model, "SIZE", 3)
    assert get_backend("kirinki").load()
    assert availability.engine_status("kirinki", {}).ready
    assert not availability.engine_status("kirinki", {}, deep=False).ready
    cmd = model._command("en")
    assert cmd[-2:] == [str(path), "en"]
    assert "--no-prompt" in cmd and "--cached-only" in cmd
    assert [arg for arg in cmd if arg.startswith("--allow-")] == [
        "--allow-read=.," + str(model.ENGINE).replace(",", ",,")]
    path.write_bytes(b"xyz")
    with pytest.raises(RuntimeError, match="damaged"):
        get_backend("kirinki").load()
    model.remove("en")
    assert path.read_bytes() == b"xyz"
    path.write_bytes(b"abc")
    model.remove("ja")
    assert not path.exists()
    assert not availability.engine_status("kirinki", {}).ready


@pytest.mark.parametrize("language", [None, "auto", "fa", "zh-TW", "ar", "vi"])
def test_refuse_unsupported_language(model, language):
    with pytest.raises(ValueError, match="Kirinki"):
        get_backend("kirinki").transcribe_to_segments("unused", language=language)


def test_stream_and_resume(model):
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout = io.BytesIO(bytes(320000))
    child.stdout = io.BytesIO((json.dumps([80000, [dict(text="日本語です。", start=0, end=5)], False])
                               + "\n[80000, [], true]\n").encode())
    decoder.wait.return_value = child.wait.return_value = 0
    saved, rows = [], []
    model.Kirinki._read(decoder, child, rows, 9, 14, None, None, None,
                        lambda items: saved.append(list(items)), "ja")
    assert rows == [dict(start=9, end=14, text="日本語です。")]
    assert saved == [rows]
    child.kill.assert_called()
    decoder.kill.assert_called()


def test_interrupted_archive_resumes_for_another_language(model, monkeypatch):
    monkeypatch.setattr(offline, "is_offline", lambda *args: False)
    monkeypatch.setattr(model, "SHA256", hashlib.sha256(b"abc").hexdigest())
    monkeypatch.setattr(model, "SIZE", 3)
    path = model.folder() / model.FILE
    path.parent.mkdir()
    part = model.downloads.part_path(path)
    part.write_bytes(b"a")

    def resume(req, timeout):
        assert req.get_header("Range") == "bytes=1-"
        response = io.BytesIO(b"bc")
        response.status = 206
        response.headers = {"Content-Range": "bytes 1-2/3"}
        return response

    monkeypatch.setattr(model.downloads._opener, "open", resume)
    model.install("it")
    assert path.read_bytes() == b"abc" and not part.exists()
    monkeypatch.setattr(offline, "is_offline", lambda *args: True)
    model.install("pl")
    assert model.Kirinki("pl").is_ready()


@pytest.mark.parametrize("reply", [b"", b"[1,[],true]", b"[80000,[],true]", b"[80000,{},false]"])
def test_refuse_broken_stream(model, reply):
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout = io.BytesIO(bytes(320000))
    child.stdout = io.BytesIO(reply)
    decoder.wait.return_value = child.wait.return_value = 0
    with pytest.raises(RuntimeError, match="Kirinki"):
        model.Kirinki._read(decoder, child, [], 0, 5, None, None, None, None, "es")
    child.kill.assert_called()
    decoder.kill.assert_called()


@pytest.mark.parametrize("start,end", [(-1, 1), (0, 6), (1, 1), (1, float("nan"))])
def test_refuse_invalid_cue_times(model, start, end):
    with pytest.raises(RuntimeError, match="cue times"):
        model.Kirinki.parse([dict(start=start, end=end, text="Hola")], 0, 5, "es")


def test_api_language():
    from core.server import httpd

    with httpd.submission_engine({"transcribe_backend": "kirinki"}):
        assert [httpd.normalize_language(x) for x in ("fr-CA", "zh-TW", "fa", "ja", "")] == [
            "fr", "", "", "ja", ""]


def test_api_requires_an_explicit_supported_language(monkeypatch):
    from core.server import httpd
    monkeypatch.setattr(httpd, "running_backend", lambda: "kirinki")
    for value in ("", "auto", "fa", "فارسی‌", "zh", "ar", "vi", "th"):
        assert httpd.english_only_problem(httpd.normalize_language(value))
    assert not httpd.english_only_problem(httpd.normalize_language("en-US"))
    monkeypatch.setattr(httpd, "running_backend", lambda: "tinyasr")
    assert not httpd.english_only_problem(httpd.normalize_language("fa"))


def test_readded_kirinki_part_uses_pinned_identity(model, monkeypatch, tmp_path):
    from app.app import _find_saved_part
    from core import _checkpoint as cp, transcriber as tr
    from core.transcriber import TranscriptionTask
    path = tmp_path / "نام‌من.mp3"
    path.write_bytes(b"recording")
    task = TranscriptionTask(str(path))
    task.language = "en"
    task.run_id = "b" * 16
    cfg = {"transcribe_backend": "kirinki", "model": {"name": "unrelated"}}
    monkeypatch.setattr(tr, "config", cfg)
    tr._note_run_identity(task)
    tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "saved"}], 1., "en", 1., None)
    data = cp.load_checkpoint(str(path))
    assert data["model_name"] == model.PIN
    task.task_settings = cfg.copy()
    _find_saved_part(task, cfg, {})
    assert task.saved_part and task.saved_part[0] == data["resume_id"]
    task.language = "fr"
    _find_saved_part(task, cfg, {})
    assert task.saved_part is None


def test_remove_partial_keeps_unrelated_and_linked_files(model):
    path = model.folder() / model.FILE
    path.parent.mkdir()
    other = path.parent / "owner.wav"
    other.write_bytes(b"safe")
    part = model.downloads.part_path(path)
    part.write_bytes(b"partial")
    model.remove("en")
    assert not part.exists()
    part.hardlink_to(other)
    with pytest.raises(model.downloads.DownloadError):
        model.remove("en")
    assert other.read_bytes() == b"safe" and part.exists()


def test_forced_boundary_persists_only_the_replay_tail(model):
    rows = model.Kirinki.parse([dict(text="今日は東京", start=0, end=21, forced=True)], 12, 21, "ja")
    assert rows[-1]["kirinki_tail"] == "今日は東京"
    plain = model.Kirinki.parse([dict(text="今日は東京", start=0, end=21)], 12, 21, "ja")
    assert "kirinki_tail" not in plain[-1]


@pytest.mark.parametrize("platform,name", [("win32", "kirinki.dll"), ("linux", "libkirinki.so"),
                                           ("darwin", "libkirinki.dylib")])
def test_optional_kirinki_library(model, monkeypatch, tmp_path, platform, name):
    import sys
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    root = tmp_path / "فارسی‌زبان, 中文"
    root.mkdir()
    monkeypatch.setattr(model, "folder", lambda: root / "模型")
    monkeypatch.setattr(model, "ENGINE", root)
    monkeypatch.setattr(sys, "platform", platform)
    assert model._working_dir() == root

    def permissions():
        return [arg for arg in model._command("ja") if arg.startswith("--allow-ffi")]

    assert not permissions()
    library = root / name
    library.write_bytes(b"test")
    assert permissions() == ([] if platform == "darwin" else ["--allow-ffi=./" + name])
    library.unlink()
    try:
        library.symlink_to(root / "run.mjs")
    except OSError:
        return
    (root / "run.mjs").write_bytes(b"test")
    assert not permissions()


def test_kirinki_shutdown_failure_keeps_last_cue(model):
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout = io.BytesIO(bytes(64000))
    child.stdout = io.BytesIO(b'[16000,[{"text":"yes","start":0,"end":1}],true]\n')
    decoder.wait.return_value = 0
    child.wait.return_value = 1
    saved = []
    with pytest.raises(RuntimeError, match="stopped"):
        model.Kirinki._read(decoder, child, [], 0, 1, None, None, None, saved.append, "en")
    assert saved == [[dict(start=0, end=1, text="yes")]]


def test_kirinki_shutdown_timeout_at_exact_eof(model):
    import subprocess
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout = io.BytesIO(bytes(64000))
    decoder.wait.return_value = 0
    child.stdout = io.BytesIO(b'[16000,[{"text":"yes","start":0,"end":1}],true]\n')
    child.wait.side_effect = subprocess.TimeoutExpired("engine", 10)
    saved = []
    with pytest.raises(RuntimeError, match="stopped"):
        model.Kirinki._read(decoder, child, [], 0, 1, None, None, None, saved.append, "en")
    assert saved[0][-1]["text"] == "yes"


def test_kirinki_resume_at_exact_eof(model):
    decoder, child = MagicMock(), MagicMock()
    decoder.stdout = io.BytesIO()
    decoder.wait.return_value = child.wait.return_value = 0
    child.stdout = io.BytesIO(b'[0,[],true]\n')
    rows = [dict(start=0, end=1, text="yes")]
    model.Kirinki._read(decoder, child, rows, 1, 1, None, None, None, None, "en")
    assert rows == [dict(start=0, end=1, text="yes")]
    child.stdout = io.BytesIO(b'[0,[],true]\n')
    with pytest.raises(RuntimeError, match="decode"):
        model.Kirinki._read(decoder, child, [], 0, 1, None, None, None, None, "en")


def test_kirinki_two_unrelated_comma_paths(model, tmp_path, monkeypatch):
    monkeypatch.setattr(model, "ENGINE", tmp_path / "engine,1")
    with pytest.raises(RuntimeError, match="comma"):
        model._command("en")


def test_kirinki_arm64_only(model, monkeypatch, tmp_path):
    import platform
    import sys

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(model, "ENGINE", tmp_path)
    monkeypatch.setattr(model, "folder", lambda: tmp_path / "models")
    lib = tmp_path / "libkirinki.dylib"
    lib.write_bytes(b"test")
    for arch in ("x86_64", "arm64"):
        monkeypatch.setattr(platform, "machine", lambda: arch)
        ffi = [a for a in model._command("ja") if a.startswith("--allow-ffi")]
        assert ffi == (["--allow-ffi=" + str(lib)] if arch == "arm64" else [])
