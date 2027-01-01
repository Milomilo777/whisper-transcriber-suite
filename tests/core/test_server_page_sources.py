"""A completed upload must not silently win over a new link."""

from pathlib import Path
import re

from tests.core.server_page import run_page


def test_phone_layout_leaves_room_for_recent_names():
    """A full-width bar is for the jobs table. In a Recent jobs row it pushed the name out."""
    page = Path(__file__).resolve().parents[2] / "core/server/static/index.html"
    phone = page.read_text(encoding="utf-8").split("@media (max-width: 480px) {", 1)[1].split("</style>", 1)[0]
    bars = re.findall(r"^ *([^{}\n]*\.minibar) \{ width: 100%; \}", phone, re.M)
    assert bars == ["#view-jobs .minibar"]
    assert "#recentBox { min-width: 0; }" in phone
    assert ".recent-row .src { flex-basis: 100%; max-width: none; }" in phone


def test_pasting_link_after_file_job_cannot_repeat_the_upload():
    run_page("""
    globalThis.FormData = class { append() {} };
    const field = el("file");
    const selected = {name:"first.wav", type:"audio/wav"};
    URL.createObjectURL = () => "blob:first";
    URL.revokeObjectURL = () => {};
    let selection = [selected];
    Object.defineProperties(field, {
      files: {get() { return selection; }},
      value: {get() { return selection.length ? selected.name : ""; },
              set(v) { if (!v) selection = []; }}
    });
    field.dispatch("change");
    el("start").click();
    await reply("/api/jobs", {job_id:"a"}, 202);
    [...timers.values()].find(t => t.ms === 1500).fn();
    await reply("/api/jobs/a", {status:"finished", job_id:"a"});
    assert.equal(el("start").disabled, false);

    const link = "https://example.org/second";
    el("url").value = link;
    el("url").dispatch("input");
    el("url").dispatch("change");
    el("start").click();
    const next = requests.find(r => r.path === "/api/jobs" && r.options.method === "POST");
    if (next) {
      assert.equal(typeof next.options.body, "string", "sent the old upload again");
      assert.equal(JSON.parse(next.options.body).url, link);
    }
    """)
