# PC Command Center

A phone-friendly control panel for my PCs (Redline and Vector), reachable only over Tailscale.

- **Agent** (this step): a small background service on each PC that does the actual work.
- **Control page** (next step): one web page on the ZimaOS home lab that talks to both agents.

## What the agent can do

| Feature | What it does |
|---|---|
| Displays off/on | Turns the monitors off or wakes them (`kscreen-doctor --dpms`). |
| Why won't my screen turn off? | Lists what's keeping the PC awake (system inhibitors + KDE power inhibitions) in plain words. |
| Status | Uptime, CPU/GPU/NVMe temps, load, memory, disk, and whether ComfyUI and Lumiverse are running. |
| Restart / shut down | Only when the request says `confirm: true`. |
| Claude Remote Control | Starts `claude remote-control` in a project folder you pick and returns the link. |

## Install (on each PC)

Open a terminal (Konsole) on the PC and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/install.sh | bash
```

It asks for your password once. At the end it prints an **Address** and a **Token**. Keep those; the control page needs them.

Run the same line again any time to update. Your settings are kept.

## Settings

File: `~/.config/pc-agent/config.toml` (see [`agent/config.example.toml`](agent/config.example.toml)).

- **Project folders for Claude:** every folder inside `rc_roots` shows up as a choice. Add more roots or single folders in `rc_folders`.
- **Apps to watch:** the `[[services]]` blocks (ComfyUI on port 8188, Lumiverse on 7860 by default).
- **Hide power buttons:** `allow_power = false`.

After editing: `systemctl --user restart pc-agent`

## Handy commands

```bash
systemctl --user status pc-agent                  # is it running?
journalctl --user -u pc-agent -n 50 --no-pager    # recent logs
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

## For developers

API reference: [docs/API.md](docs/API.md). Tests:

```bash
cd agent && python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/pytest
```
