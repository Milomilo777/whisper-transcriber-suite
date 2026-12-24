"""The storage choice affects large downloads and scratch, never saved sessions."""
import os
from contextlib import ExitStack
from pathlib import Path

import pytest

from core import (
    config, denoise, js_runtime, llama_runtime, llm, optional_deps, separator,
    storage, tts_kokoro, tts_plan, yt_dlp_update,
)
from core.backends import whisper_cpp


def test_large_downloads_share_the_chosen_root(monkeypatch, tmp_path):
    chosen = tmp_path / "big disk"
    profile = tmp_path / "profile"
    monkeypatch.setattr(storage, "selected_root", lambda: chosen)
    monkeypatch.setattr(config, "user_cache_dir", lambda: profile)
    monkeypatch.setattr(whisper_cpp, "load_config", lambda **kw: {"hub_folder": str(chosen / "models")})
    assert Path(optional_deps.extras_dir()) == chosen / "pylibs"
    assert whisper_cpp.model_dir() == chosen / "models" / "whisper_cpp"
    assert llm.model_dir() == chosen / "llm"
    assert llama_runtime.runtime_root() == chosen / "tools" / "llama.cpp"
    assert js_runtime.installed_deno_path().parent == chosen / "tools" / "deno"
    assert yt_dlp_update.cached_dir() == chosen / "tools" / "yt-dlp"
    assert tts_kokoro.model_dir().parent == tts_plan.calibration_path().parent == chosen / "tts"
    assert tts_plan.output_root() == profile / "voice_clone"
    assert denoise.cache_dir() == chosen / "denoise"
    assert separator.cache_dir() == chosen / "demucs"


def test_pip_unpack_uses_the_selected_disk_without_changing_parent(monkeypatch, tmp_path):
    monkeypatch.setenv("TMP", "system-tmp")
    monkeypatch.setattr(storage, "temp_dir", lambda: str(tmp_path))
    env = optional_deps._pip_environment()
    assert env is not None
    assert env["TMPDIR"] == env["TMP"] == env["TEMP"] == str(tmp_path)
    assert env["PIP_NO_CACHE_DIR"] == "1"
    assert os.environ["TMP"] == "system-tmp"


def test_default_profile_keeps_existing_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "selected_root", lambda: None)
    monkeypatch.setattr(optional_deps, "user_cache_dir", lambda: tmp_path)
    assert Path(optional_deps.extras_dir()) == tmp_path / "pylibs"
    assert optional_deps._pip_environment() is None


@pytest.mark.parametrize("engine", ["faster_whisper", "mlx_whisper", "whisper_cpp", "llm", "pylibs"])
def test_disconnected_volume_is_never_recreated_by_an_installer(monkeypatch, tmp_path, engine):
    import urllib.request

    import huggingface_hub
    from core import model_manager, offline

    def unexpected_download(*args, **kwargs):
        pytest.fail("download started before checking the missing drive")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_download)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", unexpected_download)
    monkeypatch.setattr(model_manager, "_download_via_huggingface", unexpected_download)
    root = tmp_path / "mount" / "private"
    hub = root / "models"
    monkeypatch.setattr(storage, "selected_root", lambda: root)
    monkeypatch.setattr(offline, "require_online", lambda *a: None)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    monkeypatch.setattr(optional_deps, "can_install", lambda: True)
    monkeypatch.setattr(optional_deps.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected pip"))
    if engine in ("faster_whisper", "mlx_whisper"):
        cfg = {"storage_folder": str(root), "hub_folder": str(hub), "transcribe_backend": engine,
               "whisper_model": "tiny", "model": {"name": "tiny"}, "model_path": str(hub / "tiny")}
        with pytest.raises(model_manager.ModelDestinationNotWritable) as error:
            model_manager.ensure_model(cfg)
        assert error.value.reason == "missing"
    elif engine == "pylibs":
        with pytest.raises(FileNotFoundError):
            optional_deps.install("test", packages=["test"])
    else:
        with pytest.raises(FileNotFoundError):
            if engine == "whisper_cpp":
                whisper_cpp.download_default_model(dest=hub / "whisper_cpp" / "model.bin")
            else:
                llm.install_local_ai(llm.LocalAIPlan(None, llm.LOCAL_MODELS[0], False))
    assert not root.parent.exists()


def test_managed_directory_creation_stops_at_links_and_accepts_external_overrides(monkeypatch, tmp_path):
    root = tmp_path / "private"
    monkeypatch.setattr(storage, "selected_root", lambda: root)
    other = tmp_path / "external" / "custom"
    storage.ensure_directory(other)
    assert other.is_dir()
    root.mkdir()
    storage.ensure_directory(root / "models" / "tiny")
    assert (root / "models" / "tiny").is_dir()
    try:
        (root / "tools").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("creating links is not available")
    with pytest.raises(OSError):
        storage.ensure_directory(root / "tools" / "deno")
    assert not (other / "deno").exists()


def test_cloud_input_copy_on_a_volume_without_file_ids_uses_selected_temp(monkeypatch, tmp_path):
    from core.backends import cloud_stt

    scratch = tmp_path / "selected"
    scratch.mkdir()
    source = tmp_path / "lecture.wav"
    source.write_bytes(b"lecture")
    monkeypatch.setattr(storage, "temp_dir", lambda: str(scratch))
    monkeypatch.setattr(cloud_stt, "_source_identity", lambda path: (1, 0, 7, 0, 0))
    with cloud_stt._cloud_input(str(source), 300, 60, None) as staged:
        assert staged is not None and Path(staged.path).parent.parent == scratch
        assert Path(staged.path).read_bytes() == b"lecture"
    assert not list(scratch.iterdir())


def test_separation_weights_use_selected_disk_and_preserve_offline_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "selected_root", lambda: tmp_path)
    monkeypatch.delenv("TORCH_HOME", raising=False)
    monkeypatch.setattr(separator.offline, "is_offline", lambda: True)
    calls = []
    monkeypatch.setattr(separator.subprocess, "run", lambda *a, **kw: calls.append(kw))
    separator._run_demucs_cli("audio.wav", tmp_path, model="htdemucs")
    assert calls[0]["env"]["TORCH_HOME"] == str(tmp_path / "torch")
    assert calls[0]["env"]["HTTPS_PROXY"] == "http://127.0.0.1:9"
    assert "TORCH_HOME" not in os.environ
    monkeypatch.setenv("TORCH_HOME", str(tmp_path / "shared"))
    separator._run_demucs_cli("audio.wav", tmp_path, model="htdemucs")
    assert calls[1]["env"]["TORCH_HOME"] == str(tmp_path / "shared")


def test_track_scratch_moves_but_resume_inputs_stay_with_the_checkpoint(monkeypatch, tmp_path):
    from core import _checkpoint, media_audio, transcriber
    from core.task import TranscriptionTask

    scratch = tmp_path / "working"
    scratch.mkdir()
    monkeypatch.setattr(storage, "temp_dir", lambda: str(scratch))
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    task = TranscriptionTask("lecture.mkv")
    task.audio_track = 1

    def prepare(source, ordinal, folder, cancelled):
        assert folder == scratch
        target = folder / "track.wav"
        target.touch()
        return target

    monkeypatch.setattr(media_audio, "prepare_audio_track", prepare)
    with ExitStack() as stack:
        assert transcriber._prepare_task_input(task, stack)
        assert Path(transcriber._audio_input(task)) == scratch / "track.wav"
    assert not (scratch / "track.wav").exists()
    repair = tmp_path / "repaired-audio-1-abcdefgh.wav"
    repair.touch()
    task.repair_name = repair.name
    with ExitStack() as stack:
        assert transcriber._prepare_task_input(task, stack)
        assert Path(transcriber._audio_input(task)) == repair
    assert repair.exists()


def test_active_repair_survives_last_checkpoint_removal(monkeypatch, tmp_path):
    from core import _checkpoint, _proc, transcriber
    from core.task import TranscriptionTask

    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(storage, "temp_dir", lambda: None)
    monkeypatch.setattr(_proc, "pid_may_be_alive", lambda pid: False)
    repair = tmp_path / "repaired-audio-1-abcdefgh.wav"
    repair.write_bytes(b"repaired")
    os.utime(repair, (1, 1))
    task = TranscriptionTask("lecture.mkv")
    task.repair_name = repair.name
    with ExitStack() as stack:
        assert transcriber._prepare_task_input(task, stack)
        # The original creator exited. Another window has retired the checkpoint.
        assert _checkpoint.sweep_partials() == 0
        _checkpoint.discard_unused_repair(repair, task.repair_identity)
        assert repair.read_bytes() == b"repaired"
    assert _checkpoint.sweep_partials() == 1


def test_second_process_cannot_reap_a_shared_render(tmp_path):
    import subprocess
    import sys
    from core.paths import retain_audio, track_audio_readers

    render = tmp_path / ("a" * 32 + "_denoised.wav")
    render.write_bytes(b"processed")

    def reap():
        code = ("import sys; from pathlib import Path; from core.paths import remove_idle_audio; "
                "print(remove_idle_audio(Path(sys.argv[1])))")
        result = subprocess.run(
            [sys.executable, "-c", code, str(render)], check=True, capture_output=True,
            timeout=30, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return result.stdout.strip()

    with ExitStack() as stack:
        track_audio_readers(stack)
        retain_audio(render)
        with ExitStack() as other:
            track_audio_readers(other)
            retain_audio(render)
        assert reap() == b"False"
        assert render.read_bytes() == b"processed"
    assert reap() == b"True"
    assert not render.exists()


def test_scratch_sweep_only_removes_abandoned_media(monkeypatch, tmp_path):
    from core import _checkpoint, _proc

    scratch = tmp_path / "working"
    scratch.mkdir()
    monkeypatch.setattr(storage, "temp_dir", lambda: str(scratch))
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(_proc, "pid_may_be_alive", lambda pid: pid == 2)
    abandoned = scratch / ("a" * 40 + ".1-3.slice.wav")
    keep = [scratch / "audio-copy-2-abcdefgh.wav", scratch / "repaired-audio-1-abcdefgh.wav",
            scratch / ("b" * 40 + ".json.tmp"), scratch / "lecture.wav"]
    for entry in [abandoned, *keep]:
        entry.touch()
        os.utime(entry, (1, 1))
    assert _checkpoint.sweep_partials() == 1
    assert not abandoned.exists()
    assert all(entry.exists() for entry in keep)


def test_curated_transformer_uses_one_folder_for_fetch_probe_and_load(monkeypatch, tmp_path):
    import huggingface_hub
    from core import language_model_fetch as fetch, language_models as lm, offline
    from core.backends import nvidia_asr

    row = lm.LANGUAGE_MODELS["fa"]
    monkeypatch.setattr(storage, "selected_root", lambda: tmp_path)
    monkeypatch.setattr(nvidia_asr, "_deps_available", lambda: True)
    monkeypatch.setattr(optional_deps, "outdated", lambda feature: [])
    monkeypatch.setattr(offline, "require_online", lambda reason: None)
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda *a: None)
    calls = []

    def download(repo, *, local_dir, ignore_patterns):
        assert repo == row.model
        assert "*.nemo" in ignore_patterns
        folder = Path(local_dir)
        assert folder.parent == tmp_path / "huggingface"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}", encoding="utf-8")
        (folder / "model.safetensors").write_bytes(b"data")
        assert not lm.installed_here(row)  # transfer hasn't returned
        calls.append(folder)
        return local_dir

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)
    assert not lm.installed_here(row)
    fetch._fetch_transformers(row, {}, lambda text: None, lambda info: None)
    assert lm.installed_here(row)
    assert fetch.transformer_source(row.model) == str(calls[0])
    assert len(calls) == 1
    assert fetch.transformer_source(str(tmp_path)) == str(tmp_path)
    (calls[0] / "model.safetensors").unlink()
    assert not lm.installed_here(row)


def test_existing_shared_snapshot_is_reused_without_moving_it(monkeypatch, tmp_path):
    import huggingface_hub
    from core import language_model_fetch as fetch, language_models as lm

    row = lm.LANGUAGE_MODELS["fa"]
    shared = tmp_path / "shared" / "snapshots" / "rev"
    shared.mkdir(parents=True)
    (shared / "config.json").write_text("{}", encoding="utf-8")
    (shared / "model.safetensors").write_bytes(b"data")
    monkeypatch.setattr(storage, "selected_root", lambda: tmp_path / "new")
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda repo, name: str(shared / name))
    assert fetch.transformer_source(row.model) == str(shared)
    monkeypatch.setattr(storage, "selected_root", lambda: None)
    assert fetch.transformer_source(row.model) == row.model


def test_direct_parakeet_load_uses_managed_snapshot_and_keeps_model_id(monkeypatch, tmp_path):
    from types import SimpleNamespace

    import huggingface_hub
    from core import offline
    from core.backends import nvidia_asr as na

    monkeypatch.setattr(storage, "selected_root", lambda: tmp_path)
    monkeypatch.setattr(offline, "require_online", lambda reason: None)
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda *a: None)
    downloaded = []

    def download(repo, *, local_dir, ignore_patterns):
        assert repo == na.DEFAULT_MODEL_ID
        folder = Path(local_dir)
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}", encoding="utf-8")
        (folder / "model.safetensors").write_bytes(b"data")
        downloaded.append(str(folder))
        return str(folder)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", download)
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(na, "_import_torch_and_transformers", lambda: (torch, None))
    built = []
    monkeypatch.setattr(na, "_build_pipeline", lambda fn, path, device, dtype: built.append(path))
    be = na.NvidiaAsrBackend(config={})
    monkeypatch.setattr(be, "prepare_engine", lambda *a: True)
    assert be.load()
    assert len(downloaded) == 1 and downloaded == built
    assert Path(built[0]).parent == tmp_path / "huggingface"
    assert be._model_id == na.DEFAULT_MODEL_ID
