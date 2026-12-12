"""A missing job after restart must not keep the form busy."""

from tests.core.server_page import run_page


def test_missing_job_releases_submit_and_explains_failure():
    run_page("""
    el("url").value = "https://example.org/talk";
    el("start").click();
    await reply("/api/jobs", {job_id:"gone"}, 202);
    [...timers.values()].find(t => t.ms === 1500).fn();
    await reply("/api/jobs/gone", {error:"no such job"}, 404);
    assert.equal(el("start").disabled, false);
    assert.match(el("submitStatus").innerHTML, /no such job|removed|restart|not found/i);
    for (const timer of [...timers.values()]) timer.fn();
    assert.ok(!requests.some(r => r.path === "/api/jobs/gone"));
    """)
