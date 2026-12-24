"""Exercise the update UI on a plain host with a stub transport and browser."""
import io
import json
from collections import deque
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app import app as gui, i18n
from app.widgets import notice, update_bar
from core import distribution, offline, updates as u

PAGE = "https://github.com/Milomilo777/whisper-transcriber-suite/releases/tag/"
FILES = (
    "WhisperTranscriberSuite-Installer-Windows-v2.6.1.exe",
    "WhisperTranscriberSuite-Portable-Windows-v2.6.1.zip",
    "WhisperTranscriberSuite-v2.6.1-macOS-x64.dmg",
    "WhisperTranscriberSuite-v2.6.1-macOS-arm64.dmg",
)
MINOR = "Version {new} available · You have {current}"
MAJOR = "Major update {new} · You have {current}"
INSTALLER = "Once downloaded, close the app and run the installer."
PORTABLE = "Once downloaded, close the app and unzip to a new folder."
MAC = "Once downloaded, quit the app and drag it from the DMG to Applications."
ERROR = "Couldn't open the browser. Try again."


@pytest.fixture
def host(monkeypatch):
    previous = i18n.current_language()
    i18n.set_language("en")
    monkeypatch.setattr(gui, "_APP_VERSION", "2.6.0")
    monkeypatch.setattr(gui, "_today", lambda: date(2026, 12, 17))
    monkeypatch.setattr(distribution, "is_store_build", lambda: False)
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    info = u.UpdateInfo("v2.6.1", "https://example.org/other", True, "Short.", ("A.",), FILES)
    view = SimpleNamespace(
        _latest_update=info, _install_kind=lambda: u.INSTALL_WINDOWS_INSTALLER,
        _update_bar=Mock(), _hide_update_bar=Mock(), nb=object(), log=Mock(),
        browser=Mock(return_value=True), notice=Mock(), _closing=False,
    )
    monkeypatch.setattr("webbrowser.open", view.browser)
    view.winfo_toplevel = lambda: view
    monkeypatch.setattr(gui, "notify", view.notice)
    try:
        yield view
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("tag", ["", "..", "v2/next", "v2.6.1#notes", "v2.6.1\n",
                                 "v2.6.1%2Fother", "v2.6.1?", "other", None])
def test_bad_tag_goes_to_latest(tag):
    assert u.release_page_url(tag) == u.RELEASES_PAGE_URL


def test_release_tag_is_a_single_encoded_component():
    assert u.release_page_url("v2.6.1+build.2") == PAGE + "v2.6.1%2Bbuild.2"


@pytest.mark.parametrize("tag,key,new", [("v2.6.1", MINOR, "2.6.1"), ("v3.0.0", MAJOR, "3.0")])
def test_localized_bar_and_handoff_in_every_catalog(host, tag, key, new):
    for lang in i18n.SUPPORTED_LANGUAGES:
        code = lang.code
        messages = json.loads((i18n.locales_dir() / f"{code}.json").read_text("utf-8"))["messages"]
        for name in (MINOR, MAJOR, INSTALLER, PORTABLE, MAC, ERROR):
            assert messages.get(name) and (code == "en" or messages[name] != name), (code, name)
        assert i18n.set_language(code) == code
        gui.App._show_update_bar(host, host._latest_update._replace(latest_tag=tag))
        args, kwargs = host._update_bar.show.call_args
        text = i18n.plain(args[0])
        assert text == messages[key].format(new=new, current="2.6.0"), code
        assert text.count(new) == text.count("2.6.0") == 1, code
        if lang.direction == "rtl":
            assert text.index(new) < text.index("2.6.0")
            if i18n.rtl_marks():
                assert args[0].startswith(i18n.RLE) and args[0] == i18n.embed_rtl(text), code
        assert kwargs["headline"] == ("Short." if code == "en" else "")


@pytest.mark.parametrize("kind,cpu,kernel,os_version,index,line", [
    (u.INSTALL_WINDOWS_INSTALLER, "", "", "", 0, INSTALLER),
    (u.INSTALL_WINDOWS_PORTABLE, "", "", "", 1, PORTABLE),
    (u.INSTALL_MACOS_APP, "x86_64", "Intel", "14", 2, MAC),
    (u.INSTALL_MACOS_APP, "arm64", "ARM64", "14", 3, MAC),
    (u.INSTALL_MACOS_APP, "x86_64", "ARM64", "13.6", 2, MAC),
    (u.INSTALL_MACOS_APP, "x86_64", "ARM64", "14.1", 3, MAC),
])
def test_package_guidance_only_after_dispatch(host, monkeypatch, kind, cpu, kernel, os_version, index, line):
    monkeypatch.setattr(u._platform, "machine", lambda: cpu)
    monkeypatch.setattr(u._platform, "version", lambda: kernel)
    monkeypatch.setattr(u._platform, "mac_ver", lambda: (os_version, (), ""))
    host._install_kind = lambda: kind
    events = Mock()
    events.attach_mock(host.browser, "browser")
    events.attach_mock(host.notice, "notice")
    gui.App._update_download(host)
    assert events.mock_calls == [
        call.browser(u.asset_download_url("v2.6.1", FILES[index])), call.notice(host, line, "info"),
    ]
    host._hide_update_bar.assert_called_once_with()


@pytest.mark.parametrize("failure", [False, OSError("private path")])
@pytest.mark.parametrize("action", ["package", "page", "notes"])
def test_browser_failure_keeps_action_and_retries(host, monkeypatch, failure, action):
    host.browser.side_effect = [failure, True]
    parent = host
    if action == "notes":
        notes = Mock()
        monkeypatch.setattr(update_bar, "show_whats_new", notes)
        gui.App._update_whats_new(host)
        parent = notes.return_value
        assert notes.call_args.kwargs["headline"] == "Short."
        assert notes.call_args.kwargs["highlights"] == ("A.",)
        click = notes.call_args.kwargs["on_full_notes"]
    else:
        if action == "page":
            host._install_kind = lambda: u.INSTALL_UNKNOWN

        def click():
            gui.App._update_download(host)

    click()
    host.notice.assert_called_once_with(parent, ERROR, "warning")
    host._hide_update_bar.assert_not_called()
    host.log.assert_not_called()
    click()
    url = u.asset_download_url("v2.6.1", FILES[0]) if action == "package" else PAGE + "v2.6.1"
    assert host.browser.call_args_list == [call(url), call(url)]
    assert host._hide_update_bar.call_count == int(action != "notes")
    assert host.notice.call_count == (2 if action == "package" else 1)


def _notice_queue(window):
    """Exercise the real queue with stubbed widgets and timer callbacks."""
    window.winfo_toplevel = lambda: window
    window.after = Mock(return_value="timer")
    window.after_cancel = Mock()
    window.tk = Mock()
    queue = object.__new__(notice.NoticeHost)
    queue.__dict__.update(window=window, current=None, pending=deque(), _hovered=False,
                          _after_id=None, _repaint_id=None, _expired_while_hovered=False,
                          _text=Mock(), frame=Mock(), _accent=Mock(), close_button=Mock())
    setattr(window, notice._HOST_ATTR, queue)
    return queue


@pytest.mark.parametrize("action", ["package", "page", "notes"])
@pytest.mark.parametrize("ahead", [0, 1, 2])
def test_retry_clears_only_its_own_warning(host, monkeypatch, action, ahead):
    monkeypatch.setattr(gui, "notify", notice.notify)
    host.browser.side_effect = [False, True]
    main = _notice_queue(host)
    if action == "notes":
        main.post(ERROR, "warning")
        dialog = Mock(return_value=SimpleNamespace())
        monkeypatch.setattr(update_bar, "show_whats_new", dialog)
        gui.App._update_whats_new(host)
        queue = _notice_queue(dialog.return_value)
        click = dialog.call_args.kwargs["on_full_notes"]
    else:
        queue = main
        if action == "page":
            host._install_kind = lambda: u.INSTALL_UNKNOWN

        def click():
            gui.App._update_download(host)

    expected = [("Saved.", "success"), ("Low disk space.", "warning")][:ahead]
    for item in expected:
        queue.post(*item)
    click()
    assert (ERROR, "warning") in [queue.current, *queue.pending]
    click()
    if action == "package":
        # The newest result shows at once; only a warning waits its turn.
        expected = [(INSTALLER, "info"), *expected[1:]]
    if action == "notes":
        assert main.current == (ERROR, "warning")
    for item in expected:
        assert queue.current == item
        queue.dismiss()
    assert queue.queued == 0


@pytest.mark.parametrize("rtl", [False, True])
def test_wrapped_update_actions_fit_shared_columns(monkeypatch, rtl):
    widths = [146, 106, 86, 178]
    cells = [Mock(winfo_reqwidth=Mock(return_value=w), winfo_reqheight=Mock(return_value=30))
             for w in widths]

    def init_row(row, parent, *, gap):
        row.__dict__.update(_cells=[], _gap=gap, _line_gap=4, _lines=[], grid=Mock(),
                            configure=Mock(), grid_anchor=Mock(), after_idle=Mock())

    # Construct the real action row selected by UpdateBar without a Tk interpreter.
    monkeypatch.setattr(update_bar.rtl_layout, "active", lambda: rtl)
    monkeypatch.setattr(update_bar._QuietBar, "__init__",
                        lambda bar, _: setattr(bar, "_button_row", Mock()))
    monkeypatch.setattr(update_bar.WrapRow, "__init__", init_row)
    make_button = Mock(side_effect=cells)
    monkeypatch.setattr(update_bar.ttk, "Button", make_button)
    bar = update_bar.UpdateBar(None, on_whats_new=Mock(), on_download=Mock(),
                               on_later=Mock(), on_skip=Mock())
    row = make_button.call_args.args[0]
    bar.label = bar.text_var = Mock()
    # Both pairs fit in 280, but their shared columns need 146 + 6 + 178.
    for available, counts in [(280, [2, 1, 1]), (330, [2, 2]), (534, [4]), (329, [2, 1, 1])]:
        bar._fit_notice(available + 40)
        assert bar._button_row.columnconfigure.call_args.kwargs["minsize"] == available
        row.reflow(available)
        slots = [cell.grid.call_args.kwargs for cell in cells]
        ncols = max(counts)
        columns = [0] * ncols
        for width, slot in zip(widths, slots):
            if slot["columnspan"] > 1:
                assert width + sum(slot["padx"]) <= available
            else:
                col = slot["column"]
                columns[col] = max(columns[col], width + sum(slot["padx"]))
        assert sum(columns) <= available
        assert [slot["row"] for slot in slots] == [i for i, n in enumerate(counts) for _ in range(n)]
        assert [slot["columnspan"] for slot in slots] == [
            ncols if n == 1 else 1 for n in counts for _ in range(n)]
        assert [slot["column"] for slot in slots] == [
            n - 1 - j if rtl else j for n in counts for j in range(n)]


def test_manual_missing_package_uses_pinned_page_even_if_automatic_checks_are_off(host, monkeypatch):
    import core
    monkeypatch.setattr(core, "__version__", "2.6.0")
    data = {"tag_name": "v2.6.1", "html_url": "https://example.org/other",
            "assets": [{"name": FILES[0].replace("2.6.1", "2.6.0")},
                       {"name": FILES[0], "state": "uploading"}]}
    transport = Mock(return_value=io.BytesIO(json.dumps(data).encode()))
    monkeypatch.setattr(u, "urlopen_https_only", transport)
    monkeypatch.setattr("core._threads.safe_thread", lambda work, **kw: work())
    host.app_config = {"update_check_enabled": False, "last_update_check": "2026-12-17"}
    host.post_to_main = lambda callback: callback()
    host.ensure_online = Mock(return_value=True)
    host._run_update_check = gui.App._run_update_check.__get__(host)
    host._on_update_result = gui.App._on_update_result.__get__(host)
    host._save_update_prefs = Mock()
    host._refresh_update_signs = Mock()
    host._show_update_bar = Mock()
    gui.App._check_for_updates_manual(host)
    host.ensure_online.assert_called_once()
    transport.assert_called_once()
    assert host._latest_update.assets == ()
    host._show_update_bar.assert_called_once_with(host._latest_update)
    gui.App._update_download(host)
    host.browser.assert_called_once_with(PAGE + "v2.6.1")
    host.notice.assert_not_called()


def test_unusable_tag_cannot_start_a_package_download(host):
    host._latest_update = host._latest_update._replace(latest_tag="v2.6.1/..")
    gui.App._update_download(host)
    host.browser.assert_called_once_with(u.RELEASES_PAGE_URL)
    host.notice.assert_not_called()


def test_translated_feedback_and_unmodified_notes(host, monkeypatch):
    i18n.set_language("de")
    notes = Mock()
    monkeypatch.setattr(update_bar, "show_whats_new", notes)
    gui.App._update_whats_new(host)
    assert notes.call_args.kwargs["headline"] == "Short."
    assert notes.call_args.kwargs["highlights"] == ("A.",)
    host.browser.side_effect = [False, True]
    gui.App._update_download(host)
    gui.App._update_download(host)
    assert host.notice.call_args_list == [
        call(host, i18n._(ERROR), "warning"), call(host, i18n._(INSTALLER), "info"),
    ]
