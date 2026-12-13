# Install the control page on ZimaOS

The page runs as one small app (a Docker container) on the ZimaOS home lab. It talks to the agents on Redline and Vector over Tailscale. You'll do this once; updates are one click.

You need: the **Address** and **Token** each PC's installer printed.

## 1. Fill in the settings

Copy [`docker-compose.yml`](../docker-compose.yml) into a note and replace:

- `PASTE-REDLINE-TOKEN-HERE` with Redline's token
- `PASTE-VECTOR-TOKEN-HERE` with Vector's token

Check the two `PCx_URL` lines match each PC's Address. Keep this text private (it holds the tokens). Don't commit it to GitHub.

## 2. Add the app in ZimaOS

1. Open the ZimaOS dashboard in a browser.
2. Open the **App Store**, then click **Custom Install** (top right). On some versions it's the **+** on the dashboard, then **Install a customized app**.
3. In the window that opens, click the **Import** icon (top right).
4. Choose the **Docker Compose** tab, paste your filled-in text, and click **Submit**.
5. The form fills itself in. Check that **Network** says **host**. Click **Install**.
6. Wait for the PC Command Center tile to appear on the dashboard.

## 3. Turn on HTTPS (so Chrome is happy)

Tailscale can give the page a real `https://` address that only your own devices can open. Do this once.

**A. Allow HTTPS in Tailscale (on any device)**
1. Open https://login.tailscale.com/admin/dns and sign in.
2. Make sure **MagicDNS** is on (it usually is).
3. Scroll to **HTTPS Certificates**, click **Enable HTTPS**, and confirm.

**B. Tell the home lab to serve the page over HTTPS (from Redline)**
1. Open Konsole on Redline and log in to the home lab: `ssh <your ZimaOS username>@<home lab 100.x address>`
2. Find the name of the Tailscale app's container:
   ```bash
   sudo docker ps --format '{{.Names}}' | grep -i tailscale
   ```
3. Turn on HTTPS, putting the name it printed in place of `TAILSCALE-NAME`:
   ```bash
   sudo docker exec TAILSCALE-NAME tailscale serve --bg http://127.0.0.1:8780
   ```
   It prints the page's address, like `https://zimaos.tail1234.ts.net/`. The first visit can take about 30 seconds while the certificate is made.

This keeps working after restarts. To undo it: `sudo docker exec TAILSCALE-NAME tailscale serve reset`.

If step 2 prints nothing, Tailscale isn't in a container. Run `sudo tailscale serve --bg http://127.0.0.1:8780` instead.

## 4. Open it on your phone

1. Make sure Tailscale is on on your phone.
2. Open the `https://....ts.net` address from step 3. (Plain `http://<home lab 100.x address>:8780` also works, but Chrome warns about it and won't install it as an app.)
3. Add it to your home screen: **⋮ > Add to Home screen** (Android Chrome) or **Share > Add to Home Screen** (iPhone).

Clicking the tile on the ZimaOS dashboard opens the page through your home network address, which the page refuses on purpose. Use the Tailscale address.

## Change a setting later

On the ZimaOS dashboard, click the **⋯** on the PC Command Center tile, then **Settings**. Edit the environment variables (for example a new token) and click **Save**. The app restarts with the new values.

| Setting | What it does |
|---|---|
| `PC1_NAME`, `PC1_URL`, `PC1_TOKEN` | First PC. Add `PC3_...` for a third PC (up to `PC9`). |
| `PC1_MAC` | Optional. That PC's wired MAC address. Adds a **Wake** button when it's off. See [WAKE.md](WAKE.md). |
| `PC1_WOL_BROADCAST` | Optional. Your home network's broadcast address (like `192.168.0.255`) for the wake message. |
| `PORT` | Port the page uses (default `8780`). |
| `ALLOW_FROM` | `tailscale` (default) only answers Tailscale devices. `any` also allows your home network. |

## Update

ZimaOS doesn't notice new versions of this app by itself, and its **Update** button doesn't restart it. Log in to the home lab (`ssh <user>@<home lab 100.x address>`) and run:

```bash
sudo docker pull ghcr.io/avinull/pc-command-center-web:latest && sudo docker compose --project-directory /var/lib/casaos/apps/custom__ienzaqwc up -d --force-recreate
```

(`custom__ienzaqwc` is the folder ZimaOS made for this app. On a fresh install the name is different: `sudo ls /var/lib/casaos/apps/`.) Your phone shortcut keeps working; just reload the page.

## Troubleshooting

| You see | Fix |
|---|---|
| "Open this through Tailscale" | You opened it by the home network address. Use the `https://....ts.net` address. |
| The `ts.net` address shows "502" or "bad gateway" | The Tailscale app can't see the page. Send Claude the output of `sudo docker inspect TAILSCALE-NAME --format '{{.HostConfig.NetworkMode}}'`. |
| A PC says "Can't reach ..." | The PC is off, or Tailscale on the home lab can't reach it. From the home lab's terminal try `curl http://<PC address>/api/v1/ping`. |
| A PC says "rejected the token" | That PC's token in Settings is wrong. Copy it again from `~/.config/pc-agent/config.toml` on the PC. |
| Install fails with "denied" pulling the image | The image isn't public yet (see below). |

## For the repo owner (one time)

GitHub builds the image automatically when `web/` changes on `main`, at `ghcr.io/avinull/pc-command-center-web`. New GitHub packages start **private**, so ZimaOS can't download it until you flip it once:

1. Go to github.com > your profile > **Packages** > **pc-command-center-web**.
2. **Package settings** (right side) > **Danger Zone** > **Change visibility** > **Public** > type the name to confirm.

The image contains no tokens or personal settings, so public is safe.
