"""A preview owns only its original neighbouring lines."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_reread as rr
from app.dialogs.transcript_viewer import TranscriptViewer
from core import reread


def cues():
    return [dict(start=i, end=i + 1, text=t, speaker=str(i), marked=True)
            for i, t in enumerate(("قبل", "می‌روم", "بعد", "پایان"))]


def test_midpoints_partition_once_and_undo():
    v = TranscriptViewer.__new__(TranscriptViewer)
    v.segments = original = cues()
    v._dirty = False
    v._show_edit_revision = lambda lines: setattr(v, "segments", lines)
    selection = reread.Selection(original, [1, 2])
    words = [(.1, .7, " padding"), (.8, 1.1, " قبل"), (.9, 1.1, " می‌آیم"),
             (1.9, 2.1, " 后"), (2.8, 3.1, "来"), (2.9, 3.1, " پایان"),
             (3.1, 3.3, " context")]
    # All three cuts change speaker. A midpoint alone cannot resolve that.
    assert all(line.uncertain and not line.text for line in selection.preview(words))
    original[1]["text"], original[2]["text"] = "می‌آیم دیروز", "后会来"
    before = [row.copy() for row in original]
    lines = selection.preview(words)
    assert [line.text for line in lines] == ["می‌آیم", "后来"] and v.segments == before
    v._apply_edit(selection.replace(v.segments, lines), "Read")
    assert v.segments[0] is original[0] and v.segments[3] is original[3]
    assert v.segments[1:3] == [
        dict(original[1], text="می‌آیم", words=[dict(start=1, end=1.1, word=" می‌آیم")]),
        dict(original[2], text="后来", words=[dict(start=2, end=2.1, word=" 后"),
                                             dict(start=2.8, end=3, word="来")]),
    ]
    assert v._edit_history.undo() == before and not v._edit_history.can_undo


def test_selection_identity_and_invalid_timing():
    original = cues()
    part = reread.Selection(original, [1])
    preview = part.preview([(1., 2., "new")])
    with pytest.raises(ValueError):
        part.replace(cues(), preview)
    with pytest.raises(ValueError):
        part.replace(original.copy(), preview)
    with pytest.raises(ValueError):
        part.replace(original, [])
    for indices in ([], [-1], [0, 2], [1, 1], [4]):
        with pytest.raises(ValueError):
            reread.Selection(original, indices)
    for end in (float("nan"), 1, 2.1, float("inf")):
        with pytest.raises(ValueError):
            reread.Selection([original[0], dict(original[1], end=end), *original[2:]], [1])
    assert part.replace(original, preview)[1]["text"] == "new"


def test_five_minutes_including_context():
    for seconds in (299, 300):
        part = reread.Selection([dict(start=20, end=20+seconds)], [0])
        assert seconds <= part.stop - part.offset <= 300
    with pytest.raises(ValueError):
        reread.Selection([dict(start=20, end=320.01)], [0])


@pytest.mark.parametrize("indexed", [True, False])
def test_selection_audio_preserves_gaps_and_opposite_channels(tmp_path, indexed):
    import shutil
    import subprocess
    import numpy as np
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for audio fixtures")
    path = tmp_path / "گفت‌وگو.mkv"
    filters = "pan=stereo|c0=c0|c1=-1*c0"
    if not indexed:
        filters += ",asetpts=PTS+gte(T\\,1)/TB"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "sine=duration=3:sample_rate=16000", "-af", filters,
                    "-c:a", "pcm_s16le", str(path)], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    samples = reread.audio_slice(str(path), 0, 1.2, 2.8, indexed)
    assert len(samples) == 25600
    assert np.max(np.abs(samples[-5000:])) > .05
    assert bool(np.max(np.abs(samples[:5000])) > .05) == indexed


@pytest.mark.parametrize("text", ["", "‌", "...", "خیلی خیلی خیلی", "你好你好你好",
                                  "hello world " * 4, "một hai ba bốn " * 3])
def test_no_empty_or_loop(text):
    original = cues()
    original[1].pop("marked")
    original[1]["words"] = [dict(start=1., end=2., word="می‌روم")]
    part = reread.Selection(original, [1, 2])
    lines = part.preview([(1, 2, text), (2, 3, "خیلی خیلی خوب", .84)])
    assert not lines[0].text and lines[0].loop == any(c.isalnum() for c in text)
    revised = part.replace(original, lines)
    assert revised[1] == dict(original[1], marked=True)
    assert "marked" not in original[1]
    assert revised[2] == dict(original[2], text="خیلی خیلی خوب", words=[
        dict(start=2., end=3., word="خیلی خیلی خوب", probability=.84)])


def test_partial_result_and_bad_clock():
    original = cues()
    part = reread.Selection(original, [1, 2])
    for words in ([(2, 3, "b"), (1, 2, "a")],
                  [(1, 2, "a"), (3, 2, "b")], [(1, 2, "a"), (2, float("nan"), "b")]):
        with pytest.raises(ValueError):
            part.preview(words)
    assert [line.text for line in part.preview([(1, 2, "نعم"), (2, 3, "ได้")])] == ["نعم", "ได้"]
    assert [line.text for line in part.preview([(1, 2, "yes")])] == ["yes", ""]
    assert part.replace(original, part.preview([])) == original
    assert part.replace(original, part.preview([(1, 2, "می‌روم")]))[1] is original[1]
    three = reread.Selection(original, [0, 1, 2])
    assert all(line.loop for line in three.preview([(i, i+1, "yes") for i in range(3)]))
    four = reread.Selection(original, [0, 1, 2, 3])
    lines = four.preview([(i, i+1, "yes") for i in range(3)] + [(3, 4, "می‌دانم")])
    assert [line.text for line in lines] == ["", "", "", "می‌دانم"]
    isolated = four.preview([(i, i+1, "yes") for i in (0, 2, 3)])
    assert [line.text for line in isolated] == ["yes", "", "yes", "yes"]


def test_real_crossing_words_belong_to_their_existing_line():
    lines = [dict(start=0, end=10.95, text="Schüler befähigen,"),
             dict(start=10.95, end=19.7, text="analytischer und kritischer"),
             dict(start=19.7, end=27.44, text="können die Schülerinnen")]
    part = reread.Selection(lines, [1])
    words = [(9.95, 11.87, " Analytischer"), (11.87, 12.23, " und"),
             (12.23, 13.01, " besser"), (19.07, 19.89, " können"), (19.89, 20.19, " die")]
    assert part.preview(words)[0].text == "Analytischer und besser"
    lines[1]["speaker"], lines[2]["speaker"] = "B", "A"
    both = reread.Selection(lines, [1, 2])
    revised = both.replace(lines, both.preview(words))
    assert [row["text"] for row in revised[1:]] == ["Analytischer und besser", "können die"]
    assert revised[2]["words"][0]["start"] == 19.7
    assert all(line.uncertain and not line.text for line in both.preview([(19.07, 19.89, " unknown")]))
    lines[1].pop("speaker")
    lines[2].pop("speaker")
    # A real repetition on both sides must not be silently deleted.
    lines[1]["text"] += " können"
    assert part.preview(words)[0].text == "Analytischer und besser können"


@pytest.mark.parametrize("prior,inside,left,right", [
    ("欢迎大家", "学习中文", "大家", "学习"),
    ("欢迎 大家", "学习 中文", "大家", "学习"),
    ("او می‌رود", "می‌روم خانه", "می‌رود", "می‌روم"),
    ("او میرود", "میروم خانه", "می‌رود", "می‌روم"),
    ("Hello there", "Welcome back", "there", "Welcome"),
])
def test_complete_edge_tokens(prior, inside, left, right):
    rows = [dict(start=0, end=1, text=prior), dict(start=1, end=2, text=inside)]
    for lines in ([1], [0, 1]):
        part = reread.Selection(rows, lines)
        assert part.preview([(.8, 1.1, right)])[-1].text == right
        assert part.preview([(.9, 1.15, left), (1.2, 1.4, right)])[-1].text == right
    assert reread.Selection(rows, [0]).preview([(.9, 1.15, left)])[0].text == left


def test_nonadjacent_overlap_and_long_pause():
    rows = [dict(start=0, end=9, text="صبح به‌خیر"), dict(start=1, end=2, text="درود"),
            dict(start=3, end=5, text="خداحافظ")]
    with pytest.raises(ValueError):
        reread.Selection(rows, [2])
    rows[0]["end"] = 1
    assert reread.Selection(rows, [2]).start == 3
    with pytest.raises(ValueError):
        reread.Selection([*rows, dict(start=.5, end=1.5)], [0])
    assert all(line.uncertain for line in reread.Selection(rows, [0, 1, 2]).preview([(.5, 4., "مرحبا")]))
    rows[1].update(start=298, end=299)
    part = reread.Selection(rows[:2], [0, 1])
    for clock in [(148, 148.2), (1, 148.), (149, 150), (157, 158)]:
        assert not any(line.text for line in part.preview([(*clock, "大家")]))
        assert part.gap_words == 1
    assert part.preview([(298.2, 298.4, "大家")])[1].text == "大家"


def test_installed_alternative_and_speed(monkeypatch):
    monkeypatch.setattr(reread, "fits", lambda slug: slug != "large-v3")
    models = [rr.Choice(slug, slug, {}, slug != "large-v2")
              for slug in ("tiny", "medium", "large-v2", "large-v3", "base", "small", "medium.en")]
    runs = [
        dict(status="finished", output_paths=["他.json"], language="de", model="base", device="cpu", speed_x=2.),
        dict(status="finished", output_paths=["آزمون.json"], language="fa-IR", model="medium", device="cuda"),
        dict(status="finished", model="small", device="cuda", speed_x=12.),
        dict(status="finished", model="small", device="cpu", speed_x=.5),
    ]
    settings = rr.defaults(models, "tiny", None, "آزمون.json", runs)
    assert settings.model == 5 and settings.language == "fa"
    assert settings.estimate("small", 60) and not settings.estimate("small", 30)
    assert not settings.estimate("tiny", 90)
    assert rr.defaults(models, "tiny", "German", "", []).language == "de"
    assert rr.defaults(models, "tiny", "xx", "", []).language is None
    assert rr.defaults(models, "tiny", "fa", "", []).model == 1
    assert rr.defaults(models[:1], "tiny", "fa", "", []).model == 0
    models[5].config["model"] = {"name": "faster-whisper-small"}
    runs[3]["model"] = "faster-whisper-small"
    runs[1]["output_paths"] = ["folder/./آزمون.json"]
    settings = rr.defaults(models, "tiny", "auto", "folder/آزمون.json", runs)
    assert settings.model == 5 and settings.language == "fa"
    assert settings.speeds == {"small": .5, "base": 2.}


def test_read_then_use_one_revision(tmp_path, monkeypatch):
    import json
    import time
    import tkinter as tk
    from app.dialogs import transcript_viewer as tv

    root = tk.Tk()
    root.withdraw()
    root.app_config = {"whisper_model": "tiny", "language": "en"}
    path = tmp_path / "نسخه.json"
    raw = json.dumps(cues())
    path.write_text(raw, encoding="utf8")
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    v = tv.TranscriptViewer(root, str(path), language="fa_IR")
    (tmp_path / "sample.mp3").write_bytes(b"audio")
    v.media_path = str(tmp_path / "sample.mp3")
    monkeypatch.setattr(rr, "choices", lambda cfg: [rr.Choice("tiny", "Tiny", {"model_path": "model"}, True)])
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda cfg: True)
    monkeypatch.setattr(rr.reread, "fits", lambda slug: True)
    worker = Mock(return_value=[(1.1, 1.3, " می‌آیم"), (2.1, 2.2, " عربی")])
    monkeypatch.setattr(rr.reread, "run", worker)
    player = Mock()
    player.get_time.return_value = 1100
    monkeypatch.setattr(rr.viewer_sound, "Playback", lambda: player)

    def settle():
        deadline = time.monotonic() + 5
        while dlg.running:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(.01)

    try:
        rr.show(v, v.segments, [1, 2])
        dlg = v._reread
        settle()
        assert dlg.languages[dlg.language.current()] == "fa" and dlg.languages[0] is None
        dlg.start.invoke()
        settle()
        assert worker.call_args.args[0]["language"] == "fa"
        assert root.app_config["language"] == "en"
        assert v.segments == cues() and not v._dirty
        assert [line.text for line in dlg.preview] == ["می‌آیم", "عربی"]
        dlg.play()
        sound = dlg.sound
        sound.play.assert_called_once()
        dlg.use.invoke()
        settle()
        sound.close.assert_called_once()
        assert v.segments[1]["text"] == "می‌آیم" and v.segments[2]["text"] == "عربی"
        assert v._dirty and path.read_text(encoding="utf8") == raw
        v._undo_edit()
        assert v.segments == cues() and not v._dirty
        v.segments[2].pop("marked")
        worker.return_value = [(1.1, 1.3, " می‌آیم")]
        notice = Mock()
        monkeypatch.setattr(rr, "notify", notice)
        rr.show(v, v.segments, [1, 2])
        dlg = v._reread
        settle()
        dlg.start.invoke()
        settle()
        assert dlg.new.tag_cget("line1", "foreground")
        assert "1" in dlg.status.cget("text")
        with monkeypatch.context() as edits:
            edits.setattr(v, "_apply_edit", lambda *args: None)
            dlg.use.invoke()
            settle()
            assert dlg.winfo_exists() and not notice.called
        dlg.use.invoke()
        settle()
        assert v.segments[2] == cues()[2] and v.segments[1]["text"] == "می‌آیم"
        assert "1" in notice.call_args.args[1]
    finally:
        root.destroy()


def test_queue_wins_and_memory_fails_closed(monkeypatch):
    app = SimpleNamespace(queue=[SimpleNamespace(status="running")])
    assert rr.busy(app)
    app.queue[0].status = "queued"
    assert rr.busy(app)
    app.queue[0].status = "finished"
    assert not rr.busy(app)
    app.active_server_jobs = Mock(return_value=True)
    assert rr.busy(app)
    monkeypatch.setattr(reread.hardware, "estimate_model_ram_mb", lambda slug: 1200)
    for available in (None, 3247, 3248):
        monkeypatch.setattr(reread.hardware, "available_ram_mb", lambda: available)
        assert reread.fits("tiny") == (available == 3248)


def test_model_selection_is_private_and_offline_hides_missing(monkeypatch, tmp_path):
    config = {"whisper_model": "tiny", "hub_folder": str(tmp_path),
              "transcribe_backend": "cloud_stt", "language": "fa"}
    original = config.copy()
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda c: c["whisper_model"] == "base")
    monkeypatch.setattr(rr.offline, "is_offline", lambda *a: True)
    assert [c.slug for c in rr.choices(config)] == ["base"]
    monkeypatch.setattr(rr.offline, "is_offline", lambda *a: False)
    models = rr.choices(config)
    assert models[0].installed and not models[1].installed and models[1].slug == "tiny"
    assert all(c.config["transcribe_backend"] == "faster_whisper" for c in models)
    assert original == config


def test_only_ordinary_question_permits_download(monkeypatch, tmp_path):
    app = SimpleNamespace(_ask_model_download=Mock(return_value=False))
    dlg = rr.Compare.__new__(rr.Compare)
    dlg.viewer = SimpleNamespace(master=app, _sound=None)
    dlg.clear = Mock()
    (tmp_path / "test.wav").write_bytes(b"audio")
    dlg.source, dlg.track, dlg.sound = str(tmp_path / "test.wav"), 0, None
    dlg.part = reread.Selection(cues(), [0])
    dlg.winfo_exists = lambda: True
    dlg.status = Mock()
    dlg.model = dlg.language = Mock()
    dlg.model.current.return_value = 0
    dlg.models = [rr.Choice("tiny", "Tiny", {"model_path": "test"}, False)]
    dlg.languages = ["de"]
    dlg.settings = rr.Defaults(0, "de", {})
    dlg.cancel = rr.Event()
    monkeypatch.setattr(rr, "_slot", Mock())
    rr._slot.locked.return_value = False
    monkeypatch.setattr(rr.reread, "fits", lambda slug: True)
    monkeypatch.setattr(rr.offline, "is_offline", lambda *a: False)
    ensure = Mock()
    monkeypatch.setattr(rr.model_manager, "ensure_model", ensure)
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda c: True)
    monkeypatch.setattr(rr.reread, "run", Mock(return_value=[]))
    dlg.background = lambda work, done, job: work()
    dlg.read()
    app._ask_model_download.assert_called_once_with("tiny")
    ensure.assert_not_called()
    app._ask_model_download.return_value = True
    dlg.read()
    ensure.assert_called_once()
    dlg.read()
    assert app._ask_model_download.call_count == 2
    ensure.assert_called_once()


@pytest.mark.parametrize("end", ["queue", "close"])
def test_interrupt_while_loading(tmp_path, monkeypatch, end):
    import sys
    import time
    import tkinter as tk
    from core.process_exit import pid_alive

    path = tmp_path / "起動‌済.txt"
    child = tmp_path / "worker.py"
    child.write_text("import os,time,sys,pathlib\n"
                     "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(15)\n")
    monkeypatch.setattr(reread, "python_command", lambda: [sys.executable, str(child), str(path)])
    root = tk.Tk()
    root.withdraw()
    root.queue = []
    viewer = tk.Toplevel(root)
    (tmp_path / "sample.wav").write_bytes(b"audio")
    viewer.media_path = str(tmp_path / "sample.wav")
    viewer._chosen_audio_track = lambda: 0
    viewer._app_config = lambda: {}
    viewer._sound = None
    viewer._insert_reading_text = TranscriptViewer._insert_reading_text
    monkeypatch.setattr(rr, "choices", lambda cfg: [rr.Choice("tiny", "Tiny", {"model_path": "model"}, True)])
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda cfg: True)
    def wait_for(check):
        deadline = time.monotonic() + 6
        while not check():
            root.update()
            time.sleep(.02)
            assert time.monotonic() < deadline
    try:
        dlg = rr.Compare(viewer, reread.Selection(cues(), [1]))
        wait_for(lambda: not dlg.running)
        dlg.read()
        wait_for(lambda: path.exists() and path.stat().st_size > 0)
        pid = int(path.read_text())
        assert pid_alive(pid)
        if end == "close":
            dlg.destroy()
        else:
            root.queue.append(SimpleNamespace(status="running"))
        wait_for(lambda: not rr._slot.locked())
        assert not pid_alive(pid) and not dlg.preview
    finally:
        root.destroy()


def test_uncertain_speaker_marks_only_affected_rows_and_names_gap():
    rows = [dict(start=0, end=1, text="سلام", speaker="A"),
            dict(start=1, end=2, text="به‌خیر", speaker="B"),
            dict(start=90, end=91, text="old", speaker="B")]
    part = reread.Selection(rows, [0, 1, 2])
    words = [(.1, .4, "你好"), (.9, 1.2, " کسی"), (1.6, 1.9, " درود"),
             (48, 49, "مرحبا"), (90, 91, "new")]
    preview = part.preview(words)
    assert part.gap_words == 1
    assert [line.uncertain for line in preview] == [True, True, False]
    result = part.replace(rows, preview)
    assert result[:2] == [dict(row, marked=True) for row in rows[:2]]
    assert result[2]["text"] == "new"
    assert not part.preview([(0, 1, "درود")])[0].uncertain and not part.gap_words
    outside = reread.Selection(rows, [1])
    assert outside.preview(words)[0].uncertain


def test_preview_uses_one_play_button_and_readable_model_name(tmp_path, monkeypatch):
    import tkinter as tk
    from tkinter import ttk
    from app.dialogs import transcript_viewer as tv

    root = tk.Tk()
    root.withdraw()
    path = tmp_path / "test.json"
    path.write_text('[{"text":"a", "start":0, "end":1}]')
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    try:
        v = tv.TranscriptViewer(root, str(path))
        v.media_path = "talk.wav"
        monkeypatch.setattr(rr.Compare, "background", lambda *args: None)
        dlg = rr.Compare(v, reread.Selection(v.segments, [0]))
        dlg.loaded(([rr.Choice("tiny", "Tiny — fastest, lowest accuracy, multilingual", {}, True),
                     rr.Choice("tiny.en", "Tiny.en — fastest, English only", {}, False)],
                    rr.Defaults(0, "en", {})))
        def buttons(w):
            for child in w.winfo_children():
                if isinstance(child, ttk.Button) and child.cget("text") == "▶ Play":
                    yield child
                yield from buttons(child)
        assert len(list(buttons(dlg))) == 1
        assert dlg.model.get() == "Tiny"
        assert "not downloaded" in dlg.model.cget("values")[1]
    finally:
        root.destroy()


@pytest.mark.parametrize("cue,first,last", [
    ("A", "A", "B"), ("می‌نا", "می‌نا", "سارا"), ("王", "陳", "陳"),
    (None, "علي", "سارة"), ("A", "A", "A"), ("می‌نا", "می‌نا", "می‌نا"),
    (None, "李", "李"), ("Alex", None, None),
])
def test_reread_word_speakers_survive_save(cue, first, last):
    import json
    from core.writers import json_writer

    def saved(rows):
        return json.loads(json_writer.write(rows, preserve_metadata=True))

    rows = saved([dict(start=0, end=2, speaker=cue, text="hi there", words=[
        dict(start=0, end=1, word="hi", speaker=first),
        dict(start=1, end=2, word=" there", speaker=last)]),
        dict(start=2, end=3, speaker="B", text="old")])
    before = saved(rows)
    part = reread.Selection(rows, [0, 1])
    preview = part.preview([(0., 1., "hello"), (1., 2., " there"), (2., 3., "new")])
    after = saved(part.replace(rows, preview))
    assert after[1]["text"] == "new" and rows == before
    if len({label for label in (cue, first, last) if label}) > 1:
        assert preview[0].uncertain and after[0] == dict(before[0], marked=True)
    else:
        assert not preview[0].uncertain and after[0]["text"] == "hello there"
        assert [w.get("speaker") for w in after[0]["words"]] == [first, last]


@pytest.mark.parametrize("left,right", [("yes", "indeed"), ("می‌روم", "باشه"), ("大家", "学习")])
def test_instant_word_on_speaker_cut_has_one_owner(left, right):
    rows = [dict(start=0, end=1, text=left, speaker="A"),
            dict(start=1, end=2, text=right, speaker="B")]
    words = [(1., 1., left), (1.1, 1.9, " " + right)]
    for indices in ([1], [0], [0, 1]):
        part = reread.Selection(rows, indices)
        assert [line.text for line in part.preview(words)] == [rows[i]["text"] for i in indices]
        assert all(line.uncertain for line in part.preview([(1., 1., "unknown")]))
    both = reread.Selection(rows, [0, 1])
    assert both.preview([(1.2, 1.2, left)])[1].text == left
    assert both.preview([(1., 1., right)])[1].text == right
