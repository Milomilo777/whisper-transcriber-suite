from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core import convert, writers


def test_labels(tmp_path):
    src = tmp_path / "a.json"
    src.write_text('[{"start":1.234,"end":360001,"speaker":"É\\tA","text":" می‌روم\\n中文 "}]', encoding="utf8")
    src.with_suffix(".aud").write_bytes(b"keep")
    with ThreadPoolExecutor(2) as pool:
        paths = list(pool.map(lambda _: convert.convert_file(str(src), "audacity"), range(2)))
    assert len(set(paths)) == 2
    for path in paths:
        assert Path(path).read_bytes() == "1.234\t360001.000\t[[É A]] می‌روم 中文\n".encode()
    assert src.with_suffix(".aud").read_bytes() == b"keep"
    assert "audacity" not in writers.WRITERS


@pytest.mark.parametrize("end", [float("inf"), float("nan"), 0, 1.0001])
def test_bad_tail(tmp_path, end):
    src = tmp_path / "a.srt"
    rows = [dict(start=0, end=1, text="ok"), dict(start=1, end=end, text="bad")]
    with pytest.raises(convert.ConvertError):
        convert.convert_file(str(src), "audacity", segments=rows)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("start", ["NaN", "-1", '"oops"'])
def test_bad_file_time(tmp_path, start):
    src = tmp_path / "bad.json"
    src.write_text('[{"start":' + start + ',"end":3,"text":"A"}]')
    with pytest.raises(convert.ConvertError):
        convert.convert_file(str(src), "audacity")
