"""Starting the app again shows the window that is already open (Windows and Linux).

Every open window listens on a loopback port. ``running-<port>.json`` in the data folder names the
port, a secret and the copy of the program it is. A second start sends its files to the newest
window that answers and ends. Whatever goes wrong (nobody listens, a stuck or closing app, another profile,
folder or X display) means a normal start: a second window is better than none.

macOS does this itself. ``--second-copy`` opens another window on purpose.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from ._threads import safe_thread
from .config import user_data_dir
from .paths import resource_base

SECOND_COPY_FLAG = "--second-copy"
_ANSWER_S = 3.0  # how long the open window may take before the second start opens its own
_NOBODY_S = 0.5  # an open port accepts at once; Windows tries a closed one for two seconds
_LONGEST = 1_000_000

#: False in a copy opened with SECOND_COPY_FLAG: the first one keeps answering.
answers = True


def _identity() -> dict[str, str]:
    """An installed app, a portable copy and a source checkout share one profile, but not one window."""
    return {"program": os.path.realpath(os.environ.get("APPIMAGE") or resource_base()),
            "display": os.environ.get("DISPLAY", "")}


def hand_over(paths: list[str]) -> bool:
    """True when an open window has taken *paths* (or was only shown): this process can end."""
    if sys.platform not in ("win32", "linux"):
        return False
    try:
        files = sorted(Path(user_data_dir()).glob("running-*.json"), key=os.path.getmtime, reverse=True)
    except OSError:
        return False
    return any(_ask(file, paths) for file in files)


def _ask(file: Path, paths: list[str]) -> bool:
    try:
        there = json.loads(file.read_text(encoding="utf-8"))
        if {key: there[key] for key in ("program", "display")} != _identity():
            return False
        request = {"secret": there["secret"], "paths": [os.path.abspath(path) for path in paths]}
        try:
            link = socket.create_connection(("127.0.0.1", int(there["port"])), timeout=_NOBODY_S)
        except (ConnectionRefusedError, TimeoutError):
            file.unlink()  # its window ended without stop(): a crash or a power cut
            return False
        with link:
            link.settimeout(_ANSWER_S + 2)
            if sys.platform == "win32":  # only the program the person just started may do this
                import ctypes
                ctypes.windll.user32.AllowSetForegroundWindow(int(there["pid"]))
            link.sendall(json.dumps(request).encode("ascii") + b"\n")
            with link.makefile("rb") as answer:
                return answer.readline(16) == b"shown\n"
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return False


def listen(show: Callable[[list[str]], None], post: Callable[[Callable[[], None]], None],
           closing: Callable[[], bool]) -> Callable[[], None]:
    """Answer second starts: ``post`` runs ``show(paths)`` on the window's thread.
    Returns the function that ends it."""
    if not answers or sys.platform not in ("win32", "linux"):
        return lambda: None
    secret = secrets.token_hex(16)
    try:
        server = socket.create_server(("127.0.0.1", 0))
    except OSError:
        return lambda: None
    port = server.getsockname()[1]
    path = os.path.join(user_data_dir(), f"running-{port}.json")
    own = json.dumps({**_identity(), "port": port, "secret": secret, "pid": os.getpid()})
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = f"{path}.{os.getpid()}.tmp"
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            file.write(own)
        os.replace(temporary, path)
    except OSError:
        server.close()
        return lambda: None

    def answer(link: socket.socket) -> None:
        with link:
            link.settimeout(2.0)
            with link.makefile("rb") as lines:
                request = json.loads(lines.readline(_LONGEST))
            if not hmac.compare_digest(str(request["secret"]).encode(), secret.encode()):
                return
            paths = [str(item) for item in request["paths"]]
            # One of the two takes it: the window, or this thread when the window did not answer in
            # time. Else the files would open here and in the second copy.
            turn = threading.Lock()
            taken = threading.Event()

            def take() -> None:
                if not closing() and turn.acquire(blocking=False):
                    taken.set()
                    show(paths)

            post(take)
            if taken.wait(_ANSWER_S) or not turn.acquire(blocking=False):
                link.sendall(b"shown\n")

    def serve() -> None:
        while True:
            try:
                link, _address = server.accept()
            except OSError:
                return  # stop() closed it
            try:
                answer(link)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue  # not a second start of this app

    def stop() -> None:
        server.close()
        try:
            os.remove(path)
        except OSError:
            pass

    safe_thread(serve, name="second-start")
    return stop
