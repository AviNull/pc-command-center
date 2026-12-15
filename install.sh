#!/usr/bin/env bash
# PC Command Center agent installer (CachyOS / Arch, KDE Plasma).
# Run as your normal user, NOT with sudo:
#   curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/install.sh | bash
# Running it again updates the agent and keeps your settings.
set -euo pipefail

REPO_URL="https://github.com/AviNull/pc-command-center.git"
APP_DIR="$HOME/.local/share/pc-command-center"
CONF_DIR="$HOME/.config/pc-agent"
CONF="$CONF_DIR/config.toml"
UNIT_DIR="$HOME/.config/systemd/user"
POLKIT_RULE="/etc/polkit-1/rules.d/49-pc-agent.rules"

say()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
  echo "Please run this as your normal user (no sudo). It will ask for your password when needed."
  exit 1
fi

say "Checking needed programs (python, git, tmux)"
MISSING=""
command -v python3 >/dev/null || MISSING="$MISSING python"
command -v git     >/dev/null || MISSING="$MISSING git"
command -v tmux    >/dev/null || MISSING="$MISSING tmux"
if [ -n "$MISSING" ]; then
  echo "Installing:$MISSING (asks for your password)"
  if ! command -v pacman >/dev/null || ! sudo pacman -S --needed --noconfirm $MISSING; then
    warn "Couldn't install:$MISSING"
    echo "    If pacman complained about a repo database (like 'could not find database'),"
    echo "    a broken extra repo in /etc/pacman.conf is the cause. Ask Claude for help with it."
    for need in python3 git; do
      command -v "$need" >/dev/null || { echo "$need is required, stopping."; exit 1; }
    done
    warn "Continuing without tmux: everything works except the Claude Remote Control button."
  fi
else
  echo "All there."
fi

say "Allowing the agent to restart/shut down this PC (no password prompt)"
sudo tee "$POLKIT_RULE" >/dev/null <<EOF
// Installed by PC Command Center: lets $USER reboot/power off without a prompt.
polkit.addRule(function(action, subject) {
  if (subject.user == "$USER" &&
      (action.id.indexOf("org.freedesktop.login1.reboot") == 0 ||
       action.id.indexOf("org.freedesktop.login1.power-off") == 0)) {
    return polkit.Result.YES;
  }
});
EOF
sudo chmod 644 "$POLKIT_RULE"

say "Turning on wake-on-LAN for wired connections"
WOL_MAC=""
if command -v nmcli >/dev/null; then
  for dev in $(nmcli -t -f DEVICE,TYPE device 2>/dev/null | awk -F: '$2=="ethernet"{print $1}'); do
    uuid="$(nmcli -t -f UUID,DEVICE connection show --active 2>/dev/null | awk -F: -v d="$dev" '$2==d{print $1; exit}')"
    [ -n "$uuid" ] || continue
    # Saved in the connection, so it survives reboots.
    if sudo nmcli connection modify "$uuid" 802-3-ethernet.wake-on-lan magic; then
      sudo nmcli device reapply "$dev" >/dev/null 2>&1 || true
      command -v ethtool >/dev/null && sudo ethtool -s "$dev" wol g >/dev/null 2>&1 || true
      WOL_MAC="$(cat "/sys/class/net/$dev/address" 2>/dev/null || true)"
      echo "Wake-on-LAN is on for $dev ($WOL_MAC)."
      break
    fi
  done
fi
[ -n "$WOL_MAC" ] || echo "No wired (ethernet) connection found, so no wake-on-LAN here. That's normal on Wi-Fi."

say "Downloading the agent"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch --quiet origin main
  git -C "$APP_DIR" reset --quiet --hard origin/main
else
  rm -rf "$APP_DIR"
  git clone --quiet --depth 1 "$REPO_URL" "$APP_DIR"
fi

say "Setting up Python packages"
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/agent/requirements.txt"

mkdir -p "$CONF_DIR"
NEW_CONF="no"
if [ ! -f "$CONF" ]; then
  NEW_CONF="yes"
  say "Creating your settings file"
  TOKEN="$("$APP_DIR/venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')"
  ROOTS=""
  for d in Projects projects Code code dev src git repos; do
    [ -d "$HOME/$d" ] && ROOTS="$ROOTS\"~/$d\", "
  done
  if [ -z "$ROOTS" ]; then mkdir -p "$HOME/Projects"; ROOTS="\"~/Projects\", "; fi
  ROOTS="[${ROOTS%, }]"
  sed -e "s|CHANGE-ME-to-a-long-random-string|$TOKEN|" \
      -e "s|^rc_roots = .*|rc_roots = $ROOTS|" \
      "$APP_DIR/agent/config.example.toml" > "$CONF"
  chmod 600 "$CONF"
else
  say "Keeping your existing settings ($CONF)"
  # Settings files from before the Kobold buttons: add Kobold, but only if this PC has it.
  has_kobold() {
    [ -f "$HOME/.config/systemd/user/koboldcpp.service" ] && return 0
    compgen -G "$HOME/koboldcpp*" >/dev/null || compgen -G "$HOME/*/koboldcpp*" >/dev/null \
      || compgen -G "$HOME/*/bin/koboldcpp*" >/dev/null || compgen -G "$HOME/Downloads/koboldcpp*" >/dev/null
  }
  if ! grep -qi 'kobold' "$CONF" && has_kobold; then
    printf '\n[[services]]\nname = "Kobold"\nport = 5001\nmatch = ["kobold"]\n' >> "$CONF"
    echo "Added Kobold (port 5001) to the apps it watches."
  fi
fi

WF_DIR="$("$APP_DIR/venv/bin/python" -c "import tomllib,sys,os; c=tomllib.load(open(sys.argv[1],'rb')); print(os.path.expanduser((c.get('comfy_workflows') or ['~/ComfyUI Phone Workflows'])[0]))" "$CONF")"
mkdir -p "$WF_DIR"

say "Installing the background service"
mkdir -p "$UNIT_DIR" "$HOME/.local/bin"
cat > "$HOME/.local/bin/pc-agent-apps" <<EOF
#!/bin/sh
# Shows how the phone page will start each app (ComfyUI, Kobold, Lumiverse...).
cd "$APP_DIR/agent" && PYTHONPATH="$APP_DIR/agent" exec "$APP_DIR/venv/bin/python" -m pcagent.apps "\$@"
EOF
chmod +x "$HOME/.local/bin/pc-agent-apps"
cat > "$UNIT_DIR/pc-agent.service" <<EOF
[Unit]
Description=PC Command Center agent
After=graphical-session.target

[Service]
WorkingDirectory=$APP_DIR/agent
Environment=PYTHONPATH=$APP_DIR/agent
Environment=PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin
ExecStart=$APP_DIR/venv/bin/python -m pcagent.main
Restart=always
RestartSec=5
# Keep Claude Remote Control sessions alive when the agent restarts or updates.
KillMode=process

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --quiet pc-agent.service
systemctl --user restart pc-agent.service

read_conf() { "$APP_DIR/venv/bin/python" -c "import tomllib,sys; print(tomllib.load(open(sys.argv[1],'rb')).get(sys.argv[2], sys.argv[3]))" "$CONF" "$1" "$2"; }
TOKEN="$(read_conf token '')"
PORT="$(read_conf port 8765)"
TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"

OK="no"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if curl -fsS "http://${TS_IP:-127.0.0.1}:$PORT/api/v1/ping" >/dev/null 2>&1; then OK="yes"; break; fi
done

command -v claude >/dev/null || [ -x "$HOME/.local/bin/claude" ] || \
  warn "Claude Code ('claude') wasn't found. The Remote Control button needs it."

echo
echo "======================================================"
echo " PC Command Center agent installed on $(hostname)"
echo "======================================================"
echo " Address : http://${TS_IP:-<tailscale not up>}:$PORT"
if [ "$NEW_CONF" = "yes" ]; then
  echo " Token   : $TOKEN"
else
  echo " Token   : unchanged (it's in $CONF if you ever need it)"
fi
echo " Running : $OK"
[ -n "$WOL_MAC" ] && echo " Wake MAC: $WOL_MAC"
echo
echo " Phone image workflows go in: $WF_DIR"
PYTHONPATH="$APP_DIR/agent" "$APP_DIR/venv/bin/python" -m pcagent.apps 2>/dev/null || true
echo " (Check this again any time with: pc-agent-apps)"
echo " (Only want some apps on this PC's card? Example: pc-agent-apps --only ComfyUI)"
echo
if [ "$NEW_CONF" = "yes" ]; then
  echo " Put the Address and Token in the control page's settings on ZimaOS (PCn_URL and PCn_TOKEN)."
  echo " The token is a password for this PC: don't paste it into chats or screenshots."
else
  echo " Updated. Nothing to change on ZimaOS."
fi
echo " Settings: $CONF"
if [ "$OK" = "no" ]; then
  echo
  warn "The agent didn't answer yet. See what happened with:"
  echo "   journalctl --user -u pc-agent -n 30 --no-pager"
fi
