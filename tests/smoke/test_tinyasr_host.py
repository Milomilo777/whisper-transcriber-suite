"""Run the actual, isolated JS reader against an empty WebAssembly module."""
import base64
import hashlib
import os
import subprocess

import pytest

from core.backends import tinyasr


def test_deno_rechecks_bytes_before_compile(tmp_path, monkeypatch):
    data = b"\0asm\x01\0\0\0"
    path = tmp_path / "tinyasr.wasm"
    path.write_bytes(data)
    monkeypatch.setattr(tinyasr, "SHARED", {"web/tinyasr.wasm": (len(data), hashlib.sha256(data).hexdigest())})
    cmd = tinyasr._command("fa")
    # Stop immediately after the first compile. Neither model nor network is needed.
    source = base64.b64decode(cmd[-4].split(",")[1]).decode()
    code, marker, _ = source.partition("const api =")
    assert marker
    code = "try {\n" + code + "\nconsole.log('ok'); } catch(e) { console.log(e.message); }"
    cmd[-4] = "data:application/javascript;base64," + base64.b64encode(code.encode()).decode()

    def run():
        return subprocess.check_output(
            cmd, cwd=tmp_path, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).strip()

    assert run() == b"ok"
    path.write_bytes(data[:-1] + b"X")
    assert run() == b"TinyASR file changed"


def test_host_passes_language_beam_and_final_pcm_to_engine(tmp_path, monkeypatch):
    import gzip
    import json

    # Model a small C API in memory. Actual reader, verification, inflate, stdin and framing.
    files = {"tinyasr.wasm": b"\0asm\x01\0\0\0", "nl-sv-no-da-is-af.tzf.gz": gzip.compress(b"fa"),
             "silero_vad.onnx.gz": gzip.compress(b"vad")}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(tinyasr, "files", lambda language: {
        n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in files.items()})
    cmd = tinyasr._command("no")
    host = base64.b64decode(cmd[-4].split(",")[1]).decode()
    stub = """
const seen = [], bytes = new Uint8Array(400000);
let nextAddress = 32, finished = false;
WebAssembly.Instance = class {
  exports = {
    memory: bytes,
    tinyasr_alloc: n => {const p = nextAddress; nextAddress += n; return p;},
    tinyasr_load: (m,n,v,k) => {seen.push([...bytes.slice(m,m+n)], [...bytes.slice(v,v+k)]); return 42;},
    tinyasr_dealloc: () => {},
    tinyasr_file_new: (m,lang,beam) => {seen.push(m,[...bytes.slice(lang,bytes.indexOf(0,lang))],beam); return 17;},
    tinyasr_file_push: (j,p,n) => seen.push(j,n,bytes[p]),
    tinyasr_file_finish: j => {seen.push(j); finished = true;},
    tinyasr_file_next: () => {
      if (!finished) return 0;
      finished = false;
      bytes.set(new TextEncoder().encode('[{"text":"a","start":0,"end":5}]\\0'),1);
      return 1;
    },
    tinyasr_file_free: j => seen.push(j),
    tinyasr_free: m => seen.push(m)
  };
};
"""
    code = stub + host + "\nconsole.log(JSON.stringify(seen));"
    cmd[-4] = "data:application/javascript;base64," + base64.b64encode(code.encode()).decode()
    output = subprocess.check_output(
        cmd, cwd=tmp_path, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}, timeout=15,
        input=bytes([8]) * 320000 + bytes([7]) * 8,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert list(map(json.loads, output.splitlines())) == [
        [80000, [], False], [80002, [[{"text": "a", "start": 0, "end": 5}]], True],
        [[102, 97], [118, 97, 100], 42, [*"no-Bokmål".encode()], 4, 17, 80000, 8, 17, 2, 7, 17, 17, 42],
    ]


SPOKEN = [{"text": "clearly", "start": 1.1, "end": 2.0}, {"text": "spoken", "start": 2.0, "end": 3.1}]


@pytest.mark.parametrize(("second", "kept"), [
    (SPOKEN, True),                                                                  # a stretch the first pass skipped
    ([{"text": "yes", "start": 1.0, "end": 1.4}], False),                            # a stray word in a pause
    ([{"text": "Said.", "start": 0.2, "end": 1.0}, {"text": "Then", "start": 4.0, "end": 4.5}], False),  # not at the pace of speech
    ([{"text": "\u3044\u3044\u3048", "start": 0.2, "end": 2.0}], False),
    ([{"text": "\u7dca\u5f35\u5ea6\u304c\u4f4e\u3044\u307b\u3069\u826f\u3044", "start": 0.2, "end": 3.2}], True),
    ([{"text": "2", "start": 0.2, "end": 0.5}, {"text": "\u7dca\u5f35\u5ea6\u304c\u4f4e\u3044\u307b\u3069", "start": 0.5, "end": 3.2}], True),
    ([], False),
])
def test_host_reads_a_stretch_without_words_once_more(tmp_path, monkeypatch, second, kept):
    """5 s blocks: words until 18 s, nothing until 24 s, words again; the engine answers only at the end, 90 s."""
    import gzip
    import json

    files = {"tinyasr.wasm": b"\0asm\x01\0\0\0", "fa.tzf.gz": gzip.compress(b"fa"),
             "silero_vad.onnx.gz": gzip.compress(b"vad")}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(tinyasr, "files", lambda language: {
        n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in files.items()})
    first = [{"text": "one", "start": 0.1, "end": 18}, {"text": "two", "start": 24, "end": 88}]
    stub = "const FIRST = " + json.dumps(first) + ", SECOND = " + json.dumps(second) + """;
const bytes = new Uint8Array(1000000), ready = {}, heard = [];
let next = 4096, jobs = 16;
WebAssembly.Instance = class {
  exports = {
    memory: bytes,
    tinyasr_alloc: n => {const p = next; next += n; return p;},
    tinyasr_load: () => 42, tinyasr_dealloc: () => {}, tinyasr_free: () => {}, tinyasr_file_free: () => {},
    tinyasr_file_new: () => {ready[++jobs] = []; return jobs;},
    tinyasr_file_push: (j,p,n) => {if (j > 17) heard.push([bytes[p], bytes[p + n*4 - 1], n]);},
    tinyasr_file_finish: j => {ready[j] = j === 17 ? [FIRST] : SECOND.length ? [SECOND] : [];},
    tinyasr_file_next: j => {
      const piece = ready[j].shift();
      if (!piece) return 0;
      bytes.set(new TextEncoder().encode(JSON.stringify(piece) + "\\0"),1);
      return 1;
    },
  };
};
"""
    cmd = tinyasr._command("fa")
    host = base64.b64decode(cmd[-4].split(",")[1]).decode()
    cmd[-4] = "data:application/javascript;base64," + base64.b64encode(
        (stub + host + "\nconsole.log(JSON.stringify(heard));").encode()).decode()
    output = subprocess.check_output(
        cmd, cwd=tmp_path, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}, timeout=15,
        input=b"".join(bytes([n]) * 320000 for n in range(1, 19)),
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    *lines, heard = map(json.loads, output.splitlines())
    pieces = [piece for _total, found, _done in lines for piece in found]
    # Only 18 to 24 s was read again, in the order of the recording, from the right blocks.
    assert heard == [[4, 4, 33600], [5, 5, 65600]]
    if not kept:
        assert pieces == [first]
        return
    shifted = [{**w, "start": pytest.approx(w["start"] + 17.9), "end": pytest.approx(w["end"] + 17.9)} for w in second]
    assert pieces == [first[:1], shifted, first[1:]]
