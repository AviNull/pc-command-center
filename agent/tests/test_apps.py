import os
import subprocess
import sys
import time

import pytest

from pcagent import apps, config
from pcagent.config import Service


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(apps, "HOME", home)
    monkeypatch.setattr(apps, "STATE_FILE", tmp_path / "state" / "apps.json")
    return home


def test_ids_and_defaults():
    assert [s.id for s in config.DEFAULT_SERVICES] == ["comfyui", "kobold", "lumiverse"]
    assert Service("My App 2").id == "my-app-2"


def test_config_reads_start_options(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('token = "' + "x" * 40 + '"\n[[services]]\nname = "ComfyUI"\nport = 8188\n'
                 'start = "./run.sh"\nworkdir = "~/ComfyUI"\nstop_timeout = 5\n'
                 '[[services]]\nname = "Other"\ncontrols = false\n')
    a, b = config.load(p).services
    assert a.start == "./run.sh" and a.workdir.endswith("/ComfyUI") and a.stop_timeout == 5
    assert not b.controls


def test_unknown_app_has_no_plan():
    assert apps.plan(Service("Kobold", 5001, ["kobold"])) is None
    r = apps.start([Service("Kobold", 5001, ["kobold"])], "kobold")
    assert not r["ok"] and "don't know how" in r["message"]
    assert not apps.start([], "nope")["ok"]


def test_plan_order_config_then_learned_then_found(isolated):
    comfy = isolated / "AI" / "ComfyUI"
    (comfy / "venv" / "bin").mkdir(parents=True)
    (comfy / "venv" / "bin" / "python").write_text("")
    (comfy / "main.py").write_text("")
    svc = Service("ComfyUI", 8188, ["comfyui"])
    p = apps.plan(svc)
    assert p["source"] == "found" and p["cwd"] == str(comfy) and p["argv"][1] == "main.py"

    apps._save_learned({"comfyui": {"argv": ["/x/python", "main.py", "--lowvram"], "cwd": "/x", "env": {"A": "1"}}})
    p = apps.plan(svc)
    assert p["source"] == "learned" and p["argv"][-1] == "--lowvram" and p["env"] == {"A": "1"}

    svc.start = "./go.sh"
    assert apps.plan(svc)["source"] == "config"


def test_kobold_setup_window_launch_is_not_reused(isolated):
    apps._save_learned({"kobold": {"argv": ["/home/j/koboldcpp-linux-x64"], "cwd": "/home/j", "env": {}}})
    svc = Service("Kobold", 5001, ["kobold"])
    assert apps.plan(svc) is None
    exe = isolated / "koboldcpp-linux-x64"
    exe.write_text("")
    exe.chmod(0o755)
    (isolated / "mymodel.kcpps").write_text("{}")
    p = apps.plan(svc)
    assert p["source"] == "found" and p["argv"] == [str(exe), "--config", str(isolated / "mymodel.kcpps")]


def test_lumiverse_found(isolated):
    d = isolated / "Lumiverse"
    d.mkdir()
    (d / "start.sh").write_text("")
    (d / "package.json").write_text("{}")
    p = apps.plan(Service("Lumiverse", 7860, ["lumiverse"]))
    assert p["argv"] == ["bash", "./start.sh"] and p["cwd"] == str(d)


def test_absolute_keeps_venv_path(tmp_path):
    vbin = tmp_path / "venv" / "bin"
    vbin.mkdir(parents=True)
    (vbin / "python").symlink_to(sys.executable)
    assert apps._absolute("python", "/", f"{vbin}:/usr/bin") == str(vbin / "python")
    assert apps._absolute("./run.sh", "/opt/app", "") == "/opt/app/run.sh"
    assert apps._absolute("/usr/bin/x", "/", "") == "/usr/bin/x"


def test_bare_shell():
    assert apps._is_bare_shell(["-fish"]) and apps._is_bare_shell(["/bin/bash", "-l"])
    assert not apps._is_bare_shell(["bash", "./start.sh"]) and not apps._is_bare_shell(["sh", "-c", "x"])


@pytest.fixture
def fake_app(tmp_path):
    """A shell script that runs a child 'app' process, like start.sh does."""
    word = f"pctest-fakeapp-{os.getpid()}"
    script = tmp_path / "start.sh"
    script.write_text(f'#!/bin/sh\n"{sys.executable}" -c "import time; time.sleep(300)" {word}\necho done\n')
    proc = subprocess.Popen(["sh", str(script)], cwd=tmp_path)
    svc = Service("Fake", None, [word])
    for _ in range(50):
        if apps.Snapshot().hit(svc):
            break
        time.sleep(0.1)
    yield svc, proc
    proc.kill()


def test_learn_finds_launch_script_and_stop_ends_tree(fake_app, tmp_path):
    svc, proc = fake_app
    rows = apps.inspect([svc])
    assert rows[0]["running"] and rows[0]["can_start"] and rows[0]["start_source"] == "learned"
    rec = apps._load_learned()["fake"]
    assert rec["argv"][-1].endswith("start.sh") and rec["cwd"] == str(tmp_path)  # the script, not the child
    assert "DISPLAY" not in rec["env"]

    r = apps.stop([svc], "fake")
    assert r["ok"], r
    proc.wait(timeout=5)
    assert not apps.Snapshot().hit(svc)


def test_stop_when_not_running_is_fine():
    r = apps.stop([Service("Fake", None, ["no-such-process-xyz"])], "fake")
    assert r["ok"] and "stopped" in r["message"]


def test_forced_stop(tmp_path):
    word = f"pctest-stubborn-{os.getpid()}"
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(300)"
    proc = subprocess.Popen([sys.executable, "-c", code, word], cwd=tmp_path, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "ready"  # SIGTERM is ignored from here on
    svc = Service("Stubborn", None, [word], stop_timeout=1)
    r = apps.stop([svc], "stubborn")
    assert r["ok"] and "forced" in r["message"]
    proc.wait(timeout=5)  # psutil may already have reaped it, so the code isn't meaningful
    assert not apps.Snapshot().hit(svc)
