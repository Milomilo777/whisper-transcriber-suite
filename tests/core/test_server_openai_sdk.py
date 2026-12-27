"""Install the test-openai extra for this loopback interoperability check."""
import io
import wave
from importlib.util import find_spec

import pytest

from tests.core.test_server_openai import _RunningServer, _assert_uploads_removed


@pytest.mark.skipif(find_spec("openai") is None, reason="requires test-openai extra")
def test_sdk_timestamps(tmp_path, monkeypatch):
    import httpx
    import openai

    monkeypatch.setattr("core.storage.temp_dir", lambda: str(tmp_path))
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))

    with _RunningServer(tmp_path, token="local-test") as srv:
        url = f"http://127.0.0.1:{srv.port}/v1/"

        def guard(request):
            if request.url != httpx.URL(url + "audio/transcriptions"):
                raise AssertionError("Unexpected SDK destination")

        with httpx.Client(trust_env=False, event_hooks={"request": [guard]}) as http:
            client = openai.OpenAI(base_url=url, api_key="local-test", max_retries=0,
                                   http_client=http, timeout=10)
            args = dict(model="whisper-1", file=("clip.wav", audio.getvalue(), "audio/wav"),
                        response_format="verbose_json")
            with pytest.raises(openai.AuthenticationError):
                client.with_options(api_key="wrong").audio.transcriptions.create(**args)
            api = client.audio.transcriptions
            for value, key, omitted in (("word", "words", "segments"), ("segment", "segments", "words")):
                raw = api.with_raw_response.create(**args, timestamp_granularities=[value])
                assert omitted not in raw.http_response.json()
                result = raw.parse()
                assert result.text == "Hello world" and getattr(result, key)
            both = api.create(**args, timestamp_granularities=["word", "segment"])
            assert both.words and both.segments
            with pytest.raises(openai.BadRequestError) as error:
                api.create(**args, timestamp_granularities=["invalid"])
            assert error.value.param == "timestamp_granularities[]"
            _assert_uploads_removed(tmp_path)
