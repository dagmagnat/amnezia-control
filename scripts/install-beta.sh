#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run with sudo on a clean test VPS.'; exit 1; }
for path in /opt/amnezia-control /var/lib/amnezia-control /etc/amnezia-control \
            /etc/systemd/system/amnezia-control.service /etc/nginx/sites-available/amnezia-control; do
  [[ ! -e $path && ! -L $path ]] || { echo "Existing installation found: $path. Use a separate test VPS."; exit 1; }
done
if ! command -v git >/dev/null; then
  apt-get update
  apt-get install -y git ca-certificates
fi
work=$(mktemp -d /tmp/ac-beta-install.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
git clone --depth 1 --branch beta --single-branch https://github.com/dagmagnat/amnezia-control.git "$work/source"
grep -Fxq 'amnezia-control-as-beta' "$work/source/BETA_CHANNEL"
bash "$work/source/scripts/install.sh" --source "$work/source"
