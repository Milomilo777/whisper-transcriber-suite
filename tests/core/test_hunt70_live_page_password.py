"""The page must not spend the server's wrong-password allowance by itself."""
from __future__ import annotations

import pytest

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


# Answers like the server: five wrong passwords, then a lock-out that refuses even the right one.
_SERVER = """
  const box = el("token");
  const sent = [];
  let wrong = 0, locked = false;
  const answer = async () => {
    for (let round = 0; round < 6; round++) {
      for (const r of requests.splice(0)) {
        const token = (r.options.headers || {})["X-Auth-Token"] || "";
        let status = 200, data = r.path === "/api/options" ?
          {formats: ["txt"], languages: [""], backend: "faster_whisper"} : {jobs: []};
        if (token) sent.push(token);
        if (token && locked) status = 429;
        else if (token !== "right") { status = 401; if (token && ++wrong > 5) locked = true; }
        r.resolve({status, ok: status < 400, json: async () => status < 400 ? data : {error: "x"}});
      }
      await new Promise(resolve => setImmediate(resolve));
    }
  };
  const type = async value => {
    box.value = value; box.dispatch("input"); box.dispatch("change"); await answer();
  };
  const wait = async () => {
    for (const [id, t] of [...timers]) {
      if (t.ms !== 2000 && t.ms !== 3000) continue;
      if (t.ms === 3000) timers.delete(id);  // a timeout, not an interval
      t.fn();
      await answer();
    }
  };
"""


@pytest.mark.parametrize("view", ["submit", "jobs", "result"])
def test_one_wrong_password_is_one_request(view):
    run_page(_SERVER + f"""
  location.hash = "#{view}"; window.dispatch("hashchange");
  await answer();
""" + """
  for (const password of ["wrong1", "wrong2", "wrong3"]) {
    await type(password);
    for (let i = 0; i < 3; i++) await wait();
  }
  assert.deepEqual(sent, ["wrong1", "wrong2", "wrong3"]);
  await type("right");
  assert.ok(sent.length > 4 && sent.slice(3).every(token => token === "right"));
  assert.equal(el("start").disabled, false);
""", load_options=False)


def test_opening_another_view_does_not_send_a_refused_password_again():
    run_page(_SERVER + """
  await answer();
  await type("wrong");
  for (const view of ["jobs", "result", "submit"]) {
    location.hash = "#" + view; window.dispatch("hashchange");
    await answer();
  }
  assert.deepEqual(sent, ["wrong"]);
""", load_options=False)


@pytest.mark.parametrize("view, notice", [
    ("submit", "recentEmpty"), ("jobs", "jobsEmpty"), ("result", "resultStatus")])
def test_the_page_recovers_by_itself_after_a_lock_out(view, notice):
    run_page(_SERVER + f"""
  location.hash = "#{view}"; window.dispatch("hashchange");
  const notice = () => el("{notice}").textContent + el("{notice}").innerHTML;
""" + """
  await answer();
  for (let i = 0; i < 6; i++) await type("wrong" + i);
  assert.equal(locked, true);
  await type("right");
  await wait();
  assert.equal(el("start").disabled, true);
  assert.match(notice(), /Too many attempts/);
  wrong = 0; locked = false;  // the time is over
  await wait(); await wait();
  assert.equal(el("start").disabled, false);
  assert.match(notice(), /No (finished )?jobs yet/);
""", load_options=False)


def test_a_password_the_server_no_longer_takes_is_refused_again():
    run_page(_SERVER + """
  location.hash = "#jobs"; window.dispatch("hashchange");
  await answer();
  await type("right");
  requests.splice(0);
  for (const [id, t] of [...timers]) if (t.ms === 2000) t.fn();
  await reply("/api/jobs", {error: "unauthorized"}, 401);
  for (const [id, t] of [...timers]) if (t.ms === 2000) t.fn();
  assert.equal(requests.length, 0);
  assert.match(el("jobsEmpty").textContent, /Access password/);
""", load_options=False)
