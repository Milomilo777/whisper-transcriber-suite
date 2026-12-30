"""Real Tk, synthetic OBS, no model or device."""
from types import SimpleNamespace

from tests.app.test_live_tab import root, app, built  # noqa: F401
from app.widgets import live_tab
from core import obs_captions


def test_obs_window(built, monkeypatch):
    monkeypatch.setattr(obs_captions.Sender, "run", lambda *a: None)
    assert not getattr(built, "_live_obs", None)
    built.live_obs_btn.invoke()
    panel = built._live_obs
    assert panel.sender is None
    built.live_session = SimpleNamespace(generation="one", elapsed=lambda: 3)
    panel.send.invoke()
    sender = panel.sender
    sender.state = "sending"
    panel.poll()
    assert sender._since == 3 and sender._generation == "one"
    assert panel.stop_btn.instate(["!disabled"])
    live_tab._stop_obs(built)
    assert sender.closed.is_set()
    panel.send.invoke()
    again = panel.sender
    assert again is not sender and again.pending.empty()
    panel.window.destroy()
    assert again.closed.is_set() and built._live_obs is None


def test_obs_startup(built, monkeypatch):
    monkeypatch.setattr(obs_captions.Sender, "run", lambda *a: None)
    built.live_obs_btn.invoke()
    panel = built._live_obs
    built._live_startup = object()
    panel.send.invoke()
    assert panel.sender is None
    built._live_startup = None
    panel.send.invoke()
    sender = panel.sender
    live_tab._clear(built)
    assert sender.closed.is_set()

def test_obs_has_its_own_place(built):
    button = built.live_obs_btn
    slot = button.grid_info()
    assert button.master.grid_slaves(row=slot["row"], column=slot["column"]) == [button]
