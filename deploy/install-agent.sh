#!/usr/bin/env bash
# Installs the guest agent on Linux. Usage: sudo ./install-agent.sh https://backup:8443 FINGERPRINT
set -euo pipefail
[[ $EUID -eq 0 && $# -eq 2 ]] || { echo "usage: sudo $0 SERVER FINGERPRINT" >&2; exit 1; }
install -m 755 "$(dirname "$0")/vmbackup-agent" /usr/local/sbin/vmbackup-agent
/usr/local/sbin/vmbackup-agent enroll -server "$1" -fingerprint "$2"
cat >/etc/systemd/system/vmbackup-agent.service <<'UNIT'
[Unit]
Description=VMware Backup guest agent
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/sbin/vmbackup-agent run
Restart=always
RestartSec=30
NoNewPrivileges=yes
ProtectHome=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now vmbackup-agent
echo "Installed. Choose this machine's volumes in the console, under Guest agents."
