"""Windowless AppImage checks, including a changed mount on the next launch."""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import app as gui
from core import config, hub, paths, sample_clip, updates, yt_dlp_update as downloader


class TestAppImagePaths(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.image = self.folder / ".mount_wts123"
        self.image.mkdir()
        self.profile = self.folder / "می‌روم 中文"
        stack.enter_context(patch.dict(os.environ, {paths.PROFILE_ENV: str(self.profile)}))
        stack.enter_context(patch.object(sys, "platform", "linux"))
        stack.enter_context(patch.object(sys, "frozen", True, create=True))
        stack.enter_context(patch.object(sys, "_MEIPASS", str(self.image), create=True))
        stack.enter_context(patch.object(sys, "executable", str(self.image / "wts")))

    def test_never_migrate_config_from_shared_mount_parent(self):
        foreign = self.folder / "config.json"
        foreign.write_text("{}", encoding="utf-8")
        with patch.object(config, "_profile_root", return_value=None), \
                patch.object(config, "_legacy_app_dirs", return_value=None), \
                patch.object(config, "user_config_dir", return_value=self.profile):
            self.assertIsNone(config._pending_legacy_path())
            self.assertFalse(Path(config.migrate_config_location()).exists())
            self.assertEqual(foreign.read_bytes(), b"{}")
            with patch.object(sys, "platform", "win32"):
                self.assertEqual(config._pending_legacy_path(), str(foreign))

    def test_sample_and_profile_survive_unmount(self):
        original = Path(__file__).resolve().parents[1] / "assets" / sample_clip.SAMPLE_CLIP_NAME
        source = self.image / "assets" / original.name
        source.parent.mkdir()
        shutil.copyfile(original, source)
        self.assertEqual(paths.resource_base(), str(self.image))
        self.assertEqual(paths.bin_dir(), str(self.image / "bin"))
        self.assertEqual(config.config_path(), str(self.profile / "config" / "config.json"))
        self.assertEqual(Path(hub.default_hub_folder()), self.profile / "cache" / "models")
        copy = sample_clip.prepare_working_copy()
        source.unlink()
        self.assertEqual(copy, str(self.profile / "data" / "samples" / original.name))
        self.assertEqual(Path(copy).read_bytes(), original.read_bytes())

    def test_update_survives_remount_but_changed_bundle_wins(self):
        binary = self.image / "bin" / downloader._exe_name()
        binary.parent.mkdir()
        binary.write_bytes(b"old")
        cached = self.profile / "cache" / "tools" / "yt-dlp" / binary.name

        def run(cmd, **kwargs):
            self.assertEqual(cmd, [str(cached), "--ignore-config", "--update-to", "stable"])
            self.assertEqual(kwargs["cwd"], str(cached.parent))
            self.assertEqual(cached.read_bytes(), b"old")
            cached.write_bytes(b"updated")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        def version(path):
            return (2,) if Path(path).read_bytes() == b"updated" else (1,)

        with patch.object(downloader.offline, "is_offline", return_value=False), \
                patch.object(downloader, "keep_awake", contextlib.nullcontext):
            result = downloader.update_cached_copy(run=run, version_of=version)
        self.assertEqual(result.status, "updated")
        self.assertEqual(binary.read_bytes(), b"old")
        other = self.folder / ".mount_中文"
        remounted = other / "bin" / binary.name
        remounted.parent.mkdir(parents=True)
        shutil.copyfile(binary, remounted)
        os.utime(remounted, (1000000000, 1000000000))
        with patch.object(sys, "_MEIPASS", str(other)):
            self.assertEqual(downloader.resolve_yt_dlp_path(), str(cached))
            with patch.object(sys, "frozen", False):
                self.assertEqual(downloader.resolve_yt_dlp_path(), str(remounted))
        replacement = self.folder / ".mount_next" / "bin" / binary.name
        replacement.parent.mkdir(parents=True)
        replacement.write_bytes(b"new")
        os.utime(replacement, (1000000000, 1000000000))
        with patch.object(sys, "_MEIPASS", str(replacement.parents[1])):
            self.assertEqual(downloader.resolve_yt_dlp_path(), str(replacement))

    def test_only_uploaded_matching_version(self):
        name = "WhisperTranscriberSuite-v2.7.0-linux-x86_64.AppImage"
        assets = [{"name": name.replace("2.7", "2.6")}, {"name": name, "state": "new"},
                  {"name": name, "state": "uploaded"}]
        release = updates.parse_release(json.dumps({"tag_name": "v2.7.0", "assets": assets}))
        self.assertEqual(release.assets, (name,))

    def test_browser_only_linux_update(self):
        kind = updates.detect_install_kind(self.image)
        self.assertTrue(updates.kind_has_a_release_file(kind))
        name = "WhisperTranscriberSuite-v2.7.0-linux-x86_64.AppImage"
        others = (name + ".sig", name.replace("x86_64", "arm64"), "中文" + name)
        self.assertIsNone(updates.pick_asset(kind, others))
        self.assertEqual(updates.pick_asset(kind, others + (name,)), name)
        self.assertEqual(updates.detect_install_kind(self.image, frozen=False), updates.INSTALL_UNKNOWN)
        host = SimpleNamespace(_latest_update=SimpleNamespace(latest_tag="v2.7.0", assets=(name,)),
                               _install_kind=lambda: kind, _hide_update_bar=Mock())
        with patch.object(gui, "_open_update_url", return_value=True) as browser, \
                patch.object(gui, "notify") as notice:
            gui.App._update_download(host)
        browser.assert_called_once_with(host, updates.asset_download_url("v2.7.0", name))
        notice.assert_not_called()
        host._hide_update_bar.assert_called_once_with()
