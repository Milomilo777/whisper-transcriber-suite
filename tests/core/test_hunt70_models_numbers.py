"""Text to Voice: a number written with a leading zero keeps its zeros."""
import pytest

from core import tts_job, tts_tinyava as ava


@pytest.mark.parametrize(("source", "spoken"), [
    ("Agent 007, pin 0042.", "Agent zero zero seven, pin zero zero four two."),
    ("Call 0912", "Call zero nine one two"),
    ("Room 00.50", "Room zero zero point five zero"),
    ("Room 0, then 0.5, at 09:05", "Room zero, then zero point five, at nine oh five"),
    ("Due 01/02/2026 or 2026-01-05.",
     "Due one, two, two thousand twenty six or two thousand twenty six, one, five."),
])
def test_english_leading_zeros(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("کد ۰۰۷", "کد صفر صفر هفت"),
    ("شماره 0912", "شماره صفر نه یک دو"),
    ("۱۴۰۵-۰۱-۰۵", "هزار و چهارصد و پنج، یک، پنج"),
])
def test_persian_leading_zeros(source, spoken):
    assert ava.numbers(source) == spoken


def test_old_reading_is_not_reused():
    """A recording made with the zeros dropped must not come back as finished."""
    assert not ava.VERSION.endswith("frontend1")
    assert tts_job.split_for_engine("tinyava", "007") == ["صفر صفر هفت"]


@pytest.mark.parametrize(("source", "spoken"), [
    ("It was -5 today, low: \u22127.5", "It was minus five today, low: minus seven point five"),
    ("At -12% (-3)", "At minus twelve percent (minus three)"),
    ("5-10 pages, - 4 items, F-16", "five-ten pages, - four items, F-sixteen"),
    ("دما −۵ درجه", "دما منفی پنج درجه"),
])
def test_minus_sign_is_spoken(source, spoken):
    """The voice has no sound for "-", so a negative number read as positive."""
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("accented", "plain"), [
    ("José café", "Jose cafe"),
    ("naïve Zoë", "naive Zoe"),
    ("Straße, Søren, Łódź", "Strasse, Soren, Lodz"),
    ("cafe\u0301", "cafe"),
])
def test_accented_letters_are_not_cut_out_of_english_words(accented, plain):
    """Only A-Z was read, so "café" was spoken as "caf"."""
    assert ava.english(accented, {}) == ava.english(plain, {}) != []
