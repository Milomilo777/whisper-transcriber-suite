import pytest

from core.tts_tinyava import numbers


@pytest.mark.parametrize(("text", "spoken"), [
    ("Add 1.5M NaCl", "Add one point five M NaCl"),
    ("Use 0.2M HCl.", "Use zero point two M HCl."),
    ("Mix .5M NaOH", "Mix zero point five M NaOH"),
    ("Add 1.5 M NaCl", "Add one point five M NaCl"),
    ("Cost $1.5M", "Cost one point five million dollars"),
    ("Total 1.5M USD", "Total one point five million USD"),
    ("Reach 1.5M viewers", "Reach one point five million viewers"),
])
def test_decimal_molarity_and_magnitudes(text, spoken):
    assert numbers(text) == spoken
