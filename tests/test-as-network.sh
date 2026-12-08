#!/usr/bin/env bash
# Only run on CI or another disposable Linux host with network namespaces.
set -Eeuo pipefail
python=${1:?Pass the absolute path to the test venv Python}
root=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
srv=ac-as-srv-$$
client=ac-as-client-$$
internet=ac-as-inet-$$
cleanup() {
  for ns in "$srv" "$client" "$internet"; do
    for pid in $(ip netns pids "$ns" 2>/dev/null || true); do kill "$pid" 2>/dev/null || true; done
    ip netns del "$ns" 2>/dev/null || true
  done
  rm -rf -- "$work"
}
trap cleanup EXIT
for ns in "$srv" "$client" "$internet"; do ip netns add "$ns"; done
ip -n "$srv" link add acwg1 type veth peer name vpn0 netns "$client"
ip -n "$srv" link add public0 type veth peer name uplink netns "$internet"
declare -A addr=(["$srv acwg1"]=10.77.1.1/24 ["$client vpn0"]=10.77.1.2/24
                 ["$srv public0"]=192.0.2.1/24 ["$internet uplink"]=192.0.2.2/24)
for pair in "${!addr[@]}"; do
  read -r ns dev <<<"$pair"
  ip -n "$ns" link set lo up
  ip -n "$ns" addr add "${addr[$pair]}" dev "$dev"
  ip -n "$ns" link set "$dev" up
done
ip -n "$internet" addr add 9.9.9.9/32 dev lo
ip -n "$internet" route add default via 192.0.2.1
ip -n "$srv" route add 9.9.9.9/32 via 192.0.2.2
ip netns exec "$srv" sysctl -qw net.ipv4.ip_forward=1
for route in 10.77.0.53/32 10.77.0.54/32 198.18.0.0/15; do
  ip -n "$client" route add "$route" via 10.77.1.1
done
ip netns exec "$internet" "$python" - <<'PY' >"$work/fixture.log" 2>&1 &
from dnslib import A, QTYPE, RR
from dnslib.server import BaseResolver, DNSServer
from http.server import BaseHTTPRequestHandler, HTTPServer

class Resolver(BaseResolver):
    def resolve(self, request, handler):
        response = request.reply()
        if request.q.qtype == QTYPE.A:
            response.add_answer(RR(request.q.qname, rdata=A('9.9.9.9')))
        return response

DNSServer(Resolver(), address='9.9.9.9', port=53).start_thread()
class HTTP(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'translated')
HTTPServer(('9.9.9.9', 8080), HTTP).serve_forever()
PY
export PYTHONPATH=$root/backend AMNEZIA_CONTROL_DATA=$work
"$python" - <<'PY'
import as_profiles
import json
import state
with state.connection() as con:
    con.executescript('''CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE profiles(interface TEXT,address TEXT,endpoint TEXT);
        CREATE TABLE clients(endpoint TEXT);
        INSERT INTO profiles VALUES('acwg1','10.77.1.1/24','vpn.example.net:51820');''')
    state.put(con, 'as_policy', json.dumps(as_profiles.DEFAULT | dict(
        mode='except-ru', domains='manual.ru', exclusions='ordinary.example.net')))
    state.put(con, 'as_activated', '1')
    state.put(con, 'dns_upstreams', '9.9.9.9')
PY
start_az() {
  rm -f -- "$work/as-status.json"
  ip netns exec "$srv" "$python" "$root/backend/as_service.py" >"$work/as.log" 2>&1 &
  az_pid=$!
  for _ in {1..30}; do
    if grep -q '"ready"' "$work/as-status.json" 2>/dev/null; then return; fi
    sleep .2
  done
  cat "$work/as.log" >&2
  return 1
}
check_routes() {
  ip netns exec "$client" "$python" - <<'PY'
from dnslib import DNSRecord
from urllib.request import build_opener, ProxyHandler

def answer(name, server, tcp=False):
    return str(DNSRecord.parse(DNSRecord.question(name).send(server, tcp=tcp, timeout=2)).rr[0].rdata)

fake = answer('youtube.com', '10.77.0.53')
assert fake.startswith('198.18.'), fake
assert answer('youtube.com', '10.77.0.54', tcp=True) == fake
assert answer('manual.ru', '10.77.0.53') == fake
assert answer('ordinary.ru', '10.77.0.53') == '9.9.9.9'
assert answer('vpn.example.net', '10.77.0.53') == '9.9.9.9'
assert answer('ordinary.example.net', '10.77.0.53') == '9.9.9.9'
opener = build_opener(ProxyHandler({}))
assert opener.open('http://' + fake + ':8080', timeout=2).read() == b'translated'
print(fake)
PY
}
start_az
fake_before=$(check_routes)
kill "$az_pid"
wait "$az_pid"
start_az
[[ $(check_routes) == "$fake_before" ]]
ip netns exec "$internet" "$python" - <<'PY'
from dnslib import DNSRecord
try:
    DNSRecord.question('youtube.com').send('10.77.0.53', timeout=1)
except TimeoutError:
    pass
else:
    raise SystemExit('AS DNS accessible from the public interface')
PY
