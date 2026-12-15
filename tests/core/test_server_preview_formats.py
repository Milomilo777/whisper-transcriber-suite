"""A transcript preview link should lead to a readable result."""

from tests.core.server_page import run_page


def test_view_transcript_link_has_a_preview_for_srt_and_txt():
    run_page(r"""
    let hidden = true;
    el("transcriptBox").classList = {
      add(name) { if (name === "hidden") hidden = true; },
      remove(name) { if (name === "hidden") hidden = false; },
      toggle(name, value) { if (name === "hidden") hidden = value; }
    };
    el("fmts").querySelectorAll = () => [{value:"srt"}, {value:"txt"}];
    el("url").value = "https://example.org/talk";
    el("start").click();
    const request = requests.find(r => r.path === "/api/jobs");
    assert.deepEqual(JSON.parse(request.options.body).formats, ["srt", "txt"]);
    await reply("/api/jobs", {job_id:"a"}, 202);
    [...timers.values()].find(t => t.ms === 1500).fn();
    const completed = {job_id:"a", status:"finished", progress:100,
                       outputs:[{fmt:"srt", name:"talk.srt"}, {fmt:"txt", name:"talk.txt"}]};
    await reply("/api/jobs/a", completed);
    if (/View transcript/i.test(el("submitStatus").innerHTML)) {
      el("resultJobId").value = "a";
      el("loadResult").click();
      await reply("/api/jobs/a", completed);
      const files = {txt:"Spoken words\n",
                     srt:"1\n00:00:00,000 --> 00:00:01,000\nSpoken words\n\n"};
      for (let attempt = 0; attempt < 3; attempt++) {
        const index = requests.findIndex(r => r.path.startsWith("/api/jobs/a/result"));
        if (index === -1) break;
        const pending = requests.splice(index, 1)[0];
        const fmt = new URL(pending.path, "https://example.org").searchParams.get("fmt");
        const text = files[fmt];
        pending.resolve({ok:!!text, status:text ? 200 : 404, text:async () => text || "",
                         json:async () => ({error:"no such output"})});
        await new Promise(resolve => setImmediate(resolve));
      }
      const words = el("transcript").innerHTML + el("transcript").textContent;
      el("copyTranscript").click();
      assert.equal(copied, "Spoken words");
      assert.ok((!hidden && words.includes("Spoken words")) ||
                /preview|requires JSON/i.test(el("resultStatus").innerHTML),
                "View transcript leads only to the same download links");
    } else { assert.fail("Missing transcript preview link"); }
    """)
