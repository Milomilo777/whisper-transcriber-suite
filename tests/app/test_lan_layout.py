"""Computer pairing stays under More options. Only a paired destination gets a picker."""
from tkinter import Tk, TclError, ttk
from types import SimpleNamespace

import pytest


@pytest.fixture
def ui(monkeypatch, tmp_path):
    def blocked(*args, **kwargs):
        pytest.fail("Unexpected external access")

    for name in ("socket.socket.connect", "socket.getaddrinfo", "socket.create_connection",
                 "urllib.request.urlopen", "http.client.HTTPConnection.request", "subprocess.Popen",
                 "secrets.token_hex", "secrets.token_bytes", "secrets.token_urlsafe"):
        monkeypatch.setattr(name, blocked)
    from app import i18n
    from app.widgets import tabs
    from core import lan_pair as pair

    monkeypatch.setattr(pair, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(pair.offline, "is_offline", lambda: False)
    i18n.set_language("en")
    return SimpleNamespace(tabs=tabs, pair=pair)


@pytest.fixture
def page(ui, monkeypatch):
    from app.dialogs import ask_text
    from tests.app.test_i18n_wave_4 import _StubApp, _patch_main_tabs

    monkeypatch.setattr(ask_text, "ask_text", lambda *a, **kw: "demo")
    _patch_main_tabs(monkeypatch, diarization="unavailable", sample=True)
    try:
        root = Tk()
    except TclError as exc:
        pytest.skip(f"No Tk display: {exc}")
    root.withdraw()
    try:
        ui.app = _StubApp(root)
        ui.frame = ttk.Frame(root)
        ui.tabs.build_transcribe_tab(ui.app, ui.frame)
        yield ui
    finally:
        root.destroy()


def _widgets(parent):
    for widget in parent.winfo_children():
        yield widget
        yield from _widgets(widget)


def _named(parent, text):
    return next(w for w in _widgets(parent) if "text" in w.keys() and w.cget("text") == text)


def test_pairing_disclosure_and_destination_refresh(page, monkeypatch):
    app = page.app
    more = app.transcribe_more_options
    assert not more.is_open
    assert _named(more.body, "Pair computer…").winfo_manager()
    forget = _named(more.body, "Forget")
    label = _named(page.frame, "Run on")
    picker = next(w for w in _widgets(page.frame) if isinstance(w, ttk.Combobox)
                  and w.cget("values") and w.cget("values")[0] == "This computer")
    assert not any(w.winfo_manager() for w in (forget, label, picker))
    app._lan_refresh(page.pair.Target("old", "Studio", "tiny", False))
    assert all(w.winfo_manager() for w in (forget, label, picker))
    assert picker.get() == "This computer"
    updated = page.pair.Target("new", "Studio", "small", True)
    app._lan_refresh(updated)
    assert picker.get() == "Studio"
    assert (app._lan_code, app._lan_name, app._lan_model, app._lan_selected) == ("new", "Studio", "small", True)
    assert any("Studio (Faster-Whisper · small)" in w.cget("text") for w in _widgets(page.frame)
               if isinstance(w, ttk.Label) and w.winfo_manager())
    saved = []
    monkeypatch.setattr(page.pair, "save_target", lambda target, selected: saved.append((target, selected)))
    picker.current(0)
    picker.event_generate("<<ComboboxSelected>>")
    assert saved == [(updated, False)]
    assert not any(w.winfo_manager() for w in (forget, label, picker))


def test_model_offer_follows_the_destination(page):
    """A finished shared job asks for the offer while the row it is packed after is hidden."""
    from app.app import App
    from core import language_models as lm

    app = page.app
    model = next(m for m in lm.LANGUAGE_MODELS.values() if m.engine not in lm.SMALL_ENGINES)
    app._language_model_suggestions = lambda: [("offer", model)]
    app._language_label = str
    app._refresh_language_model_hint = lambda: App._refresh_language_model_hint(app)
    shown = app.language_model_row.winfo_manager
    app._lan_refresh(page.pair.Target("new", "Studio", "small", True))
    assert not app.language_model_anchor.winfo_manager()
    app._refresh_language_model_hint()
    assert not shown()
    app._lan_refresh(page.pair.Target("new", "Studio", "small", False))
    assert shown()
    app._lan_refresh(page.pair.Target("new", "Studio", "small", True))
    assert not shown()


def test_pair_connection_help(page, monkeypatch):
    errors = []
    monkeypatch.setattr(page.tabs.messagebox, "showerror", lambda title, text, **kw: errors.append(text))
    monkeypatch.setattr(page.tabs, "_pair_work", lambda app, work, done, failed: failed(TimeoutError()))
    _named(page.frame, "Pair computer…").invoke()
    assert "firewall" in errors[-1] and "same network" in errors[-1]
    monkeypatch.setattr(page.pair.offline, "is_offline", lambda: True)
    _named(page.frame, "Pair computer…").invoke()
    assert errors[-1] == "Offline mode is on"


def test_running_jobs_cannot_unlock_a_pending_pairing(page, monkeypatch):
    pending = []
    monkeypatch.setattr(page.tabs, "_pair_work", lambda app, work, done, failed: pending.append(failed))
    pair_button = _named(page.frame, "Pair computer…")
    pair_button.invoke()
    assert pending and pair_button.instate(["disabled"])
    page.app._lan_refresh(page.pair.Target("new", "Studio", "small", True))
    assert pair_button.instate(["disabled"]) and _named(page.frame, "Forget").instate(["disabled"])


def test_phone_access_explains_the_prompt_and_where_to_paste(page, monkeypatch):
    timers = []
    monkeypatch.setattr(ttk.Frame, "after", lambda self, delay, func: timers.append(func))
    header = ttk.Frame(page.frame)
    page.tabs._build_sharing(page.app, header)
    _named(header, "If your system asks to allow the connection, click Allow.")
    page.app._lan_sharing.invite = "demo"
    timers.pop()()
    assert any("Transcribe → More options → Pair computer…" in w.cget("text")
               for w in _widgets(header) if isinstance(w, ttk.Label))


@pytest.mark.parametrize(("percent", "message"), [
    (-1, "Waiting for Studio"), (0, "Uploading 0%"), (52, "Uploading 52%"), (100, "Waiting for Studio"),
])
def test_queue_waits_before_and_after_upload(ui, percent, message):
    task = SimpleNamespace(status="running", lan_host="Studio", progress=max(0, percent), lan_waiting=percent == -1)
    assert ui.tabs.queue_status_cell(task) == message


def test_sharing_explains_renamed_model_folder(page, monkeypatch):
    errors = []
    monkeypatch.setattr(page.tabs.messagebox, "showerror", lambda title, text, **kw: errors.append(text))
    monkeypatch.setattr(page.tabs, "_pair_work", lambda app, work, done, failed: failed(page.pair.ModelSelectionError()))
    header = ttk.Frame(page.frame)
    page.tabs._build_sharing(page.app, header)
    _named(header, "Let my other computer use this one").invoke()
    assert "downloaded Whisper model" in errors[-1]
