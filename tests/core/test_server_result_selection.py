"""A slow result must not replace a later selection."""

from tests.core.server_page import run_page


def test_late_transcript_does_not_change_copy_or_preview():
    run_page("""
    for (const id of ["a", "b"]) {
      el("resultJobId").value = id;
      el("loadResult").click();
      await reply("/api/jobs/" + id, {status:"finished", job_id:id,
                  outputs:[{fmt:"json", name:id + ".json"}]});
    }
    await reply("/api/jobs/b/result?fmt=json", [{text:"Second recording"}]);
    await reply("/api/jobs/a/result?fmt=json", [{text:"First recording"}]);
    el("copyTranscript").click();
    assert.equal(el("resultJobId").value, "b");
    assert.match(el("resultStatus").innerHTML, /b[.]json/);
    assert.equal(copied, "Second recording");
    assert.match(el("transcript").innerHTML, /Second recording/);
    """)
