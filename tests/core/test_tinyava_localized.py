"""Read localized amounts without joining unrelated numbers."""
import pytest

from core import tts_tinyava as ava


@pytest.mark.parametrize("source, canonical", [
    ("Pay €1 234,56", "Pay €1234.56"),
    ("Pay $1 000", "Pay $1000"),
    ("مبلغ ۲ ۰۰۰ €", "مبلغ €2000"),
    ("Pay 1 000 000,25 €", "Pay €1000000.25"),
    ("Pay € −1 234.50", "Pay €−1234.50"),
])
def test_grouped_price(source, canonical):
    assert ava.numbers(source) == ava.numbers(canonical)
    assert ava.price_version(source) != ava.VERSION


def test_separate_numbers():
    for text in ("Call 1 234 567", "Code 012 345", "Pay $1 23", "Pay $1 2345", "Pay $1 234 56"):
        assert ava.price_version(text) == ava.VERSION
    assert ava.numbers("Pay $1 234 56") == "Pay one dollar two hundred thirty four fifty six"
