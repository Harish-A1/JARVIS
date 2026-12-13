"""Opt-in LAN access: home-network address detection, pairing token, static UI server.

Nothing here runs unless ``[core] lan = true`` (or ``--lan``). See protocol/README.md §8.
"""

from __future__ import annotations

import functools
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger(__name__)

TOKEN_FILE = "lan_token.txt"
TOKEN_BYTES = 24  # 192 bits
_VIRTUAL = ("virtualbox", "vmware", "hyper-v", "vethernet", "wsl", "tailscale", "wireguard", "wintun",
            "tap-", "vpn", "docker", "loopback", "bluetooth")
_HOME_NETS = tuple(ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"))


# --------------------------------------------------------------------------- address detection

@dataclass(frozen=True)
class Adapter:
    name: str
    description: str
    ip: str
    has_gateway: bool = False
    metric: int = 0


def choose_lan_ip(adapters: list[Adapter]) -> str | None:
    """Best home-network IPv4: private range, not virtual/VPN, preferably on the routed adapter."""
    def rank(a: Adapter) -> tuple[bool, int, int]:
        ip = ipaddress.ip_address(a.ip)
        net = next(i for i, n in enumerate(_HOME_NETS) if ip in n)
        return (not a.has_gateway, net, a.metric)

    usable = [
        a for a in adapters
        if any(ipaddress.ip_address(a.ip) in n for n in _HOME_NETS)
        and not any(word in f"{a.name} {a.description}".lower() for word in _VIRTUAL)
    ]
    return min(usable, key=rank).ip if usable else None


_PS_ADAPTERS = (
    "Get-NetAdapter -Physical | Where-Object Status -eq 'Up' | ForEach-Object { $a = $_; "
    "$gw = @(Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue); "
    "Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object { "
    "[pscustomobject]@{ name=$a.Name; description=$a.InterfaceDescription; ip=$_.IPAddress; "
    "has_gateway=($gw.Count -gt 0); metric=[int](Get-NetIPInterface -InterfaceIndex $a.ifIndex "
    "-AddressFamily IPv4).InterfaceMetric } } } | ConvertTo-Json -Compress"
)


def list_adapters() -> list[Adapter]:
    if os.name != "nt":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("192.0.2.1", 9))  # no packet is sent; picks the routed interface
            except OSError:
                return []
            return [Adapter("default", "", s.getsockname()[0], True)]
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_ADAPTERS],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        data = json.loads(out) if out else []
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("could not list network adapters: %s", e)
        return []
    return [Adapter(**d) for d in (data if isinstance(data, list) else [data])]


def resolve_lan_host(configured: str) -> str:
    """The address to expose JARVIS on. Raises ValueError rather than exposing every interface."""
    host = configured.strip()
    if host:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError(f"[core] lan_host must be an IPv4 address, not {host!r}") from None
        if ip.version != 4 or ip.is_unspecified:
            raise ValueError("[core] lan_host must be one specific IPv4 address (not 0.0.0.0)")
        return host
    found = choose_lan_ip(list_adapters())
    if not found:
        raise ValueError("no home-network address found; set [core] lan_host in config/jarvis.local.toml")
    return found


# --------------------------------------------------------------------------- pairing token

def load_token(data_dir: str | Path, regenerate: bool = False) -> str:
    path = Path(data_dir) / TOKEN_FILE
    if not regenerate and path.is_file():
        token = path.read_text(encoding="ascii").strip()
        if len(token) >= 22:  # >= 128 bits
            return token
    token = secrets.token_urlsafe(TOKEN_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="ascii")
    return token


def token_matches(expected: str, given: object) -> bool:
    return isinstance(given, str) and hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def pairing_url(host: str, ui_port: int, token: str, ws_port: int = 8765) -> str:
    # The token travels in the fragment, which browsers never send to a server.
    extra = "" if ws_port == 8765 else f"&ws={ws_port}"
    return f"http://{host}:{ui_port}/#pair={token}{extra}"


def print_pairing(url: str, internet: bool = False) -> None:
    """The one deliberate place the token is shown (console only, never the logger)."""
    where = ("INTERNET access is ON. ANYONE who has this link can use JARVIS on this PC" if internet
             else "Phone access is ON. On a phone on the same Wi-Fi, open")
    print(f"\n  {where}:\n\n    {url}\n", flush=True)
    try:
        import segno

        segno.make(url, error="l").terminal(out=sys.stdout, border=2)
    except Exception:  # optional nicety: no segno, or a console that cannot draw it
        pass
    print("  Keep this link private. New token: run-jarvis.ps1 -Lan -NewToken\n", flush=True)


# --------------------------------------------------------------------------- static UI server

class _StaticHandler(SimpleHTTPRequestHandler):
    def list_directory(self, path):  # never list folders
        self.send_error(HTTPStatus.NOT_FOUND)
        return None

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def log_message(self, format, *args):
        log.debug("ui %s " + format, self.client_address[0], *args)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows SO_REUSEADDR would allow another process to take the port
    daemon_threads = True


def start_static_server(dist: Path, host: str, port: int) -> ThreadingHTTPServer:
    """Serve the built web UI. Stop with ``shutdown()`` + ``server_close()``."""
    if not (dist / "index.html").is_file():
        raise ValueError(f"web UI not built: {dist} (run `npm run build` in ui/, or use run-jarvis.ps1 -Lan)")
    server = _Server((host, port), functools.partial(_StaticHandler, directory=str(dist)))
    threading.Thread(target=server.serve_forever, name="lan-ui", daemon=True).start()
    return server
