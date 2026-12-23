"""A config.json saved as UTF-16 (Windows PowerShell's default) is read, not thrown away."""
import json

import pytest

from core.config import _parse_config_bytes


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be-bom"])
def test_utf16_settings_are_read(encoding):
    data = {"hotwords": "سلام 中文", "work_offline": True}
    text = json.dumps(data, ensure_ascii=False)
    raw = (b"\xfe\xff" + text.encode("utf-16-be") if encoding.endswith("bom")
           else text.encode("utf-16"))
    assert _parse_config_bytes(raw) == data


def test_cut_off_utf16_is_damage():
    assert _parse_config_bytes(json.dumps({"a": 1}).encode("utf-16")[:-3]) is None
