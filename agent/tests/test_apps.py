import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pcagent import apps, config
from pcagent.config import Service
from pcagent.util import CmdResult


def test_ids_and_defaults():
    assert [s.id for s in config.DEFAULT_SERVICES] == ["comfyui", "kobold", "lumiverse"]
    assert Service("My App 2").id == "my-app-2"


def test_config_reads_start_options(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        'token = "' + "x" * 40 + '"\n[[services]]\nname = "ComfyUI"\nport = 8188\n'
        'start = "./run.sh"\nworkdir = "~/ComfyUI"\nstop_timeout = 5\n'
        '[[services]]\nname = "Other"\ncontrols = false\n'
    )
    a, b = config.load(p).services
    assert a.start == "./run.sh" and a.workdir.endswith("/ComfyUI") and a.stop_timeout == 5
    assert not b.controls


def test_unknown_app_has_no_plan():
    # A unique match word: any shell whose command mentions "kobold" would count as running.
    svc = Service("Kobold", 59999, ["pctest-no-such-kobold"])
    assert apps.plan(svc) is None
    r = apps.start([svc], "kobold")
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
    assert p["argv"][1:] == ["-qfec", "bash ./start.sh", "/dev/null"] and p["cwd"] == str(d)
    assert apps._base(p["argv"][0]) == "script" and p["env"]["SHELL"] == "/bin/bash"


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
    code = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(300)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code, word], cwd=tmp_path, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "ready"  # SIGTERM is ignored from here on
    svc = Service("Stubborn", None, [word], stop_timeout=1)
    r = apps.stop([svc], "stubborn")
    assert r["ok"] and "forced" in r["message"]
    proc.wait(timeout=5)  # psutil may already have reaped it, so the code isn't meaningful
    assert not apps.Snapshot().hit(svc)


@pytest.mark.parametrize(
    ("learned", "inner"),
    [
        (["/usr/bin/bash", "./start.sh"], "/usr/bin/bash ./start.sh"),
        (["/usr/bin/bash", "./start.sh", "--no-runner"], "/usr/bin/bash ./start.sh"),  # old agent starts
        (["/usr/bin/fish", "-c", "./start.sh"], "/usr/bin/fish -c ./start.sh"),  # started from tmux
        (["/usr/bin/fish", "-c", "./start.sh --no-runner"], "/usr/bin/fish -c ./start.sh"),
    ],
)
def test_learned_lumiverse_runs_with_runner_in_a_terminal(learned, inner):
    """The runner needs a terminal; without it Lumiverse's update/restart buttons don't work."""
    apps._save_learned({"lumiverse": {"argv": learned, "cwd": "/x", "env": {"SHELL": "/bin/fish"}}})
    p = apps.plan(Service("Lumiverse", 7860, ["lumiverse"]))
    assert apps._base(p["argv"][0]) == "script" and p["argv"][1] == "-qfec"
    assert shlex.split(p["argv"][2]) == shlex.split(inner) and p["argv"][3] == "/dev/null"
    assert p["env"]["SHELL"] == "/bin/bash" and p["env"]["TERM"] == "dumb"


def test_lumiverse_without_script_falls_back_to_no_runner(monkeypatch):
    monkeypatch.setattr(apps.shutil, "which", lambda _name: None)
    apps._save_learned({"lumiverse": {"argv": ["/usr/bin/bash", "./start.sh"], "cwd": "/x", "env": {}}})
    argv = apps.plan(Service("Lumiverse", 7860, ["lumiverse"]))["argv"]
    assert argv == ["/usr/bin/bash", "./start.sh", "--no-runner"]


def test_own_systemd_service_wins_over_learned(isolated, monkeypatch):
    units = isolated / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "comfyui.service").write_text("[Service]\nExecStart=/bin/true\n")
    monkeypatch.setattr(apps, "UNIT_DIRS", (str(units),))
    apps._save_learned({"comfyui": {"argv": ["/x/python", "main.py"], "cwd": "/x", "env": {}}})
    p = apps.plan(Service("ComfyUI", 8188, ["comfyui"]))
    assert p["source"] == "service" and p["unit"] == "comfyui.service"
    assert apps.own_unit(Service("Other", unit="thing")) == "thing.service"


def test_conflicts_from_config_go_both_ways(monkeypatch):
    monkeypatch.setattr(apps, "_unit_show", lambda unit, *props: {})
    comfy = Service("ComfyUI", 8188, conflicts=["Kobold"])
    kobold = Service("Kobold", 5001)
    lumi = Service("Lumiverse", 7860)
    svcs = [comfy, kobold, lumi]
    units = {s.id: None for s in svcs}
    assert [o.name for o in apps.conflicts_of(comfy, svcs, units)] == ["Kobold"]
    assert [o.name for o in apps.conflicts_of(kobold, svcs, units)] == ["ComfyUI"]
    assert apps.conflicts_of(lumi, svcs, units) == []


def test_conflicts_from_systemd(monkeypatch):
    shown = {
        "comfyui.service": {"Conflicts": "", "ConflictedBy": "koboldcpp.service shutdown.target"},
        "koboldcpp.service": {"Conflicts": "comfyui.service shutdown.target", "ConflictedBy": ""},
    }
    monkeypatch.setattr(apps, "_unit_show", lambda unit, *props: shown[unit])
    comfy, kobold = Service("ComfyUI", 8188), Service("Kobold", 5001)
    units = {"comfyui": "comfyui.service", "kobold": "koboldcpp.service"}
    assert [o.name for o in apps.conflicts_of(comfy, [comfy, kobold], units)] == ["Kobold"]
    assert [o.name for o in apps.conflicts_of(kobold, [comfy, kobold], units)] == ["ComfyUI"]


def test_start_stops_conflicting_app_first(monkeypatch):
    comfy = Service("ComfyUI", 8188, conflicts=["Kobold"])
    kobold = Service("Kobold", 5001)
    calls = []
    up = {"comfyui": False, "kobold": True}
    monkeypatch.setattr(apps, "own_unit", lambda s: {"comfyui": "comfyui.service", "kobold": "koboldcpp.service"}[s.id])
    monkeypatch.setattr(apps, "_unit_show", lambda unit, *props: {})
    monkeypatch.setattr(apps, "_is_up", lambda s, unit=None: up[s.id])

    def fake_stop(svcs, app_id):
        calls.append(("stop", app_id))
        up[app_id] = False
        return {"ok": True, "message": "stopped"}

    monkeypatch.setattr(apps, "stop", fake_stop)
    monkeypatch.setattr(apps, "run", lambda cmd, timeout=10: calls.append(tuple(cmd)) or CmdResult(True, 0, "", ""))
    monkeypatch.setattr(apps, "_port_open", lambda port: True)
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    r = apps.start([comfy, kobold], "comfyui")
    assert r["ok"] and r["message"].startswith("Stopped Kobold first.")
    assert calls[0] == ("stop", "kobold")
    assert ("systemctl", "--user", "start", "--no-block", "comfyui.service") in calls


def test_hidden_apps_are_left_off(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        'token = "' + "x" * 40 + '"\n[[services]]\nname = "ComfyUI"\nport = 8188\n'
        '[[services]]\nname = "Kobold"\nport = 5001\nhidden = true\n'
    )
    cfg = config.load(p)
    assert [s.name for s in cfg.services] == ["ComfyUI"] and cfg.hidden_services == ["Kobold"]


def test_only_rewrites_settings_text(tmp_path, monkeypatch):
    example = (
        (Path(__file__).parents[1] / "config.example.toml")
        .read_text()
        .replace("CHANGE-ME-to-a-long-random-string", "x" * 40)
    )
    new, seen = apps.set_only(example, ["comfyui"])
    assert seen == ["ComfyUI", "Kobold", "Lumiverse"]
    assert new.count("\nhidden = true") == 2 and "# Claude Remote Control" in new  # comments kept
    p = tmp_path / "c.toml"
    p.write_text(new)
    assert [s.name for s in config.load(p).services] == ["ComfyUI"]
    again, _ = apps.set_only(new, ["ComfyUI", "Kobold"])
    p.write_text(again)
    assert [s.name for s in config.load(p).services] == ["ComfyUI", "Kobold"]

    monkeypatch.setattr(config, "DEFAULT_PATH", p)
    monkeypatch.setattr(apps, "run", lambda cmd, timeout=10: CmdResult(True, 0, "", ""))
    apps.main(["--only", "all"])
    assert len(config.load(p).services) == 3
    with pytest.raises(SystemExit):
        apps.main(["--only", "Nope"])
