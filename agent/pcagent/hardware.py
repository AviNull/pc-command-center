"""GPU (VRAM, temps, load) and drive space, for the GPU and disk watch on the page."""

from __future__ import annotations

import glob
import os
import re
import shutil
from functools import lru_cache

import psutil

from .util import run

GIB = 1024**3

# Drive warnings. A drive is "warn" when it's this full, or has this little room left.
WARN_PERCENT = 90.0
CRIT_PERCENT = 95.0
WARN_FREE_GIB = 20.0
CRIT_FREE_GIB = 10.0

# Real on-disk filesystems. Skips tmpfs, overlay, squashfs (snaps), network mounts, etc.
_REAL_FS = {
    "ext2",
    "ext3",
    "ext4",
    "btrfs",
    "xfs",
    "f2fs",
    "bcachefs",
    "zfs",
    "ntfs",
    "ntfs3",
    "fuseblk",
    "exfat",
    "vfat",
}
_SKIP_MOUNT_PREFIXES = ("/boot", "/efi", "/var/lib/docker", "/snap")

_PCI_VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}


def _gb(n: float | int | None) -> float | None:
    return None if n is None else round(n / GIB, 1)


# ---------------------------------------------------------------- GPU


def _nvidia() -> list[dict]:
    if not shutil.which("nvidia-smi"):
        return []
    r = run(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.used,memory.total,temperature.gpu,utilization.gpu,power.draw",
            "--format=csv,noheader,nounits",
        ],
        timeout=5,
    )
    if not r.ok:
        return []
    out = []
    for line in r.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 6:
            continue

        def num(s: str) -> float | None:
            try:
                return float(s)
            except ValueError:  # "[N/A]"
                return None

        used, total = num(parts[1]), num(parts[2])  # MiB
        out.append(
            {
                "vendor": "nvidia",
                "name": parts[0],
                "vram_used_gb": None if used is None else round(used / 1024, 1),
                "vram_total_gb": None if total is None else round(total / 1024, 1),
                "temp_c": num(parts[3]),
                "hotspot_c": None,
                "mem_temp_c": None,
                "busy_percent": num(parts[4]),
                "power_w": num(parts[5]),
            }
        )
    return out


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path: str) -> int | None:
    s = _read(path)
    try:
        return int(s) if s is not None else None
    except ValueError:
        return None


@lru_cache(maxsize=8)  # lspci is slow-ish and the name never changes
def _amd_name(dev: str) -> str:
    name = _read(os.path.join(dev, "product_name"))
    if name:
        return name
    slot = os.path.basename(os.path.realpath(dev))
    if shutil.which("lspci"):
        r = run(["lspci", "-mm", "-s", slot], timeout=3)
        # lspci -mm: slot "class" "vendor" "device" ...
        fields = re.findall(r'"([^"]*)"', r.stdout) if r.ok else []
        if len(fields) >= 3:
            # "Navi 48 [Radeon RX 9070/9070 XT]" -> "Radeon RX 9070/9070 XT"
            m = re.search(r"\[([^\]]+)\]", fields[2])
            return m.group(1) if m else fields[2]
    return "AMD GPU"


def _hwmon_temps(dev: str) -> dict[str, float]:
    temps: dict[str, float] = {}
    for hw in glob.glob(os.path.join(dev, "hwmon", "hwmon*")):
        for inp in glob.glob(os.path.join(hw, "temp*_input")):
            label = _read(inp.replace("_input", "_label")) or os.path.basename(inp)
            v = _read_int(inp)
            if v is not None:
                temps[label.lower()] = round(v / 1000, 1)
    return temps


def _hwmon_power(dev: str) -> float | None:
    for hw in glob.glob(os.path.join(dev, "hwmon", "hwmon*")):
        for name in ("power1_average", "power1_input"):
            v = _read_int(os.path.join(hw, name))
            if v is not None:
                return round(v / 1_000_000, 1)
    return None


def _sysfs_gpus(root: str = "/sys/class/drm") -> list[dict]:
    """AMD (and Intel Arc) cards via sysfs. NVIDIA is handled by nvidia-smi."""
    out = []
    seen = set()
    for card in sorted(glob.glob(os.path.join(root, "card[0-9]*"))):
        if "-" in os.path.basename(card):  # connectors like card1-DP-1
            continue
        dev = os.path.join(card, "device")
        real = os.path.realpath(dev)
        if real in seen:
            continue
        seen.add(real)
        vendor = _PCI_VENDORS.get(_read(os.path.join(dev, "vendor")) or "")
        if vendor not in ("amd", "intel"):
            continue
        total = _read_int(os.path.join(dev, "mem_info_vram_total"))
        if not total:  # no dedicated VRAM info (most Intel iGPUs): nothing useful to show
            continue
        used = _read_int(os.path.join(dev, "mem_info_vram_used"))
        temps = _hwmon_temps(dev)
        out.append(
            {
                "vendor": vendor,
                "name": _amd_name(dev) if vendor == "amd" else "Intel GPU",
                "vram_used_gb": _gb(used),
                "vram_total_gb": _gb(total),
                "temp_c": temps.get("edge") or temps.get("temp1_input"),
                "hotspot_c": temps.get("junction"),
                "mem_temp_c": temps.get("mem"),
                "busy_percent": _read_int(os.path.join(dev, "gpu_busy_percent")),
                "power_w": _hwmon_power(dev),
            }
        )
    return out


def gpus() -> list[dict]:
    """Every GPU with its own VRAM, biggest first. Built-in graphics with a tiny
    slice of RAM are dropped when there's a real card, so the page shows the one that matters."""
    found = _nvidia() + _sysfs_gpus()
    for g in found:
        used, total = g["vram_used_gb"], g["vram_total_gb"]
        g["vram_percent"] = round(used / total * 100, 1) if used is not None and total else None
    found.sort(key=lambda g: g["vram_total_gb"] or 0, reverse=True)
    if found and (found[0]["vram_total_gb"] or 0) >= 4:
        found = [g for g in found if (g["vram_total_gb"] or 0) >= 4]
    return found


# ---------------------------------------------------------------- drives


def _label(mount: str) -> str:
    if mount == "/":
        return "System"
    if mount == "/home":
        return "Home"
    return os.path.basename(mount.rstrip("/")) or mount


def drive_level(percent: float, free_gb: float, total_gb: float) -> str:
    # The "GB left" rules only make sense on drives big enough that 20 GB is a small slice.
    small = total_gb < 100
    if percent >= CRIT_PERCENT or (not small and free_gb < CRIT_FREE_GIB):
        return "critical"
    if percent >= WARN_PERCENT or (not small and free_gb < WARN_FREE_GIB):
        return "warn"
    return "ok"


def drives() -> list[dict]:
    """One entry per real drive/partition. Btrfs subvolumes (/, /home, /var/log... on CachyOS)
    share one device, so they're shown once, under the shortest mount point."""
    by_dev: dict = {}
    try:
        parts = psutil.disk_partitions(all=False)
    except OSError:
        parts = []
    for p in parts:
        if p.fstype not in _REAL_FS or not p.device.startswith("/dev/"):
            continue
        if p.mountpoint != "/" and p.mountpoint.startswith(_SKIP_MOUNT_PREFIXES):
            continue
        cur = by_dev.get(p.device)
        if cur is None or len(p.mountpoint) < len(cur.mountpoint):
            by_dev[p.device] = p
    out = []
    for p in by_dev.values():
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        if u.total < GIB:  # tiny partitions aren't worth a line
            continue
        total, free = u.total / GIB, u.free / GIB
        out.append(
            {
                "label": _label(p.mountpoint),
                "mount": p.mountpoint,
                "device": p.device,
                "fstype": p.fstype,
                "total_gb": round(total, 1),
                "used_gb": round(u.used / GIB, 1),
                "free_gb": round(free, 1),
                "percent": u.percent,
                "level": drive_level(u.percent, free, total),
            }
        )
    out.sort(key=lambda d: (d["mount"] != "/", d["mount"] != "/home", d["mount"]))
    return out
