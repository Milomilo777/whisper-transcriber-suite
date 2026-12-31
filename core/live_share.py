"""On-demand, read-only Live captions for a trusted private IPv4 network."""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import unicodedata
from typing import Any

from .phone_link import primary_lan_ip

_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_REQUEST_SECONDS = 5.


def _private(ip: str) -> bool:
    address = ipaddress.ip_address(ip)
    return any(address in network for network in _NETWORKS)


def _addresses() -> list[str]:
    primary = primary_lan_ip()
    found = [primary] if primary and _private(primary) else []
    # Local interface discovery also works on a hotspot with no default route.
    try:
        interfaces = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        interfaces = []
    for *_, address in interfaces:
        if _private(str(address[0])):
            found.append(str(address[0]))
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        # /etc/hosts often maps the machine name only to loopback. Read each
        # interface's IPv4 address directly without sending a network packet.
        import importlib
        import struct

        ioctl = importlib.import_module("fcntl").ioctl
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            for _, name in socket.if_nameindex():
                try:
                    code = 0xC0206921 if sys.platform == "darwin" else 0x8915  # SIOCGIFADDR
                    record = ioctl(probe, code, struct.pack("256s", name.encode()))
                    ip = socket.inet_ntoa(record[20:24])
                    if _private(ip):
                        found.append(ip)
                except OSError:
                    continue
    return list(dict.fromkeys(found))


class _Reader(socketserver.StreamRequestHandler):
    server: _Server
    timeout = _REQUEST_SECONDS

    def _line(self, pending: bytearray, deadline: float) -> bytes:
        # Buffered readline can do many receives, each with a fresh timeout.
        # Keep the rest of this packet for the next header or request.
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            end = pending.find(b"\n")
            if end >= 0:
                line = bytes(pending[:end + 1])
                del pending[:end + 1]
                return line
            if len(pending) >= 2048:
                return b""
            self.connection.settimeout(remaining)
            data = self.connection.recv(2048 - len(pending))
            if not data:
                return b""
            pending.extend(data)

    def handle(self) -> None:
        pending = bytearray()
        try:
            while not self.server.closing.is_set():
                deadline = time.monotonic() + _REQUEST_SECONDS
                request = self._line(pending, deadline)
                if not request:
                    return
                match = re.fullmatch(rb"GET (/[^ ]{1,2000}) HTTP/1\.[01]\r\n", request)
                if not match:
                    break
                hosts = []
                close = request.endswith(b"1.0\r\n")
                for _ in range(48):
                    line = self._line(pending, deadline)
                    if line == b"\r\n":
                        break
                    if len(line) > 2048 or b":" not in line:
                        return
                    name, _, value = line.partition(b":")
                    if name.lower() == b"host":
                        hosts.append(value.strip())
                    if name.lower() in (b"transfer-encoding", b"content-length"):
                        return
                    if name.lower() == b"connection" and value.strip().lower() == b"close":
                        close = True
                else:
                    return
                if hosts != [self.server.host]:
                    break
                token, separator, route = match[1][1:].partition(b"/")
                if not separator or not hmac.compare_digest(token, self.server.key):
                    break
                nonce = secrets.token_urlsafe(16)
                if not route:
                    page = _OVERLAY if self.server.share.overlay else _PAGE
                    body = page.replace("NONCE", nonce).encode()
                    mime = "text/html"
                elif cursor := re.fullmatch(rb"lines\?after=([0-9]{1,10})", route):
                    body = self.server.share.read(int(cursor[1]))
                    mime = "application/json"
                else:
                    break
                self.connection.settimeout(self.timeout)
                self.wfile.write((
                    f"HTTP/1.1 200 OK\r\nContent-Type: {mime}; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                    "X-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
                    "X-Frame-Options: DENY\r\n"
                    f"Content-Security-Policy: default-src 'none'; connect-src 'self'; "
                    f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; frame-ancestors 'none'\r\n"
                    f"Connection: {'close' if close else 'keep-alive'}\r\n\r\n"
                ).encode() + body)
                self.server.share.connected.set()
                if route:
                    self.server.seen(self.client_address[0])
                if close or self.server.closing.wait(.05):
                    return
            self.wfile.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except OSError:
            pass


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 100

    def __init__(self, share: CaptionShare, address: str):
        self.share = share
        self.key = secrets.token_urlsafe(20).encode()
        self.closing = threading.Event()
        self.lock = threading.Lock()
        self.clients: dict[socket.socket, str] = {}
        self.recent: dict[str, float] = {}
        self.allow_reuse_address = share.overlay and sys.platform != "win32"
        super().__init__((address, 4456 if share.overlay else 0), _Reader)
        ip, port = self.server_address[:2]
        self.host = f"{ip}:{port}".encode()

    def seen(self, ip: str) -> None:
        with self.lock:
            if len(self.recent) >= 100 and ip not in self.recent:
                del self.recent[min(self.recent, key=self.recent.__getitem__)]
            self.recent[ip] = time.monotonic()

    def verify_request(self, request: socket.socket, client_address: Any) -> bool:
        ip = client_address[0]
        with self.lock:
            allowed = ip == "127.0.0.1" if self.share.overlay else _private(ip)
            if self.closing.is_set() or len(self.clients) >= 100 or not allowed:
                return False
            if sum(peer == ip for peer in self.clients.values()) >= 8:
                return False
            self.clients[request] = ip
            return True

    def shutdown_request(self, request: socket.socket) -> None:
        with self.lock:
            self.clients.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # No client information or request data in logs.


class CaptionShare:
    def __init__(self) -> None:
        self.overlay = False
        self._expires = 0.
        self.last_read = 0.
        self.disconnected = threading.Event()
        self.url = ""
        self.addresses: list[str] = []
        self._base = 0
        self.connected = threading.Event()
        self._server: _Server | None = None
        self._lock = threading.Lock()
        self._lines: list[tuple[str, str, str]] = []

    def readers(self) -> int:
        server = self._server
        if not server:
            return 0
        cutoff = time.monotonic() - 12
        with server.lock:
            return sum(t >= cutoff for t in server.recent.values())

    def resume(self) -> None:
        with self._lock:
            # Even an empty take has a distinct cursor range.
            self._base += len(self._lines) + 1
            self._lines.clear()

    def start_overlay(self, key: str) -> None:
        if not re.fullmatch("[a-zA-Z0-9_-]{24,64}", key):
            raise ValueError
        self.overlay = True
        self.addresses = ["127.0.0.1"]
        self._base = secrets.randbelow(1_000_000_000) + 1
        self.start("127.0.0.1", overlay_key=key)

    def start(self, address: str = "", *, overlay_key: str = "") -> None:
        if self._server is not None:
            return
        if not self.addresses:
            self.addresses = _addresses()
        for ip in self.addresses:
            if address and ip != address:
                continue
            try:
                server = _Server(self, ip)
                break
            except OSError:
                continue
        else:
            raise OSError("No usable private network address")
        self.connected.clear()
        if self.overlay:
            server.key = overlay_key.encode("ascii")
        self.url = f"http://{server.host.decode()}/{server.key.decode()}/"
        try:
            threading.Thread(target=server.serve_forever, args=(.05,), daemon=True,
                             name="live-phones").start()
        except RuntimeError:
            server.server_close()
            raise
        self._server = server

    def stop(self, *, keep_lines: bool = False) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.closing.set()
        with server.lock:
            clients = tuple(server.clients)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        server.shutdown()
        server.server_close()
        self.url = ""
        if not keep_lines:
            self.resume()

    def publish(self, text: str, language: str = "") -> None:
        strong = next((d for c in text if (d := unicodedata.bidirectional(c)) in ("L", "R", "AL")), "L")
        rtl = language.split("-")[0] in {"ar", "fa", "he", "ur", "ps", "yi", "sd"} or strong != "L"
        with self._lock:
            if self.overlay:
                self._base += len(self._lines)
                self._lines.clear()
                self._expires = time.monotonic() + 5
            self._lines.append((text, language or "und", "rtl" if rtl else "ltr"))

    def read(self, after: int) -> bytes:
        with self._lock:
            if self.overlay:
                now = time.monotonic()
                if self.last_read and now - self.last_read > 2:
                    self.disconnected.set()
                joining = after == 0 and self.last_read != 0
                self.last_read = now
                if self._lines and (self.disconnected.is_set() or now >= self._expires):
                    self._lines.clear()
                    self._base += 1
                # A new or reloaded page starts at the live edge. Other pages
                # may still need the current caption, so leave it in place.
                end = self._base + len(self._lines)
                if joining or after > end:
                    return json.dumps({"next": end, "lines": [], "reset": True}).encode()
            index = max(0, after - self._base)
            lines = self._lines[index:index + 200]
            result = {"next": self._base + index + len(lines), "lines": lines}
            if after < self._base:
                result["reset"] = True
        return json.dumps(result, ensure_ascii=False).encode()


_OVERLAY = """<!doctype html><html lang="und"><meta charset="utf-8">
<title>CC</title><style nonce="NONCE">
html,body{background:transparent;margin:0;color:white}
main{position:fixed;bottom:5%;width:100%;text-align:center;font:600 min(5vw,20vh)/1.4 system-ui;
white-space:pre-line;overflow-wrap:anywhere;unicode-bidi:plaintext}
span{background:rgba(0,0,0,.8);padding:0 .2em;box-decoration-break:clone}
</style><main><span></span></main><script nonce="NONCE">
const box=document.querySelector('span');
let after=0,timer;
async function poll(){
 const ctl=new AbortController(),timeout=setTimeout(()=>ctl.abort(),1500);
 try{
  const r=await fetch('lines?after='+after,{signal:ctl.signal,cache:'no-store'});
  if(!r.ok)throw Error();
  const data=await r.json();
  if(data.reset)box.textContent='';
  for(const [text,lang,dir] of data.lines){
   box.lang=lang;box.parentNode.dir=dir;box.textContent=text;
   clearTimeout(timer);timer=setTimeout(()=>box.textContent='',5000)
  }
  after=data.next
 }catch{box.textContent=''}
 clearTimeout(timeout);setTimeout(poll,200)
}
poll()</script></html>"""


_PAGE = """<!doctype html><html lang="und"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CC</title><style nonce="NONCE">
:root{color-scheme:dark;font:180%/1.48 system-ui;background:Canvas;color:CanvasText}
.light{color-scheme:light}body{margin:auto;max-width:38em;padding:0 .6em 1em;overflow-wrap:anywhere}
header{position:sticky;top:0;z-index:1;background:Canvas;padding:.35em 0;border-bottom:1px solid GrayText}
button{font:24px system-ui;padding:.2em .65em}p{white-space:pre-wrap;margin:.5em 0}
.lost main{opacity:.4}.lost header:after{content:"⚠";float:right}
</style><header><button>A−</button> <button>A+</button> <button>◐</button></header>
<main></main><script nonce="NONCE">
let after=0,size=180;
const root=document.documentElement, box=document.querySelector('main');
document.querySelectorAll('button').forEach((b,i)=>b.onclick=()=>{
 if(i===2)root.classList.toggle('light');
 else {size=Math.max(100,Math.min(400,size+(i?20:-20)));root.style.fontSize=size+'%'}
});
async function poll(){
 let delay=document.hidden?4000:1000;
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),5000);
 try{
  const r=await fetch('lines?after='+after,{signal:controller.signal,cache:'no-store'});
  if(r.status===404){root.classList.add('lost');clearTimeout(timer);return}
  if(!r.ok)throw Error();
  const data=await r.json(), follow=innerHeight+scrollY>=root.scrollHeight-40;
  root.classList.remove('lost');
  if(data.reset)box.textContent='';
  for(const [text,lang,dir] of data.lines){
   const p=document.createElement('p');p.lang=lang;p.dir=dir;p.textContent=text;box.append(p)
  }
  after=data.next;
  if(data.lines.length===200)delay=0;
  if(follow)scrollTo(0,root.scrollHeight)
 }catch{root.classList.add('lost');delay=2000}
 clearTimeout(timer);setTimeout(poll,delay)
}
poll()</script></html>"""
