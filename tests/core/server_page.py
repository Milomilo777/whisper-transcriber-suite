"""Run the server's inline script against a small deterministic DOM and clock."""

from pathlib import Path
import shutil
import subprocess

import pytest


def run_page(scenario, *, load_options=True, newest_job=False):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise the web form")
    page = Path(__file__).resolve().parents[2] / "core/server/static/index.html"
    script = page.read_text(encoding="utf-8").split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert = require("node:assert/strict");
const elements = new Map(), requests = [], timers = new Map();
let copied, serial = 0;
function element() {
  const listeners = {};
  return {
    value: "", checked: false, files: [], textContent: "", innerHTML: "",
    classList: {add() {}, remove() {}, toggle() {}},
    addEventListener(event, handler) { listeners[event] = handler; },
    dispatch(type) { if (listeners[type]) listeners[type].call(this, {type, target:this}); },
    click() { listeners.click(); },
    appendChild() {}, querySelector() { return null; }, cloneNode() { return element(); },
    querySelectorAll(selector) { return selector === "input:checked" ? [{value:"json"}] : []; }
  };
}
function el(id) {
  if (!elements.has(id)) elements.set(id, element());
  return elements.get(id);
}
const document = {getElementById: el, createElement: element, createTextNode: text => ({textContent:text}),
                  querySelectorAll: () => [], addEventListener() {}};
const location = {search:"", hash:"#result"};
const window = Object.assign(element(), {isSecureContext: true});
const navigator = {clipboard:{async writeText(text) { copied = text; }}};
const setInterval = (fn, ms) => {timers.set(++serial, {fn, ms}); return serial;};
const clearInterval = id => timers.delete(id);
const setTimeout = setInterval, clearTimeout = clearInterval;
function fetch(path, options) {
  return new Promise(resolve => requests.push({path, options, resolve}));
}
async function reply(path, data, status = 200) {
  const index = requests.findIndex(r => r.path === path);
  assert.ok(index >= 0, "Missing request for " + path);
  requests.splice(index, 1)[0].resolve({status, ok: status < 400, json: async () => data});
  await new Promise(resolve => setImmediate(resolve));
}
"""
    drop = "" if newest_job else """
// The page starts on the Result tab, which asks for the newest finished job; a scenario
// about other requests does not want that one in its way.
requests.splice(requests.findIndex(r => r.path === "/api/jobs"), 1);
"""
    if load_options:
        scenario = """
    await reply("/api/options", {formats:["txt","json"], languages:["","en","fr"],
          mixed_language_available:true, backend:"faster_whisper"});
""" + scenario
    code = harness + script + drop + "\n(async () => {\n" + scenario + """
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
    result = subprocess.run([node, "-"], input=code, encoding="utf-8", timeout=10,
                            capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr
