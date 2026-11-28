"""Supervise a dedicated dnsmasq resolver on a stable private VPN address."""
import ipaddress
import json
import os
import re
import signal
import socket
import struct
import subprocess
import threading
import time

import client_dns
import state
from core import Problem, atomic_text, command


STOP = threading.Event()
INTERFACE = 'acdns0'
CHAIN = 'ACDNS'
OWNER = 'amnezia-control-dns'


def firewall(address, interfaces):
    try:
        command('iptables', '-w', '-N', CHAIN)
    except Problem:
        command('iptables', '-w', '-S', CHAIN)
    lines = ['*filter', '-F ' + CHAIN]
    for protocol in ('udp', 'tcp'):
        for interface in ['lo', *interfaces]:
            if not re.fullmatch(r'[a-zA-Z0-9_-]{1,15}', interface):
                raise Problem('Invalid VPN interface')
            lines.append(f'-A {CHAIN} -d {address}/32 -i {interface} -p {protocol} --dport 53 -j ACCEPT')
        lines.append(f'-A {CHAIN} -d {address}/32 -p {protocol} --dport 53 -j DROP')
    command('iptables-restore', '-w', '5', '--noflush', input='\n'.join(lines + ['COMMIT', '']))
    try:
        command('iptables', '-w', '-C', 'INPUT', '-j', CHAIN)
    except Problem:
        command('iptables', '-w', '-I', 'INPUT', '1', '-j', CHAIN)


def cleanup():
    try:
        links = json.loads(command('ip', '-j', 'link', 'show', INTERFACE))
        if links[0].get('ifalias') != OWNER:
            raise RuntimeError('Internal DNS interface is owned by another service')
        command('ip', 'link', 'delete', INTERFACE)
    except Problem:
        pass
    try:
        command('iptables', '-w', '-D', 'INPUT', '-j', CHAIN)
        command('iptables', '-w', '-F', CHAIN)
        command('iptables', '-w', '-X', CHAIN)
    except Problem:
        pass


def stop(process):
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def check_address(address):
    local = json.loads(command('ip', '-j', '-4', 'address', 'show'))
    for link in local:
        if link['ifname'] == INTERFACE:
            continue
        for item in link.get('addr_info', []):
            network = ipaddress.ip_network(f"{item['local']}/{item['prefixlen']}", strict=False)
            if ipaddress.ip_address(address) in network:
                raise Problem('Internal DNS address overlaps a local network')


def start(config, interfaces):
    address = config['dns_internal']
    check_address(address)
    path = state.DATA / 'dnsmasq.conf'
    text = ['port=53', 'bind-interfaces', 'listen-address=' + address,
            'no-resolv', 'no-hosts', 'cache-size=1000', 'dns-loop-detect',
            'user=nobody', 'group=nogroup', 'pid-file=', 'log-facility=-']
    text.extend('server=' + server for server in config['dns_upstreams'].split(', '))
    atomic_text(path, '\n'.join(text) + '\n')
    command('dnsmasq', '--test', '--conf-file=' + str(path))
    try:
        command('ip', 'link', 'show', INTERFACE)
    except Problem:
        command('ip', 'link', 'add', INTERFACE, 'type', 'dummy')
        command('ip', 'link', 'set', INTERFACE, 'alias', OWNER)
    command('ip', 'address', 'replace', address + '/32', 'dev', INTERFACE)
    command('ip', 'link', 'set', INTERFACE, 'up')
    firewall(address, interfaces)
    process = subprocess.Popen(['dnsmasq', '--keep-in-foreground', '--conf-file=' + str(path)])
    # Confirm UDP and TCP listeners before publishing the running state.
    try:
        for _ in range(20):
            if process.poll() is not None:
                raise Problem('DNS resolver exited', 503)
            try:
                with socket.create_connection((address, 53), timeout=0.2):
                    pass
                return process
            except OSError:
                if STOP.wait(0.1):
                    break
        raise Problem('DNS resolver did not start', 503)
    except Exception:
        stop(process)
        raise


def probe(address):
    identifier = os.urandom(2)
    query = identifier + struct.pack('!HHHHH', 0x100, 1, 0, 0, 0) + b'\x07example\x03com\x00\x00\x01\x00\x01'
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.sendto(query, (address, 53))
            response, _ = sock.recvfrom(4096)
    except OSError:
        return False
    return (len(response) >= 12 and response[:2] == identifier
            and response[3] & 15 == 0 and int.from_bytes(response[6:8], 'big') > 0)


def main():
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    process, active, interfaces = None, None, []
    cleanup()
    try:
        while not STOP.is_set():
            desired = None
            try:
                with state.connection() as con:
                    profiles = [dict(row) for row in con.execute('SELECT * FROM profiles')]
                    desired = client_dns.validate(client_dns.config(con), profiles)
                names = sorted(p['interface'] for p in profiles)
                resolver_dead = bool(desired['dns_internal']) and (process is None or process.poll() is not None)
                runtime_changed = active is None or any(desired[name] != active[name] for name in ('dns_internal', 'dns_upstreams'))
                if runtime_changed or names != interfaces or resolver_dead:
                    stop(process)
                    process = None
                    cleanup()
                    if desired['dns_internal']:
                        process = start(desired, names)
                    interfaces = names
                active = desired
                state_name = 'disabled'
                if desired['dns_internal']:
                    state_name = 'running' if probe(desired['dns_internal']) else 'degraded'
                status = {'state': state_name, 'config': desired}
            except Exception as exc:
                print('DNS reconciliation failed: ' + type(exc).__name__, flush=True)
                status = {'state': 'failed', 'config': desired}
            status['checked_at'] = time.time()
            atomic_text(state.DATA / 'dns-status.json', json.dumps(status))
            STOP.wait(3)
    finally:
        stop(process)
        cleanup()


if __name__ == '__main__':
    main()
