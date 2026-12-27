import pytest

from tools import smoke_caption_exports as smoke


@pytest.mark.parametrize("fault", ["blank", "missing", "swap", "empty", "changed", "flash", "ok"])
def test_caption_checks(fault):
    video = {"codec_type": "video"}
    audio = {"codec_type": "audio"}
    text = {"codec_type": "subtitle", "codec_name": "mov_text"}
    streams = [video, audio]
    def verify():
        smoke.check(streams + ([] if fault == "missing" else [text]),
                    streams + ([text] if fault == "swap" else []),
                    b"" if fault == "empty" else b"a", b"b" if fault == "changed" else b"a",
                    bytes(1000), bytes(1000) if fault == "blank" else
                    bytes([255]) * 100 + (bytes([255]) if fault == "flash" else bytes(1)) * 900)
    if fault == "ok":
        verify()
    else:
        with pytest.raises(ValueError):
            verify()
