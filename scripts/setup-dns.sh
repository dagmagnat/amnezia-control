#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
if ! command -v dnsmasq >/dev/null; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y dnsmasq-base
fi
install -m 644 /opt/amnezia-control/systemd/ac-dns.service /etc/systemd/system/ac-dns.service
systemctl daemon-reload
systemctl enable ac-dns.service
systemctl restart ac-dns.service
systemctl is-active --quiet ac-dns.service
