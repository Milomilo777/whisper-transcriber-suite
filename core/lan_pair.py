"""Private desktop trust, separate from web passwords and shared settings."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import re
import secrets
import socket
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from core import distribution, offline
from core.backends import lan_speech as lan
from core.config import user_data_dir


def private(host: str) -> bool:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in ipaddress.IPv4Network(net)
               for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def computer_name() -> str:
    return re.sub(r"[^\w.-]", "-", socket.gethostname())[:48] or "PC"


def _name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[\w.-]{1,48}", value):
        raise ValueError
    return value


def _model(slug: str) -> str:
    from core.model_manager import MODEL_REGISTRY
    if slug not in MODEL_REGISTRY or MODEL_REGISTRY[slug].get("language"):
        raise ValueError
    return slug


class ModelSelectionError(ValueError):
    """The installed weights cannot be identified by the speech decoder."""


def matches_model(selected: object, path: str, entry: dict[str, Any]) -> bool:
    from core.hub import model_folder_for
    name = entry["name"]
    return (isinstance(selected, dict)
            and all(selected.get(k) == v for k, v in entry.items())
            and Path(path).name in (name, model_folder_for(".", name).name))


def selected_model() -> str:
    from core.config import load_config
    from core.hub import model_weights_present
    from core.model_manager import resolve_model_entry
    cfg = load_config(fetch_online=False)
    if cfg.get("transcribe_backend") != "faster_whisper" or not model_weights_present(cfg.get("model_path")):
        raise ValueError
    slug = _model(cfg["whisper_model"])
    entry = resolve_model_entry(slug)
    if not entry or not matches_model(cfg.get("model"), str(cfg["model_path"]), entry):
        raise ModelSelectionError
    return slug


def _read(role: str) -> dict[str, Any]:
    try:
        data = json.loads((user_data_dir() / role).read_text("ascii"), object_pairs_hook=lan.unique_fields)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _save(role: str, data: dict[str, Any]) -> None:
    from core.server.tls import _write_atomic
    _write_atomic(user_data_dir() / role, json.dumps(data), 0o600)


@dataclass(frozen=True, repr=False)
class Target:
    code: str = ""
    name: str = ""
    model: str = ""
    selected: bool = False


def destination() -> Target:
    data = _read("speech-target")
    try:
        lan.parse_code(data["code"])
        return Target(data["code"], _name(data["name"]), _model(data["model"]), data["selected"] is True)
    except (KeyError, TypeError, ValueError):
        return Target()


def save_target(target: Target, selected: bool) -> None:
    _save("speech-target", dict(asdict(target), selected=selected) if target.code else {})


def refresh_target(code: str, address: str, model: str) -> Target | None:
    """A late worker update must never restore a forgotten or replaced grant."""
    current = destination()
    if not code or current.code != code or not private(address):
        return None
    peer = lan.parse_code(code)
    updated = Target(f"wts1:{address}:{peer.port}:{peer.pin}:{peer.key}",
                     current.name, _model(model), current.selected)
    if current == updated:
        return None
    save_target(updated, current.selected)
    return updated


def unpack(invite: str) -> lan.Peer:
    if not re.fullmatch(r"[A-Za-z0-9_-]{94}", invite):
        raise ValueError
    raw = base64.urlsafe_b64decode(invite + "==")
    host = ipaddress.IPv4Address(raw[:4])
    port = int.from_bytes(raw[4:6], "big")
    return lan.parse_code(f"wts1:{host}:{port}:{raw[6:38].hex()}:{raw[38:].hex()}")


def _control(peer: lan.Peer, **options: str) -> dict[str, Any]:
    if distribution.is_store_build():
        raise ValueError
    return lan._request(peer, options, io.BytesIO(), 0, "", lambda: False, lambda n: None)


def preview(invite: str) -> tuple[str, str]:
    result = _control(unpack(invite), action="preview")
    return _name(result["name"]), _model(result["model"])


def connect(invite: str, name: str, model: str) -> None:
    peer = unpack(invite)
    result = _control(peer, action="connect", client=computer_name(), name=_name(name), model=_model(model))
    code = f"wts1:{peer.host}:{peer.port}:{peer.pin}:{result['key']}"
    lan.parse_code(code)
    save_target(Target(code, name, model), True)


def disconnect(target: Target) -> None:
    try:
        if _control(lan.parse_code(target.code), action="forget") != {"forgotten": True}:
            raise ValueError
    finally:
        (user_data_dir() / "speech-target").unlink(missing_ok=True)


class Sharing:
    """One-use invitation. Only the verifier of the issued key survives a restart."""

    def __init__(self, busy: Callable[[], bool], web_running: Callable[[], bool] = lambda: False) -> None:
        self.busy = busy
        self.web_running = web_running
        self.lock = threading.RLock()
        self.handle: Any = None
        self.server: Any = None
        self.invite = ""
        self.host = ""
        state = _read("speech-access")
        self.enabled = state.get("enabled") is True
        self.port = state.get("port", 8766)
        self.name = self.pin = self.verifier = ""
        try:
            if type(self.port) is not int or not 1024 <= self.port <= 65535:
                self.enabled, self.port = False, 8766
            if re.fullmatch("[a-f0-9]{64}", state["pin"]) and re.fullmatch("[a-f0-9]{64}", state["verifier"]):
                self.name = _name(state["name"])
                self.pin, self.verifier = state["pin"], state["verifier"]
        except (KeyError, TypeError, ValueError):
            pass

    def _persist(self) -> None:
        _save("speech-access", dict(enabled=self.enabled, port=self.port, pin=self.pin,
                                    name=self.name, verifier=self.verifier))

    def start(self) -> None:
        from core.phone_link import primary_lan_ip
        from core.server import ServerHandle
        offline.require_online("Speech server")
        host = primary_lan_ip()
        if not private(host) or distribution.is_store_build():
            raise ValueError
        selected_model()
        handle = ServerHandle(load_model=False, allow_model_download=False)
        with self.lock:
            if self.handle:
                raise RuntimeError
            self.handle = handle
        try:
            # A paired laptop knows only this port, including after a DHCP change.
            handle.start(host, self.port, secrets.token_hex(32), auto_port=not self.name,
                         https=True, speech_access=self)
            with self.lock:
                if self.handle is not handle:
                    raise RuntimeError
                self.attach(handle._server, host)
        except Exception:
            self.close()
            raise

    def attach(self, server: Any, host: str) -> None:
        self.host, self.server, self.port = host, server, server.server_port
        if self.pin != server.lan_pin:
            self.name = self.verifier = ""
        self.pin, self.enabled = server.lan_pin, True
        self._persist()
        if not self.name:
            self.new_code()

    def new_code(self) -> None:
        with self.lock:
            raw = (ipaddress.IPv4Address(self.host).packed + self.port.to_bytes(2, "big")
                   + bytes.fromhex(self.pin) + secrets.token_bytes(32))
            self.invite = base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def active(self) -> bool:
        server = self.server
        return bool(server and server.manager.lan_active())

    def close(self, *, disable: bool = False) -> None:
        with self.lock:
            handle, self.handle = self.handle, None
            self.invite = ""
            if self.server:
                self.server.manager.cancel_lan()
                self.server = None
        try:
            if disable:
                self.enabled = False
                try:
                    self._persist()
                except OSError:
                    # A failed preference write must not reactivate the
                    # listener on restart. Drop the saved grant instead.
                    self.forget()
                    raise
        finally:
            if handle:
                handle.stop()

    def forget(self) -> None:
        with self.lock:
            if self.server:
                self.server.manager.cancel_lan()
            self.name = self.verifier = self.invite = ""
            # Remove the previous grant before issuing a replacement, even
            # when a full disk means no new state can be written.
            (user_data_dir() / "speech-access").unlink(missing_ok=True)

    def check(self, key: str, *, revoke: bool = False) -> None:
        with self.lock:
            if not self.server or not hmac.compare_digest(self.verifier, hashlib.sha256(key.encode()).hexdigest()):
                raise PermissionError
            if offline.is_offline() or (not revoke and self.busy()):
                raise RuntimeError

    def exchange(self, key: str, options: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            if options == {"action": "forget"}:
                self.check(key, revoke=True)
                self.forget()
                return {"forgotten": True}
            if (not self.server or offline.is_offline() or not self.invite
                    or not hmac.compare_digest(unpack(self.invite).key, key)):
                raise PermissionError
            identity = dict(name=computer_name(), model=selected_model())
            if options == {"action": "preview"}:
                return identity
            client = _name(options["client"])
            if options != dict(identity, action="connect", client=client):
                raise ValueError
            self.forget()
            issued = secrets.token_hex(32)
            self.verifier = hashlib.sha256(issued.encode()).hexdigest()
            self.name = client
            try:
                self._persist()
            except OSError:
                self.name = self.verifier = ""
                raise
            return {"key": issued}
