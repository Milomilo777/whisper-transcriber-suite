import pytest

from core import burn_subs, clip_export


def test_failed_clip_releases_only_its_registration(tmp_path, monkeypatch):
    monkeypatch.setattr(burn_subs, "_encoding", {"other": (1, 2)})
    monkeypatch.setattr(burn_subs, "_journal_write", lambda entry: False)

    def fail(source, path):
        assert burn_subs._output_key(path) in burn_subs._encoding
        raise ValueError("stop")

    with pytest.raises(ValueError, match="stop"):
        with clip_export.staged_encoding("a", str(tmp_path), ".mp4", None, 1, fail, None, None):
            pytest.fail("unexpected publication")
    assert burn_subs._encoding == {"other": (1, 2)}
