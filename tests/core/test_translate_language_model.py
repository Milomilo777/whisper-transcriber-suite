"""A model trained for one language must not be offered Whisper's translate task."""
from __future__ import annotations

from core import language_models as lm
from core.translate_task import unsupported_reason


def test_translate_is_refused_while_a_one_language_whisper_model_is_in_use() -> None:
    row = next(r for r in lm.desktop_models() if r.engine == lm.ENGINE_WHISPER and "turbo" not in r.model
               and "distil" not in r.model and ".en" not in r.model)
    config = {"transcribe_backend": "faster_whisper", "whisper_model": row.model}
    assert "one-language" in unsupported_reason(config)
    config["whisper_model"] = "large-v3"
    assert unsupported_reason(config) == ""
