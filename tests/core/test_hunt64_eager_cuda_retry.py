"""Recovery must be free to reclaim the old model before loading weights."""

import gc
import weakref

import pytest

from core.backends.faster_whisper_be import WhisperDecode


@pytest.mark.parametrize("operation", ["transcribe", "detect_language"])
def test_eager_oom_releases_runner_before_recovery(operation):
    class Runner:
        def transcribe(self, audio):
            raise RuntimeError("CUDA out of memory")

        def detect_language(self, **kwargs):
            raise RuntimeError("CUDA out of memory")

    class AllocationPoint(Exception):
        pass

    slot = [Runner()]
    failed = weakref.ref(slot[0])
    released = []

    def recover(options, oom):
        assert oom
        slot.clear()
        gc.collect()
        released.append(failed() is None)
        raise AllocationPoint

    decoder = WhisperDecode(lambda options: slot[0], lambda: True, recover, None)
    with pytest.raises(AllocationPoint):
        getattr(decoder, operation)(audio=b"sample")
    assert released == [True]
