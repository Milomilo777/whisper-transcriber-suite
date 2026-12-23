"""The server's page shows right-to-left transcripts in their own direction."""
from __future__ import annotations

from tests.core.server_page import run_page


def _open(formats: str, reply: str, check: str) -> None:
    run_page("""
    el("resultJobId").value = "j1";
    el("loadResult").click();
    await reply("/api/jobs/j1", {status:"finished", outputs:[{fmt:"%s", name:"a.%s"}]});
    %s
    const html = el("transcript").innerHTML;
    %s
""" % (formats, formats, reply, check))


def test_each_segment_takes_the_direction_of_its_words():
    _open("json",
          'await reply("/api/jobs/j1/result?fmt=json", [{start:1, speaker:"SPEAKER_00", text:"\u0633\u0644\u0627\u0645."}]);',
          """assert.match(html, /<p class="seg" dir="auto">/);
    // <bdi> keeps the time and the speaker name out of the direction guess.
    assert.match(html, /<bdi class="t">\\[0:01\\]<\\/bdi> <bdi class="spk">SPEAKER_00<\\/bdi> \u0633/);""")


def test_each_line_of_a_text_preview_takes_its_own_direction():
    run_page("""
    el("resultJobId").value = "j1";
    el("loadResult").click();
    await reply("/api/jobs/j1", {status:"finished", outputs:[{fmt:"txt", name:"a.txt"}]});
    const index = requests.findIndex(r => r.path === "/api/jobs/j1/result?fmt=txt");
    requests.splice(index, 1)[0].resolve({status:200, ok:true, text: async () => "\u0633\u0644\u0627\u0645."});
    await new Promise(resolve => setImmediate(resolve));
    assert.match(el("transcript").innerHTML, /unicode-bidi:plaintext/);
""")
