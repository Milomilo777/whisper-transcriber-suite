import pytest

from core.tts_tinyava import numbers


@pytest.mark.parametrize(("text", "spoken"), [
    ("Use .3g2 files", "Use .three g two files"),
    ("Use .001 files", "Use .zero zero one files"),
    ("Archive suffix .001", "Archive suffix .zero zero one"),
    ("Open .7z .3gp .3G2 .001", "Open .seven z .three gp .three G two .zero zero one"),
    ("Rate .001", "Rate zero point zero zero one"),
    ("Pay $.001", "Pay zero point zero zero one dollars"),
    ("Time .001 seconds", "Time zero point zero zero one seconds"),
    ("Rate .001 parts per million", "Rate zero point zero zero one parts per million"),
])
def test_numeric_extensions_and_fractions(text, spoken):
    assert numbers(text) == spoken
