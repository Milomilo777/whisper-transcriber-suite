"""The Live button must describe the weights its own Start action checks."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import live_model
from core.backends import mlx_whisper_be as mlx


@pytest.mark.parametrize("installed", ["mlx", "live"])
def test_live_download_button_tracks_its_own_weights(tmp_path, installed):
    cfg = dict(hub_folder=str(tmp_path), transcribe_backend="mlx_whisper",
               whisper_model="tiny", live_model="tiny")
    start_cfg = live_model.live_model_config(cfg, "tiny")
    assert start_cfg is not None
    if installed == "mlx":
        directory = mlx.model_folder(cfg)
        directory.mkdir(parents=True)
        (directory / "config.json").write_text("{}", encoding="utf-8")
        (directory / "weights.npz").write_bytes(b"mlx marker")
    else:
        directory = Path(start_cfg["model_path"])
        directory.mkdir(parents=True)
        (directory / "model.bin").write_bytes(b"live marker")
    assert mlx.model_present(cfg) == (installed == "mlx")
    assert live_model.is_downloaded(start_cfg) == (installed == "live")

    app = SimpleNamespace(app_config=cfg, live_model_var=Mock(), live_model_btn=Mock(),
                          live_model_dl_btn=Mock(), live_model_dl_var=Mock())
    label = next(k for k, v in live_tab._live_model_choices(app) if v == "tiny")
    app.live_model_var.get.return_value = label
    live_tab._refresh_model_status(app)
    button = app.live_model_dl_btn
    assert button.grid.called != button.grid_remove.called
    assert button.grid.called == (not live_model.is_downloaded(start_cfg))
    assert live_tab._slug_downloaded(app, "tiny", main=True) == (installed == "mlx")
    assert cfg["transcribe_backend"] == "mlx_whisper"
