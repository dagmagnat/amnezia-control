#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
APP_DIR=/opt/amnezia-control
DATA_DIR=/var/lib/amnezia-control
UNIT_DIR=/etc/systemd/system
umask 077
WORK=$(mktemp -d /tmp/ac-update.XXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
SOURCE=''
RELEASE_VERSION=''
UPGRADE_STABLE=no
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) SOURCE=$(realpath "${2:?Source folder required}"); shift 2 ;;
    --version) RELEASE_VERSION=${2:?Beta release tag required}; shift 2 ;;
    --upgrade-stable) UPGRADE_STABLE=yes; shift ;;
    *) echo "Unknown argument: $1"; exit 2 ;;
  esac
done
exec 9>/run/lock/amnezia-control-beta-update.lock
flock -n 9 || { echo 'Another panel update is already running.' >&2; exit 1; }
if [[ $UPGRADE_STABLE == yes ]]; then
  [[ -s $DATA_DIR/control.db && -f $APP_DIR/backend/app.py && -x $APP_DIR/.venv/bin/python &&
     -s /etc/amnezia-control/panel.env && -f $UNIT_DIR/amnezia-control.service ]] || {
    echo 'A complete stable installation is required.' >&2; exit 1;
  }
  if [[ -e $APP_DIR/BETA_CHANNEL || -L $APP_DIR/BETA_CHANNEL ||
        $(systemctl show -p LoadState --value ac-as.service) != not-found ||
        -e $UNIT_DIR/ac-as.service || -L $UNIT_DIR/ac-as.service ]]; then
    echo 'This installation already has a Beta marker or AZ service.' >&2
    exit 1
  fi
  # A first upgrade must leave AZ disabled until it is configured in the panel.
  "$APP_DIR/.venv/bin/python" - "$DATA_DIR/control.db" <<'PY_STABLE'
import sqlite3
import sys
from pathlib import Path

with sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True) as db:
    if db.execute("SELECT 1 FROM settings WHERE key='as_activated' AND value='1'").fetchone():
        raise SystemExit('Existing AZ activation found in the stable database.')
PY_STABLE
else
  grep -Fxq 'amnezia-control-as-beta' "$APP_DIR/BETA_CHANNEL" || {
    echo 'Run the Beta installer to upgrade an existing stable panel.' >&2; exit 1;
  }
fi
[[ -z $SOURCE || -z $RELEASE_VERSION ]] || { echo 'Use either --source or --version'; exit 2; }
if [[ -z $SOURCE ]]; then
  # Verify the separate Beta archive before touching the running panel.
  python3 - "$WORK/source" "$RELEASE_VERSION" <<'PY_RELEASE'
import hashlib, io, json, pathlib, re, sys, tarfile, urllib.request
output = pathlib.Path(sys.argv[1])
version = sys.argv[2]
base = 'https://api.github.com/repos/dagmagnat/amnezia-control/releases'
if version and not re.fullmatch(r'beta-v[0-9]+\.[0-9]+\.[0-9]+-[0-9]+', version):
    raise ValueError('Expected --version beta-vMAJOR.MINOR.PATCH-N')
def download(url, limit):
    if not url.startswith('https://'):
        raise ValueError('HTTPS required')
    request = urllib.request.Request(url, headers={'User-Agent':'Amnezia-Control-updater'})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Release file exceeds size limit')
    return data
def is_beta(item):
    return (not item['draft'] and item['prerelease'] and
            re.fullmatch(r'beta-v[0-9]+\.[0-9]+\.[0-9]+-[0-9]+', item['tag_name']))
if version:
    release = json.loads(download(base + '/tags/' + version, 2*1024*1024))
else:
    published = json.loads(download(base + '?per_page=40', 2*1024*1024))
    release = next((item for item in published if is_beta(item)), None)
if not release or not is_beta(release):
    raise ValueError('No published Amnezia Control Beta release')
tag = release['tag_name']
if not re.fullmatch(r'beta-v[0-9]+\.[0-9]+\.[0-9]+-[0-9]+', tag):
    raise ValueError('Invalid release version')
name = 'amnezia-control-' + tag + '.tar.gz'
assets = {a['name']: a['browser_download_url'] for a in release['assets']}
checks = download(assets['SHA256SUMS'], 65536).decode('ascii')
expected = dict((line.split()[1],line.split()[0]) for line in checks.splitlines() if line.strip())[name]
archive = download(assets[name], 100*1024*1024)
if hashlib.sha256(archive).hexdigest() != expected:
    raise ValueError('Release SHA-256 mismatch')
with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as source:
    members = source.getmembers()
    if sum(m.size for m in members) > 300*1024*1024 or len(members) > 10000:
        raise ValueError('Archive exceeds extraction limits')
    for member in members:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or '..' in path.parts or not (member.isdir() or member.isfile()):
            raise ValueError('Unsafe release archive entry')
    output.mkdir(parents=True, exist_ok=False)
    for member in members:
        target = output / member.name
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.extractfile(member).read())
print('Verified release ' + tag)
PY_RELEASE
  SOURCE=$WORK/source
fi
[[ -f $SOURCE/backend/manage.py && -f $SOURCE/dist/app.js ]] || { echo 'Incomplete release archive';exit 1; }
grep -Fxq 'amnezia-control-as-beta' "$SOURCE/BETA_CHANNEL" || { echo 'Expected Beta source'; exit 1; }
if [[ $UPGRADE_STABLE == yes ]]; then
  grep -Fxq 'stable-upgrade-v1' "$SOURCE/BETA_CHANNEL" || { echo 'This release does not support a stable-to-Beta upgrade.' >&2; exit 1; }
  command -v rsync >/dev/null
  # Install the additional Python dependency before taking the web panel down.
  "$APP_DIR/.venv/bin/python" -m pip install -r "$SOURCE/requirements.txt"
else
  apt-get update
  apt-get install -y rsync python3-venv iptables nftables wireguard-tools
fi
install -d -m 700 /root/amnezia-control-backups
BACKUP_DIR=$(mktemp -d "/root/amnezia-control-backups/$(date +%Y%m%d-%H%M%S)-XXXXXX")
app_excludes=(--exclude=.git --exclude=.venv --exclude=work --exclude=outputs)
install -d -m 700 "$BACKUP_DIR/source"
rsync -a "${app_excludes[@]}" "$APP_DIR/" "$BACKUP_DIR/source/"
services=(amnezia-control)
if [[ $UPGRADE_STABLE == no ]]; then services+=(ac-as); fi
files_changed=no
rollback(){
  local failed=0
  echo "Update failed. Restoring previous application. Backup: $BACKUP_DIR"
  if [[ $files_changed == yes ]]; then
    systemctl stop "${services[@]}" || failed=1
    if [[ $UPGRADE_STABLE == yes && -f $UNIT_DIR/ac-as.service ]]; then
      systemctl disable --now ac-as.service || failed=1
      rm -f -- "$UNIT_DIR/ac-as.service" "$DATA_DIR/as-status.json" || failed=1
    fi
    rsync -a --delete "${app_excludes[@]}" "$BACKUP_DIR/source/" "$APP_DIR/" || failed=1
    rm -f -- "$DATA_DIR"/{control,traffic}.db-{wal,shm} || failed=1
    if [[ $UPGRADE_STABLE == yes ]]; then
      tar -xzf "$BACKUP_DIR/state.tar.gz" -C / ./var/lib/amnezia-control/ || failed=1
    else
      tar -xzf "$BACKUP_DIR/state.tar.gz" -C / || failed=1
    fi
    systemctl daemon-reload || failed=1
  fi
  systemctl start "${services[@]}" || failed=1
  if (( failed )); then
    echo "Rollback needs attention. Backup directory: $BACKUP_DIR" >&2
  fi
}
trap 'status=$?; trap - EXIT; rollback; rm -rf -- "$WORK"; exit "$status"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
systemctl stop "${services[@]}"
if ! bash "$SOURCE/scripts/backup.sh" "$BACKUP_DIR/state.tar.gz" --root-layout; then
  echo 'Could not verify the server backup. Update cancelled.'
  exit 1
fi
files_changed=yes
rsync -a "${app_excludes[@]}" "$SOURCE/" "$APP_DIR/"
find "$APP_DIR/scripts" -name '*.sh' -exec sed -i 's/\r$//' {} +
chmod +x "$APP_DIR"/scripts/*.sh
export AMNEZIA_CONTROL_ROOT=$APP_DIR AMNEZIA_CONTROL_DATA=$DATA_DIR
if [[ $UPGRADE_STABLE == no ]]; then
  bash "$APP_DIR/scripts/install-engines.sh"
  install -d -m 700 /etc/amnezia-control /etc/wireguard /etc/amnezia/amneziawg
  "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
fi
"$APP_DIR/.venv/bin/python" "$APP_DIR/backend/manage.py" migrate
if [[ $UPGRADE_STABLE == no ]]; then
  "$APP_DIR/.venv/bin/python" "$APP_DIR/backend/manage.py" web-limits
  install -m 644 "$APP_DIR/systemd/amnezia-control.service" "$UNIT_DIR/amnezia-control.service"
  install -m 644 "$APP_DIR/systemd/ac-awg@.service" "$UNIT_DIR/ac-awg@.service"
  systemctl daemon-reload
  bash "$APP_DIR/scripts/setup-warp-units.sh"
  bash "$APP_DIR/scripts/setup-dns.sh"
fi
install -m 644 "$APP_DIR/systemd/ac-as.service" "$UNIT_DIR/ac-as.service"
systemctl daemon-reload
systemctl enable ac-as
systemctl reset-failed amnezia-control
systemctl start amnezia-control
systemctl restart ac-as
bash "$APP_DIR/scripts/wait-panel.sh"
systemctl is-active --quiet amnezia-control
systemctl is-active --quiet ac-as
if [[ $UPGRADE_STABLE == no ]]; then bash "$APP_DIR/scripts/setup-awg-reply.sh"; fi
trap 'rm -rf -- "$WORK"' EXIT
printf 'Updated successfully. Backup / Копия: %s\n' "$BACKUP_DIR"
echo 'Existing VPN keys and Nginx IP:port settings preserved. Refresh browser with Ctrl+F5.'
