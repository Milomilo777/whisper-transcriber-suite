"""Only explicit omissions can change the script payload."""
import pytest

pytest.importorskip("hypothesis")
from hypothesis import given, strategies as st

from core.script_timing import parse, render


@given(st.lists(st.text(alphabet=st.sampled_from(list("a.b>--<i>\t 你中عِگچ‌زกệ🙂")), min_size=1, max_size=50)
                .filter(str.strip), min_size=1, max_size=15))
def test_literal_script(rows):
    lines = parse(("\ufeff" + "\r\n\r\n".join(rows)).encode())
    assert lines == rows
    marks = [(i*1000, i*1000+900) for i in range(len(lines))]
    payload = render(lines, marks, len(rows)*1000).decode()
    assert [cue.split("\n", 2)[2] for cue in payload.rstrip("\n").split("\n\n")] == rows
