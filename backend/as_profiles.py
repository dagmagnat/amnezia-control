"""Selective WG/AWG exports and DNS policies for the experimental AS service."""
import bisect
import ipaddress
import json
import re
import time
import urllib.request

import state
from core import Problem, host

DNS = ('10.77.0.53', '10.77.0.54')
POOL = ipaddress.IPv4Network('198.18.0.0/15')
DEFAULT = dict(mode='off', domains='', exclusions='', ips='', geosite='', geoip='')
ROOT = 'https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/sing/geo/'
RUSSIAN_ZONES = {'ru', 'su', 'xn--p1ai'}


def tokens(value):
    return list(dict.fromkeys(re.split(r'[\s,]+', value.strip()))) if value.strip() else []


def validate(value):
    if not isinstance(value, dict) or set(value) != DEFAULT.keys():
        raise Problem('Invalid AS settings')
    if value['mode'] not in ('off', 'list', 'except-ru'):
        raise Problem('Invalid AS routing mode')
    result = {'mode': value['mode']}
    for field in ('domains', 'exclusions', 'ips', 'geosite', 'geoip'):
        raw = value[field]
        if not isinstance(raw, str) or len(raw) > 32000:
            raise Problem('AS list is too large')
        items = tokens(raw)
        if field in ('domains', 'exclusions'):
            if len(items) > 1500:
                raise Problem('AS supports up to 1500 manual domains per list')
            items = [host(name.removeprefix('*.')) for name in items]
            if any(not re.search('[a-z]', name) or ':' in name for name in items):
                raise Problem('Enter domain names in the domain lists')
        elif field == 'ips':
            if len(items) > 40:
                raise Problem('AS supports up to 40 direct IPv4 routes per export')
            try:
                networks = [ipaddress.IPv4Network(item) for item in items]
            except ValueError as exc:
                raise Problem('Enter IPv4 addresses or canonical IPv4 CIDRs') from exc
            if any(not n.network_address.is_global or not n.broadcast_address.is_global
                   or n.network_address.is_multicast or n.broadcast_address.is_multicast
                   or n.prefixlen < 8 or n.overlaps(POOL) for n in networks):
                raise Problem('Use public IPv4 prefixes, /8 or smaller in size')
            items = list(map(str, networks))
        elif len(items) > 4 or any(not re.fullmatch(r'[a-z0-9][a-z0-9_@-]{0,49}', item) for item in items):
            raise Problem('Choose up to four valid GeoSite or GeoIP category names per list')
        result[field] = '\n'.join(dict.fromkeys(items))
    return result


def settings(con):
    return json.loads(state.value(con, 'as_policy', json.dumps(DEFAULT)))


def category_keys(policy):
    result = {(k, v) for k in ('geosite', 'geoip') for v in tokens(policy[k])}
    if policy['mode'] == 'except-ru':
        result.update({('geosite', 'category-ru'), ('geoip', 'ru')})
    return sorted(result)


def fetch_categories(policy):
    """Fetch only named, bounded rule sets from the configured fixed publisher."""
    data = {}
    for kind, name in category_keys(policy):
        url = ROOT + kind + '/' + name + '.json'
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                if response.geturl() != url:
                    raise ValueError('Unexpected source redirect')
                raw = response.read(1500001)
            if len(raw) > 1500000:
                raise ValueError('Category is too large')
            rules = json.loads(raw)['rules']
            parsed = {}
            for rule in rules:
                fields = {'domain', 'domain_suffix'} if kind == 'geosite' else {'ip_cidr'}
                if not set(rule) <= fields:
                    raise ValueError('Unsupported rule type')
                for field, values in rule.items():
                    if isinstance(values, str):
                        values = [values]
                    if field == 'ip_cidr':
                        entries = [str(ipaddress.ip_network(v)) for v in values]
                    else:
                        entries = [host(v.lstrip('.')) for v in values]
                    parsed.setdefault(field, []).extend(entries)
            if not any(parsed.values()):
                raise ValueError('Empty category')
            data[kind + ':' + name] = parsed
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Problem(f'Could not load {kind}:{name}; previous policy was kept', 422) from exc
    return data


def match_suffix(name, suffixes):
    labels = name.split('.')
    return any('.'.join(labels[i:]) in suffixes for i in range(len(labels)))


class Networks:
    def __init__(self, values):
        nets = [ipaddress.ip_network(v) for v in values]
        self.ranges = {}
        for family in (4, 6):
            merged = list(ipaddress.collapse_addresses(n for n in nets if n.version == family))
            self.ranges[family] = ([int(n.network_address) for n in merged],
                                   [int(n.broadcast_address) for n in merged])

    def __contains__(self, ip):
        starts, ends = self.ranges[ip.version]
        index = bisect.bisect_right(starts, int(ip)) - 1
        return index >= 0 and int(ip) <= ends[index]


class Policy:
    def __init__(self, settings, categories, endpoints):
        def category(kind, names, field):
            return {v for name in names for v in categories.get(kind + ':' + name, {}).get(field, [])}

        self.mode = settings['mode']
        self.endpoints = endpoints
        self.exclusions = frozenset(tokens(settings['exclusions']))
        geosite = tokens(settings['geosite'])
        self.geo_exact = category('geosite', geosite, 'domain')
        self.domains = set(tokens(settings['domains'])) | category('geosite', geosite, 'domain_suffix')
        self.ips = Networks(tokens(settings['ips']) +
                            list(category('geoip', tokens(settings['geoip']), 'ip_cidr')))
        self.ru_exact = category('geosite', ['category-ru'], 'domain')
        self.ru_suffix = category('geosite', ['category-ru'], 'domain_suffix') | RUSSIAN_ZONES
        self.ru_ips = Networks(category('geoip', ['ru'], 'ip_cidr'))

    def direct(self, names):
        return any(n in self.endpoints or match_suffix(n, self.exclusions) for n in names)

    def selected(self, names, addresses):
        if self.mode == 'off' or self.direct(names):
            return False
        if self.mode == 'except-ru':
            return not (any(n in self.ru_exact or match_suffix(n, self.ru_suffix) for n in names)
                        or any(ip in self.ru_ips for ip in addresses))
        return any(n in self.geo_exact or match_suffix(n, self.domains) for n in names) or any(
            ip in self.ips for ip in addresses)


def endpoint_host(endpoint):
    return host(endpoint.rsplit(':', 1)[0].strip('[]'))


def endpoint_exclusions(con):
    result = set(json.loads(state.value(con, 'as_issued_endpoints', '[]')))
    result.update(endpoint_host(row[0]) for row in con.execute(
        "SELECT endpoint FROM profiles WHERE endpoint!='' UNION SELECT endpoint FROM clients WHERE endpoint!=''"))
    vpn_host = state.value(con, 'vpn_host')
    if vpn_host:
        result.add(host(vpn_host))
    return result


def check_networks(profiles, dns_internal):
    reserved = [POOL, *(ipaddress.IPv4Network(address + '/32') for address in DNS)]
    if dns_internal in DNS:
        raise Problem('AS DNS addresses are reserved; choose another address for the ordinary resolver')
    for profile in profiles:
        network = ipaddress.ip_interface(profile['address']).network
        if any(network.overlaps(route) for route in reserved):
            raise Problem('An existing VPN subnet overlaps the AS address space')


def runtime_status():
    try:
        value = json.loads((state.DATA / 'as-status.json').read_text())
        if time.time() - value['time'] <= 15:
            return value['state']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return 'starting'


def export_status(con):
    if settings(con)['mode'] == 'off':
        return 'off'
    status = runtime_status()
    return status if status in ('ready', 'failed') else 'starting'


def export(con, text):
    if export_status(con) != 'ready':
        raise Problem('Enable AS and wait for its DNS service to be ready', 409)
    policy = settings(con)
    lines = text.splitlines()
    endpoint = next(line.partition(' = ')[2] for line in lines if line.startswith('Endpoint = '))
    name = endpoint_host(endpoint)
    for address in DNS:
        if name == address:
            raise Problem('Endpoint overlaps the AS DNS addresses')
    try:
        if ipaddress.ip_address(name) in POOL:
            raise Problem('Endpoint overlaps the AS service subnet')
    except ValueError:
        pass
    history = set(json.loads(state.value(con, 'as_issued_endpoints', '[]')))
    if name not in history:
        history.add(name)
        state.put(con, 'as_issued_endpoints', json.dumps(sorted(history)))
    routes = ', '.join([*(addr + '/32' for addr in DNS), str(POOL), *tokens(policy['ips'])])
    return '\n'.join([lines[0], 'DNS = ' + ', '.join(DNS), *(
        'AllowedIPs = ' + routes if line.startswith('AllowedIPs = ') else line
        for line in lines[1:] if not line.startswith('DNS = '))]) + '\n'
