"""When the paired computer is only switched off or asleep, the message tells the user to
pair again with a new code. The pairing is fine; only the connection is missing."""
import io

import pytest

from core.backends import lan_speech


def _message(monkeypatch, failure):
    def request(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(lan_speech, "_request", request)
    monkeypatch.setattr(lan_speech, "_resolve", lambda *_a: [])
    monkeypatch.setattr(lan_speech.distribution, "is_store_build", lambda: False)
    code = "wts1:192.168.1.5:8766:" + "a" * 64 + ":" + "b" * 64
    options = dict(model="tiny", language="en", translate=False, words=False)
    with pytest.raises(lan_speech.Refused) as error:
        lan_speech.send(code, options, io.BytesIO(bytes(32044)), 32044, lambda: False,
                        lambda _n: None, name="DESKTOP")
    return str(error.value)


def test_an_unreachable_computer_is_reported_as_a_connection_problem(monkeypatch):
    # Control: a computer that answers with another certificate does need a new code.
    wrong = _message(monkeypatch, lan_speech._WrongPeer("changed"))
    assert wrong == "Pair again with a new code from Phone access."
    told = _message(monkeypatch, ConnectionRefusedError())
    assert "connection" in told.lower(), f"the user is told: {told}"
