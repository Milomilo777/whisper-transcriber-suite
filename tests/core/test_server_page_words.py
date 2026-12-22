"""The web page speaks to a visitor: the password box, a wrong link, the Result tab."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.server import jobs
from tests.core.server_page import run_page

PAGE = (Path(jobs.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


def test_the_password_box_has_the_name_the_app_uses():
    assert "Auth token" not in PAGE
    assert 'aria-label="Access password"' in PAGE


@pytest.mark.parametrize("url", ["hello my video", "", "www.example.org/a", "ftp://example.org/a", "https://"])
def test_text_that_is_no_link_gets_an_answer_in_words(url, monkeypatch):
    monkeypatch.setattr(jobs.offline, "is_offline", lambda: False)
    manager = jobs.JobManager.__new__(jobs.JobManager)
    with pytest.raises(ValueError, match="That is not a video link"):
        manager.submit_url(url, ["txt"])


def test_a_refused_address_starts_with_what_to_do(monkeypatch):
    monkeypatch.setattr(jobs.offline, "is_offline", lambda: False)
    manager = jobs.JobManager.__new__(jobs.JobManager)
    with pytest.raises(ValueError, match="^This link cannot be used here. Use the address of a public web page"):
        manager.submit_url("http://127.0.0.1/a", ["txt"])


def test_the_result_tab_opens_the_newest_finished_job():
    run_page("""
    await reply("/api/jobs", {jobs:[{job_id:"new", status:"running"}, {job_id:"mid", status:"finished"},
                                    {job_id:"old", status:"finished"}]});
    assert.equal(el("resultJobId").value, "mid");
    await reply("/api/jobs/mid", {status:"finished", job_id:"mid", outputs:[{fmt:"txt", name:"mid.txt"}]});
    assert.match(el("resultStatus").innerHTML, /mid.txt/);
    """, newest_job=True)


def test_a_job_picked_meanwhile_wins_over_the_newest():
    run_page("""
    el("resultJobId").value = "mine";
    el("loadResult").click();
    await reply("/api/jobs", {jobs:[{job_id:"mid", status:"finished"}]});
    assert.equal(el("resultJobId").value, "mine");
    """, newest_job=True)


def test_the_result_tab_without_a_finished_job_says_so():
    run_page("""
    await reply("/api/jobs", {jobs:[{job_id:"new", status:"running"}]});
    assert.match(el("resultStatus").innerHTML, /No finished jobs yet/);
    """, newest_job=True)
