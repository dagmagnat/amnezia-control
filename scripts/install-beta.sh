#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run with sudo.'; exit 1; }
app=/opt/amnezia-control
data=/var/lib/amnezia-control
existing=no
for path in "$app" "$data" /etc/amnezia-control \
            /etc/systemd/system/amnezia-control.service /etc/nginx/sites-available/amnezia-control; do
  if [[ -e $path || -L $path ]]; then existing=yes; break; fi
done
if [[ $existing == yes ]]; then
  if [[ ! -s $data/control.db || ! -f $app/backend/app.py ||
        ! -x $app/.venv/bin/python || ! -s /etc/amnezia-control/panel.env ||
        ! -f /etc/systemd/system/amnezia-control.service ]]; then
    echo 'Found an incomplete Amnezia Control installation. Check the existing installation before upgrading.' >&2
    exit 1
  fi
  if grep -Fxq 'amnezia-control-as-beta' "$app/BETA_CHANNEL" 2>/dev/null; then
    exec bash "$app/scripts/update.sh"
  fi
  printf 'Обнаружена установленная панель Amnezia Control.\nОбновить существующую панель до бета-версии? [y/N] '
  if ! read -r answer || [[ ${answer,,} != y && ${answer,,} != yes ]]; then
    printf '\nОбновление отменено.\n'
    exit 0
  fi
  umask 077
  work=$(mktemp -d /tmp/ac-beta-install.XXXXXX)
  trap 'rm -rf -- "$work"' EXIT
  curl -fsSL --retry 2 https://raw.githubusercontent.com/dagmagnat/amnezia-control/beta/scripts/update.sh -o "$work/update.sh"
  bash "$work/update.sh" --upgrade-stable
  exit
fi
if ! command -v git >/dev/null; then
  apt-get update
  apt-get install -y git ca-certificates
fi
work=$(mktemp -d /tmp/ac-beta-install.XXXXXX)
trap 'rm -rf -- "$work"' EXIT
git clone --depth 1 --branch beta --single-branch https://github.com/dagmagnat/amnezia-control.git "$work/source"
grep -Fxq 'amnezia-control-as-beta' "$work/source/BETA_CHANNEL"
bash "$work/source/scripts/install.sh" --source "$work/source"
