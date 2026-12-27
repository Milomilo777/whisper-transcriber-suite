from core.writers import ass


def test_ass_start_only():
    text = ass.write([dict(start=1, text="می‌روم"), None, dict(start=1.4, end=1.41, text="行"),
                      dict(start=2, end=2, text="سلام")])
    assert "0:00:01.00,0:00:01.40" in text
    assert "0:00:01.40,0:00:01.41" in text
    assert "0:00:02.00,0:00:03.00" in text
