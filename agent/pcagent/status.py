"""Health snapshot: uptime, temps, load, and whether key apps are running."""

from __future__ import annotations

import os
import shutil
import socket
import time

import psutil

from .config import Service
from .util import run

# Sensor chip names -> friendly label, in order of preference.
_CPU_CHIPS = ("k10temp", "coretemp", "zenpower", "cpu_thermal")
_CPU_LABELS = ("tctl", "tdie", "package id 0", "")
_GPU_CHIPS = ("amdgpu", "nouveau", "radeon")


def _pick(entries, labels) -> float | None:
    by_label = {(e.label or "").lower(): e.current for e in entries}
    for lab in labels:
        if lab in by_label:
            return round(by_label[lab], 1)
    return round(max(e.current for e in entries), 1) if entries else None


def _nvidia_temp() -> float | None:
    if not shutil.which("nvidia-smi"):
        return None
    r = run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"], timeout=5)
    try:
        return float(r.stdout.split()[0]) if r.ok else None
    except (IndexError, ValueError):
        return None


def temperatures() -> dict:
    try:
        sensors = psutil.sensors_temperatures()
    except (AttributeError, OSError):
        sensors = {}
    cpu = next((_pick(sensors[c], _CPU_LABELS) for c in _CPU_CHIPS if c in sensors), None)
    gpu = _nvidia_temp()
    if gpu is None:
        gpu = next((_pick(sensors[c], ("junction", "edge", "")) for c in _GPU_CHIPS if c in sensors), None)
    nvme = _pick(sensors["nvme"], ("composite", "")) if "nvme" in sensors else None
    return {"cpu_c": cpu, "gpu_c": gpu, "nvme_c": nvme}


def _listening_ports() -> set[int]:
    try:
        return {
            c.laddr.port
            for c in psutil.net_connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN and c.laddr
        }
    except (psutil.Error, OSError):
        return set()


def _port_open(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


def services(svcs: list[Service]) -> list[dict]:
    procs = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or []).lower()
        except (psutil.Error, TypeError):
            continue
        if cmd:
            procs.append((p.info["pid"], cmd))
    listening = _listening_ports()
    out = []
    for s in svcs:
        pid = next((pid for pid, cmd in procs if any(m in cmd for m in s.match)), None) if s.match else None
        port_up = bool(s.port) and (s.port in listening or _port_open(s.port))
        out.append(
            {
                "name": s.name,
                "running": pid is not None or port_up,
                "pid": pid,
                "port": s.port,
                "port_open": port_up,
            }
        )
    return out


def get_status(svcs: list[Service]) -> dict:
    boot = psutil.boot_time()
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    return {
        "hostname": socket.gethostname(),
        "uptime_seconds": int(time.time() - boot),
        "boot_time": int(boot),
        "load_avg": [round(x, 2) for x in os.getloadavg()],
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "memory_percent": mem.percent,
        "disk_root_percent": disk.percent,
        "temps": temperatures(),
        "services": services(svcs),
    }
