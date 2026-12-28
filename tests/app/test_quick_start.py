"""Quick start window (app.dialogs.quick_start) and its wiring into the app.

Covers: shown once on a new install, never for an existing config, Skip keeps today's
behaviour, the chosen model and folder are saved, and nothing touches the network while
the window is open. Config tests use an isolated config folder under tmp_path.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.dialogs import quick_start as qs
from core import config as cfg
from core import hardware as hw
from core import hub
from core.model_manager import DEFAULT_MODEL_SLUG, MODEL_REGISTRY
from tests.app.tk_pump import pump
from tests.timing import HANG_TIMEOUT

_CPU = hw.CudaStatus(usable=False, gpu_present=False)
_GPU = hw.CudaStatus(usable=True, gpu_present=True, gpu_name="NVIDIA Test GPU", memory_mb=8192)


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Point every app folder at tmp_path; returns the config.json path."""
    for kind in ("config", "cache", "log", "data"):
        folder = tmp_path / kind
        folder.mkdir()
        monkeypatch.setattr(cfg, f"user_{kind}_dir", lambda folder=folder: folder)
    path = tmp_path / "config" / "config.json"
    monkeypatch.setattr(cfg, "config_path", lambda: str(path))
    monkeypatch.setattr(cfg, "_legacy_config_path", lambda: str(tmp_path / "no_legacy.json"))
    return path


def _load():
    return cfg.load_config(fetch_online=False)


# ------------------------------------------------------------ shown once

def test_new_install_shows_the_window(isolated_config):
    assert not isolated_config.exists()
    config = _load()
    assert config["quick_start_done"] is False
    assert qs.should_show(config)


def test_existing_config_from_an_older_version_never_shows_it(isolated_config):
    isolated_config.write_text(json.dumps({"theme": "dark", "hub_folder": ""}), encoding="utf-8")
    config = _load()
    assert config["quick_start_done"] is True
    assert not qs.should_show(config)


def test_an_unreadable_config_counts_as_an_existing_install(isolated_config):
    isolated_config.write_bytes(b'{"theme": "dark", "hub_fol')  # truncated
    assert not qs.should_show(_load())
    assert isolated_config.with_name("config.json.corrupt").exists()


def test_a_deleted_config_is_a_fresh_start(isolated_config):
    cfg.save_config(_load())
    cfg.save_config(_load())  # leaves config.json.bak behind
    isolated_config.unlink()
    assert isolated_config.with_name("config.json.bak").exists()
    assert qs.should_show(_load())


def test_a_new_user_who_closed_the_app_before_deciding_sees_it_again(isolated_config):
    cfg.save_config(_load())  # e.g. the window geometry saved on exit
    assert json.loads(isolated_config.read_text(encoding="utf-8"))["quick_start_done"] is False
    assert qs.should_show(_load())


@pytest.mark.parametrize("finish", [False, True])
def test_never_shows_again_after_skip_or_finish(isolated_config, tmp_path, finish):
    config = _load()
    choice = qs.QuickStartChoice("fa", "fast", str(tmp_path / "out")) if finish else None
    qs.apply_choice(config, choice)
    cfg.save_config(config)
    assert not qs.should_show(_load())


def test_config_switch_turns_it_off(isolated_config):
    isolated_config.write_text(
        json.dumps({"quick_start_enabled": False, "quick_start_done": False}), encoding="utf-8",
    )
    assert not qs.should_show(_load())


@pytest.mark.parametrize(
    "enabled, done, shown",
    [(True, False, True), (True, True, False), (False, False, False), (False, True, False)],
)
def test_should_show_truth_table(enabled, done, shown):
    assert qs.should_show({"quick_start_enabled": enabled, "quick_start_done": done}) is shown


def test_a_config_without_the_keys_is_not_a_new_install():
    assert not qs.should_show({})


# ------------------------------------------------------------ outcomes

def test_skip_changes_nothing_but_the_done_flag(isolated_config):
    config = _load()
    before = json.loads(json.dumps(config))
    qs.apply_choice(config, None)
    assert config.pop("quick_start_done") is True
    before.pop("quick_start_done")
    assert config == before
    # a new install's model is Large v3 Turbo (core.config.FRESH_INSTALL_MODEL_SLUG), not DEFAULT_MODEL_SLUG
    assert config["whisper_model"] == cfg.FRESH_INSTALL_MODEL_SLUG and config["hub_folder"] == ""


@pytest.mark.parametrize(
    "language, mode, slug",
    [("fa", "fast", "small"), ("fa", "best", "large-v3"), ("es", "best", "large-v3-turbo"),
     ("en", "fast", "small"), ("", "best", DEFAULT_MODEL_SLUG)],
)
def test_finish_saves_the_chosen_model_and_folder(isolated_config, tmp_path, language, mode, slug):
    config = _load()
    out = str(tmp_path / "out")
    qs.apply_choice(config, qs.QuickStartChoice(language, mode, out))
    cfg.save_config(config)
    saved = _load()
    assert saved["whisper_model"] == slug
    assert saved["model"]["name"] == MODEL_REGISTRY[slug]["name"]
    assert saved["download_folder"] == out
    assert saved["hub_folder"] == hub.normalise_hub_path(str(hub.default_hub_folder()))
    assert saved["model_path"].endswith(MODEL_REGISTRY[slug]["name"])
    assert not qs.should_show(saved)


def test_best_quality_for_persian_switches_to_the_persian_model(isolated_config, tmp_path):
    """"Best quality" + Persian runs the Persian model on the transformers engine; "Switch back" (the
    Transcribe tab) returns to the Whisper pick the window made, not to the install default."""
    from core import language_models as lm

    config = _load()
    qs.apply_choice(config, qs.QuickStartChoice("fa", "best", str(tmp_path / "out")))
    cfg.save_config(config)
    saved = _load()
    row = lm.LANGUAGE_MODELS["fa"]
    assert saved["transcribe_backend"] == lm.ENGINE_TRANSFORMERS and saved["nvidia_asr_model_id"] == row.model
    assert lm.active(saved) == row
    assert saved[lm.PREVIOUS_KEY]["whisper_model"] == "large-v3"
    back = lm.restore_previous(dict(saved))
    assert (back["transcribe_backend"], back["whisper_model"]) == (lm.ENGINE_WHISPER, "large-v3")


@pytest.mark.parametrize("language, mode, ram_gb", [("fa", "fast", 0.0), ("fa", "best", 7.9),
                                                     ("ar", "best", 0.0), ("", "best", 0.0)])
def test_other_picks_stay_on_whisper(tmp_path, language, mode, ram_gb):
    config = {"hub_folder": str(tmp_path / "hub")}
    choice = qs.QuickStartChoice(language, mode, str(tmp_path), ram_gb=ram_gb)
    assert choice.language_model is None
    qs.apply_choice(config, choice)
    assert config.get("transcribe_backend", "faster_whisper") == "faster_whisper"
    assert "nvidia_asr_model_id" not in config


def test_finish_keeps_a_model_folder_that_is_already_set(tmp_path):
    config = {"hub_folder": str(tmp_path / "hub"), "whisper_model": "large-v3"}
    qs.apply_choice(config, qs.QuickStartChoice("fa", "fast", str(tmp_path)))
    assert config["hub_folder"] == str(tmp_path / "hub")


def test_selected_storage_precedes_catalog_and_language_model(isolated_config, tmp_path, monkeypatch):
    from core import model_manager, storage

    config = _load()
    config["hub_folder"] = str(tmp_path / "previous")
    root = storage.new_folder(tmp_path)
    storage.reserve(root)
    real = model_manager.catalog_resolve_entry
    seen = []

    def resolve(staged, slug):
        seen.append(staged["hub_folder"])
        return real(staged, slug)

    monkeypatch.setattr(model_manager, "catalog_resolve_entry", resolve)
    choice = qs.QuickStartChoice("fa", "best", str(tmp_path), storage_folder=str(root))
    qs.apply_choice(config, choice)
    assert seen[0] == str(root / "models")
    assert storage.selected_root() is None
    cfg.save_config(config)
    assert storage.selected_root() == root
    assert _load()["hub_folder"] == str(root / "models")
    assert config["download_folder"] == str(tmp_path)


@pytest.mark.parametrize("other_drive", ["", "second"])
def test_two_first_run_windows_cannot_split_the_saved_locations(isolated_config, tmp_path, other_drive):
    first, second = _load(), _load()
    root = tmp_path / "first"
    qs.apply_choice(first, qs.QuickStartChoice("en", "fast", str(tmp_path), storage_folder=str(root)))
    cfg.save_config(first)
    other = str(tmp_path / other_drive) if other_drive else ""
    qs.apply_choice(second, qs.QuickStartChoice("en", "fast", str(tmp_path), storage_folder=other))
    with pytest.raises(cfg.ConfigSaveError):
        cfg.save_config(second)
    saved = _load()
    assert saved["storage_folder"] == str(root) and saved["hub_folder"] == str(root / "models")


def test_default_drive_also_counts_as_a_completed_first_run(isolated_config, tmp_path):
    first, second = _load(), _load()
    qs.apply_choice(first, qs.QuickStartChoice("en", "fast", str(tmp_path)))
    cfg.save_config(first)
    qs.apply_choice(second, qs.QuickStartChoice("en", "fast", str(tmp_path), storage_folder=str(tmp_path)))
    with pytest.raises(cfg.ConfigSaveError):
        cfg.save_config(second)
    saved = _load()
    assert not saved["storage_folder"] and saved["hub_folder"] == first["hub_folder"]


def test_a_model_missing_from_the_catalog_keeps_the_current_one(tmp_path, monkeypatch):
    import core.model_manager as mm

    monkeypatch.setattr(mm, "catalog_resolve_entry", lambda c, s: None)
    config = {"whisper_model": "large-v3", "model": {"name": "x"}, "model_path": "keep"}
    qs.apply_choice(config, qs.QuickStartChoice("fa", "fast", str(tmp_path)))
    assert (config["whisper_model"], config["model_path"]) == ("large-v3", "keep")
    assert config["download_folder"] == str(tmp_path)


# ------------------------------------------------------------ helpers

def test_language_options():
    options = qs.language_options()
    assert options[0] == (qs.AUTO_LANGUAGE_LABEL, "")
    codes = dict(options)
    assert codes["Persian"] == "fa"
    assert codes["Chinese (Simplified)"] == "zh" and codes["Chinese (Traditional)"] == "zh"
    assert all(code for _label, code in options[1:])
    assert len({label for label, _code in options}) == len(options)


@pytest.mark.parametrize(
    "seconds, text",
    [(4.8, "under 10 seconds"), (28.2, "about 30 seconds"), (85.2, "about 1 min 30 s"),
     (134.4, "about 2 min 15 s"), (120.0, "about 2 min"), (57.4, "about 55 seconds"),
     (57.6, "about 1 min"), (59.0, "about 1 min")],
)
def test_format_per_minute(seconds, text):
    assert qs.format_per_minute(seconds) == text


def test_default_output_folder_prefers_the_saved_one(tmp_path):
    assert qs.default_output_folder({"download_folder": str(tmp_path)}) == str(tmp_path)
    assert qs.default_output_folder({"download_folder": ""})


# ------------------------------------------------------------ estimates

def test_cpu_estimate_uses_the_benchmark_speed():
    est = hw.estimate_seconds_per_audio_minute("large-v3", _CPU, physical_cores=4)
    assert est is not None
    assert est == pytest.approx(60 * hw.CPU_SECONDS_PER_AUDIO_SECOND["large-v3"])
    assert hw.estimate_seconds_per_audio_minute("large-v3", _CPU, physical_cores=8) == est
    assert hw.estimate_seconds_per_audio_minute("large-v3", _CPU, physical_cores=0) == est
    assert hw.estimate_seconds_per_audio_minute("large-v3", _CPU, physical_cores=2) == (
        pytest.approx(2 * est))


def test_small_is_faster_than_large_everywhere():
    for status in (_CPU, _GPU):
        small = hw.estimate_seconds_per_audio_minute("small", status, physical_cores=4)
        large = hw.estimate_seconds_per_audio_minute("large-v3", status, physical_cores=4)
        assert small is not None and large is not None and small < large


def test_gpu_estimate_follows_the_published_figure():
    est = hw.estimate_seconds_per_audio_minute("large-v3", _GPU, physical_cores=2)
    assert est == pytest.approx(60 * 63 / 780)


@pytest.mark.parametrize(
    "memory_mb, on_gpu",
    [(0, {"small", "large-v3-turbo", "large-v3"}), (2048, {"small"}),
     (4096, {"small", "large-v3-turbo"}), (8192, {"small", "large-v3-turbo", "large-v3"})],
)
def test_a_model_too_big_for_the_gpu_memory_gets_the_cpu_time(memory_mb, on_gpu):
    gpu = hw.CudaStatus(usable=True, gpu_present=True, memory_mb=memory_mb)
    for slug in ("small", "large-v3-turbo", "large-v3"):
        cpu = hw.estimate_seconds_per_audio_minute(slug, _CPU, physical_cores=4)
        est = hw.estimate_seconds_per_audio_minute(slug, gpu, physical_cores=4)
        assert hw.runs_on_gpu(slug, gpu) is (slug in on_gpu)
        assert (est != cpu) is (slug in on_gpu), slug


def test_unknown_model_has_no_estimate():
    assert hw.estimate_seconds_per_audio_minute("distil-large-v3", _CPU, physical_cores=4) is None


# ------------------------------------------------------------ the window

@pytest.fixture
def tk_root(monkeypatch):
    tk = pytest.importorskip("tkinter")
    root = tk.Tk()
    root.withdraw()
    threads: list = []
    real_open = qs.QuickStartDialog._open_window

    def tracked_open(self, *args, **kwargs):
        try:
            return real_open(self, *args, **kwargs)
        finally:
            thread = getattr(self, "_thread", None)
            if thread is not None:
                threads.append(thread)

    monkeypatch.setattr(qs.QuickStartDialog, "_open_window", tracked_open)
    try:
        yield root
    finally:
        for thread in threads:
            thread.join(timeout=HANG_TIMEOUT)
        try:
            root.destroy()
        except tk.TclError:
            pass


def _pump(root, until, timeout=60.0):
    deadline = time.monotonic() + timeout
    while not until():
        assert time.monotonic() < deadline, "timed out waiting for the window"
        pump(root)
        time.sleep(0.02)


def _open(root, config, probe=lambda: (_CPU, 4)):
    results: list = []
    dialog = qs.QuickStartDialog(root, config, on_done=results.append, probe=probe)
    _pump(root, lambda: dialog._hardware is not None)
    return dialog, results


def test_window_shows_sizes_and_times_and_follows_the_language(tk_root, tmp_path):
    dialog, _results = _open(tk_root, {"download_folder": str(tmp_path)})
    fast, best = dialog.mode_detail_vars["fast"].get(), dialog.mode_detail_vars["best"].get()
    assert fast == "Small · about 500 MB download · about 30 seconds per minute of audio"
    assert best == "Large v3 Turbo · about 1.6 GB download · about 1 min 30 s per minute of audio"
    assert "4-core processor" in dialog.hardware_var.get()
    dialog.language_var.set("Spanish")
    dialog.language_combo.event_generate("<<ComboboxSelected>>")
    pump(tk_root)
    assert dialog.mode_detail_vars["best"].get().startswith("Large v3 Turbo · about 1.6 GB")
    shown = [str(w.cget("text")) for w in _all_widgets(dialog) if "text" in w.keys()]
    shown += [dialog.hardware_var.get()] + [v.get() for v in dialog.mode_detail_vars.values()]
    text = " ".join(shown).lower()
    assert "Speed or quality".lower() in text  # the scan sees the window's words
    assert "statistic" not in text and "usage" not in text
    dialog.skip()


def _all_widgets(widget):
    for child in widget.winfo_children():
        yield child
        yield from _all_widgets(child)


def test_check_privacy_returns_the_grab_to_quick_start(tk_root):
    """The Aqua menu can invoke Help while Quick start still holds the grab."""
    from app.app import App

    tk_root.deiconify()
    tk_root.app_config = {}
    tk_root.post_to_main = lambda fn: tk_root.after(0, fn)
    dialog, _results = _open(tk_root, {})
    tk_root.update()
    dialog.grab_set()
    App.open_network_log(tk_root)
    win = tk_root._network_log_window
    _pump(tk_root, lambda: dialog.grab_current() is win, timeout=HANG_TIMEOUT)
    assert App.open_network_log(tk_root) is win
    win.destroy()
    assert dialog.grab_current() is dialog
    dialog.dismiss()


def test_finish_returns_the_choice_and_creates_the_folder(tk_root, tmp_path):
    out = tmp_path / "new" / "folder"
    dialog, results = _open(tk_root, {"download_folder": str(out)})
    dialog.language_var.set("Persian")
    dialog.mode_var.set("best")
    dialog.finish()
    _pump(tk_root, lambda: bool(results))
    assert results == [qs.QuickStartChoice("fa", "best", str(out), cores=4, gpu=False)]
    assert results[0].model_slug == "large-v3-turbo"
    assert out.is_dir()
    assert not dialog.winfo_exists()


def test_the_blue_button_saves_and_asks_for_the_first_file(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(free[0]))
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **kw: None)
    free = [0]
    chosen, results = MagicMock(), []
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
                                 probe=lambda: (_CPU, 4), on_choose_file=chosen)
    blue = [w for w in _all_widgets(dialog)
            if isinstance(w, ttk.Button) and str(w.cget("style")) == "Accent.TButton"]
    assert [w.cget("text") for w in blue] == ["Transcribe your first file"]
    blue[0].invoke()
    assert not results and dialog.winfo_exists()
    chosen.assert_not_called()

    free[0] = 50 * 1024**3
    finish = next(w for w in _all_widgets(dialog) if isinstance(w, ttk.Button) and w.cget("text") == "Finish")
    finish.invoke()  # after a refused try with the blue button
    assert results
    chosen.assert_not_called()

    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
                                 probe=lambda: (_CPU, 4), on_choose_file=chosen)
    dialog.finish_and_choose_file()
    assert len(results) == 2
    chosen.assert_called_once_with()


def test_folders_stay_closed_until_asked_for_or_the_space_is_short(tk_root, tmp_path, monkeypatch):
    free = [50 * 1024**3]
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(free[0]))
    config = {"download_folder": str(tmp_path)}
    dialog, _results = _open(tk_root, config)
    assert not dialog._folders.winfo_manager()
    change = next(w for w in _all_widgets(dialog._folder_line) if isinstance(w, ttk.Button))
    change.invoke()
    assert dialog._folders.winfo_manager() and not dialog._folder_line.winfo_manager()
    dialog.dismiss()

    free[0] = 1024**3  # enough for Fast (0.5 GB), too little for Best (1.6 GB without a graphics card)
    dialog, _results = _open(tk_root, config)
    assert not dialog._folders.winfo_manager()
    dialog.mode_var.set("best")
    assert dialog._folders.winfo_manager()
    assert "Not enough free disk space" in dialog._space.get()
    dialog.mode_var.set("fast")
    assert dialog._space.get().startswith("Free disk space")
    dialog.dismiss()


def test_one_sentence_names_the_download_of_the_chosen_model(tk_root, tmp_path):
    dialog, _results = _open(tk_root, {"download_folder": str(tmp_path)})
    sentence = "The speech model is downloaded once ({}). After that it works offline."
    assert dialog._download_note.cget("text") == sentence.format("about 500 MB")
    dialog.mode_var.set("best")
    assert dialog._download_note.cget("text") == sentence.format("about 1.6 GB")  # no graphics card: Turbo
    assert not dialog._hardware_note.winfo_manager()  # the estimate's source is in the hover help
    dialog.dismiss()


def test_storage_picker_stages_until_finish(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs.shutil, "disk_usage", lambda path: SimpleNamespace(free=20 * 1024**3))
    config = {"download_folder": str(tmp_path)}
    dialog, results = _open(tk_root, config)
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    dialog._browse_storage()
    root = Path(dialog.choice().storage_folder)
    _pump(tk_root, lambda: "Free disk space" in dialog._space.get())
    assert root.parent == tmp_path and not root.exists()
    assert "storage_folder" not in config
    dialog.finish()
    _pump(tk_root, lambda: bool(results))
    assert results[0].storage_folder == str(root) and root.is_dir()


def test_default_storage_denial_and_insufficient_room_prevent_finish(tk_root, tmp_path, monkeypatch):
    from core import model_manager as mm

    warnings = []
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))
    answer = PermissionError("denied")
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(answer))
    dialog, results = _open(tk_root, {"download_folder": str(tmp_path)})
    dialog.finish()
    assert "denied" in warnings[-1][1] and not results
    answer = mm._approx_model_bytes({}, dialog.choice().model_slug) + mm._FREE_SPACE_MARGIN - 1
    dialog.finish()
    assert "Not enough free" in warnings[-1][1] and not results
    answer += 1
    dialog.finish()
    assert results and not results[0].storage_folder


def test_mount_name_is_visible_and_mlx_uses_its_own_estimate(tmp_path):
    from core.backends import mlx_whisper_be

    folder = tmp_path / "external drive"
    assert str(folder) in qs.space_text(folder, 1024**3)
    choice = qs.QuickStartChoice("en", "fast", str(tmp_path))
    cfg = {"transcribe_backend": "mlx_whisper"}
    assert qs._download_bytes(cfg, choice) == mlx_whisper_be.approx_bytes_for({"whisper_model": "small"})


def test_apple_silicon_previews_mlx_files_without_cpu_benchmarks(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(10 * 1024**3))
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    dialog, _ = _open(tk_root, {"transcribe_backend": "mlx_whisper", "download_folder": str(tmp_path),
                                "hub_folder": str(tmp_path / "old")})
    assert dialog.mode_detail_vars["fast"].get() == "Small · about 481 MB download"
    assert dialog.hardware_var.get() == "MLX · Apple GPU"
    assert dialog._preview_folder == tmp_path / "old" / "mlx-whisper" / "small"
    dialog._browse_storage()
    dialog.mode_var.set("best")
    root = Path(dialog.choice().storage_folder)
    assert dialog._preview_folder == root / "models" / "mlx-whisper" / "large-v3"
    assert str(dialog._preview_folder) in dialog._model_note.get()
    dialog.skip()


def test_frozen_build_without_transformers_keeps_a_usable_whisper_choice(tmp_path, monkeypatch):
    from core import optional_deps
    from core.backends import nvidia_asr

    monkeypatch.setattr(optional_deps, "can_install", lambda: False)
    monkeypatch.setattr(nvidia_asr, "_deps_available", lambda: False)
    choice = qs.QuickStartChoice("fa", "best", str(tmp_path), ram_gb=16)
    assert choice.language_model is None
    assert choice.model_slug == "large-v3"


def test_use_default_discards_pending_destination_without_creating_it(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(10 * 1024**3))
    dialog, results = _open(tk_root, {"download_folder": str(tmp_path)})
    dialog._browse_storage()
    chosen = Path(dialog.choice().storage_folder)
    dialog._use_default_storage()
    dialog.finish()
    assert not chosen.exists() and results[0].storage_folder == ""


def test_short_screen_keeps_actions_outside_the_scrolling_choices(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "fit_size", lambda master, w, h: (w, 300))
    tk_root.deiconify()
    dialog, _ = _open(tk_root, {"download_folder": str(tmp_path)})
    dialog.update_idletasks()
    actions = dialog._actions
    assert actions.winfo_ismapped() and actions.winfo_y() + actions.winfo_height() <= dialog.winfo_height()
    assert dialog._scroll_body.winfo_reqheight() > dialog.winfo_height()
    dialog.skip()


def test_pending_sample_cannot_start_with_a_new_incompatible_model(tk_root, tmp_path, monkeypatch):
    probes, results = [], []
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: probes.append(done))
    sample = MagicMock()
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
                                 probe=lambda: (_CPU, 4, 16.0), on_try_sample=sample)
    dialog.finish_and_try_sample()
    pending = probes[-1]
    dialog.language_var.set("Persian")
    dialog.mode_var.set("best")
    pending(20 * 1024**3)
    assert not results and dialog.winfo_exists()
    sample.assert_not_called()
    dialog.skip()


def test_stale_storage_probe_and_full_disk_cannot_save_or_start_sample(tk_root, tmp_path, monkeypatch):
    probes, warnings, results = [], [], []
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: probes.append(done))
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))
    sample = MagicMock()
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
                                 probe=lambda: (_CPU, 4), on_try_sample=sample)
    dialog._browse_storage()
    dialog.finish_and_try_sample()
    probes[0](OSError("stale"))
    probes[1](20 * 1024**3)
    assert not warnings and dialog._space.get() == "Checking…"
    probes[2](0)
    assert warnings and not results and not Path(dialog.choice().storage_folder).exists()
    sample.assert_not_called()
    dialog.dismiss()


def test_refused_save_releases_empty_storage_and_preserves_choice_for_retry(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "probe_storage", lambda owner, path, done, **kw: done(20 * 1024**3))
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(qs.messagebox, "showwarning", MagicMock())
    save = MagicMock(side_effect=[False, True])
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=save,
                                 probe=lambda: (_CPU, 4))
    dialog._browse_storage()
    root = Path(dialog.choice().storage_folder)
    dialog.finish()
    assert not root.exists() and dialog.winfo_exists()
    dialog.finish()
    assert save.call_count == 2 and root.is_dir()


def test_disconnected_storage_blocks_finish_but_not_skip(tk_root, tmp_path, monkeypatch):
    parent = tmp_path / "external"
    parent.mkdir()
    dialog, results = _open(tk_root, {"download_folder": str(tmp_path)})
    monkeypatch.setattr(qs.filedialog, "askdirectory", lambda **kw: str(parent))
    warnings = []
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))
    dialog._browse_storage()
    _pump(tk_root, lambda: "Free disk space" in dialog._space.get())
    parent.rmdir()
    dialog.finish()
    _pump(tk_root, lambda: bool(warnings))
    assert not results and not parent.exists()
    dialog.skip()
    assert results == [None]


@pytest.mark.parametrize("how", ["skip", "close"])
def test_skip_and_closing_return_distinct_outcomes_once(tk_root, tmp_path, how):
    dialog, results = _open(tk_root, {"download_folder": str(tmp_path)})
    if how == "skip":
        dialog.skip()
    else:
        tk_root.eval(dialog.protocol("WM_DELETE_WINDOW"))
    dialog.skip()  # a second close does nothing
    assert results == [None if how == "skip" else qs.DISMISSED]


def test_finish_without_a_folder_keeps_the_window_open(tk_root, monkeypatch):
    warnings: list = []
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    dialog, results = _open(tk_root, {})
    dialog.folder_var.set("   ")
    dialog.finish()
    assert results == [] and len(warnings) == 1 and dialog.winfo_exists()
    dialog.skip()


def test_a_relative_folder_is_refused(tk_root, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    warnings: list = []
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    dialog, results = _open(tk_root, {})
    dialog.folder_var.set("rel_out")
    dialog.finish()
    assert results == [] and dialog.winfo_exists()
    assert [w[0] for w in warnings] == ["Folder unavailable"]
    assert not (tmp_path / "rel_out").exists()
    dialog.skip()


def test_an_impossible_folder_name_keeps_the_window_open(tk_root, monkeypatch):
    warnings: list = []
    monkeypatch.setattr(qs.messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    dialog, results = _open(tk_root, {})
    dialog.folder_var.set("bad\x00name")
    dialog.finish()
    assert results == [] and len(warnings) == 1 and dialog.winfo_exists()
    dialog.skip()


def test_a_failing_window_leaves_nothing_behind(tk_root, monkeypatch):
    def broken():
        raise RuntimeError("no languages")

    monkeypatch.setattr(qs, "language_options", broken)
    with pytest.raises(RuntimeError):
        qs.QuickStartDialog(tk_root, {}, on_done=lambda c: None, probe=lambda: (_CPU, 4))
    pump(tk_root)
    assert tk_root.winfo_children() == []


def test_hardware_check_failure_still_lets_the_user_finish(tk_root, tmp_path):
    def broken():
        raise RuntimeError("no GPU check")

    results: list = []
    dialog = qs.QuickStartDialog(
        tk_root, {"download_folder": str(tmp_path)}, on_done=results.append, probe=broken,
    )
    _pump(tk_root, lambda: "Could not check" in dialog.hardware_var.get())
    assert "per minute" not in dialog.mode_detail_vars["fast"].get()
    dialog.finish()
    _pump(tk_root, lambda: bool(results))
    assert results == [qs.QuickStartChoice("", "fast", str(tmp_path), gpu=False)]


def test_no_network_call_while_the_window_is_open(tk_root, tmp_path, monkeypatch):
    """Real hardware probe, every choice changed, then Finish: no socket is opened and
    no model download starts."""
    import core.model_manager as mm

    attempts: list = []

    def refuse(*args, **kwargs):
        attempts.append(args[:2])
        raise OSError("network call during the quick start window")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(mm, "ensure_model", refuse)

    results: list = []
    dialog = qs.QuickStartDialog(
        tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
    )
    _pump(tk_root, lambda: dialog._hardware is not None or "Could not" in dialog.hardware_var.get())
    for label in ("Persian", "English", qs.AUTO_LANGUAGE_LABEL, "Japanese"):
        dialog.language_var.set(label)
        dialog.language_combo.event_generate("<<ComboboxSelected>>")
        pump(tk_root)
    dialog.mode_var.set("best")
    dialog.finish()
    _pump(tk_root, lambda: bool(results))
    assert results and results[0].language == "ja"
    assert attempts == []


# ------------------------------------------------------------ app wiring

def test_app_start_opens_the_window_for_a_new_install(monkeypatch):
    import app.app as app_mod

    opened = MagicMock()
    monkeypatch.setattr(app_mod, "QuickStartDialog", opened)
    fake = SimpleNamespace(
        app_config={"quick_start_enabled": True, "quick_start_done": False},
        _ensure_hub_folder=MagicMock(), _on_quick_start_done=MagicMock(),
        _quick_start_open=False,
    )
    app_mod.App._on_start(fake)  # type: ignore[arg-type]
    assert opened.call_count == 1 and fake._quick_start_open is True
    fake._ensure_hub_folder.assert_not_called()


def test_app_start_falls_back_to_the_old_path_when_the_window_fails(monkeypatch):
    import app.app as app_mod

    monkeypatch.setattr(app_mod, "QuickStartDialog", MagicMock(side_effect=RuntimeError("x")))
    fake = SimpleNamespace(
        app_config={"quick_start_enabled": True, "quick_start_done": False},
        _ensure_hub_folder=MagicMock(), _on_quick_start_done=MagicMock(),
        _quick_start_open=False,
    )
    app_mod.App._on_start(fake)  # type: ignore[arg-type]
    fake._ensure_hub_folder.assert_called_once()
    assert fake._quick_start_open is False


def test_app_start_skips_the_window_for_an_existing_user(monkeypatch, isolated_config):
    import app.app as app_mod

    isolated_config.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    opened = MagicMock()
    monkeypatch.setattr(app_mod, "QuickStartDialog", opened)
    fake = SimpleNamespace(
        app_config=_load(),
        _ensure_hub_folder=MagicMock(), _quick_start_open=False,
    )
    app_mod.App._on_start(fake)  # type: ignore[arg-type]
    opened.assert_not_called()
    fake._ensure_hub_folder.assert_called_once()


def _fake_app(monkeypatch, tmp_path):
    import app.app as app_mod

    saved: list = []
    monkeypatch.setattr(app_mod, "save_config", lambda c: saved.append(json.loads(json.dumps(c))))
    fake = SimpleNamespace(
        app_config={"quick_start_done": False, "hub_folder": "", "whisper_model": "large-v3",
                    "download_folder": ""},
        _quick_start_open=True, _ensure_hub_folder=MagicMock(), _settle_model_folder=MagicMock(),
        _refresh_model_selector=MagicMock(), _refresh_engine_selector=MagicMock(),
        _refresh_language_model_hint=MagicMock(), log=MagicMock(),
        download_folder_var=MagicMock(),
    )
    return app_mod, fake, saved


def _settle(monkeypatch, tmp_path, choice, free):
    """Skip or close the window on a computer whose default drive has ``free`` bytes."""
    from core import _threads
    from core import hub as _hub

    app_mod, fake, saved = _fake_app(monkeypatch, tmp_path)
    folder = tmp_path / "cache" / "models"
    monkeypatch.setattr(_hub, "default_hub_folder", lambda: folder)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **_k: target())

    def disk_usage(path):
        if isinstance(free, Exception):
            raise free
        return SimpleNamespace(free=free)

    monkeypatch.setattr(qs.shutil, "disk_usage", disk_usage)
    fake.post_to_main = lambda fn: fn()
    fake._settle_model_folder = lambda **kw: app_mod.App._settle_model_folder(fake, **kw)
    app_mod.App._on_quick_start_done(fake, choice)
    assert fake._quick_start_open is False
    return fake, saved, folder


def test_app_skip_uses_the_default_model_folder_without_a_second_question(monkeypatch, tmp_path):
    fake, saved, folder = _settle(monkeypatch, tmp_path, None, 50 * 1024**3)
    assert saved[-1]["quick_start_done"] is True
    assert saved[-1]["whisper_model"] == "large-v3"
    assert Path(saved[-1]["hub_folder"]) == folder == Path(fake.app_config["hub_folder"])
    fake._ensure_hub_folder.assert_not_called()
    fake._refresh_model_selector.assert_called_once()
    fake._refresh_engine_selector.assert_called_once()


@pytest.mark.parametrize("free", [1024**3, PermissionError("denied")])
@pytest.mark.parametrize("choice", [None, qs.DISMISSED])
def test_app_asks_for_a_model_folder_only_when_the_default_cannot_be_used(
    monkeypatch, tmp_path, choice, free,
):
    fake, _saved, _folder = _settle(monkeypatch, tmp_path, choice, free)
    fake._ensure_hub_folder.assert_called_once()
    assert fake.app_config["hub_folder"] == ""


def test_app_closing_quick_start_neither_asks_nor_saves(monkeypatch, tmp_path):
    fake, saved, _folder = _settle(monkeypatch, tmp_path, qs.DISMISSED, 50 * 1024**3)
    fake._ensure_hub_folder.assert_not_called()
    assert saved == []
    assert fake.app_config["quick_start_done"] is False  # the window comes back next time


def test_app_finish_saves_before_updating_the_widgets(monkeypatch, tmp_path):
    app_mod, fake, saved = _fake_app(monkeypatch, tmp_path)
    order: list = []
    fake._refresh_model_selector.side_effect = lambda: order.append("ui")
    monkeypatch.setattr(app_mod, "save_config", lambda c: (order.append("save"), saved.append(dict(c))))
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("fa", "fast", str(tmp_path)),
    )
    assert order == ["save", "ui"]
    assert saved[-1]["whisper_model"] == "small" and saved[-1]["quick_start_done"] is True
    assert fake._accuracy_choice == fake._accuracy_picked_level == "fast"
    fake.download_folder_var.set.assert_called_once_with(str(tmp_path))
    fake._ensure_hub_folder.assert_not_called()


def test_first_file_bar_does_not_move_the_tabs(tk_root):
    """It comes while the person clicks tabs: above them it put another tab under the pointer."""
    import tkinter as tk

    from app.widgets.update_bar import FirstFileBar

    window = tk.Toplevel(tk_root)  # the root is hidden and gets no size
    window.geometry("600x400")
    status = ttk.Label(window, text="Idle.")
    status.pack(side="bottom", fill="x")
    nb = ttk.Notebook(window)
    nb.add(ttk.Frame(nb), text="Transcribe")
    nb.pack(side="top", fill="both", expand=True)
    tk_root.update()
    before = nb.winfo_y()
    bar = FirstFileBar(window, on_pick=MagicMock(), on_open_result=MagicMock(), on_dismiss=MagicMock())
    bar.show("Your first transcript is ready.", before=nb)
    tk_root.update()
    assert nb.winfo_y() == before
    assert nb.winfo_y() + nb.winfo_height() <= bar.winfo_y() < status.winfo_y()
    window.destroy()


def test_first_file_bar_opens_the_saved_result_once(tk_root, monkeypatch, tmp_path):
    from tkinter import ttk

    app_mod, fake, saved = _fake_app(monkeypatch, tmp_path)
    app_type = app_mod.App
    fake.nb = ttk.Notebook(tk_root)
    fake.t1 = ttk.Frame(fake.nb)
    fake.nb.add(fake.t1, text="Transcribe")
    fake.t2 = ttk.Frame(fake.nb)
    fake.nb.add(fake.t2, text="Queue")
    fake.t3 = ttk.Frame(fake.nb)
    fake.nb.add(fake.t3, text="Download")
    # The bar is for the other tabs: Transcribe has its own drop area and result, the Queue its rows.
    fake.nb.select(fake.t3)
    fake.nb.pack()
    fake._closing = False
    fake.queue = []
    fake._has_finished_transcript = lambda: False
    fake._check_first_file_history = lambda: app_type._check_first_file_history(fake)
    fake._show_first_file_guidance = lambda has_history: app_type._show_first_file_guidance(fake, has_history)
    checks, ui_calls = [], []
    monkeypatch.setattr("core._threads.safe_thread", lambda target, **kwargs: checks.append(target))
    fake.post_to_main = ui_calls.append
    fake._hide_first_file_bar = lambda: app_type._hide_first_file_bar(fake)
    fake._open_file = MagicMock()
    fake._task_json_output = app_type._task_json_output
    fake.open_sample_result = lambda task: app_type.open_sample_result(fake, task)
    fake._run_input_check = lambda work, done: done(work())
    fake.browse = MagicMock()
    bar = app_mod.FirstFileBar(
        tk_root, on_pick=lambda: app_type._first_file_pick(fake),
        on_open_result=lambda: app_type._first_file_open_result(fake),
        on_dismiss=lambda: app_type._first_file_dismiss(fake),
    )
    fake._ensure_first_file_bar = lambda: bar
    fake._first_file_bar = None
    fake._first_file_result_task = None
    choice = qs.QuickStartChoice("fa", "fast", str(tmp_path))

    assert app_type._on_quick_start_done(fake, choice)
    assert len(saved) == 1 and saved[0]["first_file_guidance_done"] is True
    fake._first_file_bar = bar
    assert not bar.visible
    checks.pop()()
    assert not bar.visible
    ui_calls.pop()()
    assert bar.visible
    assert bar.action_button.cget("text") == "Transcribe your first file"
    bar.action_button.invoke()
    fake.browse.assert_called_once_with(start_transcription=True)
    assert str(fake.nb.select()) == str(fake.t1)
    app_type._on_tab_changed(fake)
    assert not bar.visible
    fake.nb.select(fake.t3)
    app_type._on_tab_changed(fake)
    assert bar.visible
    fake.nb.select(fake.t2)
    app_type._on_tab_changed(fake)
    assert not bar.visible
    fake.nb.select(fake.t3)
    app_type._on_tab_changed(fake)

    transcript = tmp_path / "گفتار (1).srt"
    transcript.write_text("1\n00:00:00,000 --> 00:00:01,000\nسلام\n", encoding="utf-8")
    task = app_mod.TranscriptionTask(str(tmp_path / "گفتار.wav"))
    task.output_paths = [str(transcript)]
    app_type.offer_first_file_result(fake, task)
    assert bar.action_button.cget("text") == "Open result"
    alert = MagicMock()
    monkeypatch.setattr(app_mod, "show_error", alert)
    offline = transcript.with_suffix(".away")
    transcript.rename(offline)
    bar.action_button.invoke()
    assert bar.visible and fake._first_file_result_task is task
    alert.assert_called_once()
    offline.rename(transcript)
    bar.action_button.invoke()
    fake._open_file.assert_called_once_with(str(transcript))
    assert not bar.visible
    # It is about the first transcript only: a second finished job, or any transcript opened, ends it.
    monkeypatch.setattr(app_mod, "_open_transcript_viewer", MagicMock())
    for end in (lambda: app_type.offer_first_file_result(fake, task),
                lambda: app_type.open_transcript_viewer_for(fake, task.file_path, str(transcript))):
        fake._awaiting_first_result = True
        app_type.offer_first_file_result(fake, task)
        assert bar.visible
        end()
        assert not bar.visible and fake._first_file_result_task is None
    assert app_type._on_quick_start_done(fake, choice)
    assert not checks
    assert not bar.visible


def test_app_finish_refreshes_the_engine_status_line(monkeypatch, tmp_path):
    """The engine row was probed before the window set the model folder, so it kept
    "Model not downloaded yet" next to a "Downloaded" model row."""
    app_mod, fake, saved = _fake_app(monkeypatch, tmp_path)
    order: list = []
    fake._refresh_model_selector.side_effect = lambda: order.append("model")
    fake._refresh_engine_selector.side_effect = lambda: order.append("engine")
    monkeypatch.setattr(app_mod, "save_config", lambda c: (order.append("save"), saved.append(dict(c))))
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("fa", "fast", str(tmp_path)),
    )
    assert order == ["save", "model", "engine"]


def test_app_finish_with_the_persian_model_refreshes_the_language_model_line(monkeypatch, tmp_path):
    app_mod, fake, saved = _fake_app(monkeypatch, tmp_path)
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("fa", "best", str(tmp_path)),
    )
    assert saved[-1]["transcribe_backend"] == "nvidia_asr"
    fake._refresh_language_model_hint.assert_called_once()
    assert "Nemotron ASR Persian" in fake.log.call_args[0][0]


def test_update_check_waits_until_the_window_has_closed():
    import app.app as app_mod

    fake = SimpleNamespace(
        _closing=False, _quick_start_open=True, after=MagicMock(),
        _run_update_check=MagicMock(), app_config={"update_check_enabled": True},
        _maybe_quiet_update_check=MagicMock(),
    )
    app_mod.App._maybe_quiet_update_check(fake)  # type: ignore[arg-type]
    fake.after.assert_called_once_with(4000, fake._maybe_quiet_update_check)
    fake._run_update_check.assert_not_called()


# ------------------------------------------------ hardware-aware picks (review fix 19)

def test_best_quality_is_sized_for_a_4_gb_computer(tk_root, tmp_path):
    """Best picked Large v3 (a 3 GB model) on a PC with 4 GB of memory."""
    dialog, _results = _open(
        tk_root, {"download_folder": str(tmp_path)}, probe=lambda: (_CPU, 4, 3.9),
    )
    best = dialog.mode_detail_vars["best"].get()
    assert best.startswith("Small")
    assert "sized for this computer's 4 GB of memory" in best
    dialog.mode_var.set("best")
    dialog.finish()
    _pump(tk_root, lambda: bool(_results))
    assert _results[0].model_slug == "small"


def test_mode_detail_labels_wrap_within_the_window_width(tk_root, tmp_path, monkeypatch):
    """Long post-probe detail lines (time + memory cap) wrap inside the sized window."""
    geometries: list[str] = []
    real_geometry = qs.QuickStartDialog.geometry

    def record_geometry(self, *args, **kwargs):
        if args:
            geometries.append(str(args[0]))
        return real_geometry(self, *args, **kwargs)

    monkeypatch.setattr(qs.QuickStartDialog, "geometry", record_geometry)
    dialog, _results = _open(tk_root, {"download_folder": str(tmp_path)})
    try:
        assert geometries
        window_width = int(geometries[-1].split("x", 1)[0])
        dialog._ram_gb = 4.0
        dialog._refresh_details()
        dialog.update_idletasks()
        assert any("sized for" in var.get() for var in dialog.mode_detail_vars.values())

        detail_labels = [
            (mode, widget)
            for mode, var in dialog.mode_detail_vars.items()
            for widget in _all_widgets(dialog)
            if isinstance(widget, ttk.Label) and str(widget.cget("textvariable")) == str(var)
        ]
        assert len(detail_labels) == len(dialog.mode_detail_vars)
        for mode, label in detail_labels:
            raw_wrap = str(label.cget("wraplength") or "").strip()
            assert raw_wrap, f"mode {mode!r} detail label has no wraplength"
            wraplength = label.winfo_fpixels(raw_wrap)
            assert 0 < wraplength <= window_width
            assert label.winfo_reqwidth() <= window_width
    finally:
        dialog.skip()


def test_the_window_names_the_persian_model_and_turns_off_the_english_sample(tk_root, tmp_path):
    results: list = []
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=results.append,
                                 probe=lambda: (_CPU, 4, 16.0), on_try_sample=lambda: None)
    _pump(tk_root, lambda: dialog._hardware is not None)
    button = dialog._try_button
    assert button is not None and not button.instate(["disabled"])
    dialog.language_var.set("Persian")
    dialog.language_combo.event_generate("<<ComboboxSelected>>")
    pump(tk_root)
    assert dialog.mode_detail_vars["best"].get() == "Nemotron ASR Persian · about 3.5 GB download"
    assert dialog.mode_detail_vars["fast"].get().startswith("Small ·")
    assert not button.instate(["disabled"])  # still "Fast"
    dialog.mode_var.set("best")
    assert button.instate(["disabled"])
    dialog.mode_var.set("fast")
    assert not button.instate(["disabled"])
    # "Best quality" first, then the language: the button follows the language too
    dialog.mode_var.set("best")
    for label, disabled in (("English", False), ("Persian", True)):
        dialog.language_var.set(label)
        dialog.language_combo.event_generate("<<ComboboxSelected>>")
        pump(tk_root)
        assert button.instate(["disabled"]) is disabled
    dialog.skip()


def test_persian_best_below_8_gb_keeps_whisper_and_the_sample(tk_root, tmp_path):
    dialog = qs.QuickStartDialog(tk_root, {"download_folder": str(tmp_path)}, on_done=lambda c: None,
                                 probe=lambda: (_CPU, 4, 7.2), on_try_sample=lambda: None)
    _pump(tk_root, lambda: dialog._hardware is not None)
    dialog.language_var.set("Persian")
    dialog.language_combo.event_generate("<<ComboboxSelected>>")
    dialog.mode_var.set("best")
    pump(tk_root)
    assert dialog.mode_detail_vars["best"].get().startswith("Large v3 Turbo ·")
    assert dialog._try_button is not None and not dialog._try_button.instate(["disabled"])
    assert dialog.choice().language_model is None
    dialog.skip()


@pytest.mark.parametrize("status, cores, ram, language, name", [
    (_CPU, 4, 7.2, "", "Large v3 Turbo"),
    (_CPU, 8, 16.0, "", "Large v3 Turbo"),
    (_CPU, 8, 16.0, "Turkish", "Large v3"),
    pytest.param(_GPU, 4, 7.2, "", "Large v3", marks=pytest.mark.skipif(
        sys.platform == "darwin", reason="no NVIDIA GPU is used on macOS")),
])
def test_best_quality_suits_this_computer(tk_root, tmp_path, monkeypatch, status, cores, ram, language, name):
    monkeypatch.setattr(hw, "_saved_device_choice", lambda: None)
    dialog, _results = _open(
        tk_root, {"download_folder": str(tmp_path)}, probe=lambda: (status, cores, ram),
    )
    if language:
        dialog.language_var.set(language)
        dialog._refresh_details()
    text = dialog.mode_detail_vars["best"].get()
    assert text.startswith(f"{name} ·") and "sized for" not in text
    dialog.skip()


def test_finish_waits_for_the_gpu_answer(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(qs, "_space_problem", lambda *a, **k: "")  # the disk of the test machine
    monkeypatch.setattr(hw, "large_model_gpu", lambda status, config: None if status is None else status.usable)
    answer = threading.Event()
    results: list = []

    def probe():
        assert answer.wait(HANG_TIMEOUT)
        return _GPU, 4, 16.0

    dialog = qs.QuickStartDialog(
        tk_root, {"download_folder": str(tmp_path)}, on_done=results.append, probe=probe)
    dialog.mode_var.set("best")
    dialog.finish()
    for _ in range(10):
        pump(tk_root)
    assert not results and dialog.winfo_exists()
    answer.set()
    _pump(tk_root, lambda: bool(results))
    assert results[0].gpu is True and results[0].model_slug == "large-v3"


def test_a_large_language_model_needs_a_computer_that_suits_it():
    choice = qs.QuickStartChoice("fi", "best", "x", 16.0, cores=4)
    assert [qs.replace(choice, gpu=gpu).outcome for gpu in (True, None, False)] == [
        "finnish-nlp-large-v3-fi", "finnish-nlp-large-v3-fi", "large-v3-turbo"]
    turbo_sized = qs.replace(choice, language="ru", gpu=False)
    assert turbo_sized.outcome == "podlodka-large-v3-turbo-ru"


def test_a_forced_cpu_setting_gets_cpu_times_and_text(tk_root, tmp_path):
    dialog, _results = _open(
        tk_root, {"download_folder": str(tmp_path), "device": "cpu"},
        probe=lambda: (_GPU, 4),
    )
    assert "run transcription on this computer's 4-core processor" in dialog.hardware_var.get()
    assert "min" in dialog.mode_detail_vars["best"].get()  # the CPU time, not the GPU's
    dialog.skip()


def test_choosing_the_model_folder_after_skip_refreshes_the_status_rows(monkeypatch):
    """Skip leads to the model folder picker; the engine and model rows were worked out before it."""
    import app.app as app_mod
    from app.dialogs import hub_setup
    from core import hub as _hub

    captured: dict = {}
    monkeypatch.setattr(_hub, "is_hub_configured", lambda _cfg: False)
    monkeypatch.setattr(
        hub_setup, "ensure_hub_configured",
        lambda _app, _cfg, on_done: captured.update(done=on_done),
    )
    monkeypatch.setattr(app_mod, "load_config", lambda: {"hub_folder": "chosen"})
    fake = SimpleNamespace(
        app_config={}, log=MagicMock(), _hub_setup_open=False,
        _refresh_model_selector=MagicMock(), _refresh_engine_selector=MagicMock(),
    )
    app_mod.App._ensure_hub_folder(fake)  # type: ignore[arg-type]
    assert fake._hub_setup_open is True
    captured["done"]("chosen")
    assert fake._hub_setup_open is False
    assert fake.app_config == {"hub_folder": "chosen"}
    fake._refresh_model_selector.assert_called_once()
    fake._refresh_engine_selector.assert_called_once()


class _LangVar:
    def __init__(self) -> None:
        self.value = "Auto"

    def get(self) -> str:
        return self.value

    def set(self, value: str) -> None:
        self.value = value


def test_finish_sets_this_sessions_transcribe_language(monkeypatch, tmp_path):
    """Picking English in the window chose the model only; the tab still showed Auto
    (found in a click-through test, 2026-10-21)."""
    app_mod, fake, _saved = _fake_app(monkeypatch, tmp_path)
    fake.transcribe_lang_var = _LangVar()
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("en", "fast", str(tmp_path)),
    )
    assert fake.transcribe_lang_var.get() == "English"
    # Never persisted: the picker still opens on Auto at the next launch.
    assert "transcribe_language" not in fake.app_config


def test_finish_with_several_languages_keeps_auto(monkeypatch, tmp_path):
    app_mod, fake, _saved = _fake_app(monkeypatch, tmp_path)
    fake.transcribe_lang_var = _LangVar()
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("", "fast", str(tmp_path)),
    )
    assert fake.transcribe_lang_var.get() == "Auto"


def test_every_offered_language_maps_back_to_a_transcribe_tab_name():
    from app.domain.languages import SUBTITLE_LANGUAGES

    names = {name for name, _codes in SUBTITLE_LANGUAGES}
    for _label, code in qs.language_options()[1:]:
        assert qs.language_name_for(code) in names, code
    assert qs.language_name_for("") == ""
    assert qs.language_name_for("xx") == ""


class _ReaderObservedConfig(dict):
    """A live config a concurrent reader samples: a thread (the launch ping,
    the finish hooks, the local server) may read ``app_config`` at any moment,
    including between the two statements that adopt a saved candidate."""

    def __init__(self, *args, observations: list, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._observations = observations

    def clear(self) -> None:  # noqa: D102 - sampled as a reader would see it
        super().clear()
        self._observations.append(dict(self))


def test_finish_never_empties_the_live_config_a_reader_may_sample(monkeypatch, tmp_path):
    """Applying the window's choices must not blank the shared config object.

    Other threads read ``app_config`` directly (telemetry senders, the finish
    hooks, the local server). ``clear()`` + ``update()`` exposed every key as
    missing for the moment between the two calls; a reader in that window saw
    defaults instead of the user's choices.
    """
    app_mod, fake, _saved = _fake_app(monkeypatch, tmp_path)
    observed: list = []
    fake.app_config = _ReaderObservedConfig(
        fake.app_config, observations=observed,
        telemetry_opt_in=False, install_id="kept",
    )
    app_mod.App._on_quick_start_done(  # type: ignore[arg-type]
        fake, qs.QuickStartChoice("en", "fast", str(tmp_path)),
    )
    for sample in observed:
        assert sample.get("telemetry_opt_in") is False
        assert sample.get("whisper_model") == "large-v3"
    assert fake.app_config["telemetry_opt_in"] is False
    assert fake.app_config["whisper_model"] == "small"
