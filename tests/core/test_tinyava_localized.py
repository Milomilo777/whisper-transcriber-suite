"""Read localized amounts without joining unrelated numbers."""
import pytest

from core import tts_tinyava as ava


@pytest.mark.parametrize("source, canonical", [
    ("Pay €1 234,56", "Pay €1234.56"),
    ("Pay $1 000", "Pay $1000"),
    ("مبلغ ۲ ۰۰۰ €", "مبلغ €2000"),
    ("Pay 1 000 000,25 €", "Pay €1000000.25"),
    ("Pay €− 1 234", "Pay €−1234"),
    ("Pay € −1 234.50", "Pay €−1234.50"),
])
def test_grouped_price(source, canonical):
    assert ava.numbers(source) == ava.numbers(canonical)
    assert ava.price_version(source) != ava.VERSION


def test_separate_numbers():
    for text in ("Call 1 234 567", "Code 012 345", "Pay $1 23", "Pay $1 2345", "Pay $1 234 56"):
        assert ava.price_version(text) == ava.VERSION
    assert ava.numbers("Pay $1 234 56") == "Pay one dollar two hundred thirty four fifty six"


@pytest.mark.parametrize("source", [
    "Dose 1,25 mg", "Load 12,5kg", "Use 0,05 mL", "Rate 1,25%", "Rate 1,25 %",
    "دمای ۱۲,۵ درجه", "نرخ ۲,۵٪", "می‌شود ۱,۲۵ کیلوگرم", "Temp 2,5°C", "وزن ١,٥ گرم",
])
def test_decimal_measure(source):
    assert ava.numbers(source) == ava.numbers(source.replace(",", ".").replace(" ", " "))
    assert ava.price_version(source) != ava.VERSION


@pytest.mark.parametrize("source", [
    "rooms 12, 25 and 30", "1,25,30", "1,25,30 kg", "v1,25 kg", "1.2,25 mg",
    "1,250 kg", "1,25 milesaway", "عدد ۱,۲۵ گرمخانه", "1,25 中文", "12, 25 kg",
])
def test_non_measure(source):
    assert ava.price_version(source) == ava.VERSION
    assert "point" not in ava.numbers(source).split(",")[-1]
    assert "ممیز" not in ava.numbers(source)


@pytest.mark.parametrize("source, expected", [
    ("Calculate 5−2", "Calculate five minus two"),
    ("Calculate 5 − 2", "Calculate five minus two"),
    ("Set − 0.5°C", "Set minus zero point five degrees Celsius"),
    ("می‌شود ۵−۲", "می‌شود پنج منفی دو"),
    ("عدد − ۲", "عدد منفی دو"),
    ("Read 5−.5", "Read five minus zero point five"),
    ("Pay €− 2", "Pay minus two euros"),
    ("Pay − € 2", "Pay minus two euros"),
    ("Pay − €2", "Pay minus two euros"),
])
def test_math_minus(source, expected):
    assert ava.numbers(source) == expected
    assert ava.price_version(source) != ava.VERSION


@pytest.mark.parametrize("source", ["5-2", "F-16", "- 4", "5–2", "X−Y", "−2", "الف−ب"])
def test_other_dashes(source):
    assert ava.price_version(source) == ava.VERSION


@pytest.mark.parametrize("tail", ["500mg", "500 mg", "۵۰۰ گرم", "500.2mg", "500%", "123-456", "123:45", "۵۰۰گرم"])
def test_price_then_separate_value(tail):
    assert ava.price_version("Pay $1 " + tail) == ava.VERSION
    assert ava.numbers("Pay $1 " + tail).startswith("Pay one dollar ")


def test_previous_price_key():
    assert ava.price_version("مبلغ €۱۲,۵۰") == ava.VERSION + "-cents"


@pytest.mark.parametrize("price", [
    "Pay €\u202f12.50", "Pay 12\xa0€", "می‌شود ۱۲٫۵۰\u202f€", "مبلغ €\xa0۲٬۰۰۰",
])
def test_currency_spacing_without_decimal_comma(price):
    plain = price.replace("\u202f", " ").replace("\xa0", " ")
    assert ava.numbers(price) == ava.numbers(plain)
    assert ava.price_version(price) != ava.price_version(plain)
    assert ava.numbers("Call 12\xa0345") == "Call twelve\xa0three hundred forty five"
