"""Shared client DNS settings and the private resolver configuration."""
import ipaddress
import json
import time

import state
from core import Problem


DEFAULTS = {'client_dns': '', 'dns_internal': '', 'dns_upstreams': '1.1.1.1, 8.8.8.8'}
PRIVATE = tuple(ipaddress.ip_network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def addresses(value, allow_empty=False):
    if not isinstance(value, str) or len(value) > 200:
        raise Problem('DNS must contain IPv4 addresses separated by commas')
    if not value.strip() and allow_empty:
        return ''
    try:
        result = list(dict.fromkeys(str(ipaddress.IPv4Address(part.strip())) for part in value.split(',')))
    except ValueError:
        raise Problem('DNS must contain IPv4 addresses separated by commas') from None
    if not 1 <= len(result) <= 4 or any(
            ipaddress.ip_address(ip).is_loopback or ipaddress.ip_address(ip).is_multicast
            or ipaddress.ip_address(ip).is_unspecified or ip in ('255.255.255.255', '169.254.169.254')
            for ip in result):
        raise Problem('Use 1–4 unicast IPv4 DNS addresses')
    return ', '.join(result)


def config(con):
    return {name: state.value(con, name, default) for name, default in DEFAULTS.items()}


def validate(values, profiles):
    result = {
        'client_dns': addresses(values['client_dns'], allow_empty=True),
        'dns_internal': addresses(values['dns_internal'], allow_empty=True),
        'dns_upstreams': addresses(values['dns_upstreams']),
    }
    internal = result['dns_internal']
    if internal:
        if ',' in internal or not any(ipaddress.ip_address(internal) in net for net in PRIVATE):
            raise Problem('Internal DNS requires one private IPv4 address')
        if any(ipaddress.ip_address(internal) in ipaddress.ip_interface(p['address']).network for p in profiles):
            raise Problem('Internal DNS must be outside existing VPN subnets')
        if internal in result['dns_upstreams'].split(', '):
            raise Problem('Internal DNS cannot forward queries to itself')
    return result


def export(con, text):
    """Override every export while retaining imported DNS when no override is set."""
    servers = state.value(con, 'client_dns')
    if not servers:
        return text
    lines = text.splitlines()
    dns_line = next((i for i, line in enumerate(lines) if line.startswith('DNS = ')), None)
    if dns_line is None:
        lines.insert(1, 'DNS = ' + servers)
    else:
        lines[dns_line] = 'DNS = ' + servers
    # Selective profiles need explicit routes to every configured resolver.
    for i, line in enumerate(lines):
        if line.startswith('AllowedIPs = '):
            routes = [part.strip() for part in line.split('=', 1)[1].split(',')]
            networks = [ipaddress.ip_network(route, strict=False) for route in routes]
            for server in servers.split(', '):
                address = ipaddress.ip_address(server)
                if not any(address in net for net in networks if net.version == 4):
                    routes.append(server + '/32')
            lines[i] = 'AllowedIPs = ' + ', '.join(routes)
    return '\n'.join(lines) + '\n'


def status(con):
    desired = config(con)
    if not desired['dns_internal']:
        return {'state': 'disabled'}
    try:
        value = json.loads((state.DATA / 'dns-status.json').read_text())
        if time.time() - value['checked_at'] > 15:
            return {'state': 'unavailable'}
        if value.get('config') != desired:
            return {'state': 'pending'}
        return {'state': value['state']}
    except (OSError, ValueError, KeyError, TypeError):
        return {'state': 'unavailable'}
