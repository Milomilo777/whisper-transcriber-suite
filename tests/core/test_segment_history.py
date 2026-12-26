"""Copy-on-write undo budgets count what earlier revisions keep alive."""

from core.segment_ops import History


def _shared(rows, budget=8192):
    return History(rows, capacity=1024, max_bytes=budget, copy_state=lambda state: state)


def _depth(history):
    steps = 0
    while history.can_undo:
        history.undo()
        steps += 1
    return steps


def test_bulk_corrections_charge_replaced_dictionaries():
    rows = [{"text": "ok", "start": n} for n in range(16)]
    history = _shared(rows)
    for i in range(20):
        rows = [dict(row, start=i) for row in rows]
        history.push(rows, "Shift")
    assert 1 <= _depth(history) <= 5


def test_deleted_text_counts_and_last_undo_survives_an_oversized_change():
    start = [{"text": "می‌روم العربية 日本語" * 1000}]
    history = _shared(start)
    for i in range(8):
        start = [dict(start[0], start=i)]
        history.push(start, "Retime")
    second = [{"text": "short"}]
    history.push(second, "Shorten")
    assert history.can_undo
    assert history.undo() is start
    assert not history.can_undo
    assert history.redo() is second
    history.push([{"text": "shorter"}], "Edit")
    assert history.undo() is second
    assert not history.can_undo


def test_shared_rows_keep_depth_after_insertion_and_branch():
    rows = [{"text": f"می‌روم 中文 {i}"} for i in range(100)]
    history = _shared(rows, 96 * 1024)
    for i in range(32):
        rows = [{"text": str(i)}, *rows]
        history.push(rows, "Insert")
    history.push([dict(row, text="other") for row in rows], "Replace all")
    assert history.undo_label == "Replace all"
    assert history.undo() is rows
    history.push([*rows, {"text": "new"}], "Append")
    assert not history.can_redo
    assert _depth(history) == 33


def test_shared_words_and_text_are_only_charged_when_copied():
    rows = [{"text": "می‌آیم مرحبا 한글" * 1000, "words": [{"word": str(i)} for i in range(100)]}]
    history = _shared(rows)
    for i in range(8):
        rows = [dict(rows[0], start=i)]
        history.push(rows, "Retime")
    assert _depth(history) == 8
    for i in range(8):
        rows = [dict(rows[0], words=[dict(w, start=i) for w in rows[0]["words"]])]
        history.push(rows, "Change word times")
    assert _depth(history) == 1


def test_reference_lists_and_capacity_still_limit_small_edits():
    rows = [{"text": str(i)} for i in range(1000)]
    history = _shared(rows, 24 * 1024)
    for i in range(20):
        rows = [*rows[:-1], {"text": str(i)}]
        history.push(rows, "Edit")
    assert 2 <= _depth(history) <= 6
    no_undo = History(rows, capacity=0, max_bytes=1)
    no_undo.push([], "Delete")
    assert not no_undo.can_undo
