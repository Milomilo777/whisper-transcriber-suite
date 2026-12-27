import hashlib
import io
import json
from unittest.mock import Mock

import pytest


def test_stream_choice():
    from core.local_llm_server import ChatStream, LocalLLMError

    def read(choice):
        frames = [{"choices": [choice]}, {"choices": [], "usage": {}},
                  {"choices": [{"finish_reason": "stop"}]}]
        conn = Mock()
        response = conn.getresponse.return_value
        response.status = 200
        response.readline = io.BytesIO(b"".join(
            b"data: " + json.dumps(frame).encode() + b"\n" for frame in frames)).readline
        return "".join(ChatStream(conn, Mock(), str))

    assert read({"delta": {"content": "نمی‌روم"}}) == "نمی‌روم"
    with pytest.raises(LocalLLMError):
        read({"content": "not "})


@pytest.mark.parametrize("reason", ["error", "max_tokens"])
def test_failed_translation(reason):
    from core.llm import RemoteLLMRunner, RemoteLLMConfig

    runner = RemoteLLMRunner(RemoteLLMConfig("http://localhost", "local"))
    runner._chat_once = Mock(return_value=("中文", None))
    assert runner._chat([], require_complete=True) == "中文"
    runner._chat_once.return_value = ("partial", reason)
    with pytest.raises(ValueError):
        runner._chat([], require_complete=True)


def test_empty_timed_burn(tmp_path):
    from core.burn_subs import _prepare_srt

    source = tmp_path / "می‌روم.srt"
    def prepare(body):
        source.write_text("1\n00:00:00,000 --> 00:00:01,000\n" + body, encoding="utf8")
        _prepare_srt(str(source), str(tmp_path / "out.srt"), [].append)

    prepare("2\n")
    prepare("ไทย\n")
    with pytest.raises(ValueError):
        prepare("\n2\n00:00:02,000 --> 00:00:03,000\n\n")


def test_spaced_lyric():
    from core.writers.lrc import write

    assert "[ verse] 中文" in write([dict(start=0, text="[ verse] 中文")])
    assert "［ 1:02] سلام" in write([dict(start=0, text="[ 1:02] سلام")])


@pytest.mark.parametrize("start,end", [("NaN", "500"), ("0", "inf")])
def test_invalid_tsv(start, end):
    from core import convert

    with convert.track_skipped_entries() as track:
        rows = convert._parse_tsv(f"0\t500\tسلام\n{start}\t{end}\t中文", "a.tsv")
    assert track.count == 1
    assert [r["text"] for r in rows] == ["سلام", "中文"]
    assert track.first == "a.tsv:2"


def test_legacy_shards(tmp_path):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    header = json.dumps({"w": {"data_offsets": [0, 16]}, "__metadata__": {}}).encode()
    raw = len(header).to_bytes(8, "little") + header + bytes(16)
    for name in ("a", "b"):
        path = tmp_path / (name + ".safetensors")
        path.write_bytes(raw)
    assert _ready(tmp_path)
    path.write_bytes(raw[:-1])
    assert not _ready(tmp_path)


def test_persian_clock():
    from core.convert import _parse_cue_format

    for mark in ("٫", ","):
        text = f"۰۰:۰۰:۰۱{mark}۵۰۰ --> ۰۰:۰۰:۰۲{mark}۲۵۰\nمی‌روم"
        assert _parse_cue_format(text, "a.srt", vtt=False) == [
            dict(start=1.5, end=2.25, text="می‌روم")]


def test_other_stock_weights(tmp_path, monkeypatch):
    from core import model_download as md

    def entry(data):
        info = md.FileInfo(len(data), hashlib.sha256(data).hexdigest())
        return md.ManifestEntry("abc", {"model.bin": info})

    stock = {"tiny": entry(b"tiny\0"), "large": entry(b"larger\0")}
    monkeypatch.setattr(md, "load_manifest", lambda: stock)
    path = tmp_path / "model.bin"
    path.write_bytes(b"mine\0")
    assert md.weights_match(tmp_path, stock["large"])
    path.write_bytes(b"tiny\0")
    assert md.weights_match(tmp_path, stock["tiny"])
    assert md.weights_match(tmp_path)
    assert not md.weights_match(tmp_path, stock["large"])
    assert path.read_bytes() == b"tiny\0"
    from core import model_manager as mm
    monkeypatch.setattr(mm.offline, "is_offline", lambda: False)
    monkeypatch.setattr(mm, "_resolve_hf_repo", lambda *args: "large")
    monkeypatch.setattr(mm, "model_weights_present", lambda folder: True)
    monkeypatch.setattr(mm, "_huggingface_failure", lambda *args: pytest.fail("replacement"))
    with pytest.raises(RuntimeError, match="damaged"):
        mm._ensure_model({}, {}, tmp_path, None, None, None)
    assert path.read_bytes() == b"tiny\0"


def test_zero_weights(tmp_path):
    from core.model_download import weights_match

    path = tmp_path / "model.bin"
    path.write_bytes(b"\x07" + bytes(2047))
    assert weights_match(tmp_path)
    import os
    stamp = path.stat().st_mtime_ns
    path.write_bytes(bytes(2048))
    os.utime(path, ns=(stamp, stamp))
    assert not weights_match(tmp_path)

def test_legacy_single_model_ignores_unrelated_shard(tmp_path):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    header = b'{"w":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}  '
    raw = len(header).to_bytes(8, "little") + header + bytes(4)
    (tmp_path / "model.safetensors").write_bytes(raw)
    (tmp_path / "extra.safetensors").write_bytes(raw[:-1])
    assert _ready(tmp_path)


def test_indexed_model_ignores_unlisted_shards(tmp_path):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    header = b'{"w":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}  '
    raw = len(header).to_bytes(8, "little") + header + bytes(4)
    (tmp_path / "one.safetensors").write_bytes(raw)
    (tmp_path / "extra.safetensors").write_bytes(raw[:-1])
    index = tmp_path / "model.safetensors.index.json"
    index.write_text(json.dumps({"weight_map": {"w": "one.safetensors"}}))
    assert _ready(tmp_path)
    index.write_text(json.dumps({"weight_map": {"w": "missing.safetensors"}}))
    assert not _ready(tmp_path)


@pytest.mark.parametrize("dtype,shape,n,valid", [
    ("F32", [2], 4, False), ("BF16", [2, 3], 12, True), ("I64", [], 4, False),
    ("F16", [2, 3], 6, False), ("F32", [-1, -1], 4, False), ("future", [2], 3, True),
])
def test_legacy_extent(tmp_path, dtype, shape, n, valid):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    header = json.dumps({"می‌روم": dict(dtype=dtype, shape=shape, data_offsets=[0, n])}).encode()
    (tmp_path / "model.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + bytes(n))
    assert _ready(tmp_path) is valid


def test_legacy_index_names(tmp_path):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    mapping = {"字": "a.safetensors", "文": "b.safetensors"}
    index = tmp_path / "model.safetensors.index.json"
    for key, name in mapping.items():
        header = json.dumps({key: dict(dtype="F32", shape=[1], data_offsets=[0, 4])}).encode()
        (tmp_path / name).write_bytes(len(header).to_bytes(8, "little") + header + bytes(4))
    index.write_text(json.dumps(dict(weight_map=mapping)))
    assert _ready(tmp_path)
    index.write_text(json.dumps(dict(weight_map={**mapping, "missing": "a.safetensors"})))
    assert not _ready(tmp_path)
    index.write_text(json.dumps(dict(weight_map=dict(zip(mapping, reversed(mapping.values()))))))
    assert not _ready(tmp_path)


def test_overlapping_legacy_weights(tmp_path):
    from core.language_model_fetch import _ready

    (tmp_path / ".wts-ready").touch()
    (tmp_path / "config.json").write_text("{}")
    header = json.dumps({k: dict(dtype="F32", shape=[1], data_offsets=[0, 4]) for k in "xy"}).encode()
    (tmp_path / "model.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + bytes(4))
    assert not _ready(tmp_path)


def test_same_size_stock_weights(tmp_path, monkeypatch):
    from core import model_download as md
    from tests.core.test_model_download import entry

    stock = {"a": entry(b"tiny\0"), "b": entry(b"huge\0")}
    monkeypatch.setattr(md, "load_manifest", lambda: stock)
    path = tmp_path / "model.bin"
    for body, valid in [(b"mine\0", True), (b"huge\0", True), (b"tiny\0", False)]:
        path.write_bytes(body)
        assert md.weights_match(tmp_path, stock["b"]) is valid
        assert path.read_bytes() == body


def test_downloader_refuses_stock_swap(tmp_path, monkeypatch):
    from core import model_download as md
    from tests.core.test_model_download import entry

    stock = {"a": entry(b"tiny\0"), "b": entry(b"larger\0")}
    monkeypatch.setattr(md, "load_manifest", lambda: stock)
    path = tmp_path / "model.bin"
    path.write_bytes(b"tiny\0")
    with pytest.raises(md.mm.HuggingFaceDownloadError, match="damaged"):
        md.ModelDownloader(hosts=["http://127.0.0.1:1"]).download("b", tmp_path, stock["b"])
    assert path.read_bytes() == b"tiny\0"
