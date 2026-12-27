"""Mac can deliver caption drag events to the window below the captions."""
from types import SimpleNamespace

import pytest

from app import app as desktop
from app.dialogs import advanced
from app.widgets import caption_window
from tests.app.test_caption_window import app, _open


@pytest.mark.parametrize("platform,scale,zone", [
    ("darwin", 0.75, "se"), ("darwin", 1.0, "se"), ("win32", 1.0, ""), ("linux", 1.0, ""),
])
def test_resize_inside_native_border(monkeypatch, platform, scale, zone):
    monkeypatch.setattr(caption_window.sys, "platform", platform)
    cap = object.__new__(caption_window.CaptionWindow)
    cap.scale = scale
    cap.canvas = SimpleNamespace(winfo_width=lambda: 405, winfo_height=lambda: 140)
    # On Ventura Tk first received the SE press 11 points inside the window.
    assert cap._zone(SimpleNamespace(x=394, y=129)) == zone
    assert cap._zone(SimpleNamespace(x=390, y=125)) == ""
    assert cap._zone(SimpleNamespace(x=404, y=139)) == "se"


def test_mac_caption_drag_finishes_over_main_window(app, monkeypatch):
    monkeypatch.setattr(caption_window.sys, "platform", "darwin")
    _open(app)
    cap = app._live_captions
    x, y, width, height = cap.rect()
    cap._press(SimpleNamespace(x=width - 1, y=height - 1, x_root=x+width-1, y_root=y+height-1))
    # Simulate Aqua delivering the last event to the root instead of the canvas.
    app.root.event_generate("<ButtonRelease-1>", rootx=x+width+49, rooty=y+height+19)
    app.root.update()
    assert cap.rect()[2:] == (width + 50, height + 20)
    assert cap._drag is None
    app.root.event_generate("<ButtonRelease-1>", rootx=x+width+100, rooty=y+height+100)
    assert cap.rect()[2:] == (width + 50, height + 20)


@pytest.mark.parametrize("main_click", [False, True])
def test_mac_caption_escape_after_focus_returns(app, monkeypatch, main_click):
    monkeypatch.setattr(caption_window.sys, "platform", "darwin")
    _open(app)
    cap = app._live_captions
    cap._press(SimpleNamespace(x=40, y=40, x_root=100, y_root=100))
    cap._release(None)
    if main_click:
        app.root.event_generate("<ButtonPress-1>", x=5, y=5)
    host = SimpleNamespace(_live_captions=cap, queue=[], download_queue=[])
    desktop.App._cancel_running(host)
    assert (app._live_captions is not None) is main_click


@pytest.mark.parametrize("ready", [True, False])
def test_mac_status_survives_a_narrow_picker(monkeypatch, ready):
    monkeypatch.setattr(advanced.sys, "platform", "darwin")
    base = "Large v3 " + "گفت‌وگو 中文 " * 8
    label = advanced._model_choice_label(base, ready)
    assert ("downloaded" if ready else "needs download") in label[:24]
    assert base in label


def test_mac_full_model_on_hover(monkeypatch):
    monkeypatch.setattr(advanced.sys, "platform", "darwin")
    catalog = advanced.catalog_models({})
    label = advanced._model_choice_label(max((name for _, name in catalog), key=len), False)
    assert len(label) > 40
    combo = SimpleNamespace(cget=lambda key: "readonly", get=lambda: label)
    dialog = SimpleNamespace(_model_combo=combo)
    assert advanced.AdvancedDialog._model_picker_disabled_reason(dialog) == label
    monkeypatch.setattr(advanced.sys, "platform", "linux")
    assert not advanced.AdvancedDialog._model_picker_disabled_reason(dialog)
