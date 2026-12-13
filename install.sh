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

say "Installing needed packages (asks for your password once)"
if command -v pacman >/dev/null; then
  sudo pacman -S --needed --noconfirm python git tmux
else
  warn "Not an Arch-based system; make sure python3, git and tmux are installed."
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
if [ ! -f "$CONF" ]; then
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
fi

say "Installing the background service"
mkdir -p "$UNIT_DIR"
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

TOKEN="$(sed -n 's/^token = "\(.*\)"/\1/p' "$CONF")"
PORT="$(sed -n 's/^port = \([0-9]*\)/\1/p' "$CONF")"; PORT="${PORT:-8765}"
TS_IP="$(tailscale ip -4 2>/dev/null | head -n1 || true)"

sleep 3
if curl -fsS "http://${TS_IP:-127.0.0.1}:$PORT/api/v1/ping" >/dev/null 2>&1; then
  OK="yes"
else
  OK="no"
fi

command -v claude >/dev/null || [ -x "$HOME/.local/bin/claude" ] || \
  warn "Claude Code ('claude') wasn't found. The Remote Control button needs it."

echo
echo "======================================================"
echo " PC Command Center agent installed on $(hostname)"
echo "======================================================"
echo " Address : http://${TS_IP:-<tailscale not up>}:$PORT"
echo " Token   : $TOKEN"
echo " Running : $OK"
echo
echo " Copy the Address and Token lines into the chat with Claude."
echo " Settings: $CONF"
if [ "$OK" = "no" ]; then
  echo
  warn "The agent didn't answer yet. See what happened with:"
  echo "   journalctl --user -u pc-agent -n 30 --no-pager"
fi
