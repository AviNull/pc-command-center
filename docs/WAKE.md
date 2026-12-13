# Wake-on-LAN (turn Redline on from your phone)

When Redline is off, its card on the control page shows a **⏰ Wake up Redline** button. Tapping it makes the home lab shout a special "wake up" message (a *magic packet*) across your home network. Redline's network card hears it and powers the PC on.

**Wired PCs only.** Vector is on Wi-Fi, and Wi-Fi cards can't listen while the PC is off, so Vector gets no Wake button.

**Words used here**
- **MAC address:** the network card's fixed ID, like `a8:a1:59:12:34:56`. The wake message is addressed to it.
- **BIOS / UEFI:** the setup screen you get by pressing a key (usually **Del** or **F2**) right as the PC starts.

You'll do three things, once: turn it on in the BIOS, turn it on in Linux, and give the control page Redline's MAC address.

## 1. Turn it on in the BIOS (on Redline)

1. Restart Redline and tap **Del** (or **F2**) until the setup screen opens. Switch to **Advanced Mode** if there is one (often **F7**).
2. Look for a setting with one of these names and set it to **Enabled**. It's usually under **Advanced > APM**, **Power Management**, or **Wake Up Event Setup**:
   - **Wake on LAN**
   - **Power On By PCI-E** / **Resume By PCI-E Device** / **PME Event Wake Up**
3. If you see **ErP Ready** or **ErP / EuP** or **Deep Sleep**, set it to **Disabled**. When it's on, the network card gets no power when the PC is off and can't hear the wake message.
4. Save and exit (usually **F10**).

## 2. Turn it on in Linux (on Redline)

Easiest: re-run the agent installer. It now turns wake-on-LAN on for the wired connection (saved permanently in NetworkManager) and prints the MAC address at the end:

```bash
curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/install.sh | bash
```

Look for the **Wake MAC** line in the summary.

<details><summary>Doing it by hand instead</summary>

```bash
# Find the wired connection's name (TYPE = ethernet)
nmcli connection show --active
# Turn on wake-on-LAN for it, permanently (put the name in the quotes)
sudo nmcli connection modify "Wired connection 1" 802-3-ethernet.wake-on-lan magic
sudo nmcli device reapply "$(nmcli -t -f DEVICE,TYPE device | awk -F: '$2=="ethernet"{print $1; exit}')"
```
</details>

**Only need the MAC address?** Run this on Redline:

```bash
cat /sys/class/net/$(nmcli -t -f DEVICE,TYPE device | awk -F: '$2=="ethernet"{print $1; exit}')/address
```

**Check it's armed** (optional): `sudo pacman -S --needed ethtool`, then `sudo ethtool $(nmcli -t -f DEVICE,TYPE device | awk -F: '$2=="ethernet"{print $1; exit}') | grep Wake-on`. You want `Wake-on: g`. (`Supports Wake-on` lists what the card can do; the plain `Wake-on` line is what's on.)

## 3. Give the control page the MAC address (on ZimaOS)

1. ZimaOS dashboard > **⋯** on the PC Command Center tile > **Settings**.
2. Add two environment variables, then click **Save**:

   | Name | Value |
   |---|---|
   | `PC1_MAC` | Redline's MAC, e.g. `a8:a1:59:12:34:56` |
   | `PC1_WOL_BROADCAST` | `192.168.0.255` (your home network's "everyone" address; optional but helps) |

3. Make sure the page is on the newest version and picks up the settings. Log in to the home lab (`ssh <user>@100.64.37.15`) and run:

   ```bash
   sudo docker pull ghcr.io/avinull/pc-command-center-web:latest && sudo docker compose --project-directory /var/lib/casaos/apps/custom__ienzaqwc up -d --force-recreate
   ```

## 4. Test it

1. On the page, open **Restart / shut down** on Redline and tap **Shut down**.
2. Wait until Redline is fully off (fans stopped), plus about 20 seconds.
3. Tap **⏰ Wake up Redline**. The card says "Waking up…" and checks every 5 seconds. Redline should show as online within about a minute (it has to boot and log in first).

## If it doesn't wake

| What happens | Try |
|---|---|
| Page says "Couldn't send the wake signal" | The home lab couldn't send on the home network. Send Claude the error text. |
| Nothing happens at all | Re-check step 1, especially **ErP** set to **Disabled**. Then check `Wake-on: g` (step 2). |
| Works after a restart but not after a shutdown | **ErP / Deep Sleep** is still on, or the BIOS setting is named something else. Look again in the power section. |
| Worked once, then stopped | Something reset the card's setting. Re-run the installer, or the `nmcli connection modify` line. |
| Redline turns on but stays "offline" on the page | It's booted but the agent or Tailscale isn't up yet. Give it another minute. |
| Works when Redline was shut down normally, not after a power cut | Normal on most boards. Turn on **Restore on AC Power Loss: Power On** in the BIOS if you want it to start after outages. |

Wake works from anywhere (not just home): your phone asks the home lab over Tailscale, and the home lab sends the wake message on your home network.
