"""Regression: a LAN direct-fetch name must never be a Windows DEVICE name.

``lanfetch._file_name`` derives the saved name from the URL's path. A link to
a NAS file called ``CON.mp3`` (or ``aux.wav``, ``com1.mp4``, ...) produced
exactly that name; on Windows ``CON.mp3`` names a DEVICE, not a file, so the
final ``os.replace(part, path)`` of a finished download failed with
``WinError 183`` and the fully transferred file was thrown away — the job
failed after paying for the whole download. ``jobs._safe_filename`` applies
exactly this guard to uploaded names; the LAN fetch path was missing it.

Hermetic pure test: no socket, no network, no model, no Tk root. On the
pre-fix code the reserved-name assertions see ``CON.mp3`` and FAIL.
"""
from __future__ import annotations

from core.server.lanfetch import _file_name


def test_a_reserved_device_stem_gets_an_underscore():
    assert _file_name("http://nas/share/CON.mp3", "audio/mpeg") == "_CON.mp3"
    assert _file_name("http://nas/share/aux.wav", "audio/wav") == "_aux.wav"
    assert _file_name("http://nas/share/com1.mp4", "video/mp4") == "_com1.mp4"
    assert _file_name("http://nas/share/lpt2", "audio/mpeg") == "_lpt2.mp3"
    # The reserved check ignores the case of the stem.
    assert _file_name("http://nas/share/nul.mp3", "audio/mpeg") == "_nul.mp3"


def test_a_device_name_after_extension_guessing_is_guarded_too():
    # No extension in the URL: the name comes out as stem + guessed suffix,
    # and the guard must look at the FINAL name.
    assert _file_name("http://nas/share/CON", "audio/mpeg") == "_CON.mp3"


def test_the_superscript_variants_are_devices_too():
    # Windows also reserves COM/LPT with a superscript 1/2/3.
    assert _file_name("http://nas/share/com\xb9.mp3", "audio/mpeg") == "_com\xb9.mp3"


def test_a_space_before_the_dot_does_not_hide_the_device():
    assert _file_name("http://nas/share/CON .mp3", "audio/mpeg") == "_CON .mp3"


def test_ordinary_names_are_untouched():
    assert _file_name("http://nas/share/song.mp3", "audio/mpeg") == "song.mp3"
    assert (_file_name("http://nas/share/concerto.mp3", "audio/mpeg")
            == "concerto.mp3")
    # A stem that merely CONTAINS a device word is a real file.
    assert (_file_name("http://nas/share/Console capture.mp3", "audio/mpeg")
            == "Console capture.mp3")
    assert (_file_name("http://nas/share/Con Air.1997.mp4", "video/mp4")
            == "Con Air.1997.mp4")


def test_the_guard_applies_to_the_sanitised_name():
    # "CON:x" sanitises to "CON_x"; the stem before the first dot is no longer
    # a device name, so it stays as is.
    assert _file_name("http://nas/share/CON%3Ax.mp3", "audio/mpeg") == "CON_x.mp3"
