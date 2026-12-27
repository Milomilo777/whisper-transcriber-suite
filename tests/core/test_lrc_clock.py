from core.writers import lrc


def test_lrc_clock():
    for body in ("[12:34] می‌روم", "[00:05.00]中文", "[1:2]Hi"):
        assert lrc.write([dict(start=0, text=body)]) == "[00:00.00]［" + body[1:] + "\n"
    assert lrc.write([dict(start=0, text="[音乐] [12:34]")]) == "[00:00.00][音乐] [12:34]\n"
