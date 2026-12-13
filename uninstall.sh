#!/usr/bin/env bash
# Removes the PC Command Center agent from this PC.
#   curl -fsSL https://raw.githubusercontent.com/AviNull/pc-command-center/main/uninstall.sh | bash
set -euo pipefail
systemctl --user disable --now pc-agent.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/pc-agent.service"
systemctl --user daemon-reload
tmux -L pcagent kill-server 2>/dev/null || true
rm -rf "$HOME/.local/share/pc-command-center" "$HOME/.local/state/pc-agent"
rm -f "$HOME/.local/bin/pc-agent-apps"
sudo rm -f /etc/polkit-1/rules.d/49-pc-agent.rules
echo "Agent removed. Your settings are still in ~/.config/pc-agent (delete that folder to remove them too)."
