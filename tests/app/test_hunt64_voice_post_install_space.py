"""The free space used when planning may be gone after a model download."""
import pytest

from app.widgets import voice_clone_tab as tab
from core import tts_kokoro, voice_clone
from tests.app.test_voice_clone_tab import (
    LONG, _build, _confirm_shown, _engine, fakes, no_dialogs, root,
)


@pytest.mark.parametrize("engine", ["omnivoice", "kokoro"])
def test_no_synthesis_when_space_disappears_during_install(
        root, fakes, monkeypatch, engine, tmp_path, no_dialogs):
    installed = False

    def install(**kwargs):
        nonlocal installed
        installed = True
        fakes["free"] = 0
        return True if engine == "omnivoice" else tmp_path

    if engine == "omnivoice":
        monkeypatch.setattr(voice_clone, "is_available", lambda: installed)
        monkeypatch.setattr(voice_clone, "ensure_installed", install)
    else:
        monkeypatch.setattr(tts_kokoro, "is_downloaded", lambda: installed)
        monkeypatch.setattr(tts_kokoro, "download", install)

    app = _build(root, fakes)
    _engine(app, tab._engine_label(engine == "kokoro"), LONG, mode=tab._MODE_DESIGN)
    app.vc_generate_btn.invoke()
    assert _confirm_shown(app) and app.vc_plan.disk.ok
    app.vc_confirm_start_btn.invoke()
    assert installed and fakes["free"] == 0
    assert not fakes["generate"] and not fakes["kokoro"]
    assert not app.vc_busy
    assert "Not enough free disk space" in no_dialogs[-1][2]
