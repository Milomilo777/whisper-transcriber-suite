import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const html = readFileSync(new URL("../../core/server/static/speech.html", import.meta.url), "utf8");
const request = html.slice(html.indexOf("async function request"), html.indexOf("async function read"));

const readAt = html.indexOf("async function read");
const read = html.slice(readAt, html.indexOf("try {", readAt));

test("a later note never hides why the microphone stopped", async () => {
  const quiet = "Some sound was too quiet.";
  const reply = {state: "done", finals: [], warning: quiet, next: 0, cursor: 0, more: true};
  const context = {request: async () => reply, el: () => ({}), cursor: 0, finished: true, notice: undefined};
  const poll = vm.runInNewContext(read + "\nread", context);
  await poll();
  assert.equal(context.notice, quiet);
  context.notice = "Microphone stopped. Sender fell behind.";
  await poll();
  await poll();
  assert.equal(context.notice, "Microphone stopped. Sender fell behind. " + quiet);
});

test("a failed recovery keeps the reason too", () => {
  const line = html.split("\n").find(l => l.includes("Check the saved transcript."));
  const run = vm.runInNewContext("(notice, problem) => { let said; const report = t => said = t; try { throw problem; "
    + line.trim() + " return said; }", {});
  assert.equal(run("Sender fell behind.", Error("HTTP 503")), "Sender fell behind. HTTP 503 Check the saved transcript.");
  assert.equal(run(undefined, Error("HTTP 503")), "HTTP 503 Check the saved transcript.");
});

test("retry the same frame through a long host pause, but bound network failure", async () => {
  const body = new Uint8Array(2);
  let calls = 0;
  const context = {
    key: "test", cancelled: false, AbortSignal: {timeout() {}}, sleep: async () => {},
    fetch: async (path, opts) => {
      assert.equal(path, "/api/speech/audio?seq=4");
      assert.equal(opts.body, body);
      if (++calls <= 130) return {status: 429};
      return {ok: true, json: () => ({next: 5})};
    }
  };
  const send = vm.runInNewContext(request + "\nrequest", context);
  assert.equal((await send("audio?seq=4", body)).next, 5);
  calls = 0;
  context.fetch = async () => { calls++; throw Error("offline"); };
  await assert.rejects(send("audio?seq=4", body), /No acknowledgement/);
  assert.equal(calls, 40);
});
