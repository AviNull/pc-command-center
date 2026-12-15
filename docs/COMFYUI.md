# Generate images from your phone (ComfyUI)

The control page has a **🎨 Generate** card. It has two modes: **Manual** (below) and **🤖 Claude** (see "Claude mode"). In Manual you type a prompt, tap Generate, watch the progress bar, and the finished picture shows up on your phone with a **Save image** button. It runs on Redline by default; pick Vector from the menu at the top of the card if you want.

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

## 🤖 Claude mode

Tap **🤖 Claude** at the top of the card. Type what you want in plain words and tap **Ask Claude**. Claude Code runs on the PC, looks at what's actually installed there (checkpoints, LoRAs, custom nodes and your saved workflows), picks a workflow, writes the prompt and negative prompt in the style that model likes, picks a size, and starts the picture. It usually takes 15 to 60 seconds before ComfyUI starts.

- **Workflow menu:** "Claude picks the best one" (default), "Build a new workflow", or one of yours.
- **New workflows:** ask for one ("make me a workflow with my anime LoRA and a hires fix"), or pick "Build a new workflow". Claude builds it, the PC checks every node, model and setting against ComfyUI, and Claude fixes anything wrong. It's saved in `ComfyUI Phone Workflows` as **Claude - <name>**, so it's in Manual mode too. Open it in ComfyUI on the PC if you want to see or tweak it.
- **Generate right away:** on by default. Untick it to read Claude's prompt first, then tap **Generate this**.
- **Edit in Manual** copies Claude's workflow, prompt and size into Manual mode so you can tweak and re-run.
- It uses your normal Claude login on the PC (the same one `claude rc` uses), so no API key and no extra bill. It counts toward your Claude plan's usage.
- ComfyUI has to be running on that PC (Claude needs to ask it what's installed).

If it says Claude **isn't signed in**: open Konsole on that PC, run `claude`, log in, close it, and try again.

Optional: to choose the model Claude mode uses, add `claude_model = "sonnet"` (or `"opus"`, `"haiku"`) to `~/.config/pc-agent/config.toml`, then `systemctl --user restart pc-agent`.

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
| Claude mode: "isn't signed in" | In Konsole on that PC run `claude` once and log in. |
| Claude mode: "still had problems after trying to fix them" | Try again, or describe it differently. Picking one of your own workflows always works. |
| ComfyUI refused the workflow (e.g. a model "not in list") | The workflow points at a model that isn't on that PC. Export it again from the PC you're generating on. |

## Settings (optional)

In `~/.config/pc-agent/config.toml`, above the `[[services]]` lines:

```toml
comfy_url = "http://127.0.0.1:8188"           # if ComfyUI uses another port
comfy_workflows = ["~/ComfyUI Phone Workflows"]  # add more folders if you like
```

Then `systemctl --user restart pc-agent`.
