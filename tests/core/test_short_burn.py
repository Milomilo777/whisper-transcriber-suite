import json

from core import burn_subs
from core.writers import srt


def test_burn_shortens_private_copy_and_checks_sidecar(tmp_path):
    path = tmp_path / "فیلم.srt"
    out = tmp_path / "subs.srt"
    row = dict(text="سلام دنیا " * 21, speaker="علی", start=0, end=15)
    original = srt.write([row])
    path.write_text(original, encoding="utf-8")
    sidecar = path.with_suffix(".json")
    sidecar.write_text(json.dumps([row]), encoding="utf-8")
    notes = []
    burn_subs._prepare_srt(str(path), str(out), notes.append)
    rendered = out.read_text(encoding="utf-8")
    assert rendered.count("علی:") == rendered.count("-->") > 1
    assert notes[0].estimated == 1
    assert path.read_text(encoding="utf-8") == original
    sidecar.write_text(json.dumps([dict(row, text="stale")]), encoding="utf-8")
    burn_subs._prepare_srt(str(path), str(out), notes.append)
    rendered = out.read_text(encoding="utf-8")
    assert rendered.count("-->") > 1 and "stale" not in rendered
    assert rendered.count("سلام") == 21


def test_burn_never_reinterprets_markup_or_translation(tmp_path):
    path, out = tmp_path / "film.srt", tmp_path / "subs.srt"
    row = dict(text="read this " * 22, translation="ترجمه", start=0, end=14)
    path.write_text(srt.write([row]), encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps([row]), encoding="utf-8")
    burn_subs._prepare_srt(str(path), str(out), lambda result: None)
    assert out.read_bytes() == path.read_bytes()
    path.write_text(srt.write([dict(row, text="<i>" + row["text"] + "</i>")]), encoding="utf-8")
    burn_subs._prepare_srt(str(path), str(out), lambda result: None)
    assert out.read_text(encoding="utf-8").count("-->") == 1


def test_extra_spacing_in_one_cue_does_not_block_the_rest(tmp_path):
    path, out = tmp_path / "film.srt", tmp_path / "subs.srt"
    body = srt.write([dict(text="سلام دنیا", start=0, end=3),
                      dict(text="همین امروز " * 18, start=3, end=17)])
    path.write_text(body.replace("سلام دنیا", "سلام  دنیا"), encoding="utf-8")
    burn_subs._prepare_srt(str(path), str(out), lambda result: None)
    assert out.read_text(encoding="utf-8").count("-->") > 2
