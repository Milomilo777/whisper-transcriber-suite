"""Headless assistant-control security and transport checks."""
import errno
import io
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.server import mcp


def call(name, arguments=None, peer="stdio", manager=None):
    if manager is None:
        manager = Mock()
        manager.submit_local.return_value = "job"
    return mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments or {}}},
                      manager, app_version="test", client_address=peer)


def test_settings_never_expose_secrets(monkeypatch):
    from core import config
    monkeypatch.setattr(config, "load_config", lambda: {
        **config.DEFAULT_CONFIG, "server_token": "SECRET", "api_key": "SECRET"})
    response = call("get_settings")
    assert response["result"]["isError"] is False
    assert "SECRET" not in json.dumps(response)
    assert "mcp_allowed_folders" not in json.dumps(response)


@pytest.mark.parametrize("peer", ["192.168.1.2", "::ffff:192.168.1.2", "2001:db8::2",
                                  "", "127.0.0.1.evil", "localhost"])
def test_file_refused_for_nonlocal_peer(peer):
    manager = Mock()
    response = call("transcribe_file", {"path": "/file.wav"}, peer, manager=manager)
    assert response["result"]["isError"] is True
    assert "local files require stdio or a" in response["result"]["content"][0]["text"]
    manager.submit_local.assert_not_called()


def test_stdio_round_trip():
    from core.server.mcp_stdio import serve
    source = io.StringIO('{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
                         'invalid\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    out = io.StringIO()
    serve(Mock(), source, out)
    responses = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(responses) == 2
    assert responses[0]["error"]["code"] == -32700
    assert responses[1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_file_allowlist_and_staging(monkeypatch, tmp_path):
    from core import config
    folder = tmp_path / "allowed"
    folder.mkdir()
    media = folder / "sample.wav"
    media.write_bytes(b"media")
    monkeypatch.setattr(config, "load_config", lambda: {
        **config.DEFAULT_CONFIG, "mcp_allowed_folders": [str(folder)]})
    manager = Mock()
    manager.submit_local.return_value = "job"
    assert call("transcribe_file", {"path": str(media)}, manager=manager)["result"]["isError"] is False
    manager.submit_local.assert_called_once()
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"outside")
    for path in (outside, folder / ".." / "outside.wav"):
        assert call("transcribe_file", {"path": str(path)})["result"]["isError"] is True
    link = folder / "escape.wav"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert call("transcribe_file", {"path": str(link)})["result"]["isError"] is True


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_file_submission_from_loopback_preserves_folder_grant(monkeypatch, tmp_path, peer):
    from core import config
    media = tmp_path / "sample.wav"
    media.write_bytes(b"media")
    cfg = {**config.DEFAULT_CONFIG, "mcp_allowed_folders": []}
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    manager = Mock()
    manager.submit_local.return_value = "job"
    assert call("transcribe_file", {"path": str(media)}, peer, manager)["result"]["isError"]
    manager.submit_local.assert_not_called()
    cfg["mcp_allowed_folders"] = [str(tmp_path)]
    assert not call("transcribe_file", {"path": str(media)}, peer, manager)["result"]["isError"]
    manager.submit_local.assert_called_once()


@pytest.mark.parametrize("values", [{"server_token": "secret"}, {"model_path": "/tmp"},
                                   {"batch_size": True}, {"batch_size": 0},
                                   {"device": "evil"}, {"output_formats": ["evil"]},
                                   {"whisper_model": "../../evil"}, {"vad_enabled": 1}])
def test_settings_refuse_invalid(values, monkeypatch):
    from core import config
    save = Mock()
    monkeypatch.setattr(config, "save_config", save)
    response = call("set_settings", {"settings": values})
    assert response["result"]["isError"] is True
    save.assert_not_called()


def test_empty_allowlist_explains_grant(monkeypatch, tmp_path):
    from core import config
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    response = call("transcribe_file", {"path": str(tmp_path / "file.wav")})
    assert response["result"]["isError"] is True
    assert "mcp_allowed_folders" in response["result"]["content"][0]["text"]


def test_settings_save_atomic_validation(monkeypatch):
    from core import config
    cfg = dict(config.DEFAULT_CONFIG)
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    save = Mock()
    monkeypatch.setattr(config, "save_config", save)
    response = call("set_settings", {"settings": {"batch_size": 4, "language": "en"}})
    assert response["result"]["isError"] is False
    assert response["result"]["structuredContent"]["settings"]["language"] == "en"
    assert cfg["mcp_language"] == "en"
    save.assert_called_once_with(cfg)
    response = call("set_settings", {"settings": {"batch_size": 8, "server_token": "secret"}})
    assert response["result"]["isError"] is True
    assert cfg["batch_size"] == 4


def test_missing_grant_does_not_block_another_trusted_folder(monkeypatch, tmp_path):
    from core import config

    folder = tmp_path / "connected"
    folder.mkdir()
    media = folder / "sample.wav"
    media.touch()
    monkeypatch.setattr(config, "load_config", lambda: {
        **config.DEFAULT_CONFIG,
        "mcp_allowed_folders": [str(tmp_path / "disconnected"), str(folder)],
    })
    manager = Mock()
    manager.submit_local.return_value = "job"
    assert call("transcribe_file", {"path": str(media)}, manager=manager)["result"]["isError"] is False
    assert manager.submit_local.call_args.args[:2] == (str(media.resolve()), str(folder.resolve()))


def test_settings_save_failure_hides_paths(monkeypatch):
    from core import config
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    monkeypatch.setattr(config, "save_config", Mock(side_effect=OSError("C:/private/secret/config.json")))
    response = call("set_settings", {"settings": {"batch_size": 4}})
    assert response["result"]["isError"] is True
    assert "C:/private/secret" not in json.dumps(response)


def test_model_catalogue_has_no_paths(monkeypatch):
    from core import config, model_manager
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    monkeypatch.setattr(model_manager, "catalog_models", lambda cfg: [("tiny", "Tiny")])
    monkeypatch.setattr(model_manager, "model_downloaded", lambda cfg, slug: True)
    response = call("list_models")
    assert response["result"]["structuredContent"] == {"models": [{"id": "tiny", "installed": True}]}
    assert call("list_models", {"path": "secret"})["result"]["isError"] is True


def test_system_status_gpu_and_versions(monkeypatch):
    from core import config
    from core.server import mcp_control
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    monkeypatch.setattr(mcp_control, "models", lambda cfg: [])
    monkeypatch.setattr(mcp_control.subprocess, "run", Mock(return_value=Mock(
        returncode=0, stdout="GPU, 2048, 8192, 40\n")))
    data = call("system_status")["result"]["structuredContent"]
    assert data["gpus"] == [{"name": "GPU", "free_vram_mib": 2048,
                             "total_vram_mib": 8192, "temperature_c": 40}]
    assert "python" in data["versions"]
    assert call("system_status", {"command": "evil"})["result"]["isError"] is True


@pytest.mark.parametrize(("reported", "expected"), [("55.56", 56), ("61", 61), ("[N/A]", None)])
def test_system_status_reads_decimal_gpu_temperature(monkeypatch, reported, expected):
    # Recent NVIDIA drivers report temperature.gpu with decimals (seen: 59.81 on an RTX 3070).
    from core import config
    from core.server import mcp_control
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    monkeypatch.setattr(mcp_control, "models", lambda cfg: [])
    monkeypatch.setattr(mcp_control.subprocess, "run", Mock(return_value=Mock(
        returncode=0, stdout=f"GPU, 2048, 8192, {reported}\n")))
    data = call("system_status")["result"]["structuredContent"]
    assert data["gpus"][0]["temperature_c"] == expected


def test_system_status_reports_a_gpu_whose_memory_fields_are_unavailable(monkeypatch):
    # nvidia-smi prints "[N/A]" for queries the driver cannot answer (same
    # reason temperature uses _celsius); one such field must not erase every
    # GPU from the report.
    from core import config
    from core.server import mcp_control
    monkeypatch.setattr(config, "load_config", lambda: dict(config.DEFAULT_CONFIG))
    monkeypatch.setattr(mcp_control, "models", lambda cfg: [])
    monkeypatch.setattr(mcp_control.subprocess, "run", Mock(return_value=Mock(
        returncode=0, stdout="GPU, [N/A], 8192, 40\nGPU, variant, 1024, [N/A], 55.5\n")))
    data = call("system_status")["result"]["structuredContent"]
    assert data["gpus"] == [
        {"name": "GPU", "free_vram_mib": None, "total_vram_mib": 8192,
         "temperature_c": 40},
        {"name": "GPU, variant", "free_vram_mib": 1024, "total_vram_mib": None,
         "temperature_c": 56},
    ]


def test_local_job_preserves_original_and_exports_before_done(tmp_path):
    from core.server.jobs import JobManager, STATUS_FINISHED
    source = tmp_path / "media.wav"
    source.write_bytes(b"original")

    def transcribe(task, progress_cb=None, log_cb=None, language_cb=None):
        output = task.file_path + ".txt"
        with open(output, "w", encoding="utf-8") as handle:
            handle.write("transcript")
        task.output_paths = [output]

    manager = JobManager(transcribe, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(tmp_path / "outputs"), record_history=False)
    job_id = manager.submit_local(str(source), str(tmp_path), ["txt"])
    job = manager.get(job_id)
    assert job.media_path != str(source)
    manager._run_one(job)
    assert job.status == STATUS_FINISHED
    assert source.read_bytes() == b"original"
    exported = tmp_path / f"media.{job_id}.0.txt"
    assert exported.read_text() == "transcript"
    assert manager.output_path(job_id, "txt")
    # Existing local results must not be overwritten on a repeated export.
    exported.write_text("existing")
    with pytest.raises(FileExistsError):
        manager._export_local_outputs(job)
    assert exported.read_text() == "existing"
    manager.stop()


def test_local_export_publishes_only_complete_output(tmp_path, monkeypatch):
    from core.server import jobs

    source = tmp_path / "media.wav"
    source.write_bytes(b"original")
    output = tmp_path / "archived.txt"
    output.write_bytes(b"complete transcript")
    job = jobs.Job("job", "upload", ["txt"], local_source=str(source),
                   local_root=str(tmp_path), outputs=[("txt", str(output))])
    manager = object.__new__(jobs.JobManager)
    target = tmp_path / "media.job.0.txt"

    with monkeypatch.context() as patch:
        def interrupted_copy(src, dest):
            dest.write(src.read(4))
            assert not target.exists()
            raise OSError(errno.ENOSPC, "disk full")

        patch.setattr(jobs.shutil, "copyfileobj", interrupted_copy)
        with pytest.raises(OSError, match="disk full"):
            manager._export_local_outputs(job)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["archived.txt", "media.wav"]
    manager._export_local_outputs(job)
    assert target.read_bytes() == output.read_bytes()


@pytest.fixture
def posix_export(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from core.server import mcp_files

    folder = tmp_path.resolve()
    if os.name == "nt":
        # Windows cannot open directory-relative FDs. Translate them to paths
        # while leaving exclusive creation, writes and file identity to the OS.
        directory_fd = -2
        nofollow = 1 << 20
        posix_os = SimpleNamespace(**vars(os))
        posix_os.name = "posix"
        posix_os.O_NOFOLLOW = nofollow
        deferred_unlinks = set()

        def open_at(name, flags, mode, *, dir_fd):
            assert dir_fd == directory_fd
            assert flags & nofollow
            return os.open(folder / name, (flags & ~nofollow) | os.O_BINARY, mode)

        def stat_at(name, *, dir_fd, follow_symlinks):
            assert dir_fd == directory_fd
            return os.stat(folder / name, follow_symlinks=follow_symlinks)

        def unlink_at(name, *, dir_fd):
            assert dir_fd == directory_fd
            try:
                os.unlink(folder / name)
            except PermissionError:
                # POSIX permits unlink while the owned descriptor is open.
                deferred_unlinks.add(name)

        def close(fd):
            os.close(fd)
            for name in tuple(deferred_unlinks):
                os.unlink(folder / name)
                deferred_unlinks.remove(name)

        posix_os.open = open_at
        posix_os.stat = stat_at
        posix_os.unlink = unlink_at
        posix_os.close = close
        monkeypatch.setattr(mcp_files, "os", posix_os)
        monkeypatch.setattr(mcp_files, "_pinned_directory", lambda *_: nullcontext(directory_fd))
        monkeypatch.setattr(mcp_files, "opened_path", lambda _: folder)

    return mcp_files, folder


def _fail_export_link(monkeypatch, mcp_files, code):
    def fail_link(_entry, _name, *, src_dir_fd, dst_dir_fd, follow_symlinks):
        assert src_dir_fd is not None and src_dir_fd == dst_dir_fd
        assert not follow_symlinks
        raise OSError(code, "synthetic link error")

    monkeypatch.setattr(mcp_files.os, "link", fail_link)


@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP,
                                 errno.EXDEV, errno.ENOSYS, errno.EMLINK])
def test_posix_export_copies_when_hard_links_are_unavailable(posix_export, monkeypatch, code):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, code)
    name = "résumé.txt"
    payload = bytes(range(256)) * 513
    with mcp_files.confined_open(folder, folder, name, "xb") as dest:
        dest.write(payload)
        assert not (folder / name).exists()

    assert (folder / name).read_bytes() == payload
    assert list(folder.iterdir()) == [folder / name]


@pytest.mark.parametrize("code", [errno.EEXIST, errno.EACCES])
def test_posix_export_propagates_other_link_errors(posix_export, monkeypatch, code):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, code)
    with pytest.raises(OSError) as failure:
        with mcp_files.confined_open(folder, folder, "transcript.txt", "xb") as dest:
            dest.write(b"new transcript")

    assert failure.value.errno == code
    assert list(folder.iterdir()) == []


def test_posix_export_copy_refuses_an_existing_output(posix_export, monkeypatch):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, errno.EPERM)
    target = folder / "transcript.txt"
    target.write_bytes(b"previous transcript")
    with pytest.raises(FileExistsError):
        with mcp_files.confined_open(folder, folder, target.name, "xb") as dest:
            dest.write(b"new transcript")

    assert target.read_bytes() == b"previous transcript"
    assert list(folder.iterdir()) == [target]


@pytest.mark.parametrize("raises", [True, False], ids=["write-error", "short-copy"])
def test_posix_export_copy_cleans_up_partial_output(posix_export, monkeypatch, raises):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, errno.EPERM)

    def partial_copy(source, output, *args):
        output.write(source.read(3))
        output.flush()
        if raises:
            raise OSError(errno.ENOSPC, "synthetic write failure")

    monkeypatch.setattr("shutil.copyfileobj", partial_copy)
    with pytest.raises(OSError, match="synthetic write failure" if raises else "size"):
        with mcp_files.confined_open(folder, folder, "transcript.txt", "xb") as dest:
            dest.write(b"complete transcript")

    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("fail_sync", [False, True], ids=["synced", "sync-error"])
def test_posix_export_copy_syncs_the_complete_output(posix_export, monkeypatch, fail_sync):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, errno.EPERM)
    target = folder / "transcript.txt"
    payload = b"complete transcript"
    real_fsync = os.fsync
    synced = []

    def sync(fd):
        identity = os.fstat(fd)
        assert os.path.samestat(identity, target.stat())
        assert identity.st_size == len(payload)
        synced.append(fd)
        if fail_sync:
            raise OSError(errno.EIO, "synthetic sync failure")
        real_fsync(fd)

    def export():
        with mcp_files.confined_open(folder, folder, target.name, "xb") as dest:
            dest.write(payload)

    with monkeypatch.context() as patch:
        patch.setattr(mcp_files.os, "fsync", sync)
        if fail_sync:
            with pytest.raises(OSError, match="synthetic sync failure"):
                export()
        else:
            export()

    assert len(synced) == 1
    if fail_sync:
        assert list(folder.iterdir()) == []
    else:
        assert target.read_bytes() == payload
        assert list(folder.iterdir()) == [target]


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX replacement of an open file")
def test_posix_export_copy_failure_preserves_a_replacement(posix_export, monkeypatch):
    mcp_files, folder = posix_export
    _fail_export_link(monkeypatch, mcp_files, errno.EPERM)
    target = folder / "transcript.txt"
    replacement = folder / "replacement.txt"
    replacement.write_bytes(b"other writer's transcript")

    def partial_copy(source, output):
        output.write(source.read(3))
        output.flush()
        replacement.replace(target)
        raise OSError(errno.ENOSPC, "synthetic write failure")

    monkeypatch.setattr("shutil.copyfileobj", partial_copy)
    with pytest.raises(OSError, match="synthetic write failure"):
        with mcp_files.confined_open(folder, folder, target.name, "xb") as dest:
            dest.write(b"complete transcript")

    assert target.read_bytes() == b"other writer's transcript"
    assert list(folder.iterdir()) == [target]


@pytest.fixture
def fat_inode_numbers(posix_export, monkeypatch):
    mcp_files, folder = posix_export
    fd_stat = mcp_files.os.fstat
    entry_stat = mcp_files.os.stat

    def simulate_unallocated_inode(info):
        if info.st_size:
            return info
        fields = list(info)
        fields[1] = 999_999_999
        return os.stat_result(fields)

    def stat_at(path, *args, **kwargs):
        info = entry_stat(path, *args, **kwargs)
        return simulate_unallocated_inode(info) if kwargs.get("dir_fd") is not None else info

    monkeypatch.setattr(mcp_files.os, "fstat", lambda fd: simulate_unallocated_inode(fd_stat(fd)))
    monkeypatch.setattr(mcp_files.os, "stat", stat_at)
    return mcp_files, folder


@pytest.mark.parametrize("fail_copy", [False, True], ids=["publish", "rollback"])
def test_posix_export_handles_identity_changes_after_allocation(fat_inode_numbers, monkeypatch, fail_copy):
    mcp_files, folder = fat_inode_numbers
    _fail_export_link(monkeypatch, mcp_files, errno.ENOTSUP)
    target = folder / "transcript.txt"
    payload = b"complete transcript"

    def partial(source, output):
        output.write(source.read(3))
        output.flush()
        raise OSError(errno.ENOSPC, "synthetic write failure")

    def export():
        with mcp_files.confined_open(folder, folder, target.name, "xb") as dest:
            dest.write(payload)

    if fail_copy:
        monkeypatch.setattr("shutil.copyfileobj", partial)
        with pytest.raises(OSError, match="synthetic write failure"):
            export()
        assert list(folder.iterdir()) == []
    else:
        export()
        assert target.read_bytes() == payload
        assert list(folder.iterdir()) == [target]


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX metadata changes on an open file")
@pytest.mark.parametrize("replaced", [False, True], ids=["owned", "replaced"])
def test_posix_export_rollback_distinguishes_empty_fat_files(fat_inode_numbers, monkeypatch, replaced):
    mcp_files, folder = fat_inode_numbers
    monkeypatch.setattr(mcp_files, "sys", SimpleNamespace(platform="darwin"), raising=False)
    _fail_export_link(monkeypatch, mcp_files, errno.ENOTSUP)
    target = folder / "transcript.txt"
    timestamp = 1_800_000_000

    def fail_before_writing(_source, output):
        os.utime(output.fileno(), (timestamp, timestamp))
        if replaced:
            other = folder / "other.txt"
            other.touch()
            os.utime(other, (timestamp, timestamp))
            other.replace(target)
        raise OSError(errno.ENOSPC, "synthetic write failure")

    monkeypatch.setattr("shutil.copyfileobj", fail_before_writing)
    with pytest.raises(OSError, match="synthetic write failure"):
        with mcp_files.confined_open(folder, folder, target.name, "xb") as dest:
            dest.write(b"complete transcript")

    if replaced:
        assert list(folder.iterdir()) == [target]
        assert target.stat().st_mtime == timestamp
    else:
        assert list(folder.iterdir()) == []


def test_local_job_retains_transcript_if_original_media_is_moved(tmp_path):
    from pathlib import Path
    from core.server.jobs import JobManager, STATUS_ERROR

    source = tmp_path / "media.wav"
    source.write_bytes(b"original")

    def transcribe(task, *_args):
        source.rename(source.with_name("moved.wav"))
        result = Path(task.file_path).with_suffix(".txt")
        result.write_text("transcript", encoding="utf-8")
        task.output_paths = [str(result)]

    manager = JobManager(transcribe, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(tmp_path / "outputs"), record_history=False)
    try:
        job_id = manager.submit_local(str(source), str(tmp_path), ["txt"])
        job = manager.get(job_id)
        manager._run_one(job)
        assert job.status == STATUS_ERROR
        assert job.warning == "Results retained by the server; saving beside the original failed."
        kept = manager.output_path(job_id, "txt")
        assert kept and Path(kept).read_text(encoding="utf-8") == "transcript"
    finally:
        manager.stop()


@pytest.mark.parametrize("first_backend", ["faster_whisper", "whisper_cpp"])
def test_stdio_reuses_models_until_their_settings_change(monkeypatch, first_backend):
    from core import config, hardware, server, transcriber
    from core.server import jobs, mcp_stdio

    cfg = {**config.DEFAULT_CONFIG, "model_path": "first", "device": "cpu",
           "transcribe_backend": first_backend}
    monkeypatch.setattr(config, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(hardware, "detect_device_for", lambda cfg: (cfg["device"], "int8"))
    monkeypatch.setattr(transcriber, "config", {})
    for key, value in (("MODEL", None), ("PIPELINE", None), ("MODEL_READY", False),
                       ("_ALT_BACKEND", None), ("_ALT_BACKEND_NAME", ""),
                       ("_DEVICE_DOWNGRADED", False), ("_CUDA_BATCH_SIZE", 0),
                       ("device", "cpu"), ("compute_type", "int8")):
        monkeypatch.setattr(transcriber, key, value)
    loads = []
    alternate = Mock()

    def load(_status):
        assert transcriber.MODEL is None
        assert transcriber._ALT_BACKEND is None
        backend = transcriber.config["transcribe_backend"]
        loads.append((backend, transcriber.config["model_path"], transcriber.device))
        if backend == "whisper_cpp":
            transcriber._ALT_BACKEND = alternate
            transcriber._ALT_BACKEND_NAME = backend
        else:
            transcriber.MODEL = object()
        transcriber.MODEL_READY = True
        return True

    monkeypatch.setattr(transcriber, "load_existing_model", load)
    decode = Mock()
    monkeypatch.setattr(server, "_real_transcribe", decode)
    factory = Mock()
    monkeypatch.setattr(jobs, "JobManager", factory)
    monkeypatch.setattr(mcp_stdio.sys, "stdin", io.StringIO())
    monkeypatch.setattr(mcp_stdio.sys, "stdout", io.StringIO())

    def serve(*_args):
        submit = factory.call_args.args[0]
        submit("first job")
        cfg["batch_size"] = 3
        submit("second job")
        assert transcriber.config["batch_size"] == 3
        cfg["transcribe_backend"] = "faster_whisper"
        cfg["model_path"] = "second"
        submit("changed model")
        cfg["whisper_model"] = "tiny"
        submit("changed catalog selection at the same path")
        cfg["model"] = {**cfg["model"], "hf_repo": "Systran/another-tiny"}
        submit("changed catalog repository at the same path")
        cfg["device"] = "cuda"
        submit("changed device")

    monkeypatch.setattr(mcp_stdio, "serve", serve)
    assert mcp_stdio.main() == 0
    assert loads == [(first_backend, "first", "cpu"),
                     ("faster_whisper", "second", "cpu"),
                     ("faster_whisper", "second", "cpu"),
                     ("faster_whisper", "second", "cpu"),
                     ("faster_whisper", "second", "cuda")]
    assert alternate.unload.call_count == int(first_backend == "whisper_cpp")
    assert decode.call_count == 6


def test_stdio_model_key_follows_saved_catalog_selection(monkeypatch, tmp_path):
    from core import config, model_manager
    from core.server.mcp_stdio import _model_settings

    config_path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(config_path))
    monkeypatch.setattr(config, "_legacy_config_path", lambda: str(tmp_path / "absent.json"))
    monkeypatch.setattr(config, "_LAST_GOOD", None)
    load = config.load_config
    monkeypatch.setattr(config, "load_config", lambda: load(fetch_online=False))
    tiny = model_manager.MODEL_REGISTRY["tiny"]
    config_path.write_text(json.dumps({
        "hub_folder": str(tmp_path / "models"), "transcribe_backend": "faster_whisper",
        "model_catalog": {"local-tiny": {**tiny, "hf_repo": "Systran/another-tiny"}},
    }), encoding="utf-8")

    def select(slug):
        result = call("set_settings", {"settings": {"whisper_model": slug}})["result"]
        assert not result["isError"], result
        return config.load_config()

    base = select("base")
    first = select("tiny")
    replacement = select("local-tiny")
    assert base["model_path"] != first["model_path"]
    assert first["model_path"] == replacement["model_path"]
    assert first["model"]["hf_repo"] != replacement["model"]["hf_repo"]
    target = ("cpu", "int8")
    assert _model_settings(base, target) != _model_settings(first, target)
    assert _model_settings(first, target) != _model_settings(replacement, target)


def test_stdio_oversize_frame_and_diagnostic_isolation(monkeypatch, capsys):
    from core.server import mcp_stdio
    monkeypatch.setattr(mcp_stdio, "MAX_MESSAGE", 80)
    original = mcp.handle

    def noisy(*args, **kwargs):
        print("diagnostic")
        return original(*args, **kwargs)

    monkeypatch.setattr(mcp, "handle", noisy)
    out = io.StringIO()
    mcp_stdio.serve(Mock(), io.StringIO("x" * 100 + '\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n'), out)
    frames = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(frames) == 2 and frames[1]["result"] == {}
    assert "diagnostic" in capsys.readouterr().err


def test_stdio_message_cap_counts_the_frame_not_the_newline(monkeypatch):
    # A frame of exactly MAX_MESSAGE characters is the documented cap (the
    # HTTP transport accepts a body of exactly 1 MiB too); the newline
    # terminator the transport adds is not part of the message.
    from core.server import mcp_stdio
    monkeypatch.setattr(mcp_stdio, "MAX_MESSAGE", 80)
    head = '{"jsonrpc":"2.0","id":"'
    tail = '","method":"ping"}'
    payload = head + "p" * (80 - len(head) - len(tail)) + tail
    assert len(payload) == 80
    oversized = payload + "!"
    out = io.StringIO()
    mcp_stdio.serve(Mock(),
                    io.StringIO(payload + "\n" + oversized + "\n"
                                '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'),
                    out)
    answers = [json.loads(line) for line in out.getvalue().splitlines()]
    assert "error" not in answers[0]
    assert answers[0]["result"] == {}
    assert answers[1]["error"]["code"] == -32700
    assert answers[1]["error"]["message"] == "message too large"
    assert answers[2] == {"jsonrpc": "2.0", "id": 2, "result": {}}


@pytest.mark.parametrize("peer", ["127.0.0.1", "192.168.1.20"])
def test_http_dispatch_uses_actual_peer_not_forwarded_header(peer, monkeypatch, tmp_path):
    from core import config
    from core.server.httpd import JobRequestHandler
    source = tmp_path / "sample.wav"
    source.write_bytes(b"audio")
    monkeypatch.setattr(config, "load_config", lambda: {
        **config.DEFAULT_CONFIG, "mcp_allowed_folders": [str(tmp_path)]})
    request = Mock()
    request.headers = {"Content-Type": "application/json", "X-Forwarded-For": "127.0.0.1"}
    request.client_address = (peer, 1000)
    request._read_json_body.return_value = json.dumps({"jsonrpc": "2.0", "id": 1,
        "method": "tools/call", "params": {"name": "transcribe_file",
        "arguments": {"path": str(source)}}}).encode()
    request._srv.manager.submit_local.return_value = "job"
    JobRequestHandler._mcp_dispatch(request)
    response = request._send_json.call_args.args[1]
    assert response["result"]["isError"] is (peer != "127.0.0.1")
    assert request._srv.manager.submit_local.called is (peer == "127.0.0.1")


@pytest.mark.parametrize("peer,password,saved", [
    ("127.0.0.1", "", True), ("::1", "", True), ("192.168.1.20", "", False),
    ("::ffff:192.168.1.20", "", False), ("192.168.1.20", "secret", True)])
def test_another_device_changes_settings_only_with_a_password(peer, password, saved, monkeypatch):
    from core import config
    from core.server.httpd import JobRequestHandler
    cfg = dict(config.DEFAULT_CONFIG)
    save = Mock()
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    monkeypatch.setattr(config, "save_config", save)
    request = Mock()
    request.headers = {"Content-Type": "application/json", "X-Forwarded-For": "127.0.0.1"}
    request.client_address = (peer, 1000)
    request._srv.token = password  # do_POST has compared it before the dispatch

    def ask(tool, arguments):
        request._read_json_body.return_value = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": arguments}}).encode()
        JobRequestHandler._mcp_dispatch(request)
        return request._send_json.call_args.args[1]["result"]

    answer = ask("set_settings", {"settings": {"batch_size": 4}})
    assert answer["isError"] is not saved and save.called is saved
    if not saved:
        assert "access password" in answer["content"][0]["text"]
    assert ask("get_settings", {})["isError"] is False  # reading stays open


def test_staging_refuses_file_swapped_after_validation(monkeypatch, tmp_path):
    from core.server import mcp_control
    from core.server.jobs import JobManager
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    source = allowed / "sample.wav"
    source.write_bytes(b"media")
    outside = tmp_path / "private.wav"
    outside.write_bytes(b"private")
    probe = allowed / "probe.wav"
    try:
        probe.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation unavailable")
    probe.unlink()
    original = mcp_control.allowed_file

    def swap(*args):
        result = original(*args)
        source.unlink()
        source.symlink_to(outside)
        return result

    monkeypatch.setattr(mcp_control, "allowed_file", swap)
    manager = JobManager(Mock(), jobs_root=str(tmp_path / "jobs"), record_history=False)
    with pytest.raises((OSError, ValueError)):
        manager.submit_local(str(source), str(allowed), ["txt"])
    assert manager.list() == []
    assert outside.read_bytes() == b"private"
    manager.stop()


def test_export_refuses_directory_swapped_after_validation(monkeypatch, tmp_path):
    from core.server import mcp_control
    from core.server.jobs import Job, JobManager
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    sub = allowed / "sub"
    sub.mkdir()
    (sub / "sample.wav").write_bytes(b"media")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sample.wav").write_bytes(b"private")
    probe = allowed / "probe"
    try:
        probe.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    probe.unlink()
    output = tmp_path / "result.txt"
    output.write_text("transcript")
    original = mcp_control.allowed_file

    def swap(*args):
        result = original(*args)
        sub.rename(allowed / "saved")
        sub.symlink_to(outside, target_is_directory=True)
        return result

    monkeypatch.setattr(mcp_control, "allowed_file", swap)
    job = Job("job", "upload", ["txt"], local_source=str(sub / "sample.wav"),
              local_root=str(allowed), outputs=[("txt", str(output))])
    manager = JobManager(Mock(), record_history=False, jobs_root=str(tmp_path / "jobs"))
    with pytest.raises((OSError, ValueError)):
        manager._export_local_outputs(job)
    assert list(outside.iterdir()) == [outside / "sample.wav"]
    manager.stop()


def test_stdio_invalid_utf8_becomes_parse_error():
    from core.server.mcp_stdio import serve
    out = io.StringIO()
    serve(Mock(), io.TextIOWrapper(io.BytesIO(b"\xff\n"), encoding="utf-8"), out)
    assert json.loads(out.getvalue())["error"]["code"] == -32700


@pytest.mark.parametrize("arguments,windowed", [(["mcp"], False),
    (["--safe-mode", "mcp"], False), (["mcp"], True)])
def test_cli_stdio_process_round_trip(tmp_path, arguments, windowed):
    import subprocess
    import sys
    import os
    if windowed and os.name != "nt":
        pytest.skip("Windows inherited pipe restoration")
    script = '''
import json, sys, platformdirs
from core import config
root = sys.argv[1]
for name in ('user_config_dir', 'user_cache_dir', 'user_data_dir', 'user_log_dir', 'user_state_dir'):
    setattr(platformdirs, name, lambda *a, **k: root)
config.load_config = lambda: dict(config.DEFAULT_CONFIG)
import gui
gui._activate_safe_mode = lambda: None
if sys.argv[3] == 'True':
    sys.stdin = sys.stdout = None
sys.argv = ['gui.py', *json.loads(sys.argv[2])]
raise SystemExit(gui.main())
'''
    frames = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18"}},
              {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
              {"jsonrpc": "2.0", "id": 3, "method": "ping"}]
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), json.dumps(arguments), str(windowed)],
                            input="".join(json.dumps(frame) + "\n" for frame in frames),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    answers = [json.loads(line) for line in result.stdout.splitlines()]
    assert [answer["id"] for answer in answers] == [1, 2, 3]
    assert len(answers[1]["result"]["tools"]) == 10
    assert answers[2]["result"] == {}

@pytest.mark.parametrize("enabled,ceiling", [(True, 60), (False, 70), (True, 90)])
def test_temperature_settings_save_and_reach_assistant_jobs(monkeypatch, tmp_path, enabled, ceiling):
    from core import config
    cfg = dict(config.DEFAULT_CONFIG)
    media = tmp_path / "media.wav"
    media.write_bytes(b"media")
    cfg["mcp_allowed_folders"] = [str(tmp_path)]
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    save = Mock()
    monkeypatch.setattr(config, "save_config", save)
    values = {"gpu_temperature_limit_enabled": enabled, "gpu_temperature_limit_c": ceiling}
    response = call("set_settings", {"settings": values})
    assert response["result"]["isError"] is False
    save.assert_called_once_with(cfg)
    settings = call("get_settings")["result"]["structuredContent"]["settings"]
    assert all(settings[key] == value for key, value in values.items())
    for tool, args, submit in [("transcribe_file", {"path": str(media)}, "submit_local"),
                               ("transcribe_url", {"url": "https://example.com/media"}, "submit_url")]:
        manager = Mock()
        getattr(manager, submit).return_value = "job"
        assert call(tool, args, manager=manager)["result"]["isError"] is False
        options = getattr(manager, submit).call_args.kwargs["options"]
        assert all(options[key] == value for key, value in values.items())
        assert config._validate_overrides(options, tmp_path) == options
        from core import transcriber as tr
        from core.task import TranscriptionTask
        monkeypatch.setattr(tr, "config", dict(config.DEFAULT_CONFIG))
        monkeypatch.setattr(tr, "load_config", lambda: cfg)
        (tmp_path / config.PROJECT_FILE_NAME).write_text(json.dumps(options), encoding="utf-8")
        before = dict(tr.config)
        with tr._runtime_overrides_scope(TranscriptionTask(str(media))):
            assert all(tr.config[key] == value for key, value in values.items())
        assert all(tr.config[key] == before[key] for key in values)


@pytest.mark.parametrize("values", [
    {"gpu_temperature_limit_c": 59}, {"gpu_temperature_limit_c": 91},
    {"gpu_temperature_limit_c": True}, {"gpu_temperature_limit_c": 83.0},
    {"gpu_temperature_limit_c": "83"}, {"gpu_temperature_limit_enabled": 1},
])
def test_invalid_temperature_settings_are_atomic(monkeypatch, values):
    from core import config
    cfg = dict(config.DEFAULT_CONFIG)
    original = dict(cfg)
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    save = Mock()
    monkeypatch.setattr(config, "save_config", save)
    response = call("set_settings", {"settings": {"batch_size": 4, **values}})
    assert response["result"]["isError"] is True
    save.assert_not_called()
    assert cfg == original


# --- transcribe_file: language pair, clip window, local staging size --------------

@pytest.fixture
def local_cfg(monkeypatch, tmp_path):
    """The app configuration with tmp_path granted; the engine checks are neutral."""
    from core import config
    from core.server import httpd
    cfg = {**config.DEFAULT_CONFIG, "mcp_allowed_folders": [str(tmp_path)]}
    monkeypatch.setattr(config, "load_config", lambda: cfg)
    monkeypatch.setattr(httpd, "_server_engine_is_faster_whisper", lambda: True)
    monkeypatch.setattr(httpd, "english_only_problem", lambda _language: None)
    return cfg


@pytest.fixture
def local_media(local_cfg, tmp_path):
    media = tmp_path / "talk.wav"
    media.write_bytes(b"media")
    return media


def _file_call(media, **arguments):
    manager = Mock()
    manager.submit_local.return_value = "job"
    response = call("transcribe_file", {"path": str(media), **arguments}, manager=manager)
    return response["result"], manager


def _error_text(result):
    assert result["isError"] is True
    return result["content"][0]["text"]


def test_file_language_pair_reaches_the_job(local_media):
    result, manager = _file_call(local_media, languages=["FA-ir", "en"])
    assert result["isError"] is False
    (path, _root, _formats, language), kwargs = manager.submit_local.call_args
    assert (language, kwargs["language2"]) == ("fa", "en")
    assert kwargs["clip_start"] is None and kwargs["clip_end"] is None


def test_file_without_a_pair_sends_no_second_language(local_media):
    result, manager = _file_call(local_media, language="en")
    assert result["isError"] is False
    assert manager.submit_local.call_args.args[3] == "en"
    assert manager.submit_local.call_args.kwargs["language2"] == ""


def test_file_pair_ignores_the_saved_default_language(local_media, local_cfg):
    local_cfg["mcp_language"] = "de"
    for extra in ({}, {"language": None}, {"language": ""}, {"language": "  "}):
        result, manager = _file_call(local_media, languages=["fa", "en"], **extra)
        assert result["isError"] is False, extra
        assert manager.submit_local.call_args.args[3] == "fa"


@pytest.mark.parametrize("pair", [
    [], ["en"], ["en", "fa", "de"], ["en", "en"], ["en", "EN-us"], ["en", ""], ["", "en"],
    ["en", None], ["en", 3], [["en"], "fa"], "en,fa", "en", {"0": "en", "1": "fa"}, 7, True,
    ["en", "xx"], ["xx", "en"],
])
def test_file_refuses_a_bad_pair(local_media, pair):
    result, manager = _file_call(local_media, languages=pair)
    assert "language" in _error_text(result)
    manager.submit_local.assert_not_called()


def test_file_refuses_language_together_with_a_pair(local_media):
    result, manager = _file_call(local_media, language="en", languages=["en", "fa"])
    text = _error_text(result)
    assert "language" in text and "languages" in text
    manager.submit_local.assert_not_called()


def test_file_null_pair_is_no_pair(local_media):
    result, manager = _file_call(local_media, language="fa", languages=None)
    assert result["isError"] is False
    assert manager.submit_local.call_args.args[3] == "fa"
    assert manager.submit_local.call_args.kwargs["language2"] == ""


def test_file_pair_needs_the_whisper_engine(local_media, monkeypatch):
    from core.server import httpd
    monkeypatch.setattr(httpd, "_server_engine_is_faster_whisper", lambda: False)
    result, manager = _file_call(local_media, languages=["en", "fa"])
    assert "faster-whisper" in _error_text(result)
    manager.submit_local.assert_not_called()


@pytest.mark.parametrize("pair", [["en", "fa"], ["fa", "en"]])
def test_file_pair_applies_the_english_only_guard_to_both_codes(local_media, monkeypatch, pair):
    from core.server import httpd
    monkeypatch.setattr(httpd, "english_only_problem",
                        lambda language: None if language == "en" else "english only")
    result, manager = _file_call(local_media, languages=pair)
    assert _error_text(result) == "english only"
    manager.submit_local.assert_not_called()


def test_file_clip_window_reaches_the_job(local_media):
    result, manager = _file_call(local_media, clip_start=10, clip_end=20.5)
    assert result["isError"] is False
    kwargs = manager.submit_local.call_args.kwargs
    assert (kwargs["clip_start"], kwargs["clip_end"]) == (10.0, 20.5)
    _result, manager = _file_call(local_media, clip_end=30)
    assert manager.submit_local.call_args.kwargs["clip_start"] is None
    assert manager.submit_local.call_args.kwargs["clip_end"] == 30.0
    # The URL tool treats a start of 0 as "from the beginning"; so does this one.
    _result, manager = _file_call(local_media, clip_start=0, clip_end=5)
    assert manager.submit_local.call_args.kwargs["clip_start"] is None


@pytest.mark.parametrize("clip,needle", [
    ({"clip_start": 30, "clip_end": 10}, "clip_end"),
    ({"clip_start": 30, "clip_end": 30}, "clip_end"),
    ({"clip_start": -1}, "clip_start"),
    ({"clip_end": -5}, "clip_end"),
    ({"clip_end": 0}, "clip_end"),
    ({"clip_start": True}, "clip_start"),
    ({"clip_end": "9"}, "clip_end"),
    ({"clip_start": float("nan")}, "clip_start"),
    ({"clip_end": float("inf")}, "clip_end"),
])
def test_file_refuses_a_bad_clip_window(local_media, clip, needle):
    result, manager = _file_call(local_media, **clip)
    assert needle in _error_text(result)
    manager.submit_local.assert_not_called()


def test_file_clip_and_pair_together(local_media):
    result, manager = _file_call(local_media, languages=["en", "fa"], clip_start=1, clip_end=2)
    assert result["isError"] is False
    kwargs = manager.submit_local.call_args.kwargs
    assert (kwargs["language2"], kwargs["clip_start"], kwargs["clip_end"]) == ("fa", 1.0, 2.0)


def test_file_still_refuses_unknown_arguments(local_media):
    result, manager = _file_call(local_media, url="https://example.com/a")
    assert "url" in _error_text(result)
    manager.submit_local.assert_not_called()


def test_file_schema_lists_pair_and_clip():
    tool = next(t for t in mcp.tool_definitions() if t["name"] == "transcribe_file")
    schema = tool["inputSchema"]
    assert schema["additionalProperties"] is False and schema["required"] == ["path"]
    pair = schema["properties"]["languages"]
    assert pair["type"] in ("array", ["array", "null"])
    assert pair["minItems"] == 2 and pair["maxItems"] == 2 and pair["items"]["type"] == "string"
    assert schema["properties"]["clip_start"]["minimum"] == 0
    assert schema["properties"]["clip_end"]["exclusiveMinimum"] == 0
    assert "language" in schema["properties"] and "formats" in schema["properties"]
    for key in ("languages", "clip_start", "clip_end"):
        assert schema["properties"][key]["description"]
    assert "languages" in tool["description"] or "languages" in pair["description"]


def test_file_refusal_from_the_manager_is_a_plain_tool_error(local_media):
    manager = Mock()
    manager.submit_local.side_effect = ValueError("not enough free disk space to stage this file")
    response = call("transcribe_file", {"path": str(local_media)}, manager=manager)
    assert _error_text(response["result"]) == "not enough free disk space to stage this file"


def _manager(tmp_path, **kwargs):
    from core.server.jobs import JobManager
    return JobManager(Mock(), jobs_root=str(tmp_path / "jobs"), record_history=False, **kwargs)


def test_local_job_carries_pair_and_clip(tmp_path):
    from core.server.jobs import _ServerTask
    source = tmp_path / "media.wav"
    source.write_bytes(b"audio")
    manager = _manager(tmp_path)
    job_id = manager.submit_local(str(source), str(tmp_path), ["txt"], "fa", language2="en",
                                  clip_start=5.0, clip_end=9.5)
    task = _ServerTask(manager.get(job_id))
    assert task.languages == ("fa", "en") and task.language == "fa"
    assert (task.clip_start, task.clip_end) == (5.0, 9.5)
    from core.transcriber import mixed_language_pair
    assert mixed_language_pair(task) == ("fa", "en")  # what the engine reads
    manager.stop()


def test_local_job_without_a_pair_has_no_languages(tmp_path):
    from core.server.jobs import _ServerTask
    source = tmp_path / "media.wav"
    source.write_bytes(b"audio")
    manager = _manager(tmp_path)
    task = _ServerTask(manager.get(manager.submit_local(str(source), str(tmp_path), ["txt"], "fa")))
    assert task.languages is None and (task.clip_start, task.clip_end) == (None, None)
    manager.stop()


def test_local_media_is_not_held_to_the_download_cap(tmp_path):
    # The download cap bounds a transfer from the network; a file the owner
    # granted is limited by free disk space only.
    source = tmp_path / "long.wav"
    source.write_bytes(b"x" * 4096)
    manager = _manager(tmp_path, max_download_bytes=16)
    job = manager.get(manager.submit_local(str(source), str(tmp_path), ["txt"]))
    assert os.path.getsize(job.media_path) == 4096
    manager.stop()


def test_local_media_refused_when_the_disk_is_short(tmp_path, monkeypatch):
    from core.server import jobs
    source = tmp_path / "long.wav"
    source.write_bytes(b"x" * 4096)
    manager = _manager(tmp_path)
    monkeypatch.setattr(jobs.shutil, "disk_usage",
                        lambda _path: SimpleNamespace(total=10**9, used=10**9 - 1000, free=1000))
    with pytest.raises(ValueError, match="free disk space") as caught:
        manager.submit_local(str(source), str(tmp_path), ["txt"])
    assert "FLAC" in str(caught.value) and str(tmp_path) not in str(caught.value)
    assert manager.list() == []
    assert not any((tmp_path / "jobs").iterdir())
    manager.stop()


@pytest.mark.parametrize("free_mib,fits", [(2048, True), (400, False)])
def test_staging_space_for_a_527_mib_wav(monkeypatch, free_mib, fits):
    # 104 minutes of 44.1 kHz 16-bit mono: sized by arithmetic, never written.
    from core.server import jobs
    size = 527 * 1024 * 1024
    monkeypatch.setattr(jobs.shutil, "disk_usage",
                        lambda _path: SimpleNamespace(total=10**12, used=0, free=free_mib * 1024 * 1024))
    if fits:
        jobs.require_staging_space("anywhere", size)
        return
    with pytest.raises(ValueError, match="free disk space") as caught:
        jobs.require_staging_space("anywhere", size)
    assert "527 MiB" in str(caught.value) and "400 MiB" in str(caught.value)


def test_copy_refuses_a_source_that_grew_or_shrank():
    import io
    from core.server import jobs
    dest = io.BytesIO()
    jobs.copy_local_media(io.BytesIO(b"abcd"), dest, 4)
    assert dest.getvalue() == b"abcd"
    grown = io.BytesIO()
    with pytest.raises(ValueError, match="changed while"):
        jobs.copy_local_media(io.BytesIO(b"abcdef"), grown, 4)
    assert len(grown.getvalue()) <= 5
    with pytest.raises(ValueError, match="changed while"):
        jobs.copy_local_media(io.BytesIO(b"ab"), io.BytesIO(), 4)
    empty = io.BytesIO()
    jobs.copy_local_media(io.BytesIO(b""), empty, 0)
    assert empty.getvalue() == b""


def test_assistant_docs_list_every_transcribe_file_argument_and_no_stale_cap():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[2] / "docs" / "AI_ASSISTANTS.md").read_text(encoding="utf-8")
    tool = next(t for t in mcp.tool_definitions() if t["name"] == "transcribe_file")
    for key in tool["inputSchema"]["properties"]:
        assert f"`{key}`" in doc, key
    assert "512 MiB" not in doc


def test_tool_reports_the_disk_refusal_with_its_advice(local_media, tmp_path, monkeypatch):
    from core.server import jobs
    manager = _manager(tmp_path)
    monkeypatch.setattr(jobs.shutil, "disk_usage",
                        lambda _path: SimpleNamespace(total=10**9, used=10**9, free=0))
    response = call("transcribe_file", {"path": str(local_media)}, manager=manager)
    text = _error_text(response["result"])
    assert "free disk space" in text and "FLAC" in text and "MiB" in text
    assert str(tmp_path) not in text and "failed" not in text
    assert manager.list() == []
    manager.stop()


# --- transcribe_file: a language with a model trained for it -------------------------------------

@pytest.fixture
def persian_model(monkeypatch):
    """The server runs faster-whisper and the Persian model is installed here (ADR 0016)."""
    from core import language_models as lm
    from core import transcriber as tr
    monkeypatch.setitem(tr.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(tr.config, "nvidia_asr_model_id", "nvidia/parakeet-tdt-0.6b-v3")
    monkeypatch.setattr(lm, "installed_here",
                        lambda row, cfg=None: row.engine == lm.ENGINE_TRANSFORMERS)
    row = lm.LANGUAGE_MODELS["fa"]
    return row.model, row.name


def test_file_job_runs_on_the_language_model_like_a_link_job(local_media, persian_model):
    result, manager = _file_call(local_media, language="fa")
    assert result["isError"] is False
    assert manager.submit_local.call_args.kwargs["language_model"] == persian_model
    # The same choice the link tool and the HTTP routes make for the same language.
    from core.server.httpd import job_language_model
    assert job_language_model("fa") == persian_model


def test_file_job_uses_the_saved_default_language_to_pick_the_model(local_media, local_cfg, persian_model):
    local_cfg["mcp_language"] = "fa"
    result, manager = _file_call(local_media)
    assert result["isError"] is False
    assert manager.submit_local.call_args.kwargs["language_model"] == persian_model


@pytest.mark.parametrize("extra", [{"language": "en"}, {"language": ""}, {"languages": ["fa", "en"]}])
def test_file_job_without_a_model_for_its_language_sends_none(local_media, persian_model, extra):
    # English, auto-detect and a mixed-language pair stay on the general model.
    result, manager = _file_call(local_media, **extra)
    assert result["isError"] is False
    assert "language_model" not in manager.submit_local.call_args.kwargs


def test_file_job_asks_for_the_model_with_both_languages(local_media, monkeypatch):
    from core.server import httpd
    asked = []

    def choose(language, language2=""):
        asked.append((language, language2))
        return "some/model", "Some model"

    monkeypatch.setattr(httpd, "job_language_model", choose)
    _result, manager = _file_call(local_media, languages=["fa", "en"])
    assert asked == [("fa", "en")]
    assert manager.submit_local.call_args.kwargs["language_model"] == ("some/model", "Some model")


def test_file_job_is_not_queued_when_the_language_is_refused(local_media, persian_model, monkeypatch):
    from core.server import httpd
    monkeypatch.setattr(httpd, "job_language_model",
                        lambda *a: pytest.fail("the choice must follow validation"))
    result, manager = _file_call(local_media, language="xx")
    assert "language" in _error_text(result)
    manager.submit_local.assert_not_called()


def test_local_job_carries_the_language_model(tmp_path):
    from core.server.jobs import _ServerTask
    source = tmp_path / "media.wav"
    source.write_bytes(b"audio")
    manager = _manager(tmp_path)
    job_id = manager.submit_local(str(source), str(tmp_path), ["txt"], "fa",
                                  language_model=("some/model", "Some model"))
    task = _ServerTask(manager.get(job_id))
    assert task.language_model == "some/model"
    assert manager.get(job_id).public_dict()["language_model"] == "Some model"
    plain = manager.get(manager.submit_local(str(source), str(tmp_path), ["txt"], "en"))
    assert _ServerTask(plain).language_model == "" and "language_model" not in plain.public_dict()
    manager.stop()


def test_assistant_docs_say_a_file_job_uses_the_language_model():
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[2] / "docs" / "AI_ASSISTANTS.md").read_text(encoding="utf-8")
    assert "`language_model`" in doc and "trained for it" in doc


@pytest.mark.parametrize("tool", ["transcribe_file", "transcribe_url"])
def test_language_help_distinguishes_saved_default_from_auto_detection(
    tool, local_media, local_cfg, persian_model,
):
    import re

    local_cfg["mcp_language"] = "fa"
    for extra, expected in [({}, "fa"), ({"language": None}, ""), ({"language": ""}, "")]:
        manager = Mock()
        if tool == "transcribe_file":
            args, submit = {"path": str(local_media)}, manager.submit_local
        else:
            args, submit = {"url": "https://example.com/media"}, manager.submit_url
        submit.return_value = "job"
        result = call(tool, {**args, **extra}, manager=manager)["result"]
        assert result["isError"] is False
        assert submit.call_args.args[-1] == expected
        assert submit.call_args.kwargs.get("language_model") == (persian_model if expected else None)

    schema = next(t["inputSchema"] for t in mcp.tool_definitions() if t["name"] == tool)
    help_text = schema["properties"]["language"]["description"].lower()
    assert re.search(r"omit[^.;]*saved", help_text), help_text
    assert re.search(r"null[^.;]*(?:empty|''|\"\")[^.;]*auto", help_text), help_text


def test_unsupported_language_explains_explicit_detection(local_cfg):
    local_cfg["mcp_language"] = "fa"
    result = call("transcribe_url", {"url": "https://example.com/audio", "language": "bad-code"})["result"]
    assert result["isError"]
    hint = result["content"][0]["text"]
    assert "null or an empty string to auto-detect" in hint


def test_every_media_type_of_the_app_is_accepted(tmp_path):
    from core.media_types import MEDIA_EXTENSIONS
    from core.server import mcp_control

    cfg = {"mcp_allowed_folders": [str(tmp_path)]}
    for ext in MEDIA_EXTENSIONS:
        media = tmp_path / ("clip" + ext.upper())
        media.write_bytes(b"media")
        assert mcp_control.allowed_file(str(media), cfg)[0] == media.resolve()


def test_a_file_that_is_not_media_is_refused_for_its_type(tmp_path):
    from core.server import mcp_control

    cfg = {"mcp_allowed_folders": [str(tmp_path)]}
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    with pytest.raises(mcp._ToolError, match=r"'\.txt' is not a supported media type.*\.mts"):
        mcp_control.allowed_file(str(notes), cfg)
    folder = tmp_path / "folder.wav"
    folder.mkdir()
    with pytest.raises(mcp._ToolError, match="existing regular"):
        mcp_control.allowed_file(str(folder), cfg)
