#!/bin/sh
set -eu

program=/usr/sbin/ac-az-dns-failover
service=/etc/init.d/ac-az-dns-failover
runtime=/tmp/ac-az-dns
resolver=$runtime/resolv.conf
zone='dhcp.@dnsmasq[0]'
az_primary=10.77.0.53
az_secondary=10.77.0.54

resolvers() {
    mkdir -p "$runtime"
    chmod 755 "$runtime"
    next=$(mktemp "$runtime/resolv.XXXXXX")
    for address in "$@"; do
        printf 'nameserver %s\n' "$address"
    done >"$next"
    if test -f "$resolver" && cmp -s "$next" "$resolver"; then
        rm -f "$next"
    else
        chmod 644 "$next"
        mv -f "$next" "$resolver"
    fi
}

answers() {
    nslookup -type=A -timeout=2 -retry=1 "$1" "$2" 2>/dev/null |
        grep -Eq '^Address:[[:space:]]+[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$'
}

via_tunnel() {
    ip -4 route get "$1" 2>/dev/null | awk -v tunnel="$interface" '
        { for (i=1; i<NF; i++) if ($i=="dev" && $(i+1)==tunnel) found=1 }
        END { exit !found }
    '
}

check_resolver() {
    via_tunnel "$1" && answers example.com "$1"
}

case "${1:-}" in
    --watch)
        wan_dns=$2
        interface=$3
        sleep 1
        while :; do
            if check_resolver "$az_primary" || check_resolver "$az_secondary"; then
                resolvers "$az_primary" "$az_secondary"
            else
                resolvers "$wan_dns"
            fi
            sleep 5
        done
        ;;
esac

if test "$#" -ne 3; then
    echo "Usage: sh $0 <WAN DNS IPv4> <VPN endpoint domain> <AmneziaWG interface>" >&2
    exit 2
fi

wan_dns=$1
endpoint=$2
interface=$3
if ! printf '%s\n' "$wan_dns" | awk -F. '
    NF!=4 { exit 1 }
    { for(i=1;i<=4;i++) if ($i !~ /^[0-9]+$/ || $i>255) exit 1 }
' || ! printf '%s\n' "$endpoint" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z0-9]+$' ||
     ! printf '%s\n' "$interface" | grep -Eq '^[A-Za-z0-9_-]+$'; then
    echo 'Check WAN DNS, endpoint and interface arguments.' >&2
    exit 2
fi

if test "$(id -u)" -ne 0 || ! command -v uci >/dev/null || ! command -v ubus >/dev/null; then
    echo 'Run as root on OpenWrt.' >&2
    exit 1
fi
if test -e "$service" || test -e "$program" || test -n "$(uci changes dhcp)"; then
    echo 'An existing failover setup or unapplied DHCP changes were found.' >&2
    exit 1
fi
if via_tunnel "$wan_dns" || ! answers "$endpoint" "$wan_dns"; then
    echo 'WAN DNS must resolve the VPN domain without using the tunnel.' >&2
    exit 1
fi

# Accept a clean setup or the strict AZ setup, preserving other DNS rules.
old_servers=$(uci -q get "$zone.server" || true)
for entry in $old_servers; do
    case "$entry" in
        "$az_primary"|"$az_secondary"|"/$endpoint/$wan_dns") ;;
        *) echo "Existing DNS forwarding rule requires manual review: $entry" >&2; exit 1 ;;
    esac
done

umask 077
backup=$(mktemp -d /root/ac-az-failover-before.XXXXXX)
cp -p /etc/config/dhcp "$backup/dhcp"
cp -p /etc/dnsmasq.conf "$backup/dnsmasq.conf"
rollback() {
    if test -x "$service"; then
        "$service" stop || true
        "$service" disable || true
    fi
    rm -f "$service" "$program"
    uci -q revert dhcp || true
    cp -p "$backup/dhcp" /etc/config/dhcp
    cp -p "$backup/dnsmasq.conf" /etc/dnsmasq.conf
    /etc/init.d/dnsmasq restart
}
trap 'status=$?; trap - EXIT; if test "$status" -ne 0; then rollback; fi; exit "$status"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

cp "$0" "$program"
chmod 755 "$program"
cat >"$service" <<EOF
#!/bin/sh /etc/rc.common
START=18
USE_PROCD=1
start_service() {
    mkdir -p '$runtime'
    chmod 755 '$runtime'
    if test ! -s '$resolver'; then
        printf 'nameserver %s\\n' '$wan_dns' >'$resolver'
        chmod 644 '$resolver'
    fi
    procd_open_instance
    procd_set_param command '$program' --watch '$wan_dns' '$interface'
    procd_set_param respawn
    procd_close_instance
}
EOF
chmod 755 "$service"

# Only the endpoint uses WAN DNS in both modes. Normal queries follow the watcher.
uci -q delete "$zone.server" || true
uci add_list "$zone.server=/$endpoint/$wan_dns"
uci set "$zone.noresolv=0"
uci set "$zone.resolvfile=$resolver"
uci set "$zone.localuse=1"
uci commit dhcp
grep -qx 'clear-on-reload' /etc/dnsmasq.conf ||
    printf '\nclear-on-reload\n' >>/etc/dnsmasq.conf
dnsmasq --test
"$service" enable
"$service" start
/etc/init.d/dnsmasq restart
for attempt in 1 2 3 4 5; do
    if answers "$endpoint" 127.0.0.1 && answers example.com 127.0.0.1; then
        printf 'AZ DNS failover installed. Backup: %s\n' "$backup"
        exit 0
    fi
    sleep 2
done
echo 'DNS did not become ready after restart. Restoring previous configuration.' >&2
exit 1
