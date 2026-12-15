# PC Command Center

A phone-friendly control panel for my PCs (Redline and Vector), reachable only over Tailscale.

- **Agent** ([`agent/`](agent)): a small background service on each PC that does the actual work.
- **Control page** ([`web/`](web)): one phone-friendly web page on the ZimaOS home lab that talks to both agents. Install steps: [docs/ZIMAOS.md](docs/ZIMAOS.md).

## What the agent can do

| Feature | What it does |
|---|---|
| Displays off/on | Turns the monitors off or wakes them (`kscreen-doctor --dpms`). |
| Why won't my screen turn off? | Lists what's keeping the PC awake (system inhibitors + KDE power inhibitions) in plain words. |
| Status | Uptime, CPU/GPU/NVMe temps, load, memory, disk, and whether ComfyUI, Kobold and Lumiverse are running. |
| Start / stop apps | Start or stop ComfyUI, Kobold and Lumiverse. The PC learns how you start each one. Guide: [docs/APPS.md](docs/APPS.md). |
| Restart / shut down | Only when the request says `confirm: true`. |
| Claude Remote Control | Starts `claude remote-control` in a project folder you pick and returns the link. |
| Generate images | Runs your ComfyUI workflows with a prompt from your phone and sends back the picture. Setup: [docs/COMFYUI.md](docs/COMFYUI.md). |

## Install (on each PC)

Open a terminal (Konsole) on the PC and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/install.sh | bash
```

It asks for your password once. On a wired PC it also turns on wake-on-LAN. At the end it prints an **Address** and a **Token** (and a **Wake MAC** on wired PCs). Keep those; the control page needs them.

Run the same line again any time to update. Your settings are kept.

## Settings

File: `~/.config/pc-agent/config.toml` (see [`agent/config.example.toml`](agent/config.example.toml)).

- **Project folders for Claude:** every folder inside `rc_roots` shows up as a choice. Add more roots or single folders in `rc_folders`.
- **Apps to watch and start/stop:** the `[[services]]` blocks (ComfyUI 8188, Kobold 5001, Lumiverse 7860 by default). See [docs/APPS.md](docs/APPS.md).
- **Hide power buttons:** `allow_power = false`.

After editing: `systemctl --user restart pc-agent`

## Handy commands

```bash
systemctl --user status pc-agent                  # is it running?
journalctl --user -u pc-agent -n 50 --no-pager    # recent logs
pc-agent-apps                                     # can the phone start each app?
tmux -L pcagent ls                                # Claude Remote Control sessions
tmux -L pcagent attach -t <name>                  # peek at one (Ctrl+b then d to leave)
```

## Security

- Listens **only on the PC's Tailscale address**, never on your home network or the internet.
- Every request except `/api/v1/ping` needs the token.
- The installer adds one polkit rule so your user can restart/shut down without a password prompt: `/etc/polkit-1/rules.d/49-pc-agent.rules`.

## Uninstall

```bash
curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/uninstall.sh | bash
```

## Control page

A card per PC with a Wake button for wired PCs ([docs/WAKE.md](docs/WAKE.md)), screens off/on, "why won't my screen turn off?", temps/uptime/apps, Claude Remote Control, and restart/shut down (with a confirm step). The page's server holds the agent tokens, so they never reach your phone. It only answers Tailscale devices.

Install on ZimaOS: [docs/ZIMAOS.md](docs/ZIMAOS.md).

## Where things live

| Piece | Runs on | Port | Data |
|---|---|---|---|
| Agent | each PC (systemd user service `pc-agent`) | 8765, Tailscale IP only | settings `~/.config/pc-agent/config.toml`, learned app launch info `~/.local/state/pc-agent/apps.json` |
| Control page | ZimaOS (Docker, `restart: unless-stopped`) | 8780, HTTPS through Tailscale Serve | none of its own: settings are the container's environment variables |

Nothing needs backing up on ZimaOS: the page keeps no data. On each PC, `~/.config/pc-agent/` holds the token and settings.

## For developers

Linting: Ruff (Python) and Biome (page JS/CSS) run before every commit. One-time setup in a clone:
`pip install pre-commit && pre-commit install`. Run on everything: `pre-commit run --all-files`.
GitHub runs the same checks plus both test suites on every pull request.

API reference: [docs/API.md](docs/API.md). Tests:

```bash
cd agent && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest
cd web && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest
```

Run the page locally: `cd web && PC1_NAME=Redline PC1_URL=http://100.x.y.z:8765 PC1_TOKEN=... python -m app.main`, then open http://127.0.0.1:8780.

The control page image is built by `.github/workflows/web-image.yml` and pushed to `ghcr.io/avinull/pc-command-center-web`.
