import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const html = readFileSync(new URL("../../core/server/static/speech.html", import.meta.url), "utf8");
const request = html.slice(html.indexOf("async function request"), html.indexOf("async function read"));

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
