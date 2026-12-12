"""A temporary options error cannot supply a new word timing preference."""

from tests.core.server_page import run_page


def test_options_503_does_not_send_word_timestamps_false():
    run_page("""
    await reply("/api/options", {error:"server is busy; try again shortly"}, 503);
    el("url").value = "https://example.org/talk";
    el("start").click();
    const job = requests.find(r => r.path === "/api/jobs" && r.options.method === "POST");
    if (job) {
      const options = JSON.parse(job.options.body);
      assert.ok(!Object.hasOwn(options, "word_timestamps"));
    }
    """)
