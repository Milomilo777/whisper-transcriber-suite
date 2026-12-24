"""Text to Voice: symbols beside a number are spoken, and each number follows its own sentence."""
import pytest

from core import tts_job, tts_kokoro, tts_tinyava as ava


@pytest.mark.parametrize(("source", "spoken"), [
    ("It costs $5.", "It costs five dollars."),
    ("Only $1 or 1€ left", "Only one dollar or one euro left"),
    ("Pay $5.50 now", "Pay five point five zero dollars now"),
    ("A £1,250 fee, ¥300, ₹2 and ﷼10", "A one thousand two hundred fifty pounds fee, three hundred yen, two rupees and ten rials"),
    ("Worth $5 million today", "Worth five million dollars today"),
    ("Down -$5 or $-7", "Down minus five dollars or minus seven dollars"),
    ("Up %50 or +5", "Up fifty percent or plus five"),
    ("It is 25°C, not 77 °F or 3°", "It is twenty five degrees Celsius, not seventy seven degrees Fahrenheit or three degrees"),
    ("2+2=4 and x = 5", "two plus two equals four and x equals five"),
    ("Room #5, № 7", "Room number five, number seven"),
    ("AT&T, me@site, a % sign", "AT and T, me at site, a percent sign"),
    ("C# and A+ stay, === too", "C# and A+ stay, === too"),
])
def test_english_symbols(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("قیمت $۵ است", "قیمت پنج دلار است"),
    ("قیمت ۵$ و ۱€", "قیمت پنج دلار و یک یورو"),
    ("قیمت $5 میلیارد", "قیمت پنج میلیارد دلار"),
    ("دمای ۲۵°C بود", "دمای بیست و پنج درجه سانتی‌گراد بود"),
    ("سود %۵۰ و +۵", "سود پنجاه درصد و به علاوه پنج"),
    ("شماره #۵ و علی & رضا", "شماره شماره پنج و علی و رضا"),
])
def test_persian_symbols(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("In 1999 she said سلام", "In one thousand nine hundred ninety nine she said سلام"),
    ("سال 1999 in", "سال هزار و نهصد و نود و نه in"),
    ("5 apples و سیب", "five apples و سیب"),
    ("فایل PDF به 85% رسید", "فایل PDF به هشتاد و پنج درصد رسید"),
    ("25°C is hot", "twenty five degrees Celsius is hot"),
])
def test_each_number_follows_the_nearest_word(source, spoken):
    assert ava.numbers(source) == spoken


def test_digits_only_text_follows_the_voice():
    assert tts_job.split_for_engine("tinyava", "25°C, $5", "maya") == ["twenty five degrees Celsius, five dollars"]
    assert tts_job.split_for_engine("tinyava", "5", "mana") == ["پنج"]
    assert tts_job.split_for_engine("tinyava", "5") == ["پنج"]
    job = tts_job.open_job("tinyava", "7. " * 60, {"voice": "maya"}, 1.0, root=".unused")
    assert job.pieces[0].startswith("seven.")


@pytest.mark.parametrize("text", ["Привет, как дела?", "你好，世界。", "नमस्ते दुनिया", "안녕하세요"])
def test_unreadable_scripts_are_named(text):
    assert tts_kokoro.unsupported_script(text, ava.READABLE_SCRIPTS)


@pytest.mark.parametrize("text", ["سلام دنیا", "Hello, world", "می‌گویم 你 to you", "123 + 4"])
def test_readable_text_is_not_refused(text):
    assert tts_kokoro.unsupported_script(text, ava.READABLE_SCRIPTS) is None


def test_reading_changed_so_the_version_did():
    assert ava.VERSION.endswith("-frontend4")


@pytest.mark.parametrize(("source", "spoken"), [
    ("Hello. 5 سیب", "Hello. پنج سیب"),
    ("سلام. 5 apples", "سلام. five apples"),
    ("What? 7 دانه! 8 more", "What? هفت دانه! eight more"),
    ("سال خوبی بود\n5 books", "سال خوبی بود\nfive books"),
    ("Intro. 1999. پایان", "Intro. one thousand nine hundred ninety nine. پایان"),
    ("متن است.\n1. Go home", "متن است.\none. Go home"),
])
def test_a_number_follows_its_own_sentence(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("Worth $5M, $1m, €2bn or $2.5k.", "Worth five million dollars, one million dollars, two billion euros or two point five thousand dollars."),
    ("Run 5k now", "Run five thousand now"),
    ("It is 3x faster", "It is three times faster"),
    ("At 10am or 10:30 p.m. today", "At ten ayem or ten thirty peeem today"),
    ("Come at 5 PM.", "Come at five peeem."),
    ("Leave at 9 a.m. Then rest", "Leave at nine ayem. Then rest"),
    ("The 1st, 2nd, 3rd, 5th, 12th, 20th, 21st and 100th", "The first, second, third, fifth, twelfth, twentieth, twenty first and one hundredth"),
    ("A 4K TV in room 5B, 4x4, 5km", "A four K TV in room five B, four x four, five km"),
])
def test_english_suffixes(source, spoken):
    assert ava.numbers(source, "maya") == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("۵k نفر آمدند", "پنج هزار نفر آمدند"),
    ("بودجه $5M است", "بودجه پنج میلیون دلار است"),
])
def test_persian_keeps_its_own_words_beside_a_suffix(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("9:05 PM", "nine oh five peeem"),
    ("7am-9am", "seven ayem-nine ayem"),
    ("1st 2nd 3rd", "first second third"),
    ("10k", "ten thousand"),
    ("12\n1st", "twelve\nfirst"),
    ("25°C", "بیست و پنج درجه سانتی‌گراد"),
    ("12", "دوازده"),
])
def test_a_suffix_is_english_when_the_text_has_no_other_letters(source, spoken):
    assert ava.numbers(source, "mana") == spoken


def test_am_and_pm_are_said_as_letters():
    assert ava.lookup("ayem", {}) == "ˈeɪ ˈɛ m" and ava.lookup("peeem", {}) == "p ˈiː ˈɛ m"
