# Agent API (v1)

Base URL: `http://<tailscale-ip>:8765/api/v1`
Auth: `Authorization: Bearer <token>` on every route except `/ping`.
All responses are JSON. Action routes return `{"ok": bool, "message": "<plain words for the UI>", ...}`.

The control page should call agents from its **server side** (so tokens never reach the phone's browser).

## `GET /ping` (no token)
`{"ok": true, "hostname": "redline", "version": "0.1.0"}`. Use for the online/offline dot.

## `GET /status`
```json
{
  "hostname": "redline", "uptime_seconds": 86400, "boot_time": 1797000000,
  "load_avg": [0.5, 0.4, 0.3], "cpu_percent": 7.5, "memory_percent": 41.2, "disk_root_percent": 63.0,
  "temps": {"cpu_c": 48.1, "gpu_c": 41.0, "nvme_c": 39.9},
  "services": [{"id": "comfyui", "name": "ComfyUI", "running": true, "pid": 1234, "port": 8188, "port_open": true,
                "state": "running", "controls": true, "can_start": true, "start_source": "service",
                "conflicts": ["Kobold"]}]
}
```
Temps are `null` when a sensor isn't found.

`state` is `running`, `starting` (its service is up but the port isn't answering yet, e.g. loading a model) or `stopped`. `conflicts` lists apps that get stopped first when this one starts (shared GPU). `start_source` is `config`, `service`, `learned`, `found`, or `null` (doesn't know how to start it yet). See [APPS.md](APPS.md).

## `GET /apps`
`{"apps": [...]}`: the same entries as `services` above.

## `POST /apps/start`
Body `{"app": "comfyui"}`. Stops conflicting apps first, then starts the app's own systemd user service if it has one, otherwise runs it as the unit `pcapp-<id>`. Waits up to ~15 s for its port. Returns `{"ok", "message", "source"}`; if it dies right away, `ok: false` plus `log` (last lines it printed).

## `POST /apps/stop`
Body `{"app": "comfyui"}`. SIGTERM, then SIGKILL after the app's `stop_timeout`. Works for apps started by hand too.

## `POST /display`
Body `{"state": "off" | "on"}` → `{"ok": true, "state": "off", "message": "Screens are going dark."}`

## `GET /blockers`
```json
{
  "screen_off_blocked": true,
  "summary": "firefox (audio-playing) is keeping the screen on.",
  "kde_says_screen_blocked": true,
  "kde_says_sleep_blocked": false,
  "items": [
    {"source": "system", "who": "firefox", "why": "audio-playing", "what": "idle",
     "what_plain": "keeping the PC from counting as idle (this stops the screen turning off)",
     "mode": "block", "pid": 4321, "uid": 1000, "process": "firefox",
     "blocks_screen_off": true, "harmless": false},
    {"source": "kde", "who": "Firefox", "why": "Playing video", "what": "...", "mode": "block",
     "allowed": true, "blocks_screen_off": true, "harmless": false}
  ],
  "errors": []
}
```
Items are sorted culprits first. `harmless: true` items (power-key handlers, shutdown delays) can be collapsed in the UI.

## `POST /power`
Body `{"action": "reboot" | "shutdown", "confirm": true}`. Without `confirm: true` nothing happens (`ok: false`). Acts after ~3 seconds.

## `GET /rc/folders`
`{"folders": [{"name": "my-app", "path": "/home/jeff/Projects/my-app"}]}`

## `GET /rc/sessions`
```json
{"sessions": [{"id": "rc-my-app-12345", "folder": "/home/jeff/Projects/my-app",
  "url": "https://claude.ai/code/...", "state": "starting" | "ready" | "exited",
  "output_tail": ["...last lines of the terminal..."], "attach_command": "tmux -L pcagent attach -t rc-my-app-12345"}]}
```

## `POST /rc/start`
Body `{"folder": "<path from /rc/folders>"}`. Waits up to ~25 s for the link. Returns `{"ok", "message", "session": {...}}`. If a session is already running for that folder, returns it. Folders not on the allowlist are refused. The agent answers Claude's one-time "Trust this folder?" and "Enable Remote Control?" questions with yes.

## `POST /rc/stop`
Body `{"session": "<id>"}`.

## ComfyUI (generate images)

The agent talks to ComfyUI at `comfy_url` (default `http://127.0.0.1:8188`). Workflows are "Export (API)" JSON files in the `comfy_workflows` folders (default `~/ComfyUI Phone Workflows`). The agent finds the prompt, negative prompt, size and seed by following the sampler's links, so files need no editing.

### `GET /comfy/workflows`
`{"online": true, "url": "...", "folders": ["..."], "workflows": [{"name": "SDXL", "file": "SDXL.json", "ok": true, "problem": null, "has_prompt": true, "has_negative": true, "has_size": true, "has_seed": true, "prompt": "default text", "negative": "...", "width": 1024, "height": 1024}]}`
Files saved the normal way (not Export (API)) come back with `ok: false` and a `problem` explaining it.

### `POST /comfy/generate`
Body `{"workflow": "SDXL", "prompt": "...", "negative": "...", "width": 832, "height": 1216, "seed": 123}`. Everything but `workflow` is optional (left out = keep the workflow's value; seed left out = random). Sizes are rounded to a multiple of 8. Returns `{"ok": true, "prompt_id": "...", "seed": 123}`. Problems return 400 with a plain `detail`.

### `GET /comfy/jobs/{prompt_id}`
`state` is one of: `queued` (`ahead`), `running` (`value`, `max`, `node` from ComfyUI's live progress), `done` (`images: [{filename, subfolder, type}]`), `error` / `lost` (`message`).

### `POST /comfy/cancel`
Body `{"prompt_id": "..."}`. Removes it from the queue, or stops it if running.

### `GET /comfy/image?filename=&subfolder=&type=output`
The image bytes from ComfyUI.
