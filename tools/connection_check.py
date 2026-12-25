"""Record every connection a Windows build opens to another computer (release check).

  python tools/connection_check.py BUILD --media speech.mp3 --hub-folder MODELS [--work-offline]
  python tools/connection_check.py --self-test

BUILD is an unpacked Portable ZIP, an installed app folder or a source tree. The app starts with an
own empty profile (usage statistics and the update check off, `--update-check` turns the latter on),
is left alone for `--start` seconds, transcribes a copy of `--media` that is put into its watched
folder, and is left alone again for `--idle` seconds. Use the window during that time to include
Live or speaker labels. It works without administrator rights and needs `psutil`.

Exit code 0: nothing wrong. 1: a connection to another computer, or a UDP socket that can reach one, while
Work offline was on. 2: the check itself failed (self-test, app ended early, no transcript); it then proves nothing.

How it looks: all processes the build starts are held in one Windows job object, also those whose
parent has ended, and the system's TCP table is read many times a second. "Another computer" is any
address that is not loopback, this computer's own network address included. Every run begins with the
self-test.

What it cannot see: where UDP packets go (Windows names only the local port, so HTTP/3 and own DNS
queries show as "UDP socket"), a TCP connection that opens and closes between two looks (the longest
gap is printed), and work done for the app by another program, such as a Windows service, the web
browser or a proxy on this computer. Name lookups go through a Windows service; new names in its cache are
listed, but they belong to the whole computer. Only a packet capture sees everything.
"""
from __future__ import annotations

import argparse
import ctypes
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

import psutil

POLL_SECONDS = 0.01
_SUSPENDED, _NO_WINDOW = 0x4, 0x08000000


def is_outside(address: str) -> bool:
    """Whether an address of the TCP table is another computer (or this one's network address)."""
    ip = ipaddress.ip_address(address.partition("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not (ip.is_loopback or ip.is_unspecified)


class _JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only ``flags`` is set."""
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("working_set", ctypes.c_size_t * 2),
                ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD * 2),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


class ProcessTree:
    """A command and everything it starts, held in a job object: none of it outlives this process."""

    def __init__(self, command: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None) -> None:
        k32 = self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
        self._job = k32.CreateJobObjectW(None, None)
        if not self._job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _JobLimits(flags=0x2000)  # kill on close, also when this check is stopped half way
        if not k32.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Suspended: it must not start a child before it is in the job.
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        creationflags=_SUSPENDED | _NO_WINDOW)
        handle = wintypes.HANDLE(int(self.process._handle))  # type: ignore[attr-defined]
        if not k32.AssignProcessToJobObject(self._job, handle):
            error = ctypes.WinError(ctypes.get_last_error())
            self.process.kill()
            raise error
        ctypes.WinDLL("ntdll").NtResumeProcess(handle)

    def pids(self) -> set[int]:
        room = 1024

        class _List(ctypes.Structure):
            _fields_ = [("assigned", wintypes.DWORD), ("listed", wintypes.DWORD), ("pids", ctypes.c_size_t * room)]

        found = _List()
        if not self._k32.QueryInformationJobObject(self._job, 3, ctypes.byref(found), ctypes.sizeof(found), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return set(found.pids[:found.listed])

    def close(self) -> None:
        job, self._job = self._job, None
        if job:
            self._k32.TerminateJobObject(job, 1)
            self._k32.CloseHandle(job)
            self.process.wait(30)


class Recorder:
    """Reads the connection table in its own thread and keeps what belongs to ``pids()``."""

    def __init__(self, pids: Callable[[], set[int]]) -> None:
        self.phase = "start"
        # (process, protocol, address, port) -> {"phases", "states", "first", "pid"}
        self.rows: dict[tuple[str, str, str, int], dict[str, Any]] = {}
        self.looks = 0
        self.longest_gap = 0.0
        self.error: BaseException | None = None
        self._pids, self._names = pids, {}  # type: ignore[var-annotated]
        self._began = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="connection-recorder", daemon=True)
        self._thread.start()

    def _name(self, pid: int) -> str:
        if pid not in self._names:
            try:
                self._names[pid] = psutil.Process(pid).name()
            except psutil.Error:
                return "(ended)"
        return self._names[pid]

    def _run(self) -> None:
        try:
            last, before = time.monotonic(), set()  # type: ignore[var-annotated]
            while not self._stop.wait(POLL_SECONDS):
                table = psutil.net_connections("inet")
                pids = self._pids()
                now = time.monotonic()
                self.longest_gap, last = max(self.longest_gap, now - last), now
                self.looks += 1
                for row in table:
                    # `before`: a process can end between the two reads.
                    if row.pid in pids or row.pid in before:
                        self._keep(row, now)
                before = pids
        except BaseException as e:  # noqa: BLE001 - a dead recorder must not read as "no connections"
            self.error = e

    def _keep(self, row: Any, now: float) -> None:
        if row.type == socket.SOCK_DGRAM:
            key = (self._name(row.pid), "udp", row.laddr.ip, 0)
        elif row.raddr:
            key = (self._name(row.pid), "tcp", row.raddr.ip, row.raddr.port)
        else:
            return  # a listener
        kept = self.rows.setdefault(key, {"phases": [], "states": [], "first": now - self._began, "pid": row.pid})
        for field, value in (("phases", self.phase), ("states", row.status)):
            if value not in kept[field]:
                kept[field].append(value)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(30)
        if self.error is not None:
            raise RuntimeError(f"the recorder stopped: {self.error!r}") from self.error

    def outside(self) -> dict[tuple[str, str, str, int], dict[str, Any]]:
        return {k: v for k, v in self.rows.items() if k[1] == "tcp" and is_outside(k[2])}

    def udp(self) -> dict[tuple[str, str, str, int], dict[str, Any]]:
        """UDP sockets not bound to loopback; where they send to is unknown."""
        return {k: v for k, v in self.rows.items()
                if k[1] == "udp" and (ipaddress.ip_address(k[2].partition("%")[0]).is_unspecified or is_outside(k[2]))}


def _network_address() -> str:
    adapters = psutil.net_if_stats()
    for adapter, addresses in psutil.net_if_addrs().items():
        for a in addresses:
            # An adapter that is off, or has only a 169.254 address, refuses at once and leaves no trace.
            if (a.family == socket.AF_INET and adapter in adapters and adapters[adapter].isup
                    and is_outside(a.address) and not ipaddress.ip_address(a.address).is_link_local):
                return a.address
    return ""


# A process that starts this and ends at once: the recorder has to follow the orphan.
_PARENT = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', *sys.argv[1:]], creationflags=0x08000000)"
_CHILD = """
import socket, sys, time
time.sleep(0.5)
inside = socket.create_connection(("127.0.0.1", int(sys.argv[2])))
time.sleep(0.1)
inside.close()
s = socket.socket(); s.settimeout(1)
try: s.connect((sys.argv[1], int(sys.argv[3])))
except OSError: pass
"""


def self_test() -> list[str]:
    """What the recorder got wrong about connections that are known; [] when it works.

    Nothing leaves the computer: the "outside" connection goes to a closed port of its own network address.
    """
    address = _network_address()
    if not address:
        return ["this computer has no network address to test with"]
    with socket.create_server(("127.0.0.1", 0)) as server, socket.create_server(("127.0.0.1", 0)) as other:
        inside, closed = server.getsockname()[1], other.getsockname()[1]
        other.close()
        tree = ProcessTree([sys.executable, "-c", _PARENT, _CHILD, address, str(inside), str(closed)])
        try:
            recorder = Recorder(tree.pids)
            # The same connections by this process, which is not part of the tree.
            with socket.create_connection(server.getsockname()):
                end = time.monotonic() + 30
                while time.monotonic() < end and (tree.pids() or recorder.looks < 20):
                    time.sleep(0.05)
            recorder.stop()
            seen_pids = {row["pid"] for row in recorder.rows.values()}
        finally:
            tree.close()
    problems = []
    if [k[2:] for k in recorder.outside()] != [(address, closed)]:
        problems.append(f"expected one outside connection to {address}:{closed}, recorded {list(recorder.outside())}")
    if not any(k[1:] == ("tcp", "127.0.0.1", inside) for k in recorder.rows):
        problems.append("a connection of 0.1 s inside this computer was not seen")
    if os.getpid() in seen_pids:
        problems.append("a connection of another program was recorded")
    return problems


def _dns_names() -> dict[str, set[str]]:
    """Name -> addresses in the cache of the Windows DNS service (the whole computer)."""
    script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "Get-DnsClientCache -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Entry)`t$($_.Data)\" }")
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=60, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return {}
    names: dict[str, set[str]] = {}
    for line in done.stdout.splitlines():
        name, _tab, data = line.partition("\t")
        if name:
            names.setdefault(name.lower(), set()).add(data.strip())
    return names


def _command(build: Path) -> list[str]:
    bundled = build / "python" / "pythonw.exe"
    if not (build / "gui.py").is_file():
        raise SystemExit(f"error: no gui.py in {build}")
    return [str(bundled if bundled.is_file() else Path(sys.executable)), "-E", str(build / "gui.py")]


def _wait(seconds: float, tree: ProcessTree, recorder: Recorder, done: Callable[[], bool] = lambda: False) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if recorder.error is not None:
            recorder.stop()  # raises
        if not tree.pids():
            raise RuntimeError("the app ended by itself")
        if done():
            return True
        time.sleep(0.25)
    return False


def check(args: argparse.Namespace, folder: Path) -> tuple[Recorder, dict[str, set[str]], set[str]]:
    """Run the three phases with a profile inside ``folder``: the record, every name in the DNS cache
    before or after with its addresses, and the names that are new."""
    watched, settings = folder / "watched", folder / "profile" / "config" / "config.json"
    watched.mkdir()
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "telemetry_opt_in": False, "update_check_enabled": args.update_check, "work_offline": args.work_offline,
        "quick_start_done": True, "whisper_model": args.model,
        "model": {"name": f"faster-whisper-{args.model}", "hf_repo": f"Systran/faster-whisper-{args.model}"},
        "output_formats": ["txt"],
        "watched_folder": str(watched), "watched_folder_enabled": True,
        **({"hub_folder": str(Path(args.hub_folder).resolve())} if args.hub_folder else {}),
    }), encoding="utf-8")
    known = _dns_names()
    build = Path(args.build).resolve()
    tree = ProcessTree(_command(build), cwd=str(build),
                       env={**os.environ, "WTS_PROFILE_DIR": str(folder / "profile")})
    try:
        recorder = Recorder(tree.pids)
        print(f"start: {args.start:.0f} s", flush=True)
        _wait(args.start, tree, recorder)
        recorder.phase = "transcription"
        print("transcription", flush=True)
        media = Path(args.media)
        shutil.copyfile(media, watched / media.name)
        text = watched / f"{media.stem}.txt"
        if not _wait(args.transcription, tree, recorder, lambda: text.is_file() and text.stat().st_size > 0):
            log = folder / "profile" / "logs" / "app.log"
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:] if log.is_file() else []
            raise RuntimeError("no transcript was made\n" + "\n".join(tail))
        recorder.phase = "idle"
        print(f"idle: {args.idle:.0f} s", flush=True)
        _wait(args.idle, tree, recorder)
        recorder.stop()
    finally:
        tree.close()
    after = _dns_names()
    return recorder, {name: known.get(name, set()) | after.get(name, set()) for name in {*known, *after}}, (
        after.keys() - known.keys())


def report(recorder: Recorder, names: dict[str, set[str]], new: set[str]) -> None:
    print(f"\n{recorder.looks} looks at the TCP table, the longest gap {recorder.longest_gap * 1000:.0f} ms")
    outside = recorder.outside()
    print(f"Connections to another computer: {len(outside)}")
    for (process, _tcp, ip, port), row in sorted(outside.items(), key=lambda item: item[1]["first"]):
        called = ", ".join(sorted(name for name, ips in names.items() if ip in ips)) or "name unknown"
        print(f"  {row['first']:6.1f} s  {process} (first pid {row['pid']}) -> {ip}:{port} [{called}]  "
              f"{'+'.join(row['phases'])}  {', '.join(row['states'])}")
    udp = recorder.udp()
    print(f"UDP sockets that can reach another computer (where they send to is unknown): {len(udp)}")
    for (process, _udp, ip, _port), row in udp.items():
        print(f"  {row['first']:6.1f} s  {process} (first pid {row['pid']}) on {ip}  {'+'.join(row['phases'])}")
    print(f"New names in the DNS cache of the whole computer: {', '.join(sorted(new)) or 'none'}")
    if proxies := urllib.request.getproxies():
        print(f"Note: a proxy is set ({', '.join(sorted(proxies))}); on this computer it would hide the real addresses")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("build", nargs="?", help="folder with gui.py")
    parser.add_argument("--self-test", action="store_true", help="only check that known connections are caught")
    parser.add_argument("--media", help="audio or video file with speech")
    parser.add_argument("--hub-folder",
                        help="model folder of an installed app (Cache\\models); without it the app downloads the model")
    parser.add_argument("--model", choices=("tiny", "base", "small"), default="tiny")
    parser.add_argument("--work-offline", action="store_true", help="switch Work offline on")
    parser.add_argument("--update-check", action="store_true", help="leave the update check on")
    parser.add_argument("--start", type=float, default=60, help="seconds after the start (%(default)s)")
    parser.add_argument("--transcription", type=float, default=900, help="longest wait for it (%(default)s)")
    parser.add_argument("--idle", type=float, default=120, help="seconds after it (%(default)s)")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        print("error: this check runs on Windows only", file=sys.stderr)
        return 2
    if not args.self_test and not (args.build and args.media and os.path.isfile(args.media)):
        parser.error("BUILD and --media FILE are needed (or --self-test)")
    weights = Path(args.hub_folder or "", f"models--Systran--faster-whisper-{args.model}", "model.bin")
    if args.hub_folder and not weights.is_file():
        parser.error(f"the model is not there: {weights}")
    problems = self_test()
    print("self-test: " + ("; ".join(problems) or "known connections are caught"), flush=True)
    if problems or args.self_test:
        return 2 if problems else 0
    with tempfile.TemporaryDirectory(prefix="wts-connections-", ignore_cleanup_errors=True) as folder:
        try:
            recorder, names, new = check(args, Path(folder))
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    report(recorder, names, new)
    return 1 if args.work_offline and (recorder.outside() or recorder.udp()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
