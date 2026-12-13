"""Settings come from environment variables (entered in ZimaOS), never from the repo.

    PC1_NAME=Redline   PC1_URL=http://100.x.y.z:8765   PC1_TOKEN=...
    PC2_NAME=Vector    PC2_URL=http://100.a.b.c:8765   PC2_TOKEN=...
    (up to PC9_*)

    PORT=8780            port the page listens on
    ALLOW_FROM=tailscale only answer Tailscale (100.64.0.0/10) and this box itself;
                         set to "any" to also allow your home network
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class PC:
    id: str
    name: str
    url: str
    token: str


@dataclass
class Settings:
    pcs: list[PC] = field(default_factory=list)
    port: int = 8780
    allow_any: bool = False
    problems: list[str] = field(default_factory=list)


TAILSCALE_NETS = [
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
]


def client_allowed(host: str | None, allow_any: bool) -> bool:
    if allow_any:
        return True
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "testclient"  # FastAPI's test client
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in TAILSCALE_NETS)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "pc"


def load(env: dict[str, str] | None = None) -> Settings:
    env = dict(os.environ if env is None else env)
    s = Settings()
    seen: set[str] = set()
    for n in range(1, 10):
        name = env.get(f"PC{n}_NAME", "").strip()
        url = env.get(f"PC{n}_URL", "").strip().rstrip("/")
        token = env.get(f"PC{n}_TOKEN", "").strip()
        if not (name or url or token):
            continue
        name = name or f"PC {n}"
        if not url or not token:
            s.problems.append(f"PC{n} ({name}) needs both PC{n}_URL and PC{n}_TOKEN.")
            continue
        if not url.startswith(("http://", "https://")):
            url = "http://" + url
        pid = slug(name)
        while pid in seen:
            pid += "-2"
        seen.add(pid)
        s.pcs.append(PC(id=pid, name=name, url=url, token=token))
    if not s.pcs and not s.problems:
        s.problems.append("No PCs set up yet. Add PC1_NAME, PC1_URL and PC1_TOKEN in the app settings.")
    try:
        s.port = int(env.get("PORT", "8780"))
    except ValueError:
        s.problems.append("PORT must be a number; using 8780.")
    s.allow_any = env.get("ALLOW_FROM", "tailscale").strip().lower() == "any"
    return s
