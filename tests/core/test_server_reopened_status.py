"""Returning to a result should still explain failure and storage problems."""

from tests.core.server_page import run_page


def test_result_keeps_storage_warning_and_cpu_notice():
    run_page("""
    el("resultJobId").value = "a";
    el("loadResult").click();
    await reply("/api/jobs/a", {
      status:"finished", job_id:"a", progress:100,
      outputs:[{fmt:"txt", name:"take.txt"}],
      warning:"The results could not be copied. Download them now.",
      warnings:["Transcription is running on the CPU."]
    });
    assert.match(el("resultStatus").innerHTML, /Download them now/);
    assert.match(el("resultStatus").innerHTML, /running on the CPU/);
    """)


def test_result_explains_failed_job():
    run_page("""
    el("resultJobId").value = "b";
    el("loadResult").click();
    await reply("/api/jobs/b", {status:"error", job_id:"b", outputs:[],
                                error:"No audio track was found."});
    assert.match(el("resultStatus").innerHTML, /No audio track was found/);
    """)
