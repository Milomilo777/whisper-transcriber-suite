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
      appendChild() {},
      addEventListener(name, fn) { events[name] = fn; },
      fire(name) { events[name](); }
    });
  }
  return elements.get(id);
}
const document = {
  getElementById: el, querySelectorAll: () => [], addEventListener() {},
  createElement: () => el(Symbol())
};
const events = {}, timers = new Map();
const window = {isSecureContext: true, addEventListener(name, fn) { events[name] = fn; }};
function setInterval(fn, ms) { timers.set(ms, fn); return ms; }
function clearInterval(ms) { timers.delete(ms); }
const navigator = {clipboard: {writeText(text) { copied.push(text); return Promise.resolve(); }}};
const location = {hash: "#result", search: ""};
const setTimeout = setInterval, clearTimeout = clearInterval;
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
    program = ("(function () {\n" + harness + "\n" + script
               # The page starts on the Result tab, which first asks for the newest finished job.
               + "\nrequests.splice(requests.findIndex(r => r.path === '/api/jobs'), 1);"
               + "\n(async () => {\n" + scenario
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


def test_matching_sources_have_visible_job_references_from_acceptance_to_controls():
    _run_page(r"""
    const mine = "0123456789abcdef0123456789abcdef";
    const next = "9876543210abcdef0123456789abcdef";
    const visible = id => el(id).innerHTML.replace(/<[^>]+>/g, "");
    await reply("/api/options", {
      defaults: {word_timestamps: true}, formats: ["txt"], languages: [""],
      mixed_language_available: true, diarization_available: true
    });
    assert.equal(el("o_word_timestamps").checked, true);
    el("fmts").querySelectorAll = () => [{value: "txt"}];
    el("url").value = "https://example.org/meeting";
    el("start").fire("click");
    await reply("/api/jobs", {job_id: mine}, 202);
    assert.ok(visible("submitStatus").includes(mine));
    if (!requests.some(r => r.path === "/api/jobs/" + mine)) { timers.get(1500)(); }
    await reply("/api/jobs/" + mine, {job_id: mine, status: "queued"});
    assert.match(visible("submitStatus"), /0123456789ab/);
    const jobs = [next, mine].map(job_id => ({
      job_id, source: "https://example.org/meeting", status: "queued", formats: ["txt"]
    }));
    for (const [view, id] of [["#submit", "recentList"], ["#jobs", "jobsBody"]]) {
      location.hash = view;
      events.hashchange();
      await reply("/api/jobs", {jobs});
      assert.match(visible(id), /9876543210ab.*0123456789ab/);
    }
    for (const id of [mine, next]) {
      assert.ok(el("jobsBody").innerHTML.includes('data-act="cancel" data-id="' + id + '"'));
    }
    """)
