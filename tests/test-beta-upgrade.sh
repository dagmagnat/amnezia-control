#!/usr/bin/env bash
set -Eeuo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
fixture=$(mktemp -d)
trap 'rm -rf -- "$fixture"' EXIT

export FIXTURE=$fixture
export PATH="$fixture/bin:$PATH"
app=$fixture/opt/amnezia-control
data=$fixture/var/lib/amnezia-control
units=$fixture/etc/systemd/system
source=$fixture/release
mkdir -p "$fixture/bin" "$fixture/run/lock" "$fixture/tmp" "$app/backend" "$app/.venv/bin" \
  "$data" "$units" "$fixture/etc/amnezia-control" "$fixture/etc/wireguard" "$source"

# Run the real entry points against disposable paths and a simulated service manager.
relocate(){
  sed -e 's/\$EUID -eq 0/0 -eq 0/g' \
      -e "s|/opt/amnezia-control|$app|g" \
      -e "s|-C / ./var/lib/amnezia-control/|-C $fixture ./ARCHIVE_DATA/|" \
      -e 's|DB_DIR=\$WORK/var/lib/amnezia-control|DB_DIR=$WORK/ARCHIVE_DATA|' \
      -e "s|/var/lib/amnezia-control|$data|g" \
      -e 's|ARCHIVE_DATA|var/lib/amnezia-control|g' \
      -e "s|/etc/amnezia-control|$fixture/etc/amnezia-control|g" \
      -e "s|/etc/systemd/system|$units|g" \
      -e "s|/etc/wireguard|$fixture/etc/wireguard|g" \
      -e "s|/run/lock/|$fixture/run/lock/|g" \
      -e "s|/root/amnezia-control-backups|$fixture/backups|g" \
      -e "s|/tmp/ac-|$fixture/tmp/ac-|g" "$1"
}
relocate "$repo/scripts/install-beta.sh" > "$fixture/install-beta.sh"
relocate "$repo/scripts/update.sh" > "$fixture/update.sh"
mkdir -p "$source/backend" "$source/dist" "$source/scripts" "$source/systemd"
cp "$repo/BETA_CHANNEL" "$repo/requirements.txt" "$source/"
cp "$repo/backend/"*.py "$source/backend/"
cp "$repo/dist/app.js" "$source/dist/"
cp "$repo/systemd/ac-as.service" "$source/systemd/"
relocate "$repo/scripts/backup.sh" | sed 's|cp -a --parents "$path" "$WORK/"|:|' > "$source/scripts/backup.sh"
printf 'exit "${FAIL_HEALTH_CHECK:-0}"\n' > "$source/scripts/wait-panel.sh"
printf 'stable application\n' > "$app/backend/app.py"
printf 'existing configuration\n' > "$fixture/etc/wireguard/wg0.conf"
printf 'existing panel secret\n' > "$fixture/etc/amnezia-control/panel.env"
printf 'existing panel unit\n' > "$units/amnezia-control.service"

cat > "$app/.venv/bin/python" <<'PYTHON'
#!/usr/bin/env bash
if [[ $1 == -m && $2 == pip ]]; then exit 0; fi
exec python3 "$@"
PYTHON
cat > "$fixture/bin/systemctl" <<'SYSTEMCTL'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FIXTURE/services.log"
case "$1" in
  show) echo not-found ;;
  stop|start|restart|daemon-reload|enable|disable|is-active|reset-failed) ;;
  *) exit 1 ;;
esac
SYSTEMCTL
cat > "$fixture/bin/curl" <<'CURL'
#!/usr/bin/env bash
set -eu
while [[ $1 != -o ]]; do shift; done
printf 'exec bash "%s/update.sh" --source "%s/release" "$@"\n' "$FIXTURE" "$FIXTURE" > "$2"
CURL
chmod +x "$app/.venv/bin/python" "$fixture/bin/"*

PYTHONPATH="$repo/backend" AMNEZIA_CONTROL_DATA="$data" python3 - <<'PY'
import state
state.initialize()
with state.connection() as db:
    state.put(db, 'admin_user', 'existing-admin')
    state.put(db, 'vpn_host', 'vpn.example.test')
    db.execute("""INSERT INTO clients
        (name,protocol,version,address,public_key,private_key,created_at,last_seen)
        VALUES ('Existing client','wireguard','wg','10.77.1.2/32','public','private',0,1700000000)""")
PY
cp "$data/control.db" "$fixture/original.db"
check_database(){
  python3 - "$fixture/original.db" "$data/control.db" <<'PY'
import sqlite3
import sys

with sqlite3.connect(sys.argv[1]) as before, sqlite3.connect(sys.argv[2]) as after:
    assert after.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    assert list(before.iterdump()) == list(after.iterdump())
PY
}
printf 'n\n' | bash "$fixture/install-beta.sh" > "$fixture/cancel.log"
grep -Fq 'Обновить существующую панель до бета-версии? [y/N]' "$fixture/cancel.log"
grep -q 'Обновление отменено' "$fixture/cancel.log"
[[ ! -e $fixture/services.log && ! -e $app/BETA_CHANNEL ]]

if printf 'yes\n' | FAIL_HEALTH_CHECK=1 bash "$fixture/install-beta.sh" > "$fixture/failed.log" 2>&1; then
  echo 'Expected a failed health check to abort the upgrade.' >&2
  exit 1
fi
grep -q 'Restoring previous application' "$fixture/failed.log"
if grep -q 'Rollback needs attention' "$fixture/failed.log"; then cat "$fixture/failed.log"; exit 1; fi
[[ ! -e $app/BETA_CHANNEL && ! -e $units/ac-as.service ]]
[[ $(cat "$app/backend/app.py") == 'stable application' ]]
check_database

printf 'y\n' | bash "$fixture/install-beta.sh" > "$fixture/success.log"
grep -q 'Updated successfully' "$fixture/success.log"
grep -Fqx 'stable-upgrade-v1' "$app/BETA_CHANNEL"
[[ -f $units/ac-as.service ]]
check_database
[[ $(cat "$units/amnezia-control.service") == 'existing panel unit' ]]
[[ $(cat "$fixture/etc/amnezia-control/panel.env") == 'existing panel secret' ]]
[[ $(cat "$fixture/etc/wireguard/wg0.conf") == 'existing configuration' ]]
! grep -Eq '^(stop|start|restart).*(wg-quick|ac-awg|ac-dns|ac-warp|nginx)' "$fixture/services.log"
