import json
import random
from pathlib import Path

import pytest

from core import config


@pytest.mark.parametrize("count", [2, 3])
def test_window_edits_survive_read_repairs(tmp_path, monkeypatch, count):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(vad_threshold=0, hotwords=None,
                                    output_formats=["txt", {}], vad_enabled=0)))

    def read():
        return config.load_config(fetch_online=False)

    choices = dict(vad_threshold=[0.0, 0.75], hotwords=["中文", "می‌روم"],
                   output_formats=[["txt"], ["vtt"]], vad_enabled=[False, True])
    rng = random.Random(23)
    windows = [read().copy() for _ in range(count)]
    expected = {k: windows[0][k] for k in choices}
    saved = [dict(w) for w in windows]
    for step in range(100):
        i = rng.randrange(count)
        w = windows[i]
        if step == 0:
            w.update({k: v[-1] for k, v in choices.items()})
            first = i
        elif step == 1:
            i = (first + 1) % count
            w = windows[i]
            w["theme"] = "dark"
        elif rng.random() < .25:
            windows[i] = read()
            saved[i] = dict(windows[i])
            continue
        elif rng.random() < .6:
            key = rng.choice(list(choices))
            w[key] = rng.choice(choices[key])
            continue
        expected.update({k: w[k] for k in choices if w[k] != saved[i][k]})
        config.save_config(w)
        saved[i] = dict(w)
        actual = read()
        assert {k: actual[k] for k in choices} == expected


def test_copied_repair_is_conditional(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"vad_threshold": 0, "hotwords": null}')
    window = config.load_config(fetch_online=False).copy()
    path.write_text('{"vad_threshold": false, "hotwords": null}')
    config.save_config(window)
    raw = json.loads(path.read_bytes())
    assert raw["vad_threshold"] is False
    assert raw["hotwords"] == ""
    path.write_text('{"hotwords": null}')
    config.save_config(window)
    assert json.loads(path.read_bytes())["hotwords"] is None
