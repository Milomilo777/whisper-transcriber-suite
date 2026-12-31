"""Pairing state in isolated profiles. No network, model load or real secrets."""
import pytest
from types import SimpleNamespace
from contextlib import ExitStack
from unittest.mock import patch

with ExitStack() as stack:
    for target in ("socket.socket.connect", "socket.create_connection", "urllib.request.urlopen",
                   "subprocess.Popen", "secrets.token_urlsafe", "secrets.token_hex"):
        stack.enter_context(patch(target, side_effect=AssertionError("unexpected external access")))
    from core import lan_pair as pair
    from core.backends import lan_speech as lan


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(pair, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(pair, "computer_name", lambda: "Office")
    monkeypatch.setattr(pair, "selected_model", lambda: "tiny")
    monkeypatch.setattr(pair.offline, "is_offline", lambda: False)
    manager = SimpleNamespace(cancel_lan=lambda: True, lan_active=lambda: False)
    server = SimpleNamespace(lan_pin="a"*64, server_port=8770, manager=manager)
    sharing = pair.Sharing(lambda: False)
    sharing.attach(server, "192.168.1.2")

    def request(peer, options, *args):
        assert peer.pin == server.lan_pin
        return sharing.exchange(peer.key, options)

    monkeypatch.setattr(lan, "_request", request)
    return sharing, server


def test_restart_forget(home):
    sharing, server = home
    invite = sharing.invite
    name, model = pair.preview(invite)
    assert (name, model) == ("Office", "tiny")
    pair.connect(invite, name, model)
    target = pair.destination()
    assert target.selected and target.name == sharing.name == name
    assert target.model == model and target.code not in repr(target)
    pair.save_target(target, False)
    assert not pair.destination().selected
    key = lan.parse_code(target.code).key
    assert key != pair.unpack(invite).key
    with pytest.raises(PermissionError):
        pair.preview(invite)
    again = pair.Sharing(lambda: False)
    assert again.enabled and again.name == name
    again.attach(server, "192.168.1.3")
    again.check(key)
    again.forget()
    for state in (again, pair.Sharing(lambda: False)):
        with pytest.raises(PermissionError):
            state.check(key)
    assert not pair.Sharing(lambda: False).name


def test_laptop_forget(home):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    target = pair.destination()
    pair.disconnect(target)
    assert not pair.destination().code and not pair.Sharing(lambda: False).name
    with pytest.raises(PermissionError):
        sharing.check(lan.parse_code(target.code).key)


def test_certificate_replacement(home):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    server.lan_pin = "c"*64
    replacement = pair.Sharing(lambda: False)
    replacement.attach(server, "192.168.1.2")
    assert not replacement.name
    with pytest.raises(PermissionError):
        replacement.check(lan.parse_code(pair.destination().code).key)


@pytest.mark.parametrize("invalid", ["192.0.2.5", "127.0.0.1", "169.254.1.1", "::1", "8.8.8.8"])
def test_private_only(invalid):
    assert pair.private("10.0.0.1") and not pair.private(invalid)


def test_busy_and_offline(home, monkeypatch):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    key = lan.parse_code(pair.destination().code).key
    sharing.check(key)
    sharing.busy = lambda: True
    with pytest.raises(RuntimeError):
        sharing.check(key)
    sharing.busy = lambda: False
    monkeypatch.setattr(pair.offline, "is_offline", lambda: True)
    with pytest.raises(RuntimeError):
        sharing.check(key)


def test_changed_identity(home):
    sharing, server = home
    with pytest.raises(ValueError):
        pair.connect(sharing.invite, "Other", "tiny")
    assert not pair.destination().code



def test_forget_with_full_disk(home, monkeypatch):
    from core.server import tls
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    target = pair.destination()

    def full(*args):
        raise OSError("disk full")

    monkeypatch.setattr(tls, "_write_atomic", full)
    pair.disconnect(target)
    assert not pair.destination().code and not pair.Sharing(lambda: False).name
    with pytest.raises(PermissionError):
        sharing.check(lan.parse_code(target.code).key)


def test_closed_server_rejects_copy(home):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    key = lan.parse_code(pair.destination().code).key
    sharing.close(disable=True)
    assert not pair.Sharing(lambda: False).enabled
    with pytest.raises(PermissionError):
        sharing.check(key)


def test_damaged_profile(tmp_path, home):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    assert pair.destination().selected
    (tmp_path / "speech-target").write_text('{"code":')
    assert not pair.destination().selected


def test_disk_full_while_disabling(home, monkeypatch):
    from core.server import tls
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")

    def full(*args):
        raise OSError("no space")

    monkeypatch.setattr(tls, "_write_atomic", full)
    with pytest.raises(OSError):
        sharing.close(disable=True)
    assert not pair.Sharing(lambda: False).enabled
    assert sharing.server is None


def test_new_code_after_address_change(home):
    sharing, server = home
    pair.connect(sharing.invite, "Office", "tiny")
    old = pair.destination()
    sharing.close()
    again = pair.Sharing(lambda: False)
    again.attach(server, "192.168.1.4")
    again.new_code()
    assert pair.unpack(again.invite).host == "192.168.1.4"
    again.exchange(pair.unpack(again.invite).key, dict(action="connect", client="Office",
                                                      name="Office", model="tiny"))
    with pytest.raises(PermissionError):
        again.check(lan.parse_code(old.code).key)


@pytest.mark.parametrize("name", ["", "x\r\nX:1", "a" * 49, "\u202eabc", "<script>"])
def test_invalid_peer_name(name):
    assert pair._name("Office-2") == "Office-2"
    with pytest.raises(ValueError):
        pair._name(name)


def test_bad_code(home):
    sharing, server = home
    invite = sharing.invite
    assert pair.unpack(invite).host == sharing.host
    for bad in [invite + "a", invite[:-1], "!" + invite[1:]]:
        with pytest.raises(ValueError):
            pair.unpack(bad)
    sharing.new_code()
    with pytest.raises(PermissionError):
        pair.preview(invite)


def test_listener_only_accepts_home_sources(home):
    from core.server.httpd import JobHTTPServer
    server = SimpleNamespace(speech_access=home[0])
    assert JobHTTPServer.verify_request(server, None, ("192.168.1.3", 12000))
    assert not JobHTTPServer.verify_request(server, None, ("203.0.113.1", 12000))


@pytest.mark.parametrize("folder", ["tiny", "custom", "\u0645\u06cc\u200c\u0631\u0648\u0645", "\u4e2d\u6587"])
def test_sharing_rejects_folder_decoder_will_refuse(monkeypatch, folder):
    from core import config, hub
    from core.model_manager import resolve_model_entry
    cfg = dict(transcribe_backend="faster_whisper", whisper_model="tiny",
               model=resolve_model_entry("tiny"), model_path="models/" + folder)
    monkeypatch.setattr(config, "load_config", lambda **kw: cfg)
    monkeypatch.setattr(hub, "model_weights_present", lambda path: True)
    with pytest.raises(pair.ModelSelectionError):
        pair.selected_model()


@pytest.mark.parametrize("folder", ["faster-whisper-tiny", "models--Systran--faster-whisper-tiny"])
def test_sharing_accepts_both_installed_layouts(monkeypatch, folder):
    from core import config, hub
    from core.model_manager import resolve_model_entry
    cfg = dict(transcribe_backend="faster_whisper", whisper_model="tiny",
               model=resolve_model_entry("tiny"), model_path="models/" + folder)
    monkeypatch.setattr(config, "load_config", lambda **kw: cfg)
    monkeypatch.setattr(hub, "model_weights_present", lambda path: True)
    assert pair.selected_model() == "tiny"


def test_sharing_rejects_mismatched_model_metadata(monkeypatch):
    from core import config, hub
    cfg = dict(transcribe_backend="faster_whisper", whisper_model="tiny", model_path="models/faster-whisper-tiny",
               model={"name": "faster-whisper-tiny", "hf_repo": "other/custom"})
    monkeypatch.setattr(config, "load_config", lambda **kw: cfg)
    monkeypatch.setattr(hub, "model_weights_present", lambda path: True)
    with pytest.raises(pair.ModelSelectionError):
        pair.selected_model()
