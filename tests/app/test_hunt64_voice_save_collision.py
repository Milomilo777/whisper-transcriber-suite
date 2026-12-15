"""A new WAV can arrive while Save As copies a long recording."""
import shutil
from types import SimpleNamespace

from app.widgets import voice_clone_tab as tab
from core import synthetic_audio
from tests.core.test_tts_job import _write_wav


def test_voice_export_keeps_destination_created_during_copy(tmp_path, monkeypatch):
    source = tmp_path / "first.wav"
    other = tmp_path / "second.wav"
    target = tmp_path / "export.wav"
    for value, path in enumerate((source, other), 1):
        _write_wav(str(path), 1, value=value)
        synthetic_audio.tag_wav(path)
    assert source.read_bytes() != other.read_bytes()
    logs, errors = [], []
    app = SimpleNamespace(vc_last_output=str(source), log=logs.append)

    def choose_name(**kwargs):
        assert not target.exists()
        return str(target)

    copy = shutil.copyfile

    def copy_with_other_save(src, dst, **kwargs):
        result = copy(src, dst, **kwargs)
        with target.open("xb") as arrival:
            arrival.write(other.read_bytes())
        return result

    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", choose_name)
    monkeypatch.setattr(tab, "show_error", lambda *args, **kwargs: errors.append(args))
    monkeypatch.setattr(shutil, "copyfile", copy_with_other_save)
    tab._save(app)
    assert target.read_bytes() == other.read_bytes()
    assert len(errors) == 1 and not logs
    assert not list(tmp_path.glob(".voice-save-*"))
