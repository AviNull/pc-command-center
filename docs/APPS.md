# Start and stop apps from your phone

Each PC card shows your AI apps (ComfyUI, Kobold, Lumiverse) with a **Start** or **Stop** button.

## How the PC knows how to start each app

You don't have to type anything. The agent uses the first of these that fits:

1. **You wrote it down.** A `start` (or `unit`) line for the app in `~/.config/pc-agent/config.toml` (see below).
2. **Your own systemd service.** If `comfyui.service`, `koboldcpp.service` or `lumiverse.service` exists in `~/.config/systemd/user`, Start and Stop just start and stop that service. (This is how Redline runs ComfyUI and Kobold.)
3. **You started it once.** While the agent is running, start the app the way you normally do. Within a minute the agent notices it and remembers the exact command, folder and settings.
4. **A standard install.** For example `~/ComfyUI` with a `venv` folder inside, or `~/Projects/Lumiverse` with its `start.sh`. Lumiverse is started with its runner inside a pseudo-terminal (`script`), because Lumiverse's own Update and Restart buttons need the runner and the runner needs a terminal. Its output still goes to the journal.

## Apps that share the graphics card

Some apps can't run together (ComfyUI and Kobold each need most of Redline's 16 GB of VRAM). The page shows "Shares the graphics card with ..." under them, and tapping **Start** on one asks first, then stops the other one before starting.

The agent knows which apps clash from `Conflicts=` in the systemd service files, or from a `conflicts` line in the settings:

```toml
[[services]]
name = "ComfyUI"
port = 8188
conflicts = ["Kobold"]
```

**Kobold note:** if you open Kobold with its setup window, the phone can't click through that window. In the window, pick your model and settings, click **Save Config**, save the `.kcpps` file next to the koboldcpp file, then click **Launch**. The Start button then loads that saved config.

## Only some apps on a PC

If a PC doesn't have an app, hide it from that PC's card. In Konsole on that PC:

```bash
pc-agent-apps --only ComfyUI          # Vector: just ComfyUI
pc-agent-apps --only ComfyUI Kobold   # any list of names
pc-agent-apps --only all              # show everything again
```

It saves `hidden = true` on the other apps in the settings file and restarts the agent. Refresh the phone page to see it.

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
# or, to use a systemd user service you already have:
# unit = "comfyui.service"
# optional extra stop command (runs before the normal stop):
# stop = "pkill -f 'bun --smol src/index.ts'"
```

Then: `systemctl --user restart pc-agent`

Add more apps the same way (any name, its port, and a word from its command line). `controls = false` shows an app as running/stopped without buttons.

## Where apps run and where their output goes

Apps with their own service log to it (`journalctl --user -u koboldcpp.service`). Other apps started from the phone run as a background service the agent makes (`pcapp-lumiverse` and so on), so updating or restarting the agent doesn't stop them. See what an app printed:

```bash
journalctl --user -u pcapp-lumiverse -n 50 --no-pager
```

**Stop** asks the app to close (like Ctrl+C), waits up to `stop_timeout` seconds, then forces it. It works whether the app was started from the phone or by hand.
