# Start and stop apps from your phone

Each PC card shows your AI apps (ComfyUI, Kobold, Lumiverse) with a **Start** or **Stop** button.

## How the PC knows how to start each app

You don't have to type anything. The agent works it out in this order:

1. **You started it once.** While the agent is running, start the app the way you normally do (terminal, script, whatever). Within a minute the agent notices it and remembers the exact command, folder and settings. From then on the phone's Start button runs it the same way.
2. **A standard install.** For example `~/ComfyUI` (or `~/AI/ComfyUI`) with a `venv` folder inside, or `~/Lumiverse` with its `start.sh`.
3. **You wrote it down.** Add a `start` line to the app in `~/.config/pc-agent/config.toml` (see below). This always wins.

**Kobold note:** if you open Kobold with its setup window, the phone can't click through that window. In the window, pick your model and settings, click **Save Config**, save the `.kcpps` file next to the koboldcpp file, then click **Launch**. The Start button then loads that saved config.

## Check what it knows

In Konsole on the PC:

```bash
pc-agent-apps
```

It lists each app, whether the Start button is ready, and the exact command it will run.

## Writing a start command yourself (optional)

```toml
[[services]]
name = "ComfyUI"
port = 8188
match = ["comfyui"]
start = "./venv/bin/python main.py --listen 127.0.0.1"
workdir = "~/ComfyUI"
stop_timeout = 20   # seconds to wait for a clean exit before forcing it
```

Then: `systemctl --user restart pc-agent`

Add more apps the same way (any name, its port, and a word from its command line). `controls = false` shows an app as running/stopped without buttons.

## Where apps run and where their output goes

Apps started from the phone run as their own background service (`pcapp-comfyui`, `pcapp-kobold`, `pcapp-lumiverse`), so updating or restarting the agent doesn't stop them. See what an app printed:

```bash
journalctl --user -u pcapp-comfyui -n 50 --no-pager
```

**Stop** asks the app to close (like Ctrl+C), waits up to `stop_timeout` seconds, then forces it. It works whether the app was started from the phone or by hand.
