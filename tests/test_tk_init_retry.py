"""The test-suite helper that retries the transient Tcl ``init.tcl`` start-up fault."""
from __future__ import annotations

import tkinter

import pytest

from tests import tk_init_retry as r

_INIT_TCL_MSG = (
    "Can't find a usable init.tcl in the following directories: \n"
    "    C:/Python314/tcl/tcl8.6\n\n"
    'C:/Python314/tcl/tcl8.6/init.tcl: couldn\'t read file "x": No error'
)


@pytest.fixture(autouse=True)
def _clean_retries():
    # A real retry earlier in the run may already be recorded; count from empty here, then put the
    # suite-wide list back so these tests neither see nor add to it.
    before = list(r.retries)
    r.retries.clear()
    yield
    r.retries[:] = before


def _flaky(failures: int, message: str = _INIT_TCL_MSG):
    calls = {"n": 0}

    def original(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= failures:
            raise tkinter.TclError(message)
        return "ok"

    return r.wrap_init(original), calls


def test_retries_init_tcl_error_then_succeeds(capsys):
    wrapped, calls = _flaky(failures=2)
    assert wrapped(object()) == "ok"
    assert calls["n"] == 3
    assert len(r.retries) == 2
    assert capsys.readouterr().err.count("[tk-init-retry]") == 2


@pytest.mark.parametrize(
    "message",
    [
        "Can't find a usable tk.tcl in the following directories: \n    C:/Python314/tcl/tk8.6",
        'invalid command name "tcl_findLibrary"',
        'couldn\'t read file "C:/Python/3.11.9/x64/tcl/tcl8.6/auto.tcl": no such file or directory',
        'couldn\'t read file "C:\\Python\\tcl\\tk8.6\\listbox.tcl": No error',
    ],
)
def test_retries_the_other_spellings_of_the_same_fault(message):
    wrapped, calls = _flaky(failures=1, message=message)
    assert wrapped(object()) == "ok"
    assert calls["n"] == 2
    assert len(r.retries) == 1


def test_unrelated_invalid_command_name_is_not_retried():
    wrapped, calls = _flaky(failures=99, message='invalid command name ".!frame.!button"')
    with pytest.raises(tkinter.TclError, match="invalid command"):
        wrapped(object())
    assert calls["n"] == 1
    assert r.retries == []


def test_an_unreadable_script_outside_the_tcl_library_is_not_retried():
    wrapped, calls = _flaky(failures=99, message='couldn\'t read file "C:/app/theme/dark.tcl": No error')
    with pytest.raises(tkinter.TclError, match="dark.tcl"):
        wrapped(object())
    assert calls["n"] == 1
    assert r.retries == []


def test_gives_up_after_max_tries_with_the_original_error():
    wrapped, calls = _flaky(failures=99)
    with pytest.raises(tkinter.TclError, match="init.tcl"):
        wrapped(object())
    assert calls["n"] == r.MAX_TRIES


def test_other_tcl_errors_are_not_retried():
    wrapped, calls = _flaky(failures=99, message="no display name and no $DISPLAY")
    with pytest.raises(tkinter.TclError, match="no display"):
        wrapped(object())
    assert calls["n"] == 1
    assert r.retries == []


def test_non_tcl_errors_are_not_retried():
    calls = {"n": 0}

    def original(self):
        calls["n"] += 1
        raise ValueError("init.tcl")

    with pytest.raises(ValueError):
        r.wrap_init(original)(object())
    assert calls["n"] == 1


def test_conftest_wraps_the_real_tk_class():
    assert hasattr(tkinter.Tk.__init__, "__wrapped__")


_SV_READ_MSG = 'couldn\'t read file "C:/x/site-packages/sv_ttk/sv.tcl": No error'


def _sv_flaky(errors):
    calls = {"n": 0}

    def original(style):
        calls["n"] += 1
        if calls["n"] <= len(errors):
            raise tkinter.TclError(errors[calls["n"] - 1])
        return "loaded"

    return original, calls


def test_sv_ttk_empty_error_after_the_read_fault_is_retried(monkeypatch):
    monkeypatch.setattr(r.time, "sleep", lambda _s: None)
    original, calls = _sv_flaky([_SV_READ_MSG, ""])
    assert r.wrap_sv_ttk_load(original)(object()) == "loaded"
    assert calls["n"] == 3


@pytest.mark.parametrize("message", [
    _SV_READ_MSG,
    'couldn\'t read file "C:/x/site-packages/sv_ttk/theme/dark.tcl": No error',   # CI 2026-10-20
    'couldn\'t read file "C:\\x\\site-packages\\sv_ttk\\theme\\light.tcl": No error',
])
def test_every_sv_ttk_script_read_fault_is_retried(monkeypatch, message):
    monkeypatch.setattr(r.time, "sleep", lambda _s: None)
    original, calls = _sv_flaky([message])
    assert r.wrap_sv_ttk_load(original)(object()) == "loaded"
    assert calls["n"] == 2


@pytest.mark.parametrize("message", [
    'couldn\'t read file "C:/x/my_theme/dark.tcl": No error',          # not sv_ttk's
    'couldn\'t read file "C:/x/site-packages/sv_ttk/sv.png": No error',  # not a script
    "couldn't read file sv_ttk: permission denied",                      # no quoted path
])
def test_other_read_errors_are_not_taken_for_the_sv_ttk_fault(message):
    assert not r.is_sv_ttk_read_error(tkinter.TclError(message))


def test_sv_ttk_empty_error_alone_is_not_retried(monkeypatch):
    monkeypatch.setattr(r.time, "sleep", lambda _s: None)
    original, calls = _sv_flaky([""])
    with pytest.raises(tkinter.TclError):
        r.wrap_sv_ttk_load(original)(object())
    assert calls["n"] == 1
