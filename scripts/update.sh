#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
APP_DIR=/opt/amnezia-control
grep -Fxq 'amnezia-control-as-beta' "$APP_DIR/BETA_CHANNEL" || {
  echo 'This updater is for an existing Beta installation only.'; exit 1;
}
WORK=$(mktemp -d /tmp/ac-update.XXXXXX)
trap 'rm -rf -- "$WORK"' EXIT
SOURCE=''
RELEASE_VERSION=''
while [[ $# -gt 0 ]]; do
  case "$1" in
    --source) SOURCE=$(realpath "${2:?Source folder required}"); shift 2 ;;
    --version) RELEASE_VERSION=${2:?Beta release tag required}; shift 2 ;;
    *) echo "Unknown argument: $1"; exit 2 ;;
  esac
done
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
apt-get update
apt-get install -y rsync python3-venv iptables nftables wireguard-tools
BACKUP_DIR=/root/amnezia-control-backups/$(date +%Y%m%d-%H%M%S)
install -d -m 700 "$BACKUP_DIR/source"
rsync -a --exclude=.git --exclude=.venv --exclude=work --exclude=outputs "$APP_DIR/" "$BACKUP_DIR/source/"
systemctl stop ac-as amnezia-control
umask 077
if ! bash "$SOURCE/scripts/backup.sh" "$BACKUP_DIR/state.tar.gz" --root-layout; then
  systemctl start amnezia-control ac-as
  echo 'Could not verify the server backup. Update cancelled.'
  exit 1
fi
rollback(){
  echo "Update failed. Restoring previous application. Backup: $BACKUP_DIR"
  systemctl stop ac-as amnezia-control || true
  rsync -a "$BACKUP_DIR/source/" "$APP_DIR/"
  # Restore data while the service is stopped. VPN interfaces were not restarted.
  rm -f /var/lib/amnezia-control/{control,traffic}.db-{wal,shm}
  tar -xzf "$BACKUP_DIR/state.tar.gz" -C /
  systemctl daemon-reload
  systemctl start amnezia-control ac-as || true
}
trap 'rollback; rm -rf -- "$WORK"' ERR
rsync -a --exclude=.git --exclude=.venv --exclude=work --exclude=outputs "$SOURCE/" "$APP_DIR/"
find "$APP_DIR/scripts" -name '*.sh' -exec sed -i 's/\r$//' {} +
chmod +x "$APP_DIR"/scripts/*.sh
bash "$APP_DIR/scripts/install-engines.sh"
install -d -m 700 /etc/amnezia-control /etc/wireguard /etc/amnezia/amneziawg
"$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
export AMNEZIA_CONTROL_ROOT=$APP_DIR AMNEZIA_CONTROL_DATA=/var/lib/amnezia-control
"$APP_DIR/.venv/bin/python" "$APP_DIR/backend/manage.py" migrate
"$APP_DIR/.venv/bin/python" "$APP_DIR/backend/manage.py" web-limits
install -m 644 "$APP_DIR/systemd/amnezia-control.service" /etc/systemd/system/amnezia-control.service
install -m 644 "$APP_DIR/systemd/ac-awg@.service" /etc/systemd/system/ac-awg@.service
systemctl daemon-reload
bash "$APP_DIR/scripts/setup-warp-units.sh"
bash "$APP_DIR/scripts/setup-dns.sh"
install -m 644 "$APP_DIR/systemd/ac-as.service" /etc/systemd/system/ac-as.service
systemctl daemon-reload
systemctl enable ac-as
systemctl restart ac-as
systemctl reset-failed amnezia-control
systemctl start amnezia-control
bash "$APP_DIR/scripts/wait-panel.sh"
systemctl is-active --quiet amnezia-control
bash "$APP_DIR/scripts/setup-awg-reply.sh"
trap - ERR
printf 'Updated successfully. Backup / Копия: %s\n' "$BACKUP_DIR"
echo 'Existing VPN keys and Nginx IP:port settings preserved. Refresh browser with Ctrl+F5.'
