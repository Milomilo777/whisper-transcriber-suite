"""An earlier job's final reply must never end the new polling cycle."""

from tests.core.server_page import run_page


def test_late_finished_reply_cannot_stop_second_job():
    run_page("""
    el("url").value = "https://example.org/one";
    el("start").click();
    await reply("/api/jobs", {job_id:"a"}, 202);
    const tick = [...timers.values()].find(t => t.ms === 1500).fn;
    tick();
    tick();
    await reply("/api/jobs/a", {status:"finished", job_id:"a"});
    assert.equal(el("start").disabled, false);
    el("url").value = "https://example.org/two";
    el("start").click();
    await reply("/api/jobs", {job_id:"b"}, 202);
    if (requests.some(r => r.path === "/api/jobs/a")) {
      await reply("/api/jobs/a", {status:"finished", job_id:"a"});
    }
    assert.equal(el("start").disabled, true);
    for (const timer of [...timers.values()]) timer.fn();
    assert.ok(requests.some(r => r.path === "/api/jobs/b"));
    """)
