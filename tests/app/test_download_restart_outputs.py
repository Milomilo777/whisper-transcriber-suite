"""A resumed job may reuse only its own outputs, and only complete creator text."""
import json
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds, format_service as fs
from app.services.playlist_service import downloaded
from core.history import HistoryDB
from tests.app.test_download_recovery import window
from tests.app.test_playlist_queue import videos, queue, add


@pytest.mark.parametrize("case", ["last", "edges", "middle", "sparse", "exact", "region", "full", "wrong",
                                  "stretched", "interlude", "short_end", "unknown_end", "unknown_short_end",
                                  "short_start", "short_start_30", "short_complete"])
def test_complete_creator_language(tmp_path, monkeypatch, case):
    app, service = queue(monkeypatch)
    app.download_events, app.app_config, app.entry_file = Queue(), {}, __file__
    add(service, 1, captions_first=True, caption_formats=("txt",))
    task, = app.download_queue
    task.folder, task._run_generation = str(tmp_path), 1
    langs = ["fa-IR"] if case == "region" else ["fa-IR", "fa"]
    info = dict(id="0", duration=1800, subtitles={k: [{}] for k in langs})
    if case.startswith("unknown"):
        info.pop("duration")
    if case.startswith("short"):
        info["duration"] = 30 if case.endswith("_30") else 25
    monkeypatch.setattr(fs, "probe_video", Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(info))))
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(service, "maybe_update_yt_dlp", Mock())
    monkeypatch.setattr(service, "_media_phase", Mock())
    for method in ("begin_download", "end_download"):
        monkeypatch.setattr(ds.yt_dlp_update, method, Mock())
    monkeypatch.setattr(service, "build_subtitle_command", lambda t, c, **kw: ds.build_subtitle_command(
        t, c, yt_dlp_path="tool", bin_path=""))
    asked = []

    def stamp(i):
        return f"00:{i//60:02}:{i%60:02}.000"

    def spawn(cmd, **kwargs):
        asked.append(cmd[cmd.index("--sub-langs")+1])
        lines = ['wts-caption-id:"0"']
        for code in (langs if case == "exact" else ["fa-IR"] if case in ("region", "wrong") else ["fa"]):
            path = Path(cmd[cmd.index("-o")+1]).with_name("درس‌ها." + code + ".vtt")
            times = {"last": [1796], "edges": [0, 1796], "middle": range(500, 1300, 4),
                     "stretched": [0], "interlude": [0, *range(140, 1800, 4)],
                     "short_end": [22], "unknown_end": [1796], "unknown_short_end": [22],
                     "short_start": [0], "short_start_30": [0], "short_complete": range(0, 24, 3),
                     "sparse": range(0, 1800, 60)}.get(case, range(0, 1800, 4))
            path.write_text("WEBVTT\n\n" + "".join(
                f"{stamp(i)} --> {stamp(1800 if case == 'stretched' else i+3)}\n中文 می‌روم {code}\n\n"
                for i in times), encoding="utf8")
            lines.append(f"Writing video subtitles to: {path}")
        return SimpleNamespace(stdout=lines, wait=lambda: 0)

    monkeypatch.setattr(ds.subprocess, "Popen", spawn)
    service._run_claimed_task(task, 1)
    ok = case in ("exact", "region", "full", "interlude", "short_complete")
    assert task.caption_only == ok
    assert service._media_phase.call_count == int(not ok)
    if ok:
        expected = "fa-IR" if case == "region" else "fa"
        assert [p.name for p in tmp_path.glob("*.vtt")] == [f"درس‌ها.{expected}.vtt"]
        assert asked == [expected]
    else:
        assert not list(tmp_path.glob("*.txt"))
        assert any(e[0] == "log" and "Using media" in str(e[-1]) for e in app.download_events.queue)


@pytest.mark.parametrize("repeat", [
    "later", "tie", "surviving", "ambiguous", "boundary", "later_ambiguous",
    "unknown", "unknown_tie", "unknown_after_transcript", "unknown_after_legacy",
    "unknown_with_legacy", "unknown_before_legacy",
])
def test_same_title_transcript_is_bounded(tmp_path, repeat):
    path = tmp_path / "خانه‌ام 中文.mp3"
    sub = tmp_path / "عربي.txt"
    entries = videos(2)
    with HistoryDB(tmp_path / "history.db") as db:
        earlier = repeat in ("surviving", "unknown_after_transcript")
        for i, entry in enumerate(entries):
            path.write_bytes(b"media" * (i+1))
            anonymous_index = 0 if repeat == "unknown_before_legacy" else 1
            unknown = i == anonymous_index and repeat.startswith("unknown")
            url = "https://example.org/lesson" if unknown else entry.url
            simultaneous = repeat in ("tie", "unknown_tie", "unknown_with_legacy", "unknown_before_legacy")
            row = db.insert_download(url, started_at=10 if simultaneous else 10 + 20*i)
            db.finish_download(row, "finished", [str(path)],
                               media_info=None if unknown or repeat.endswith("legacy") else {
                                   "stamp": ds._media_stamp(str(path))})
            db._conn.execute("UPDATE downloads SET finished_at=started_at WHERE id=?", (row,))
            # Dispatch while the intended recording is actually at this path.
            if i == (0 if earlier else 1):
                start = 20 if earlier else 30 if repeat == "boundary" else 40
                tr = db.insert_transcription(str(path), started_at=start)
                db.finish_transcription(tr, "finished", [str(sub)])
        sub.write_text("ไทย", encoding="utf8")
        uncertain = repeat in ("ambiguous", "boundary", "later_ambiguous", "unknown", "unknown_tie",
                               "unknown_after_legacy")
        if earlier or uncertain or repeat.endswith("legacy"):
            path.rename(tmp_path / "archive.mp3")
        if repeat == "ambiguous":
            db._conn.execute("UPDATE downloads SET finished_at=40")
        if repeat == "later_ambiguous":
            db._conn.execute("UPDATE downloads SET finished_at=35")
        expected = set() if uncertain else {("youtube", "0" if earlier or repeat == "unknown_with_legacy" else "1")}
        assert downloaded(db, entries) == expected


def job(tmp_path, db):
    w = window(db)
    w.entry_file, w.download_events = __file__, Queue()
    task = VideoDownloadTask("https://example.org/watch", str(tmp_path), "Audio",
                             dict(mode="Audio", audio=dict(kind="best_audio"), video=None, output="mp3"),
                             "درس‌ها", subtitles_enabled=True, subtitle_lang="fa")
    w.download_queue.append(task)
    w.refresh_download_queue()
    task.status = "running"
    w.download_service._start_history(task)
    return w, task


def restore(db):
    db.mark_interrupted_on_launch()
    w = window(db)
    w.entry_file, w.download_events = __file__, Queue()
    w.download_service.restore_queue(w.download_service.recovery_candidates(), True)
    task, = w.download_queue
    return w, task


@pytest.mark.parametrize("change", ["none", "replace", "job", "active", "foreign", "folder", "missing", "row",
                                    "legacy"])
def test_cancel_restored_claim(tmp_path, monkeypatch, change):
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path/"claims.json")
    with HistoryDB(tmp_path/"history.db") as db:
        w, task = job(tmp_path, db)
        dest = str(tmp_path/"درس‌ها.mp3")
        part = Path(dest+".part")
        w.download_service._claim_names(task, ["tool", "-o", dest], [ds.download_guard.PlannedItem(dest,dest)], [])
        part.write_bytes(b"audio"*500)
        task.partial_paths = [dest]
        ds._note_claim_files(task, [str(part)])
        ds._release_run_claims(task)
        App.pause_download(w, task)
        monkeypatch.setattr(ds, "_SESSION", "new")
        w, task = restore(db)
        claims = ds._load_claims()
        stem, = claims
        record = claims[stem]
        if change == "replace":
            part.write_bytes(b"replacement")
        if change == "job":
            task.url += "?other"
        if change == "folder":
            task.folder = str(tmp_path / "中文")
        if change == "active":
            assert ds._hold_run_names({stem}, id(w)) is None
        if change == "foreign":
            record["task"] = "other"
        if change == "row":
            record["job"] += 1
        if change == "missing":
            record.pop("identities")
        if change == "legacy":
            record.pop("checked_inventory", None)
        ds._save_claims(claims)
        try:
            App.cancel_download(w, task)
            assert part.exists() == (change != "none")
            if change == "none":
                assert not ds._load_claims()
        finally:
            ds._release_run_claims(w)


@pytest.mark.parametrize("mode", ["resume", "restart", "edit", "missing", "edited_caption", "new", "collision",
                                  "interrupted", "restamped", "in_memory", "changed_during_export",
                                  "late_number", "late_changed", "late_retry", "late_edit", "retry", "retry_edit"])
def test_resumed_subtitle_receipts(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path/"claims.json")
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    text = "می‌روم 中文 ไทย"
    source = tmp_path/"درس‌ها.fa.vtt"
    if mode == "collision":
        source.write_bytes(b"prior")

    def spawn(cmd, **kwargs):
        path = Path(cmd[cmd.index("-o")+1]).with_name(source.name)
        path.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:03.000\n"+text+"\n", encoding="utf8")
        return SimpleNamespace(stdout=[f"Writing video subtitles to: {path}"], wait=lambda: 0)

    monkeypatch.setattr(ds.subprocess, "Popen", spawn)

    def run(w, task):
        s = w.download_service
        monkeypatch.setattr(s, "_reserve_name", lambda *a: None)
        monkeypatch.setattr(s, "build_subtitle_command", lambda t, c, **kw: ds.build_subtitle_command(
            t, c, yt_dlp_path="tool", bin_path=""))
        task._run_generation = getattr(task, "_run_generation", 0) + 1
        task.status = "running"
        s._start_history(task)
        assert not s._subtitle_phase(task, task._run_generation)

    def files():
        return set(p for p in tmp_path.iterdir() if p.suffix in (".vtt", ".txt", ".otr", ".docx"))

    with HistoryDB(tmp_path/"history.db") as db:
        w, task = job(tmp_path, db)
        with monkeypatch.context() as patch:
            if mode == "changed_during_export":
                export = ds.write_subtitle_extra_formats

                def change_then_export(path, **kwargs):
                    source.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:03.000\nDifferent\n", encoding="utf8")
                    return export(path, **kwargs)

                patch.setattr(ds, "write_subtitle_extra_formats", change_then_export)
            run(w, task)
        if mode in ("late_retry", "late_edit"):
            if mode == "late_edit":
                import os
                old = source.with_suffix(".txt")
                stamp = old.stat()
                old.write_bytes(b"x" * stamp.st_size)
                os.utime(old, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            task.status = "error"
            db.finish_download(task.history_id, "error", [])
            App._rerun_download(w, task)
            task = w.download_queue[-1]
            run(w, task)
        if mode.startswith("late_"):
            media = tmp_path/"درس‌ها.mp3"
            media.write_bytes(b"unrelated")
            plan = [ds.download_guard.PlannedItem(str(media), str(media))]
            s = w.download_service
            _, _, _, number = s._claim_names(task, ["tool", "-o", str(media)], plan, [])
            assert number == 1
            if mode == "late_changed":
                source.with_suffix(".txt").write_bytes(b"edited")
            s._renumber_subtitles(task, plan, 0, number)
            if mode == "late_edit":
                assert old.read_bytes() == b"x" * stamp.st_size
            source = tmp_path/"درس‌ها (1).fa.vtt"
            part = tmp_path/"درس‌ها (1).mp3.part"
            part.write_bytes(b"part")
            ds._note_claim_files(task, [str(part)])
            ds._release_run_claims(task)
        before = files()
        assert len(before) >= 3
        if mode in ("retry", "retry_edit"):
            task.status = "error"
            db.finish_download(task.history_id, "error", [])
            if mode == "retry_edit":
                source.write_bytes(b"edit")
            App._rerun_download(w, task)
            run(w, w.download_queue[-1])
            if mode == "retry_edit":
                assert source.read_bytes() == b"edit"
                assert before < files()
            else:
                assert files() == before
            return
        if mode != "interrupted":
            App.pause_download(w, task)
    with HistoryDB(tmp_path/"history.db") as db:
        if mode not in ("resume", "in_memory"):
            w, task = restore(db)
        else:
            w.history = db
        old = next(tmp_path.glob("*.txt"))
        if mode == "in_memory":
            task.subtitle_receipts = {}
            task.caption_only = True
            w.download_service.build_subtitle_command = lambda t, c, **kw: ds.build_subtitle_command(
                t, c, yt_dlp_path="tool", bin_path="")
            task.paused = False
            paths, *_ = w.download_service._run_subtitle_process(task, "fa")
            assert paths == [str(source)]
            return
        if mode == "restamped":
            import os
            stamp = old.stat()
            old.write_bytes(b"x"*stamp.st_size)
            os.utime(old, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if mode == "edit":
            old.write_bytes(b"edit")
        if mode == "missing":
            old.unlink()
        if mode == "edited_caption":
            source.write_bytes(b"edit")
        if mode == "new":
            text = "العربية"
        if mode != "interrupted":
            App.resume_download(w, task)
        run(w, task)
        after = files()
        if mode == "new":
            assert len(after) == len(before)*2
        elif mode == "changed_during_export":
            assert "Different" in source.read_text(encoding="utf8")
            assert any(text in p.read_text(encoding="utf8") for p in tmp_path.glob("*.txt"))
        elif mode == "edited_caption":
            assert before < after and len(after - before) == 2
            renamed, = tmp_path.glob("* (1).vtt")
            assert json.loads(renamed.with_suffix(".otr").read_text(encoding="utf8"))["media"] == renamed.name
        else:
            assert len(after) == len(before)+int(mode in ("edit", "restamped", "late_changed"))
            assert before <= after
        if mode.startswith("late_"):
            assert json.loads(source.with_suffix(".otr").read_text(encoding="utf8"))["media"] == source.name
            if mode == "late_changed":
                assert (tmp_path/"درس‌ها.fa.txt").read_bytes() == b"edited"
        if mode == "edit":
            assert old.read_bytes() == b"edit"
        if mode == "edited_caption":
            assert source.read_bytes() == b"edit"
        if mode == "collision":
            assert source.read_bytes() == b"prior"


@pytest.mark.parametrize("stage", ["before_plan", "mixed_case", "before_launch", "no_plan", "own"])
def test_never_adopt_sibling_fragment(tmp_path, monkeypatch, stage):
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path/"claims.json")
    with HistoryDB(tmp_path/"history.db") as db:
        w, task = job(tmp_path, db)
        dest = str(tmp_path/"Talk درس‌ها.mp3")
        other = Path(dest+".part-frag1")
        if stage == "mixed_case":
            other = Path(dest+".PART-FraG1")
        if stage in ("before_plan", "mixed_case"):
            other.write_bytes(b"foreign")
        plan = [ds.download_guard.PlannedItem(dest, dest)]
        s = w.download_service
        _, items, _, number = s._claim_names(task, ["tool", "-o", dest], plan, [])
        ds._release_run_claims(task)
        if stage in ("before_plan", "mixed_case"):
            assert number == 1
            assert items[0].final != dest
            assert other.read_bytes() == b"foreign"
            return
        if stage in ("before_launch", "no_plan"):
            other = Path(dest+".part-Frag1")
            other.write_bytes(b"foreign")
        task._start_listing = ds._listing(task.folder)
        part = Path(dest+".part")
        part.write_bytes(b"mine")
        if stage == "own":
            other.write_bytes(b"mine")
        task.created_paths = task.partial_paths = [dest]
        if stage == "no_plan":
            ds._save_claims({})
            s.remove_partial_files(task)
        else:
            ds._note_claim_files(task, [dest])
            App.pause_download(w, task)
            monkeypatch.setattr(ds, "_SESSION", "next")
            w, task = restore(db)
            App.cancel_download(w, task)
        if stage == "own":
            assert not other.exists()
        else:
            assert other.read_bytes() == b"foreign"
        assert not part.exists()


def test_no_partial_authority_without_directory_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path/"claims.json")
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    with HistoryDB(tmp_path/"history.db") as db:
        w, task = job(tmp_path, db)
        s = w.download_service
        monkeypatch.setattr(s, "_plan_pass", lambda *args: None)
        spawn = Mock(side_effect=AssertionError("started without inventory"))
        with monkeypatch.context() as patch:
            patch.setattr(ds.os, "listdir", Mock(side_effect=PermissionError("unreadable")))
            patch.setattr(ds.subprocess, "Popen", spawn)
            with pytest.raises((OSError, ds.DownloadRefused)):
                s._run_media_locked(task, ["tool", "-o", str(tmp_path/"file.mp3")], None)
        spawn.assert_not_called()
