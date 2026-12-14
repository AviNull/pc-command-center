from collections import namedtuple

from pcagent import hardware
from pcagent.util import CmdResult

GIB = 1024 ** 3


def _w(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _amd_card(root, n, vram_total, vram_used, busy=55):
    dev = root / f"card{n}" / "device"
    _w(dev / "vendor", "0x1002\n")
    _w(dev / "product_name", "Radeon Test\n")
    _w(dev / "mem_info_vram_total", str(vram_total))
    _w(dev / "mem_info_vram_used", str(vram_used))
    _w(dev / "gpu_busy_percent", str(busy))
    hw = dev / "hwmon" / "hwmon3"
    for i, (label, milli) in enumerate([("edge", 61000), ("junction", 74000), ("mem", 70000)], 1):
        _w(hw / f"temp{i}_label", label)
        _w(hw / f"temp{i}_input", str(milli))
    _w(hw / "power1_average", "212000000")
    (root / f"card{n}-DP-1").mkdir()


def test_amd_from_sysfs(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda _: None)
    _amd_card(tmp_path, 1, 16 * GIB, 12 * GIB)
    _amd_card(tmp_path, 2, 512 * 1024 ** 2, 100 * 1024 ** 2, busy=0)  # tiny iGPU
    found = hardware._sysfs_gpus(str(tmp_path))
    assert len(found) == 2
    monkeypatch.setattr(hardware, "_sysfs_gpus", lambda: found)
    gpus = hardware.gpus()
    assert len(gpus) == 1, "the iGPU is dropped when there's a real card"
    g = gpus[0]
    assert g["name"] == "Radeon Test" and g["vram_total_gb"] == 16.0 and g["vram_percent"] == 75.0
    assert (g["temp_c"], g["hotspot_c"], g["mem_temp_c"]) == (61.0, 74.0, 70.0)
    assert g["busy_percent"] == 55 and g["power_w"] == 212.0


def test_nvidia(monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda _: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(hardware, "run", lambda *a, **k: CmdResult(
        True, 0, "NVIDIA GeForce RTX 4080, 8192, 16376, 58, 97, 280.12\n", ""))
    monkeypatch.setattr(hardware, "_sysfs_gpus", lambda: [])
    g = hardware.gpus()[0]
    assert g["vendor"] == "nvidia" and g["vram_used_gb"] == 8.0 and g["vram_total_gb"] == 16.0
    assert g["temp_c"] == 58 and g["busy_percent"] == 97 and g["vram_percent"] == 50.0


def test_no_gpu(monkeypatch):
    monkeypatch.setattr(hardware.shutil, "which", lambda _: None)
    monkeypatch.setattr(hardware, "_sysfs_gpus", lambda: [])
    assert hardware.gpus() == []


Part = namedtuple("Part", "device mountpoint fstype opts")
Usage = namedtuple("Usage", "total used free percent")


def test_drives_dedupe_and_warn(monkeypatch):
    parts = [
        Part("/dev/nvme0n1p2", "/", "btrfs", ""),
        Part("/dev/nvme0n1p2", "/home", "btrfs", ""),   # same btrfs device: shown once
        Part("/dev/nvme0n1p2", "/var/log", "btrfs", ""),
        Part("/dev/nvme0n1p1", "/boot", "vfat", ""),     # skipped
        Part("/dev/sda1", "/mnt/Games", "ext4", ""),
        Part("/dev/sdb1", "/run/media/j/Backup", "ntfs3", ""),
        Part("tmpfs", "/tmp", "tmpfs", ""),
    ]
    usage = {
        "/": Usage(1000 * GIB, 500 * GIB, 500 * GIB, 50.0),
        "/mnt/Games": Usage(2000 * GIB, 1850 * GIB, 150 * GIB, 92.5),
        "/run/media/j/Backup": Usage(4000 * GIB, 3995 * GIB, 5 * GIB, 99.9),
    }
    monkeypatch.setattr(hardware.psutil, "disk_partitions", lambda all=False: parts)
    monkeypatch.setattr(hardware.psutil, "disk_usage", lambda m: usage[m])
    d = hardware.drives()
    assert [x["label"] for x in d] == ["System", "Games", "Backup"]
    assert [x["level"] for x in d] == ["ok", "warn", "critical"]


def test_drive_level_free_space():
    assert hardware.drive_level(80, 15, 4000) == "warn"       # 80% but only 15 GB left
    assert hardware.drive_level(85, 8, 4000) == "critical"
    assert hardware.drive_level(80, 15, 60) == "ok"           # small drive: percent rule only
