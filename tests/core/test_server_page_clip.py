"""Do not silently expand a reversed clip to the rest of a recording."""

from tests.core.server_page import run_page


def test_browser_refuses_reversed_clip_before_submitting():
    run_page("""
    el("url").value = "https://example.org/long-recording";
    el("o_clip_start").value = "120";
    el("o_clip_end").value = "60";
    el("start").click();
    assert.ok(!requests.some(r => r.path === "/api/jobs" && r.options.method === "POST"));
    assert.match(el("submitStatus").innerHTML, /start|end|clip/i);
    """)
