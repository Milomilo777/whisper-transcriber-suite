"""Later choices win, even if the original drop still has a disk check pending."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App


@pytest.mark.parametrize("folder", [True, False])
@pytest.mark.parametrize("later", ["edit", "drop", "none"])
def test_drop_order(tmp_path, folder, later):
    root = tmp_path / "中文"
    root.mkdir()
    first, last = root / "درس‌یک.wav", tmp_path / "ملف.wav"
    first.touch()
    last.touch()
    checks = []
    app = SimpleNamespace(_closing=False, app_config={}, fv=Mock(), nb=Mock(), t1=1,
                          log=Mock(), _bulk_enqueue=Mock(),
                          _run_input_check=lambda work, done: checks.append((work, done)))
    app.fv.get.return_value = ""

    def complete():
        work, done = checks.pop()
        done(work())

    App.open_paths(app, [str(root if folder else first)])
    if folder:
        complete()
    if later == "edit":
        app.fv.get.return_value = "می‌خوانم"
    elif later == "drop":
        App.open_paths(app, [str(last)])
        complete()
    complete()
    app._bulk_enqueue.assert_not_called()
    if later == "edit":
        app.fv.set.assert_not_called()
    else:
        app.fv.set.assert_called_once_with(str(last if later == "drop" else first))


def test_drop_keeps_independent_batch(tmp_path):
    paths = [str(tmp_path / name) for name in ("一.wav", "二.wav")]
    for name in paths:
        open(name, "wb").close()
    checks = []
    app = SimpleNamespace(_closing=False, app_config={}, fv=Mock(), nb=Mock(), t1=1,
                          log=Mock(), _bulk_enqueue=Mock(),
                          _run_input_check=lambda work, done: checks.append((work, done)))
    App.open_paths(app, paths)
    App.open_paths(app, paths[:1])
    for work, done in reversed(checks):
        done(work())
    app._bulk_enqueue.assert_called_once_with(paths)


def test_single_then_batch(tmp_path):
    paths = [str(tmp_path / name) for name in ("می‌خوانم.wav", "一.wav", "二.wav")]
    for name in paths:
        open(name, "wb").close()
    checks = []
    app = SimpleNamespace(_closing=False, app_config={}, fv=Mock(), nb=Mock(), t1=1,
                          log=Mock(), _bulk_enqueue=Mock(),
                          _run_input_check=lambda work, done: checks.append((work, done)))
    App.open_paths(app, paths[:1])
    App.open_paths(app, paths[1:])
    for work, done in reversed(checks):
        done(work())
    app._bulk_enqueue.assert_called_once_with(paths[1:])
    app.fv.set.assert_called_once_with(paths[0])


@pytest.mark.parametrize("later_first", [True, False])
def test_partial_batch_stays_independent(tmp_path, later_first):
    from tests.app.test_file_input import _fake_app

    first, second = tmp_path / "درس‌یک.wav", tmp_path / "二.wav"
    first.touch()
    second.touch()
    checks = []
    app = _fake_app(app_config={}, _bulk_enqueue=Mock(),
                    _run_input_check=lambda work, done: checks.append((work, done)))
    App.open_paths(app, [str(first)])
    App.open_paths(app, [str(second), str(tmp_path / "gone.wav")])
    for work, done in reversed(checks) if later_first else checks:
        done(work())
    assert app.fv.get() == str(first)
    app._bulk_enqueue.assert_called_once_with([str(second)])


@pytest.mark.parametrize("with_file", [True, False])
def test_link_does_not_count_as_a_file_pick(tmp_path, with_file):
    from tests.app.test_file_input import _fake_app

    first, second = tmp_path / "درس‌یک.wav", tmp_path / "二.wav"
    first.touch()
    second.touch()
    checks = []
    app = _fake_app(app_config={}, _run_input_check=lambda work, done: checks.append((work, done)))
    App.open_paths(app, [str(first)])
    App.open_paths(app, ["https://example.org"] + ([str(second)] if with_file else []))
    for work, done in checks:
        done(work())
    assert app.fv.get() == str(second if with_file else first)
