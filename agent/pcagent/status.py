"""Health snapshot: uptime, temps, load, and whether key apps are running."""

from __future__ import annotations

import logging
import os
import shutil
import socket
import time

import psutil

from . import apps, hardware
from .config import Service
from .util import run

log = logging.getLogger("pcagent")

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


def services(svcs: list[Service]) -> list[dict]:
    return apps.inspect(svcs)


def _safe(fn, fallback):
    """One broken sensor or odd drive must not blank the whole status card."""
    try:
        return fn()
    except Exception:
        log.exception("status: %s failed", getattr(fn, "__name__", fn))
        return fallback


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
        "temps": _safe(temperatures, {}),
        "services": services(svcs),
        "gpus": _safe(hardware.gpus, []),
        "drives": _safe(hardware.drives, None),
    }
