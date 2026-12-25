"""Windowless tests of the AppImage's optional system VLC binding."""
import builtins
import contextlib
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.dialogs import transcript_viewer as viewer


class TestAppImageVLC(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(sys, "platform", "linux"))
        stack.enter_context(patch.object(sys, "frozen", True, create=True))
        stack.enter_context(patch.dict(os.environ))
        stack.enter_context(patch.object(viewer, "_locate_vlc_dir", return_value=None))
        self.binding = SimpleNamespace(dll=SimpleNamespace(libvlc_new=Mock()), Instance=Mock())
        stack.enter_context(patch.dict(sys.modules, vlc=self.binding))

    def test_process_handle_is_not_vlc(self):
        # python-vlc 3.0.21203 calls CDLL(None) when find_library misses.
        self.binding.dll = SimpleNamespace(_name=None)
        self.binding.Instance.side_effect = NameError("no function 'libvlc_new'")
        self.assertEqual(viewer._try_load_vlc(), (None, viewer._vlc_missing_hint("linux")))
        self.binding.Instance.assert_not_called()
        self.assertNotIn("vlc", sys.modules)  # the next Play imports it again and finds a new VLC
        host = SimpleNamespace(media_path="می‌روم 中文/audio.mp3")
        with patch.object(viewer, "open_file") as system_player:
            viewer.TranscriptViewer._open_in_system_player(host)
        self.assertEqual(system_player.call_args.args, (host.media_path,))

    def test_loader_errors_leave_viewer_available(self):
        original = builtins.__import__
        for failure in (NotImplementedError("no libvlc"), SystemExit(1), RuntimeError("loader")):
            def import_module(name, *args, **kwargs):
                if name == "vlc":
                    raise failure
                return original(name, *args, **kwargs)

            with self.subTest(failure=failure), patch("builtins.__import__", import_module):
                self.assertEqual(viewer._try_load_vlc(), (None, viewer._vlc_missing_hint("linux")))

    def test_native_discovery_and_playback_probe(self):
        for key in ("PYTHON_VLC_LIB_PATH", "PYTHON_VLC_MODULE_PATH", "VLC_PLUGIN_PATH"):
            os.environ.pop(key, None)
        with patch.object(viewer, "_locate_vlc_dir", return_value="/snap/vlc/current/usr/lib"), \
                patch.object(viewer, "_vlc_lib_file", return_value="/snap/vlc/libvlc.so"), \
                patch.object(viewer, "_vlc_plugins_dir", return_value="/usr/lib/plugins"):
            self.assertEqual(viewer._try_load_vlc(), (self.binding, ""))
        self.assertFalse("PYTHON_VLC_LIB_PATH" in os.environ)
        self.assertFalse("PYTHON_VLC_MODULE_PATH" in os.environ)
        self.binding.Instance.return_value.release.assert_called_once_with()
        self.binding.Instance.return_value = None
        self.assertEqual(viewer._try_load_vlc(), (None, viewer._vlc_start_failed_hint("linux")))
        self.assertNotIn("vlc", sys.modules)

    def test_other_builds_keep_existing_probe(self):
        self.binding.dll = None
        for platform, frozen in (("linux", False), ("darwin", True), ("win32", True)):
            with patch.object(sys, "platform", platform), patch.object(sys, "frozen", frozen):
                self.assertEqual(viewer._try_load_vlc(), (self.binding, ""))
