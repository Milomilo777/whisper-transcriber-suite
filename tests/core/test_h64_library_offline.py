"""The process that did not change the switch may still have a local override."""
import json
import uuid
from types import SimpleNamespace

import pytest

from core import config, offline, stats


@pytest.mark.parametrize("transition", ["offline", "damaged", "partial"])
def test_new_post_respects_closed_switches_in_another_window(tmp_path, monkeypatch, transition):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    cached = {
        "install_id": str(uuid.uuid4()), "work_offline": False,
        "telemetry_opt_in": True, "stats_url": "https://example.invalid/run",
    }
    path.write_text(json.dumps(cached), encoding="utf-8")
    monkeypatch.setattr(offline, "_override", None)
    offline.set_offline(offline.flag_from(cached))
    sent = []
    monkeypatch.setattr(stats, "_post", lambda url, row, timeout: sent.append(row))
    monkeypatch.setattr(
        stats, "threading",
        SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=target)),
    )
    row = {"status": "finished", "install_id": cached["install_id"]}
    stats.post_stats_async(cached, row)
    assert len(sent) == 1
    sent.clear()

    if transition == "offline":
        path.write_text(json.dumps({**cached, "work_offline": True}), encoding="utf-8")
    else:
        path.write_text("{", encoding="utf-8")
        path.rename(tmp_path / "config.json.corrupt")
        if transition == "partial":
            path.write_text(json.dumps({"install_id": cached["install_id"]}), encoding="utf-8")
    saved = config.read_local_config_for_switches()
    assert saved["work_offline"] is True

    stats.post_stats_async(cached, row)
    assert sent == []
