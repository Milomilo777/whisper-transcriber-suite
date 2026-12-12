"""A correctly named but stale package must not win the update notice."""
import json

import pytest

from core import updates
from tools import check_public_release


OLD = "WhisperTranscriberSuite-Installer-Windows-v2.5.1.exe"
CURRENT = "WhisperTranscriberSuite-Installer-Windows-v2.6.0.exe"


def test_upload_list_belongs_to_one_version():
    with pytest.raises((AssertionError, ValueError)):
        check_public_release.check_release_assets([OLD, CURRENT])


def test_update_download_matches_announced_version():
    release = updates.parse_release(json.dumps({
        "tag_name": "v2.6.0",
        "assets": [{"state": "uploaded", "name": name} for name in (OLD, CURRENT)],
    }))
    assert updates.is_newer(release.tag, "2.5.1")
    chosen = updates.pick_asset(updates.INSTALL_WINDOWS_INSTALLER, release.assets)
    assert chosen == CURRENT


@pytest.mark.parametrize("name", [
    OLD,
    "old-" + OLD,
    "WhisperProject-v1.5.0-macOS-x64.dmg",
    "WhisperTranscriberSuite-v2.6.0-Installer-Windows-v2.5.1.exe",
    "WhisperTranscriberSuite-Portable-Windows-v2.6.01.zip",
    "WhisperTranscriberSuite-v2.5.1-macOS-arm64.dmg",
    "WhisperTranscriberSuite-v2.5.1-macOS-x64.dmg",
])
def test_mismatched_package_alone_does_not_enable_download(name):
    release = updates.parse_release(json.dumps({
        "tag_name": "v2.6.0", "assets": [{"name": name}],
    }))
    assert release.assets == ()
