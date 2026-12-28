"""Alignment must preserve the decoder's text and IDs."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from faster_whisper.tokenizer import Tokenizer

from core.backends import faster_whisper_be as be


class Bytes(Tokenizer):
    eot = 256
    translate = 257

    def __init__(self, language, task=None):
        self.language_code = language
        self.task = task

    def decode_with_timestamps(self, tokens):
        return bytes(t for t in tokens if t < self.eot).decode(errors="replace")


def split(tokenizer, data):
    ids = list(data) + [tokenizer.eot]
    words, groups = be._alignment_tokenizer(tokenizer).split_to_word_tokens(ids)
    assert [i for group in groups for i in group] == ids
    assert "".join(words) == tokenizer.decode_with_timestamps(ids)
    assert groups[-1] == [tokenizer.eot]
    return words[:-1]


@pytest.mark.parametrize("lang", ["hi", "mr", "ne", "bn", "as", "sa"])
@pytest.mark.parametrize("stop", ["।", "॥"])
def test_danda(lang, stop):
    tokenizer = Bytes(lang)
    assert split(tokenizer, ("एक" + stop + "दो").encode()) == ["एक" + stop, "दो"]
    for mark in ["\u200c", "\u200d", "ि", "،"]:
        assert split(tokenizer, (stop + mark + "क").encode()) == [stop + mark + "क"]


def test_fragments():
    tokenizer = Bytes("zh")
    assert split(tokenizer, "�你".encode()) == ["�", "你"]
    assert split(tokenizer, b"\xef\xbf" + "中".encode()) == ["�", "中"]
    assert split(tokenizer, b"\xff\xff") == ["�", "�"]


@pytest.mark.parametrize("lang,text", [
    ("fa", "می‌گوید"), ("ar", "قال،ثم"), ("th", "ภาษาไทย"), ("zh", "中文"),
    ("vi", "chào bạn"), ("en", "hello world"), ("en", "a।b"),
])
def test_native(lang, text):
    tokenizer = Bytes(lang)
    ids = list(text.encode()) + [tokenizer.eot]
    assert be._alignment_tokenizer(tokenizer).split_to_word_tokens(ids) == tokenizer.split_to_word_tokens(ids)


def test_translation_and_concurrent_calls():
    shared = Bytes("hi", Bytes.translate)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: split(shared, "a।b".encode()), range(8))) == [["a।b"]] * 8
    assert "split_to_word_tokens" not in vars(shared)


def test_alignment_seam(monkeypatch):
    seen = []

    def align(self, segments, tokenizer, *args):
        seen.append(tokenizer.split_to_word_tokens(list("a।b".encode()) + [256])[0])

    monkeypatch.setattr(be._WhisperModel, "add_word_timestamps", align)
    model = object.__new__(be.WhisperModel)
    model.add_word_timestamps([], Bytes("hi"), None, 10, "", "", 0)
    assert seen == [["a।", "b", ""]]


def test_literal_replacement_and_next_lead_share_one_token():
    class Packed(Bytes):
        def decode_with_timestamps(self, tokens):
            return b"".join(b"\xbd\xe4" if i == 0 else bytes([i])
                            for i in tokens if i != self.eot).decode(errors="replace")

    assert split(Packed("zh"), [239, 191, 0, 189, 160]) == ["�你"]
    assert split(Packed("zh"), [239, 191, 0, 189, 0, 189, 160]) == ["�佽你"]
