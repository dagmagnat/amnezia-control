"""Private DNS and IPv4 destination mapping for AZ WireGuard clients."""
import ipaddress
import json
import re
import secrets
import signal
import socket
import socketserver
import struct
import threading
import time
import sys

from dnslib import A, DNSRecord, QTYPE, RCODE, RR
from dnslib.dns import DNSError

import as_profiles as profiles
import client_dns
import state
from core import Problem, atomic_text, command

TABLE = 'ac_as'
DEVICE = 'acas0'
OWNER = 'amnezia-control-as'
CHAIN = 'ACASDNS'
STOP = threading.Event()
WORKERS = threading.BoundedSemaphore(32)
TTL = 30


def available_address(ip):
    return ip.version == 4 and ip.is_global and not ip.is_multicast and ip not in profiles.POOL


def dns_query(query, upstreams):
    outgoing = DNSRecord.parse(query.pack())
    for upstream in upstreams:
        try:
            outgoing.header.id = secrets.randbits(16)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.settimeout(1.5)
                sock.connect((upstream, 53))
                sock.send(outgoing.pack())
                reply = DNSRecord.parse(sock.recv(65535))
            if reply.header.tc:
                reply = DNSRecord.parse(outgoing.send(upstream, tcp=True, timeout=1.5))
            if (reply.header.id == outgoing.header.id and reply.header.qr
                    and reply.questions == outgoing.questions and reply.header.rcode not in (RCODE.SERVFAIL, RCODE.REFUSED)):
                reply.header.id = query.header.id
                return reply
        except (OSError, ValueError, DNSError):
            continue
    result = query.reply()
    result.header.rcode = RCODE.SERVFAIL
    return result


def answer_details(query, answer):
    names = {str(query.q.qname).lower().rstrip('.')}
    aliases = [(str(rr.rname).lower().rstrip('.'), str(rr.rdata).lower().rstrip('.'))
               for rr in answer.rr if rr.rtype == QTYPE.CNAME]
    for _ in range(16):
        extra = {target for name, target in aliases if name in names} - names
        if not extra:
            break
        names.update(extra)
    addresses = [ipaddress.ip_address(str(rr.rdata)) for rr in answer.rr
                 if rr.rtype in (QTYPE.A, QTYPE.AAAA) and str(rr.rname).lower().rstrip('.') in names]
    return names, addresses


def resolve(query, policy, upstream, allocate):
    if len(query.questions) != 1 or query.header.opcode != 0 or query.q.qclass != 1:
        refusal = query.reply()
        refusal.header.rcode = RCODE.REFUSED
        return refusal
    answer = upstream(query)
    kind = query.q.qtype
    if answer.header.rcode != RCODE.NOERROR or policy.mode == 'off' or kind not in (
            QTYPE.A, QTYPE.AAAA, QTYPE.HTTPS, QTYPE.SVCB, QTYPE.ANY):
        return answer
    names, addresses = answer_details(query, answer)
    if policy.direct(names):
        return answer
    if kind != QTYPE.A:
        # Consult A for IP-based selection and CNAMEs even when an app asks
        # for AAAA or HTTPS address hints before it asks for A.
        extra_names, extra_addresses = answer_details(query, upstream(DNSRecord.question(str(query.q.qname), 'A')))
        names |= extra_names
        addresses += extra_addresses
    if not policy.selected(names, addresses):
        return answer
    response = query.reply()
    response.header.ad = 0
    if kind in (QTYPE.A, QTYPE.ANY):
        targets = list(dict.fromkeys(ip for ip in addresses if available_address(ip)))
        for ip in targets[:16]:
            response.add_answer(RR(query.q.qname, QTYPE.A, ttl=TTL, rdata=A(allocate(ip))))
    return response


def nft(script):
    command('nft', '-f', '-', input=script + '\n')


def elements(names):
    if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,15}', name) for name in names):
        raise Problem('Invalid AZ VPN interface')
    return ', '.join('"' + name + '"' for name in names)


def firewall_setup(rows):
    addresses = ', '.join(profiles.DNS)
    # One atomic transaction replaces our table. Unknown fake destinations
    # are dropped before the host's default gateway can receive them.
    prefix = ''
    try:
        command('nft', 'list', 'table', 'ip', TABLE)
    except Problem:
        pass
    else:
        prefix = f'delete table ip {TABLE}\n'
    script = prefix + f'''table ip {TABLE} {{
    set interfaces {{ type ifname; }}
    map destinations {{ type ipv4_addr : ipv4_addr; size 131072; }}
    chain translate {{
        type nat hook prerouting priority -105; policy accept;
        iifname @interfaces ip daddr {profiles.POOL} dnat to ip daddr map @destinations
    }}
    chain reject_unmapped {{
        type filter hook prerouting priority -90; policy accept;
        iifname @interfaces ip daddr {profiles.POOL} drop
    }}
    chain private_dns {{
        type filter hook input priority -10; policy accept;
        ct original ip daddr {profiles.POOL} drop
        ip daddr {{ {addresses} }} iifname "lo" accept
        ip daddr {{ {addresses} }} iifname @interfaces udp dport 53 accept
        ip daddr {{ {addresses} }} iifname @interfaces tcp dport 53 accept
        ip daddr {{ {addresses} }} drop
    }}
}}'''
    # Restore persistent aliases in the same transaction before listening.
    for start in range(0, len(rows), 512):
        batch = rows[start:start + 512]
        pairs = ', '.join(f'{ipaddress.IPv4Address(fake)} : {ipaddress.IPv4Address(real)}'
                          for fake, real in batch)
        script += f'\nadd element ip {TABLE} destinations {{ {pairs} }}'
    nft(script)


def firewall_interfaces(names):
    entries = elements(names)
    # nft enforces privacy independently of the host INPUT policy. The
    # iptables chain also permits requests on systems using UFW/iptables.
    try:
        command('iptables', '-w', '-N', CHAIN)
    except Problem:
        command('iptables', '-w', '-S', CHAIN)
    lines = ['*filter', f'-F {CHAIN}']
    for address in profiles.DNS:
        for iface in ('lo', *names):
            for protocol in ('udp', 'tcp'):
                lines.append(f'-A {CHAIN} -d {address}/32 -i {iface} -p {protocol} --dport 53 -j ACCEPT')
    command('iptables-restore', '-w', '5', '--noflush', input='\n'.join(lines + ['COMMIT', '']))
    try:
        command('iptables', '-w', '-C', 'INPUT', '-j', CHAIN)
    except Problem:
        command('iptables', '-w', '-I', 'INPUT', '1', '-j', CHAIN)
    nft(f'flush set ip {TABLE} interfaces' + (
        f'\nadd element ip {TABLE} interfaces {{ {entries} }}' if entries else ''))


def bind_addresses():
    # iproute2 only includes the owner alias in detailed address listings.
    links = json.loads(command('ip', '-j', '-details', '-4', 'address', 'show'))
    owned = next((link for link in links if link['ifname'] == DEVICE), None)
    if owned and owned.get('ifalias') != OWNER:
        raise Problem('AZ interface name is already in use')
    for link in links:
        if link['ifname'] == DEVICE:
            continue
        for item in link.get('addr_info', []):
            network = ipaddress.IPv4Interface(f"{item['local']}/{item['prefixlen']}").network
            if network.overlaps(profiles.POOL) or any(ipaddress.IPv4Address(a) in network for a in profiles.DNS):
                raise Problem('AZ address space overlaps a local network')
    if not owned:
        command('ip', 'link', 'add', DEVICE, 'type', 'dummy')
        command('ip', 'link', 'set', DEVICE, 'alias', OWNER)
    for address in profiles.DNS:
        command('ip', 'address', 'replace', address + '/32', 'dev', DEVICE)
    command('ip', 'link', 'set', DEVICE, 'up')


class Service:
    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = None
        self.interfaces = None
        self.known = {}
        self.next = int(profiles.POOL.network_address) + 1

    def prepare(self):
        with state.connection() as con:
            con.execute('CREATE TABLE IF NOT EXISTS as_mappings(fake INTEGER PRIMARY KEY, real INTEGER UNIQUE NOT NULL)')
            rows = con.execute('SELECT fake,real FROM as_mappings').fetchall()
        firewall_setup(rows)
        for fake, real in rows:
            self.known[real] = fake
            self.next = max(fake + 1, self.next)

    def allocate(self, ip):
        real = int(ip)
        with self.lock:
            if real in self.known:
                return str(ipaddress.IPv4Address(self.known[real]))
            fake = self.next
            if fake >= int(profiles.POOL.broadcast_address):
                raise Problem('AZ address pool exhausted')
            name = str(ipaddress.IPv4Address(fake))
            with state.connection() as con:
                nft(f'add element ip {TABLE} destinations {{ {name} : {ip} }}')
                try:
                    con.execute('INSERT INTO as_mappings(fake,real) VALUES(?,?)', (fake, real))
                    con.commit()
                except Exception:
                    nft(f'delete element ip {TABLE} destinations {{ {name} }}')
                    raise
            self.known[real] = fake
            self.next += 1
            return name

    def refresh(self):
        with state.connection() as con:
            policy = profiles.settings(con)
            interfaces = [dict(p) for p in con.execute('SELECT interface,address FROM profiles ORDER BY interface')]
            dns = client_dns.config(con)
            endpoints = profiles.endpoint_exclusions(con)
            categories = state.value(con, 'as_categories', '{}')
        profiles.check_networks(interfaces, dns['dns_internal'])
        names = [p['interface'] for p in interfaces]
        if names != self.interfaces:
            firewall_interfaces(names)
            self.interfaces = names
        if self.snapshot is None or self.snapshot[:3] != (policy, categories, endpoints):
            compiled = profiles.Policy(policy, json.loads(categories), endpoints)
        else:
            compiled = self.snapshot[3]
        upstreams = client_dns.addresses(dns['dns_upstreams']).split(', ')
        if any(ip in profiles.DNS for ip in upstreams):
            raise Problem('AZ DNS may not forward to itself')
        self.snapshot = (policy, categories, endpoints, compiled, upstreams)
        return 'ready' if policy['mode'] != 'off' else 'off'

    def reply(self, packet):
        query = DNSRecord.parse(packet)
        snapshot = self.snapshot
        if snapshot is None:
            result = query.reply()
            result.header.rcode = RCODE.SERVFAIL
        else:
            try:
                result = resolve(query, snapshot[3], lambda q: dns_query(q, snapshot[4]), self.allocate)
            except Problem:
                result = query.reply()
                result.header.rcode = RCODE.SERVFAIL
        return query, result


class BoundedServer(socketserver.ThreadingMixIn):
    daemon_threads = True

    def process_request(self, request, address):
        if not WORKERS.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            WORKERS.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            WORKERS.release()

    def handle_error(self, request, address):
        # Malformed DNS and timed-out client sockets require no per-query log.
        pass


class UDPServer(BoundedServer, socketserver.UDPServer):
    pass


class TCPServer(BoundedServer, socketserver.TCPServer):
    allow_reuse_address = True


class UDPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        packet, sock = self.request
        query, reply = self.server.service.reply(packet)
        data = reply.pack()
        size = min(1232, next((rr.rclass for rr in query.ar if rr.rtype == QTYPE.OPT), 512))
        if len(data) > max(512, size):
            truncated = query.reply()
            truncated.header.tc = 1
            data = truncated.pack()
        sock.sendto(data, self.client_address)


class TCPHandler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        for _ in range(16):
            length = self.rfile.read(2)
            if len(length) != 2:
                return
            expected = struct.unpack('!H', length)[0]
            packet = self.rfile.read(expected)
            if not packet or len(packet) != expected:
                return
            data = self.server.service.reply(packet)[1].pack()
            self.wfile.write(struct.pack('!H', len(data)) + data)


def main():
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOP.set())
    service = Service()
    servers = []
    try:
        while not STOP.is_set():
            with state.connection() as con:
                active = state.value(con, 'as_activated') == '1'
            if active:
                break
            publish('off')
            STOP.wait(2)
        if STOP.is_set():
            return
        bind_addresses()
        service.prepare()
        service.refresh()
        for address in profiles.DNS:
            for server_class, handler in ((UDPServer, UDPHandler), (TCPServer, TCPHandler)):
                server = server_class((address, 53), handler)
                server.service = service
                servers.append(server)
                threading.Thread(target=server.serve_forever, daemon=True).start()
        while not STOP.is_set():
            try:
                status = service.refresh()
            except Exception:
                service.snapshot = None
                raise
            publish(status)
            STOP.wait(2)
    except Exception:
        publish('failed')
        raise
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def publish(status):
    atomic_text(state.DATA / 'as-status.json', json.dumps({'state': status, 'time': time.time()}))


def remove():
    for args in (('iptables', '-w', '-D', 'INPUT', '-j', CHAIN),
                 ('iptables', '-w', '-F', CHAIN), ('iptables', '-w', '-X', CHAIN),
                 ('nft', 'delete', 'table', 'ip', TABLE)):
        try:
            command(*args)
        except Problem:
            pass
    try:
        links = json.loads(command('ip', '-j', 'link', 'show', DEVICE))
        if links and links[0].get('ifalias') == OWNER:
            command('ip', 'link', 'delete', DEVICE)
    except Problem:
        pass


if __name__ == '__main__':
    remove() if sys.argv[1:] == ['--remove'] else main()
