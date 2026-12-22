"""``apex network``: which programs on this PC talk to what, right now, on Windows.

The idea (a live picture of the network, and what changed in it) comes from Skydive
(github.com/skydive-project/skydive, Apache-2.0). Skydive itself reads Linux network namespaces and
packet captures, so none of its code is used here: this asks Windows' own NetTCPIP cmdlets.

It only reads, needs no administrator rights, and sends nothing anywhere: no lookups, no model.
Places are addresses. They get names from Windows' DNS cache, which newer Windows 11 builds show
only to an administrator, or from ``--names``, which asks your DNS server (and many sites have no
answer there). It shows connections, not their contents or how much was sent; that would need a
packet-capture driver.
"""
from __future__ import annotations

import base64
import html
import ipaddress
import json
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'; $ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
$names = @{}; Get-Process | ForEach-Object { $names[[int]$_.Id] = $_.ProcessName }
$tcp = @(Get-NetTCPConnection | Where-Object { [int]$_.State -in 2, 3, 5 } | ForEach-Object {
  [pscustomobject]@{ pid = [int]$_.OwningProcess; program = [string]$names[[int]$_.OwningProcess]; state = [int]$_.State
    local = [string]$_.LocalAddress; lport = [int]$_.LocalPort; remote = [string]$_.RemoteAddress; rport = [int]$_.RemotePort } })
$dns = @(Get-DnsClientCache | Where-Object { $_.Type -in 1, 28 -and $_.Data } | ForEach-Object {
  [pscustomobject]@{ name = [string]$_.Entry; address = [string]$_.Data } })
$net = @([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
  Where-Object { $_.OperationalStatus -eq 'Up' -and $_.NetworkInterfaceType -ne 'Loopback' } | ForEach-Object {
    $ip = $_.GetIPProperties()
    [pscustomobject]@{ name = $_.Name
      address = [string]($ip.UnicastAddresses.Address | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1)
      gateway = [string]($ip.GatewayAddresses.Address | Where-Object AddressFamily -eq 'InterNetwork' | Select-Object -First 1) } })
[pscustomobject]@{ tcp = $tcp; dns = $dns; adapters = $net } | ConvertTo-Json -Depth 4 -Compress
"""
_LISTEN = 2                 # MIB_TCP_STATE: 2 listening, 3 connecting (SYN sent), 5 established


@dataclass(frozen=True)
class Link:
    """One program talking to one place, however many connections it holds there."""
    program: str
    place: str
    port: int
    where: str              # internet | home network | this PC


@dataclass
class Picture:
    links: dict[Link, int] = field(default_factory=dict)
    open_ports: list[tuple[str, int]] = field(default_factory=list)      # reachable from other computers
    adapters: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"links": [{**asdict(link), "connections": n} for link, n in self.links.items()],
                "open_ports": [{"program": p, "port": n} for p, n in self.open_ports], "adapters": self.adapters}


def _windows() -> dict[str, Any]:
    if sys.platform != "win32":
        raise RuntimeError("apex network reads Windows' own network tables, so it runs on Windows only. "
                           "On Linux, Skydive does this and more: https://github.com/skydive-project/skydive")
    code = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode()
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                       capture_output=True, timeout=60, stdin=subprocess.DEVNULL, creationflags=0x08000000)
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace").lstrip("\ufeff"))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise RuntimeError("Windows didn't answer: "
                           + (r.stderr.decode("utf-8", "replace").strip()[:200] or "no output"))
    return data


def _ip(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def _where(address: str) -> str:
    ip = _ip(address)
    if ip is None or ip.is_loopback:
        return "this PC"
    return "home network" if ip.is_private or ip.is_link_local else "internet"


def read(raw: dict[str, Any]) -> Picture:
    """Windows' answer as links between programs and places."""
    names: dict[str, str] = {}
    for d in raw.get("dns") or []:
        names.setdefault(str(_ip(d["address"]) or d["address"]), d["name"])
    pic = Picture(adapters=[a for a in raw.get("adapters") or [] if a.get("address")])
    ports = set()
    for c in raw.get("tcp") or []:
        program = c.get("program") or ("System" if c["pid"] in (0, 4) else f"process {c['pid']}")
        if c["state"] == _LISTEN:
            if _where(c["local"]) != "this PC":
                ports.add((program, c["lport"]))
            continue
        where = _where(c["remote"])
        ip = str(_ip(c["remote"]) or c["remote"])
        link = Link(program, "this PC" if where == "this PC" else names.get(ip, ip), c["rport"], where)
        pic.links[link] = pic.links.get(link, 0) + 1
    order = {"internet": 0, "home network": 1, "this PC": 2}
    pic.links = dict(sorted(pic.links.items(), key=lambda i: (order[i[0].where], i[0].program.lower(), i[0].place)))
    pic.open_ports = sorted(ports, key=lambda p: (p[0].lower(), p[1]))
    return pic


def snapshot(source: Callable[[], dict[str, Any]] | None = None) -> Picture:
    return read((source or _windows)())


def with_names(pic: Picture, lookup: Callable[[str], str] | None = None) -> Picture:
    """Names for the addresses still shown as numbers, asked of your DNS server."""
    def ask(address: str) -> str:
        try:
            return (lookup or (lambda a: socket.gethostbyaddr(a)[0]))(address) or address
        except OSError:
            return address

    numbers = sorted({k.place for k in pic.links if k.where != "this PC" and _ip(k.place)})
    with ThreadPoolExecutor(16) as pool:
        names = dict(zip(numbers, pool.map(ask, numbers), strict=True))
    links: dict[Link, int] = {}
    for k, n in pic.links.items():
        named = Link(k.program, names.get(k.place, k.place), k.port, k.where)
        links[named] = links.get(named, 0) + n
    return Picture(links, pic.open_ports, pic.adapters)


def changes(before: Picture, after: Picture) -> tuple[list[Link], list[Link]]:
    """(links that opened, links that closed)"""
    return [k for k in after.links if k not in before.links], [k for k in before.links if k not in after.links]


def watch(seconds: float, every: float = 3.0, source: Callable[[], dict[str, Any]] | None = None,
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
          ) -> Iterator[tuple[str, Link]]:
    """("opened" | "closed", link) as it happens. A link shorter than ``every`` can be missed."""
    end, last = clock() + seconds, snapshot(source)
    while clock() < end:
        sleep(min(every, max(0.0, end - clock())))
        now = snapshot(source)
        opened, closed = changes(last, now)
        yield from (("opened", link) for link in opened)
        yield from (("closed", link) for link in closed)
        last = now


def text(pic: Picture, everything: bool = False) -> str:
    out = [f"{a['name']}: {a['address']}" + (f", router {a['gateway']}" if a.get("gateway") else "")
           for a in pic.adapters]
    for where in ("internet", "home network", *(["this PC"] if everything else [])):
        rows = [(link, n) for link, n in pic.links.items() if link.where == where]
        out += ["", f"{where[0].upper()}{where[1:]}" + ("" if rows else ": nothing right now")]
        program = ""
        for link, n in rows:
            if link.program != program:
                program = link.program
                out.append(f"  {program}")
            out.append(f"    {link.place}:{link.port}" + (f"  x{n}" if n > 1 else ""))
    out += ["", "Listening beyond this PC (your firewall may still block them)"
            + ("" if pic.open_ports else ": nothing")]
    by_program: dict[str, list[str]] = {}
    for program, port in pic.open_ports:
        by_program.setdefault(program, []).append(str(port))
    out += [f"  {program}: {', '.join(ports)}" for program, ports in by_program.items()]
    return "\n".join(out).strip("\n")


def map_html(pic: Picture) -> str:
    """The same picture as one offline page: programs on the left, the places they talk to on the right."""
    links = [link for link in pic.links if link.where != "this PC"]
    programs = list(dict.fromkeys(link.program for link in links))
    places = list(dict.fromkeys((link.place, link.where) for link in links))
    row, top = 30, 60
    height = top + row * max(len(programs), len(places), 1) + 20

    def y(i: int, n: int) -> float:
        return top + (height - top - 20) * (i + 0.5) / max(n, 1)

    left = {p: y(i, len(programs)) for i, p in enumerate(programs)}
    right = {p: y(i, len(places)) for i, p in enumerate(places)}
    svg = []
    for p, w in dict.fromkeys((link.program, (link.place, link.where)) for link in links):
        a, b = left[p], right[w]
        svg.append(f'<path class="{"net" if w[1] == "internet" else "home"}" d="M250 {a:.0f}C400 {a:.0f} 400 {b:.0f} '
                   f'550 {b:.0f}"><title>{html.escape(p)} to {html.escape(w[0])}</title></path>')
    svg += [f'<text x="240" y="{v + 5:.0f}" text-anchor="end">{html.escape(p)}</text>' for p, v in left.items()]
    svg += [f'<text x="560" y="{v + 5:.0f}">{html.escape(w[0])}</text>' for w, v in right.items()]
    return ("<!doctype html><html lang=en><meta charset=utf-8><title>APEX network map</title><style>"
            ":root{color-scheme:light dark}body{font:15px system-ui;margin:24px;background:Canvas;color:CanvasText}"
            "svg{width:100%;max-width:1000px;height:auto}text{fill:CanvasText;font-size:14px}"
            "path{fill:none;stroke-width:1.5;opacity:.6}path:hover{stroke-width:4;opacity:1}.net{stroke:#2563eb}"
            ".home{stroke:#d97706}</style><h1>What this PC is talking to</h1>"
            f"<p>{time.strftime('%d %B %Y, %H:%M')}. Blue is the internet, orange is your home network.</p>"
            f'<svg viewBox="0 0 1000 {height}" role="img" aria-label="Programs and the places they connect to">'
            '<text x="240" y="30" text-anchor="end" font-weight="bold">Program</text>'
            f'<text x="560" y="30" font-weight="bold">Place</text>{"".join(svg)}</svg>'
            f"<pre>{html.escape(text(pic))}</pre></html>")


def save_map(pic: Picture, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(map_html(pic), encoding="utf-8")
    return path
