"""A spelling example must fit the same report fields as ordinary prose."""
import string
import urllib.parse

import pytest

from core import problem_report


def test_report_with_spaced_letters_fits_the_viewer_and_round_trips():
    text = (
        "The recording repeats the alphabet, but only the first line has times. The text is "
        + " ".join(string.ascii_uppercase * 3)
    )
    assert len(text) <= problem_report.MAX_CHARS
    rows = problem_report.build_payloads(text)
    cells = [row["model"] for row in rows]
    assert max(map(len, cells)) <= problem_report.VIEWER_CHARS
    assert len(cells) <= 9  # The numbered report format reserves one digit per number.
    assert len(cells) == 2
    pieces = []
    for index, cell in enumerate(cells, start=1):
        prefix = f"[{index}/{len(cells)}] "
        assert cell.startswith(prefix)
        # The viewer trims each complete cell before the reader removes its label.
        pieces.append(cell.strip().removeprefix(prefix))
    assert "".join(pieces) == text


@pytest.mark.parametrize("separator", [" ", "\u00a0", "\u3000"])
def test_spelling_survives_every_viewer_cut_up_to_the_report_limit(separator):
    for length in range(problem_report.VIEWER_CHARS + 1, problem_report.MAX_CHARS + 1):
        text = ("A" + separator) * ((length - 1) // 2) + "A" * (2 - length % 2)
        cells = problem_report.viewer_pieces(text)
        assert len(cells) <= 5
        assert all(len(cell) <= problem_report.VIEWER_CHARS for cell in cells)
        assert "".join(cell.strip()[6:] for cell in cells) == text


def test_spelling_sends_two_complete_rows(monkeypatch):
    from tests.core.test_server_webhooks import _Recorder

    monkeypatch.setattr(problem_report.offline, "is_offline", lambda: False)
    text = " ".join(chr(0x4e00 + i) for i in range(119))
    with _Recorder() as receiver:
        problem_report.send({"stats_url": receiver.url}, text)
    cells = [urllib.parse.parse_qs(body["raw"])["model"][0] for _, body in receiver.received]
    assert len(cells) == 2
    assert "".join(cell.strip()[6:] for cell in cells) == text


def test_cleaning_keeps_cells_trimmable_at_unicode_spaces_and_the_limit():
    text = "A" * 120 + "\u3000 " * 50 + "B" * 390 + " extra"
    cleaned = problem_report.clean_text(text)
    assert cleaned == "A" * 120 + " " + "B" * 390
    assert "".join(cell.strip()[6:] for cell in problem_report.viewer_pieces(cleaned)) == cleaned
