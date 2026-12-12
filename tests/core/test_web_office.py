"""Exercise the shipped phone page with delayed replies and no live server."""
from pathlib import Path
import shutil
import subprocess

import pytest


_PAGE = Path(__file__).resolve().parents[2] / "core/server/static/index.html"


def _run_page(scenario: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise the phone page")
    script = _PAGE.read_text(encoding="utf-8").split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert = require("node:assert/strict");
const elements = new Map(), requests = [], copied = [];
function el(id) {
  if (!elements.has(id)) {
    const events = {};
    elements.set(id, {
      value: "", files: [], checked: false, textContent: "", innerHTML: "",
      classList: {add() {}, remove() {}, toggle() {}},
      querySelectorAll: () => [], querySelector: () => null,
      addEventListener(name, fn) { events[name] = fn; },
      fire(name) { events[name](); }
    });
  }
  return elements.get(id);
}
const document = {getElementById: el, querySelectorAll: () => [], addEventListener() {}};
const window = {isSecureContext: true, addEventListener() {}};
const navigator = {clipboard: {writeText(text) { copied.push(text); return Promise.resolve(); }}};
const location = {hash: "#result", search: ""};
const setTimeout = () => {};
function fetch(path, options) {
  return new Promise(resolve => requests.push({path, options, resolve}));
}
async function reply(path, data, status = 200) {
  const i = requests.findIndex(request => request.path === path);
  assert.notEqual(i, -1, path);
  requests.splice(i, 1)[0].resolve({ok: status < 400, status, json: async () => data});
  await new Promise(resolve => setImmediate(resolve));
}
function openJob(id) {
  el("resultJobId").value = id;
  el("loadResult").fire("click");
}
function finished(id) {
  return {status: "finished", outputs: [{fmt: "json", name: id + ".json"}]};
}
"""
    program = ("(function () {\n" + harness + "\n" + script + "\n(async () => {\n" + scenario
               + "\n})().catch(e => { console.error(e); process.exitCode = 1; });\n})();")
    result = subprocess.run(
        [node, "-"], input=program.encode("utf-8"), capture_output=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_late_transcript_cannot_replace_current_job_or_clipboard():
    _run_page("""
    openJob("first");
    await reply("/api/jobs/first", finished("first"));
    openJob("second");
    await reply("/api/jobs/second", finished("second"));
    await reply("/api/jobs/second/result?fmt=json", [{text: "New notes"}]);
    await reply("/api/jobs/first/result?fmt=json", [{text: "Old notes"}]);
    el("copyTranscript").fire("click");
    assert.deepEqual(copied, ["New notes"]);
    assert.match(el("transcript").innerHTML, /New notes/);
    """)


def test_late_job_or_error_cannot_replace_new_downloads():
    _run_page("""
    openJob("first");
    openJob("missing");
    openJob("second");
    await reply("/api/jobs/second", finished("second"));
    await reply("/api/jobs/first", finished("first"));
    assert.match(el("resultStatus").innerHTML, /second.json/);
    await reply("/api/jobs/missing", {error: "Gone"}, 404);
    assert.match(el("resultStatus").innerHTML, /second.json/);
    el("resultJobId").value = "";
    el("resultJobId").fire("input");
    await reply("/api/jobs/second/result?fmt=json", [{text: "Late notes"}]);
    assert.equal(el("transcript").innerHTML, "");
    assert.equal(el("resultStatus").innerHTML, "");
    """)
