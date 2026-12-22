"""A refused request is neither an empty queue nor a successful action."""
import pytest

from tests.core.server_page import run_page


@pytest.mark.parametrize("view,notice", [("jobs", "jobsEmpty"), ("submit", "recentEmpty")])
def test_job_lists_distinguish_refusal_from_empty_and_recover(view, notice):
    run_page(f'location.hash = "#{view}"; const notice = el("{notice}");' + """
    window.dispatch("hashchange");
    await reply("/api/jobs", {error:"unauthorized"}, 401);
    assert.match(notice.textContent, /Access password/);
    el("token").value = "corrected";
    [...timers.values()].find(t => t.ms === 2000).fn();
    await reply("/api/jobs", {jobs:[]});
    assert.equal(notice.textContent, "No jobs yet.");
    """)


def test_submit_reports_access_failure_and_resumes_same_job():
    run_page("""
    el("url").value = "https://example.org/clip";
    el("start").click();
    await reply("/api/jobs", {job_id:"clip123"}, 202);
    const tick = [...timers.values()].find(t => t.ms === 1500).fn;
    tick();
    await reply("/api/jobs/clip123", {error:"unauthorized"}, 401);
    assert.match(el("submitStatus").innerHTML, /Access password/);
    assert.match(el("submitStatus").innerHTML, /clip123/);
    assert.equal(el("start").disabled, true);
    el("token").value = "corrected";
    tick();
    await reply("/api/jobs/clip123", {status:"finished"});
    assert.match(el("submitStatus").innerHTML, /finished/);
    assert.equal(el("start").disabled, false);
    """)


def test_failed_job_action_is_visible_across_refresh():
    run_page("""
    const button = element();
    button.getAttribute = key => key === "data-id" ? "abc123" : "pause";
    el("jobsBody").querySelectorAll = sel => sel.startsWith("button") ? [button] : [];
    location.hash = "#jobs";
    window.dispatch("hashchange");
    await reply("/api/jobs", {jobs:[{job_id:"abc123",status:"running",source:"clip"}]});
    button.click();
    await reply("/api/jobs/abc123/pause", {error:"no such active job"}, 404);
    [...timers.values()].find(t => t.ms === 2000).fn();
    await reply("/api/jobs", {jobs:[]});
    assert.match(el("jobActionStatus").textContent, /pause.*abc123.*active job/i);
    """)


def test_slow_job_list_can_render_while_next_poll_is_pending():
    run_page("""
    location.hash = "#jobs";
    window.dispatch("hashchange");
    [...timers.values()].find(t => t.ms === 2000).fn();
    await reply("/api/jobs", {jobs:[{job_id:"abc123",status:"running",source:"clip"}]});
    assert.match(el("jobsBody").innerHTML, /abc123/);
    await reply("/api/jobs", {jobs:[]});
    assert.equal(el("jobsEmpty").textContent, "No jobs yet.");
    """)


def test_late_refusal_cannot_clear_a_newer_list_and_malformed_reply_is_visible():
    run_page("""
    location.hash = "#jobs";
    window.dispatch("hashchange");
    const tick = [...timers.values()].find(t => t.ms === 2000).fn;
    tick();
    requests.reverse();
    await reply("/api/jobs", {jobs:[{job_id:"fresh",status:"running",source:"clip"}]});
    await reply("/api/jobs", {}, 401);
    assert.match(el("jobsBody").innerHTML, /fresh/);
    tick();
    await reply("/api/jobs", {error:"not a list"});
    assert.match(el("jobsEmpty").textContent, /unavailable/);
    assert.equal(el("jobsBody").innerHTML, "");
    """)
