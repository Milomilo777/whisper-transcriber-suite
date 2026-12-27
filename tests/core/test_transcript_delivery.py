import hashlib
import json
from pathlib import Path

import pytest

from app.services import integrations_service as service
from core import burn_subs, convert, finish_hooks
from core.transcriber import _write_outputs
from core.writers import docx_writer, json_writer
from tests.core.test_otranscribe_save_safety import integration


@pytest.mark.parametrize("export", [True, False])
@pytest.mark.parametrize("edit", [True, False])
def test_approved_target(integration, monkeypatch, export, edit):
    api, task, source, _, status, errors = integration
    otr = source.with_suffix(".otr")
    otr.write_text(service.srt_to_otr(str(source)), encoding="utf8")
    target = otr if export else source
    target.write_bytes(b"before")
    monkeypatch.setattr(service.messagebox, "askyesnocancel", lambda *a, **kw: True)
    monkeypatch.setattr(service.filedialog, "askopenfilename", lambda **kw: str(otr))
    monkeypatch.setattr(service.filedialog, "asksaveasfilename", lambda **kw: str(source))
    stage = convert._stage_output

    def concurrent_save(*args):
        staged = stage(*args)
        if edit:
            target.write_bytes("می‌روم".encode())
        return staged

    monkeypatch.setattr(convert, "_stage_output", concurrent_save)
    if export:
        api.export_task_to_otr(task)
    else:
        api.import_otr_to_srt()
    assert not errors
    saved = target
    if edit:
        assert target.read_bytes() == "می‌روم".encode()
        saved = target.with_stem(target.stem + " (1)")
    assert saved.name in status[-1] and b"COMPLETE" in saved.read_bytes()


def test_moved_target(tmp_path):
    path = tmp_path / "a.otr"
    path.write_bytes(b"first")
    approved = path.stat()
    path.rename(tmp_path / "old.otr")
    convert._replace_atomically(str(path), b"second", approved=approved)
    assert path.read_bytes() == b"second"


@pytest.mark.parametrize("when", ["before", "during", "never"])
def test_finished_version(tmp_path, monkeypatch, when):
    path = tmp_path / "中文.json"
    path.write_text('[{"start":0,"end":2,"text":"First"}]')
    job = finish_hooks.FinishedJob("1", "Talk", "a.wav", "finished", output_paths=[str(path)])
    read = finish_hooks._read_segments

    def replace():
        other = tmp_path / "other"
        other.write_text('[{"start":0,"end":2,"text":"Other"}]')
        other.replace(path)

    def changed(p, *args):
        replace()
        return read(p, *args)

    if when == "before":
        replace()
        monkeypatch.setattr(finish_hooks, "_read_segments", lambda *a: pytest.fail("read a replacement"))
    elif when == "during":
        monkeypatch.setattr(finish_hooks, "_read_segments", changed)
    finish_hooks.deliver(dict(obsidian_vault_dir=str(tmp_path)), job)
    note = tmp_path / "Talk.md"
    if when == "never":
        assert "First" in note.read_text(encoding="utf8")
    else:
        assert not note.exists()

@pytest.mark.parametrize("replace", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
def test_published_digest(tmp_path, monkeypatch, replace, legacy):
    from tests.app.test_finish_hooks_service import _finish, _task

    source = tmp_path / "talk.json"
    source.write_bytes(b'[{"start":0,"end":2,"text":"First"}]')
    proof = ["run", {str(source): hashlib.sha256(source.read_bytes()).hexdigest()}]
    task = _task(output_paths=[str(source)], run_id="run", _export_proof=proof)
    if legacy:
        task._export_proof = None
        task.transcript_stamp = [str(source), proof[1][str(source)]]
    if replace:
        source.write_bytes(b'[{"start":0,"end":2,"text":"Other"}]')
    monkeypatch.setattr(finish_hooks, "deliver_async", finish_hooks.deliver)
    _finish(task, {"obsidian_vault_dir": str(tmp_path)}, [])
    assert (tmp_path / "clip.md").exists() == (not replace)


@pytest.mark.parametrize("prefix", ["می‌روم 中文", "  "])
def test_inq_opening(prefix):
    rows = convert._parse_inqscribe(prefix + "[00:05]Next", "talk.inqscr")
    assert rows[-1]["text"] == "Next"
    assert rows[:-1] == ([dict(start=0, end=5, text=prefix)] if prefix.strip() else [])
    assert convert._parse_inqscribe("Intro [00:00]Next", "talk") == [dict(start=0, end=5, text="Intro Next")]
    assert convert._parse_inqscribe("Intro [00:10]", "talk") == [dict(start=0, end=10, text="Intro")]


@pytest.mark.parametrize("comma", ["،", "，", ",", "bad", "missing"])
def test_otr_clock(integration, monkeypatch, comma):
    api, task, source, _, _, _ = integration
    warnings = []
    monkeypatch.setattr(service.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))
    with source.open("a", encoding="utf8") as stream:
        if comma == "missing":
            stream.write("2\n00:00:03,500 -> 00:00:04,000\n中文\n")
        else:
            stream.write(f"2\n00:00:03{comma}500 --> 00:00:04,000\n中文\n")
    api.export_task_to_otr(task)
    body = json.loads(source.with_suffix(".otr").read_text(encoding="utf8"))["text"]
    assert ("中文" in body) == (comma not in ("bad", "missing"))
    assert bool(warnings) == (comma in ("bad", "missing"))


@pytest.mark.parametrize("duration", [4, 5, 0])
def test_burn_overlap(tmp_path, monkeypatch, duration):
    video = tmp_path / "in.mp4"
    video.touch()
    sub = tmp_path / "字幕.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:02,000\n\n2\n00:00:04,000 --> 00:00:06,000\nمی‌روم\n", encoding="utf8")
    monkeypatch.setattr(burn_subs, "probe_media", lambda *a, **kw: burn_subs.MediaInfo(duration, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", lambda *a, **kw: pytest.fail("encode"))
    with pytest.raises(ValueError if duration == 4 else pytest.fail.Exception):
        burn_subs.burn(str(video), str(sub), str(tmp_path / "out.mp4"))


@pytest.mark.parametrize("score", [None, 0.0, 0.87, True, -1])
def test_unknown_score(score):
    word = dict(start=0, end=1, word="中文")
    if score is not None:
        word["probability"] = score
    saved = json.loads(json_writer.write([dict(start=0, end=2, text="中文", words=[word])]))
    assert saved[0]["words"][0].get("probability", "absent") == (
        score if score in (0.0, 0.87) else "absent")


@pytest.mark.parametrize("suffix", ["", ".{ext}", ".JSON"])
def test_template_suffix(tmp_path, suffix):
    paths = _write_outputs(str(tmp_path / "talk"), [dict(start=0, end=2, text="中文")],
                           "talk.wav", ["json"], template="{base}.{lang}" + suffix, lang="fa")
    assert Path(paths[0]).name == ("talk.fa.JSON" if suffix == ".JSON" else "talk.fa.json")
    assert finish_hooks.load_segments(paths)[0]["text"] == "中文"


def test_template_folder(tmp_path):
    paths = _write_outputs(str(tmp_path / "talk"), [dict(start=0, end=2, text="中文")],
                           "talk.wav", ["json"], template="{base}/{ext}/transcript")
    assert Path(paths[0]).name == "transcript.json"


@pytest.mark.parametrize("end", [4, 16])
def test_word_span(tmp_path, end):
    docx = pytest.importorskip("docx")
    path = tmp_path / "talk.docx"
    path.write_bytes(docx_writer.write_bytes([dict(start=0, end=15, text="A"), dict(start=3, end=end, text="B")]))
    assert f"00:00:{max(15, end)}" in docx.Document(path).paragraphs[1].text
