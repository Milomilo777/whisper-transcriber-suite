"""Budget for UTF-8 file names and the suffixes the server itself adds."""

from contextlib import contextmanager

from core.server import jobs, mcp_control, mcp_files


def test_upload_name_fits_a_255_byte_component():
    name = jobs._safe_filename("\u4e00" * 90 + ".wav")
    assert name.endswith(".wav")
    assert len(name.encode("utf-8")) <= 255


def test_mcp_export_accounts_for_job_id_and_index(tmp_path, monkeypatch):
    source = tmp_path / ("\u4e00" * 80 + ".wav")
    assert len(source.name.encode("utf-8")) <= 255
    monkeypatch.setattr(mcp_control, "allowed_file", lambda *_: (source, tmp_path))
    result = tmp_path / "transcript.txt"
    result.write_bytes(b"transcript")
    names = []

    @contextmanager
    def capture(parent, root, name, mode):
        names.append(name)
        # Use a real descriptor for the exporter's flush and fsync.
        with (tmp_path / "copy").open(mode) as out:
            yield out

    monkeypatch.setattr(mcp_files, "confined_open", capture)
    job = jobs.Job("a" * 32, "upload", ["txt"], local_source=str(source),
                   local_root=str(tmp_path), outputs=[("txt", str(result))])
    jobs.JobManager(lambda *_: None, jobs_root=str(tmp_path / "jobs"))._export_local_outputs(job)
    assert names[0].endswith(f".{job.job_id}.0.txt")
    assert len(names[0].encode("utf-8")) <= 255
