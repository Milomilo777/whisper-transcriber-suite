"""The status after stopping a first download should tell the user how to proceed."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as desktop


@pytest.mark.parametrize("cancelled", [True, False])
def test_model_cancel_explains_retry_only_after_cancel(monkeypatch, cancelled):
    event = Mock()
    event.is_set.return_value = cancelled
    dialog = SimpleNamespace(success=False, cancel_event=event)
    monkeypatch.setattr(desktop, "ModelDownloadDialog", lambda parent: dialog)
    app = SimpleNamespace(model_setup_running=False, wait_window=Mock(), status_var=Mock(),
                          log=Mock(), _closing=False)
    monkeypatch.setattr(desktop.App, "_settle_model_requests", Mock())
    assert not desktop.App._open_model_download_modal(app)
    assert ("try again" in app.status_var.set.call_args.args[0].lower()) is cancelled
