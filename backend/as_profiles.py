"""Selective WG/AWG exports and DNS policies for the AZ service."""
import bisect
import ipaddress
import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import state
from core import Problem, host

DNS = ('10.77.0.53', '10.77.0.54')
POOL = ipaddress.IPv4Network('198.18.0.0/15')
DEFAULT = dict(mode='off', domains='', exclusions='', ips='', geosite='', geoip='')
ROOT = 'https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/sing/geo/'
RUSSIAN_ZONES = {'ru', 'su', 'xn--p1ai'}
CATEGORY_LIMIT = 16
CATEGORY_NAME = re.compile(r'[a-z0-9][a-z0-9_@!-]{0,49}')
# Each expression is anchored and has at most two repeated character classes.
# This supports sources such as OpenAI without accepting arbitrary regexes.
DOMAIN_REGEX = re.compile(r'\^(?:[a-zA-Z0-9-]|\\\.|\\[dS]\+)+\$')


def tokens(value):
    return list(dict.fromkeys(re.split(r'[\s,]+', value.strip()))) if value.strip() else []


def validate(value):
    if not isinstance(value, dict) or set(value) != DEFAULT.keys():
        raise Problem('Invalid AZ settings')
    if value['mode'] not in ('off', 'list', 'except-ru'):
        raise Problem('Invalid AZ routing mode')
    result = {'mode': value['mode']}
    for field in ('domains', 'exclusions', 'ips', 'geosite', 'geoip'):
        raw = value[field]
        if not isinstance(raw, str) or len(raw) > 32000:
            raise Problem('AZ list is too large')
        items = tokens(raw)
        if field in ('domains', 'exclusions'):
            if len(items) > 1500:
                raise Problem('AZ supports up to 1500 manual domains per list')
            items = [host(name.removeprefix('*.')) for name in items]
            if any(not re.search('[a-z]', name) or ':' in name for name in items):
                raise Problem('Enter domain names in the domain lists')
        elif field == 'ips':
            if len(items) > 40:
                raise Problem('AZ supports up to 40 direct IPv4 routes per export')
            try:
                networks = [ipaddress.IPv4Network(item) for item in items]
            except ValueError as exc:
                raise Problem('Enter IPv4 addresses or canonical IPv4 CIDRs') from exc
            if any(not n.network_address.is_global or not n.broadcast_address.is_global
                   or n.network_address.is_multicast or n.broadcast_address.is_multicast
                   or n.prefixlen < 8 or n.overlaps(POOL) for n in networks):
                raise Problem('Use public IPv4 prefixes, /8 or smaller in size')
            items = list(map(str, networks))
        elif len(items) > CATEGORY_LIMIT or any(not CATEGORY_NAME.fullmatch(item) for item in items):
            raise Problem(f'Choose up to {CATEGORY_LIMIT} valid GeoSite or GeoIP categories per list')
        result[field] = '\n'.join(dict.fromkeys(items))
    return result


def settings(con):
    return json.loads(state.value(con, 'as_policy', json.dumps(DEFAULT)))


def category_keys(policy):
    result = {(k, v) for k in ('geosite', 'geoip') for v in tokens(policy[k])}
    if policy['mode'] == 'except-ru':
        result.update({('geosite', 'category-ru'), ('geoip', 'ru')})
    return sorted(result)


def parse_category(kind, raw):
    if len(raw) > 1500000:
        raise ValueError('Category is too large')
    fields = {'domain', 'domain_suffix', 'domain_keyword', 'domain_regex'} if kind == 'geosite' else {'ip_cidr'}
    parsed = {}
    for rule in json.loads(raw)['rules']:
        if not set(rule) <= fields:
            raise ValueError('Unsupported rule type')
        for field, values in rule.items():
            if isinstance(values, str):
                values = [values]
            if field == 'ip_cidr':
                entries = [str(ipaddress.ip_network(v)) for v in values]
            elif field == 'domain_keyword':
                entries = [v.lower() for v in values if v]
            elif field == 'domain_regex':
                if any(len(v) > 253 or v.count('+') > 2 or not DOMAIN_REGEX.fullmatch(v) for v in values):
                    raise ValueError('Unsupported domain expression')
                entries = values
            else:
                entries = [host(v.lstrip('.')) for v in values]
            parsed.setdefault(field, []).extend(entries)
    if not any(parsed.values()):
        raise ValueError('Empty category')
    return parsed


def fetch_category(key):
    kind, name = key
    url = ROOT + kind + '/' + name + '.json'
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            if response.geturl() != url:
                raise ValueError('Unexpected source redirect')
            parsed = parse_category(kind, response.read(1500001))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Problem) as exc:
        raise Problem(f'Could not load {kind}:{name}; previous policy was kept', 422) from exc
    return kind + ':' + name, parsed


def fetch_categories(policy):
    """Fetch only named, bounded rule sets from the configured fixed publisher."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(pool.map(fetch_category, category_keys(policy)))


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


class Domains:
    def __init__(self, names, categories, suffixes):
        def values(field):
            return {v for name in names for v in categories.get('geosite:' + name, {}).get(field, [])}

        self.exact = values('domain')
        self.suffixes = set(suffixes) | values('domain_suffix')
        self.keywords = values('domain_keyword')
        self.patterns = [re.compile(value) for value in values('domain_regex')]

    def __contains__(self, name):
        return (name in self.exact or match_suffix(name, self.suffixes)
                or any(keyword in name for keyword in self.keywords)
                or any(pattern.fullmatch(name) for pattern in self.patterns))


class Policy:
    def __init__(self, settings, categories, endpoints):
        def ip_ranges(names):
            return [v for name in names for v in categories.get('geoip:' + name, {}).get('ip_cidr', [])]

        self.mode = settings['mode']
        self.endpoints = endpoints
        self.exclusions = frozenset(tokens(settings['exclusions']))
        self.domains = Domains(tokens(settings['geosite']), categories, tokens(settings['domains']))
        self.ips = Networks(tokens(settings['ips']) + ip_ranges(tokens(settings['geoip'])))
        self.ru_domains = Domains(['category-ru'], categories, RUSSIAN_ZONES)
        self.ru_ips = Networks(ip_ranges(['ru']))

    def direct(self, names):
        return any(n in self.endpoints or match_suffix(n, self.exclusions) for n in names)

    def selected(self, names, addresses):
        if self.mode == 'off' or self.direct(names):
            return False
        if any(n in self.domains for n in names) or any(ip in self.ips for ip in addresses):
            return True
        if self.mode == 'except-ru':
            return not (any(n in self.ru_domains for n in names) or any(ip in self.ru_ips for ip in addresses))
        return False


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
        raise Problem('AZ DNS addresses are reserved; choose another address for the ordinary resolver')
    for profile in profiles:
        network = ipaddress.ip_interface(profile['address']).network
        if any(network.overlaps(route) for route in reserved):
            raise Problem('An existing VPN subnet overlaps the AZ address space')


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
        raise Problem('Enable AZ and wait for its DNS service to be ready', 409)
    policy = settings(con)
    lines = text.splitlines()
    endpoint = next(line.partition(' = ')[2] for line in lines if line.startswith('Endpoint = '))
    name = endpoint_host(endpoint)
    for address in DNS:
        if name == address:
            raise Problem('Endpoint overlaps the AZ DNS addresses')
    try:
        if ipaddress.ip_address(name) in POOL:
            raise Problem('Endpoint overlaps the AZ service subnet')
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
