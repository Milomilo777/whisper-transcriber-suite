"""The page must not spend the server's wrong-password allowance by itself."""
from __future__ import annotations

from tests.core.server_page import run_page

_HELPERS = """
  const sent = () => requests.splice(0).map(r => (r.options.headers || {})["X-Auth-Token"] || "");
  const tick = ms => { for (const [id, t] of [...timers]) if (t.ms === ms) t.fn(); };
  const box = el("token");
  location.hash = "#jobs";
  window.dispatch("hashchange");
  sent();
"""


def test_a_password_still_being_typed_is_not_sent():
    run_page(_HELPERS + """
  const got = [];
  for (const part of ["s", "se", "sec", "secr", "secre", "secret"]) {
    box.value = part;
    box.dispatch("input");
    tick(2000);  // the list poll comes round between two keystrokes
    got.push(...sent());
  }
  assert.deepEqual(got, []);
  tick(1500);  // the typing has stopped
  tick(2000);
  const after = sent();
  assert.ok(after.length > 0 && after.every(value => value === "secret"));
""")


def test_leaving_the_box_sends_the_password_at_once():
    run_page(_HELPERS + """
  box.value = "secret";
  box.dispatch("input");
  box.dispatch("change");
  assert.deepEqual(sent(), ["secret"]);
""")


def test_a_refused_password_is_not_polled_again():
    run_page(_HELPERS + """
  box.value = "old";
  box.dispatch("input");
  box.dispatch("change");
  await reply("/api/jobs", {error: "unauthorized"}, 401);
  sent();
  for (let i = 0; i < 5; i++) tick(2000);
  assert.deepEqual(sent(), []);
  assert.match(el("jobsEmpty").textContent, /Access password/);
  box.value = "new";
  box.dispatch("input");
  box.dispatch("change");
  assert.deepEqual(sent(), ["new"]);
""")


def test_the_options_retry_does_not_repeat_a_refused_password():
    run_page("""
  const sent = () => requests.splice(0).filter(r => r.path === "/api/options").length;
  await reply("/api/options", {error: "unauthorized"}, 401);
  el("token").value = "old";
  el("token").dispatch("input");
  el("token").dispatch("change");
  await reply("/api/options", {error: "unauthorized"}, 401);
  sent();
  for (let i = 0; i < 4; i++) for (const [id, t] of [...timers]) if (t.ms === 3000) t.fn();
  assert.equal(sent(), 0);
""", load_options=False)
