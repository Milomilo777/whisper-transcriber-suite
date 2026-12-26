import json
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given, settings, strategies as st

from core import burn_subs
from core.convert import _parse_cue_format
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


def test_merged_sidecar_is_ignored(tmp_path):
    path = tmp_path / "صدا.srt"
    row = dict(text="می‌روم " * 24, start=1, end=9)
    saved = [dict(row, end=1), row]
    source = srt.write(saved)
    expected = burn_subs._short_srt(str(path), source, None)
    path.with_suffix(".json").write_text(json.dumps(saved), encoding="utf-8")
    assert burn_subs._short_srt(str(path), source, None) == expected


@settings(deadline=None)
@given(st.lists(st.tuples(st.integers(0, 4), st.sampled_from([0, 1, 50, 9000]),
                          st.sampled_from(["word ", "می‌روم ", "漢字", "ภาษา ", "عربي "])),
                min_size=1, max_size=10))
def test_burn_preserves_selected_words_and_times(cases):
    saved = [dict(text=token * 25, start=start, end=start + length / 1000)
             for start, length, token in sorted(cases)]
    source = srt.write(saved)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "export.srt"
        path.with_suffix(".json").write_text(json.dumps(saved), encoding="utf-8")
        result = burn_subs._short_srt(str(path), source, None)
    output = iter(_parse_cue_format(result, str(path)))
    for original in _parse_cue_format(source, str(path)):
        remaining = "".join(original["text"].split())
        start = original["start"]
        while remaining:
            piece = next(output)
            assert piece["start"] == start < piece["end"] <= original["end"]
            start = piece["end"]
            text = "".join(piece["text"].split())
            assert text and remaining.startswith(text)
            remaining = remaining[len(text):]
        assert start == original["end"]
    assert next(output, None) is None
