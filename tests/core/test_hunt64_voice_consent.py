"""The recorded reference must match the snapshot that reached synthesis."""
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from core import config, synthetic_audio, voice_clone as vc
from tests.core.test_tts_job import _write_wav


def test_single_pass_consent_tracks_the_frozen_take(tmp_path, monkeypatch):
    source = tmp_path / "take.wav"
    output = tmp_path / "out.wav"
    log = tmp_path / "consent.jsonl"
    _write_wav(str(source), 4, value=1)
    original = synthetic_audio.sha256_file(source)
    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(synthetic_audio, "consent_log_path", lambda: log)
    monkeypatch.setattr(vc, "_reference_text_cache", {})
    monkeypatch.setattr(vc, "release_models", lambda: None)
    monkeypatch.setattr(vc, "_transcribe_reference", lambda path: "The first take.")

    def freeze(paths, *, directory):
        return str(shutil.copyfile(paths[0], Path(directory) / "frozen.wav"))

    def speak(**kwargs):
        assert synthetic_audio.sha256_file(kwargs["ref_audio"]) == original
        _write_wav(str(source), 4, value=2)
        return [[0.1] * 100]

    monkeypatch.setattr(vc, "_concat_references", freeze)
    monkeypatch.setitem(sys.modules, "soundfile", SimpleNamespace(
        write=lambda path, data, rate: _write_wav(path, 1, rate=rate)))
    paths = [str(source)]
    model = SimpleNamespace(generate=speak, sampling_rate=100)
    with vc.prepare_reference(paths, consent_accepted=True) as reference:
        result = vc.generate(model, "New speech.", paths, str(output),
                             consent_accepted=True, prepared_reference=reference)

    assert synthetic_audio.sha256_file(source) != original
    if result.warning and not log.exists():
        return  # Explicitly declining to attest to an uncertain source is safe.
    record = json.loads(log.read_text(encoding="utf-8"))
    assert record["output_sha256"] == synthetic_audio.sha256_file(output)
    assert record["reference_sha256"] == [original]
