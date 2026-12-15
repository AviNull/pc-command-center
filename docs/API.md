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

`/status` also has the GPU and disk watch:
```json
"gpus": [{"vendor": "amd", "name": "Radeon RX 9070 XT", "vram_used_gb": 12.1, "vram_total_gb": 15.9, "vram_percent": 76.1,
          "temp_c": 64.0, "hotspot_c": 78.0, "mem_temp_c": 70.0, "busy_percent": 98, "power_w": 212.0}],
"drives": [{"label": "Games", "mount": "/mnt/Games", "device": "/dev/sda1", "fstype": "ext4",
            "total_gb": 1863.0, "used_gb": 1723.0, "free_gb": 140.0, "percent": 92.5, "level": "warn"}]
```
GPUs come from `nvidia-smi` (NVIDIA) or `/sys/class/drm` (AMD), biggest VRAM first; built-in graphics are dropped when there's a real card. Sizes are GiB. Any field can be `null`.
Drives are real filesystems only (no tmpfs, snaps, `/boot`); btrfs subvolumes on one partition show once. `level` is `critical` at 95%+ full or under 10 GB left, `warn` at 90%+ or under 20 GB left, else `ok` (the "GB left" rules skip drives under 100 GB).

`state` is `running`, `starting` (its service is up but the port isn't answering yet, e.g. loading a model) or `stopped`. `conflicts` lists apps that get stopped first when this one starts (shared GPU). `start_source` is `config`, `service`, `learned`, `found`, or `null` (doesn't know how to start it yet). See [APPS.md](APPS.md).

## `GET /apps`
`{"apps": [...]}`: the same entries as `services` above.

## `POST /apps/start`
Body `{"app": "comfyui"}`. Stops conflicting apps first, then starts the app's own systemd user service if it has one, otherwise runs it as the unit `pcapp-<id>`. Waits up to ~15 s for its port. Returns `{"ok", "message", "source"}`; if it dies right away, `ok: false` plus `log` (last lines it printed).

## `POST /apps/stop`
Body `{"app": "comfyui"}`. SIGTERM, then SIGKILL after the app's `stop_timeout`. Works for apps started by hand too.

## `POST /display`
Body `{"state": "off" | "on"}` → `{"ok": true, "state": "off", "message": "Screens are going dark."}`

## `GET /display`
Are the monitors on right now? Asks KWin through `kscreen-doctor --dpms show` (Plasma 6.3+), so it also sees screens that went dark by themselves after the idle timeout.
```json
{"state": "off", "screens": [{"name": "DP-1", "mode": "off", "on": false}], "message": "",
 "timer": {"active": true, "due_at": 1797000600, "seconds_left": 583}}
```
`state` is `on`, `off`, `some` (mixed) or `unknown` (then `message` says why). `/status` includes the same object as `screens`.

## `POST /display/timer`
Body `{"minutes": 10}` (1 to 240) starts a "screens off in N minutes" timer, replacing any running one. Body `{"cancel": true}` stops it. Returns `{"ok", "message"}` plus the `timer` fields. The timer lives in the agent, so it keeps going with the phone closed, but an agent restart drops it.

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

Every item also has `key`, `can_close`, `close_label` ("Close Firefox"), `close_warning`, `close_note` (why there's no Close button: system-owned, part of the desktop, or no matching program) and `can_pause` (a media player from that app is playing).

## `POST /blockers/act`
Body `{"key": "<item key>", "action": "close" | "pause"}`. The agent re-reads the list and finds the program itself; it never kills a PID sent by the caller. `close` sends SIGTERM to the app's main process, waits 8 s, then SIGKILL. It refuses root-owned processes, desktop parts (plasmashell, kwin, PowerDevil, portals, PipeWire...) and the agent itself. `pause` sends MPRIS `Pause` to that app's playing media players.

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

### `POST /comfy/claude` (Claude mode)
Body `{"idea": "plain words", "workflow": "", "generate": true}`. `workflow` is `""` (Claude picks), `"__new__"` (build a new one) or a saved workflow's name. Starts Claude Code headless (`claude -p`, your normal Claude login) in `~/.local/state/pc-agent/claude-gen`, a folder the agent fills with ComfyUI's `/object_info` (one file per node), the installed models and your saved workflows. Claude may only read that folder (Read/Grep/Glob). New workflows are checked against `/object_info` (node types, required inputs, allowed values, links) and sent back to Claude to fix, twice at most, then saved as `Claude - <name>.json` in the first workflows folder. Returns `{"ok": true, "id": "..."}`, or `ok: false` (with `id`) if Claude is already working on one. Set `claude_model` in the config to pick a model.

### `GET /comfy/claude/{id}`
`state`: `working` (`step`, `seconds`), `done` (`result: {workflow, new_workflow, prompt, negative, width, height, note, prompt_id?, seed?}`; `prompt_id` is there when `generate` was true), `error` / `cancelled` / `lost` (`message`).

### `POST /comfy/claude/cancel`
Body `{"id": "..."}`. Stops Claude.
