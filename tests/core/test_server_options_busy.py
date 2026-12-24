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
    assert.ok(!job);
    assert.equal(el("mixed").disabled, true);
    """, load_options=False)


def test_mixed_mode_needs_two_choices_after_options_retry():
    run_page("""
    await reply("/api/options", {error:"busy"}, 503);
    [...timers.values()].find(t => t.ms === 3000).fn();
    await reply("/api/options", {formats:["txt"], languages:["","en","fr"],
        mixed_language_available:true, backend:"faster_whisper"});
    assert.equal(el("mixed").disabled, false);
    el("mixed").checked = true;
    el("lang").value = "fr";
    el("lang2").value = "";
    el("url").value = "https://example.org/talk";
    el("start").click();
    assert.ok(!requests.some(r => r.path === "/api/jobs"));
    el("lang2").value = "en";
    el("start").click();
    assert.equal(JSON.parse(requests.find(r => r.path === "/api/jobs").options.body).language2, "en");
    """, load_options=False)


def test_options_refresh_discloses_cloud_processing_before_submit():
    run_page("""
    await reply("/api/options", {}, 401);
    el("token").dispatch("input");
    [...timers.values()].find(t => t.ms === 1500).fn();
    await reply("/api/options", {formats:["txt"], languages:[""], backend:"cloud_stt",
        mixed_language_available:false});
    assert.match(el("engineNotice").textContent, /audio.*Google Gemini/);
    assert.equal(el("mixed").disabled, true);
    assert.equal(el("start").disabled, false);
    """, load_options=False)
