# Generate images from your phone (ComfyUI)

The control page has a **🎨 Generate** card. You type a prompt, tap Generate, watch the progress bar, and the finished picture shows up on your phone with a **Save image** button. It runs on Redline by default; pick Vector from the menu at the top of the card if you want.

It uses your own ComfyUI workflows. You save each one once as a template.

## 1. Update the PCs (once)

On **each PC**, open Konsole and paste the usual install line (it updates and keeps your settings):

```bash
curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/install.sh | bash
```

This also creates a folder in your home folder called **`ComfyUI Phone Workflows`**.

## 2. Add a workflow (repeat for each one you want on the phone)

1. On the PC, open ComfyUI in the browser and load a workflow that already makes images you like.
2. Open the ComfyUI menu (the logo in the top-left corner) › **File** › **Export (API)**. Give it a short name like `SDXL portrait`. That name is what you'll see on your phone. (Older ComfyUI versions call it **Workflow › Export (API)**.)
3. It saves a `.json` file to **Downloads**. Move it into **`ComfyUI Phone Workflows`** in your home folder (drag it in Dolphin).
4. On your phone, tap **↻** at the top of the page. The workflow shows up in the list.

Use **Export (API)**, not the normal **Save** or **Export**. A normal save shows up in red on the phone with a note saying so.

The page fills in your prompt, negative prompt, size and seed automatically. Everything else (model, steps, LoRAs, sampler) stays exactly as it was in the workflow. To change those, change the workflow in ComfyUI and export it again over the old file.

## Tips

- **Seed:** leave it blank for a new picture every time. After a picture you like, tap **Keep this seed**, then tweak the prompt to get variations of it.
- **Size:** "Workflow's size" uses whatever was set in the workflow.
- **Negative prompt / size / seed** are hidden for workflows that don't have them (Flux workflows usually have no negative prompt).
- You can lock the phone while it works. When you come back the page picks up where it left off.
- ComfyUI must already be running on that PC. The card's dot shows green when it is.
- The pictures also land in ComfyUI's normal `output` folder on the PC, like any other run.

## If something's off

| What you see | Fix |
|---|---|
| "ComfyUI isn't running" | Start ComfyUI on that PC, then tap ↻. |
| "No workflows yet" | Put an Export (API) file in `~/ComfyUI Phone Workflows`, then tap ↻. |
| "This is a normal save" | Re-export with **File › Export (API)**. |
| "Couldn't find the prompt box" | The workflow uses an unusual text node. It still runs, but with the prompt saved inside it. Tell Claude which nodes it uses. |
| ComfyUI refused the workflow (e.g. a model "not in list") | The workflow points at a model that isn't on that PC. Export it again from the PC you're generating on. |

## Settings (optional)

In `~/.config/pc-agent/config.toml`, above the `[[services]]` lines:

```toml
comfy_url = "http://127.0.0.1:8188"           # if ComfyUI uses another port
comfy_workflows = ["~/ComfyUI Phone Workflows"]  # add more folders if you like
```

Then `systemctl --user restart pc-agent`.
