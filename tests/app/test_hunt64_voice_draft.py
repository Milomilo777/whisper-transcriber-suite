"""An edit made while estimating must agree with the later Start decision."""
from app.widgets import voice_clone_tab as tab
from core import _threads
from tests.app.test_voice_clone_tab import (
    LONG, _build, _confirm_shown, _engine, fakes, no_dialogs, root,
)


def test_start_matches_the_draft_shown_at_confirmation(root, fakes, monkeypatch):
    app = _build(root, fakes)
    _engine(app, tab._ENGINE_OMNI, "Delete this line.\n" + LONG, mode=tab._MODE_DESIGN)
    plans = []
    with monkeypatch.context() as planning:
        planning.setattr(_threads, "safe_thread", lambda fn, **kwargs: plans.append(fn))
        app.vc_generate_btn.invoke()
        assert app.vc_planning and len(plans) == 1
        assert str(app.vc_text.cget("state")) == "disabled"
        assert app.vc_speed_scale.instate(["disabled"])
        if str(app.vc_text.cget("state")) == "normal":
            app.vc_text.delete("1.0", "2.0")
        if not app.vc_speed_scale.instate(["disabled"]):
            app.vc_speed_scale.set(1.25)
    plans.pop()()
    if not _confirm_shown(app):
        assert not fakes["generate"] and not app.vc_busy  # Invalidating is safe.
        return
    shown = app.vc_text.get("1.0", "end-1c").strip(), app.vc_speed_var.get()
    app.vc_confirm_start_btn.invoke()
    request, = fakes["generate"]
    assert (request["text"], request["speed"]) == shown
    assert str(app.vc_text.cget("state")) == "normal"
    assert not app.vc_speed_scale.instate(["disabled"])
