"""Run the actual, isolated JS reader against an empty WebAssembly module."""
import base64
import hashlib
import os
import subprocess

from core.backends import tinyasr


def test_deno_rechecks_bytes_before_compile(tmp_path, monkeypatch):
    data = b"\0asm\x01\0\0\0"
    path = tmp_path / "tinyasr.wasm"
    path.write_bytes(data)
    monkeypatch.setattr(tinyasr, "FILES", {"web/tinyasr.wasm": (len(data), hashlib.sha256(data).hexdigest())})
    cmd = tinyasr._command()
    # Stop immediately after the first compile. Neither model nor network is needed.
    source = base64.b64decode(cmd[-2].split(",")[1]).decode()
    code, marker, _ = source.partition("const api =")
    assert marker
    code = "try {\n" + code + "\nconsole.log('ok'); } catch(e) { console.log(e.message); }"
    cmd[-2] = "data:application/javascript;base64," + base64.b64encode(code.encode()).decode()

    def run():
        return subprocess.check_output(
            cmd, cwd=tmp_path, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        ).strip()

    assert run() == b"ok"
    path.write_bytes(data[:-1] + b"X")
    assert run() == b"TinyASR file changed"


def test_host_passes_persian_beam_and_final_pcm_to_engine(tmp_path, monkeypatch):
    import gzip
    import json

    # Model a small C API in memory. Actual reader, verification, inflate, stdin and framing.
    files = {"tinyasr.wasm": b"\0asm\x01\0\0\0", "fa.tzf.gz": gzip.compress(b"fa"),
             "silero_vad.onnx.gz": gzip.compress(b"vad")}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    monkeypatch.setattr(tinyasr, "FILES", {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in files.items()})
    cmd = tinyasr._command()
    host = base64.b64decode(cmd[-2].split(",")[1]).decode()
    stub = """
const seen = [], bytes = new Uint8Array(400000);
let nextAddress = 32, finished = false;
WebAssembly.Instance = class {
  exports = {
    memory: bytes,
    tinyasr_alloc: n => {const p = nextAddress; nextAddress += n; return p;},
    tinyasr_load: (m,n,v,k) => {seen.push([...bytes.slice(m,m+n)], [...bytes.slice(v,v+k)]); return 42;},
    tinyasr_dealloc: () => {},
    tinyasr_file_new: (m,lang,beam) => {seen.push(m,[...bytes.slice(lang,lang+3)],beam); return 17;},
    tinyasr_file_push: (j,p,n) => seen.push(j,n,bytes[p]),
    tinyasr_file_finish: j => {seen.push(j); finished = true;},
    tinyasr_file_next: () => {
      if (!finished) return 0;
      finished = false;
      bytes.set([91,49,93,0],1);
      return 1;
    },
    tinyasr_file_free: j => seen.push(j),
    tinyasr_free: m => seen.push(m)
  };
};
"""
    code = stub + host + "\nconsole.log(JSON.stringify(seen));"
    cmd[-2] = "data:application/javascript;base64," + base64.b64encode(code.encode()).decode()
    output = subprocess.check_output(
        cmd, cwd=tmp_path, env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}, timeout=15,
        input=bytes([8]) * 320000 + bytes([7]) * 8,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert list(map(json.loads, output.splitlines())) == [
        [80000, [], False], [80002, [[1]], True],
        [[102, 97], [118, 97, 100], 42, [102, 97, 0], 4, 17, 80000, 8, 17, 2, 7, 17, 17, 42],
    ]
