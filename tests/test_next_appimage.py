"""The next Linux build and its update data travel together."""
import json
import re
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from core import updates
from tools import check_public_release as policy

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "WhisperTranscriberSuite-v2.9.0-linux-x86_64.AppImage"


def test_next_image_is_recognised_without_selecting_the_update_data():
    others = [IMAGE + ".zsync", IMAGE.replace("2.9", "2.8"), IMAGE.replace("x86_64", "arm64")]
    release = updates.parse_release(json.dumps({
        "tag_name": "v2.9.0", "assets": [{"name": n} for n in others + [IMAGE]]
    }))
    assert updates.pick_asset(updates.INSTALL_APPIMAGE, release.assets) == IMAGE
    assert updates.pick_asset(updates.INSTALL_APPIMAGE, (IMAGE + ".zsync",)) is None


def test_the_published_image_recognises_the_name_the_build_script_gives():
    # Copied from core/updates.py of the published 2.7.0 image, which cannot be changed any more.
    published = re.compile(r"^WhisperTranscriberSuite-v[0-9]+(?:\.[0-9]+){2}-linux-x86_64\.AppImage\Z")
    script = (ROOT / "platform/linux/build_appimage.sh").read_text("utf-8")
    template, = re.findall(r'^image="dist/([^"]+)"$', script, re.M)
    built = template.replace("${version}", "2.9.0")
    assert published.match(built), built
    assert updates.pick_asset(updates.INSTALL_APPIMAGE, (built,)) == built
    policy.check_release_assets([built, built + ".zsync",
                                 "WhisperTranscriberSuite-v2.9.0-source-ffmpeg-8.1.3-1018-g945159fc5b.tar.gz"])


def test_update_data_requires_matching_image_and_source():
    source = "WhisperTranscriberSuite-v2.9.0-source-ffmpeg-8.1.3-1018-g945159fc5b.tar.gz"
    policy.check_release_assets([IMAGE, IMAGE + ".zsync", source])
    for bad in ([IMAGE, source], [IMAGE + ".zsync", source], [IMAGE, IMAGE + ".zsync"],
                [IMAGE, IMAGE + ".zsync", source, IMAGE + ".sig"]):
        with pytest.raises(AssertionError):
            policy.check_release_assets(bad)


def test_update_metadata_and_workflow():
    linux = ROOT / "platform/linux"
    script = (linux / "build_appimage.sh").read_text("utf-8")
    assert 'WhisperTranscriberSuite-v${version}-linux-x86_64.AppImage' in script
    assert "gh-releases-zsync|Milomilo777|whisper-transcriber-suite|latest|WhisperTranscriberSuite-v*-linux-x86_64.AppImage.zsync" in script
    assert ' -u "$update"' in script and '--appimage-updateinformation' in script
    assert "dist/*.AppImage.zsync" in (ROOT / ".github/workflows/linux-appimage.yml").read_text("utf-8")
    path, = linux.glob("*.metainfo.xml")
    meta = ET.parse(path).getroot()
    assert meta.findtext("id") + ".metainfo.xml" == path.name
    assert meta.findtext("launchable") == "io.github.Milomilo777.WhisperTranscriberSuite.desktop"
    assert meta.findtext("project_license") == "BSD-3-Clause"
    assert path.name in script
