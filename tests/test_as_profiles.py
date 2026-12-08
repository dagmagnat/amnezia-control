import ipaddress
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from dnslib import A, AAAA, CNAME, DNSRecord, QTYPE, RR

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
import as_profiles
import as_service
import state
from core import Problem
import test_api as fixtures


class ASProfilesTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(':memory:')
        self.con.row_factory = sqlite3.Row
        self.addCleanup(self.con.close)
        self.con.executescript('''CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE profiles(endpoint TEXT); CREATE TABLE clients(endpoint TEXT);
            INSERT INTO profiles VALUES('VPN.Example.net:51820');
            INSERT INTO clients VALUES('relay.example.net:51820');''')

    def policy(self, **values):
        return as_profiles.validate(as_profiles.DEFAULT | {'mode': 'list'} | values)

    def test_domain_edits_keep_the_same_export_and_persist_previous_endpoint(self):
        text = ('[Interface]\nPrivateKey = key\nAddress = 10.77.1.2/32\nDNS = 8.8.8.8\n\n'
                '[Peer]\nPublicKey = key\nEndpoint = old.example.net:51820\nAllowedIPs = 0.0.0.0/0\n')
        with patch.object(as_profiles, 'runtime_status', return_value='ready'):
            state.put(self.con, 'as_policy', json.dumps(self.policy(domains='youtube.com')))
            first = as_profiles.export(self.con, text)
            state.put(self.con, 'as_policy', json.dumps(self.policy(domains='youtube.com instagram.com')))
            self.assertEqual(as_profiles.export(self.con, text), first)
        self.assertIn('DNS = 10.77.0.53, 10.77.0.54', first)
        self.assertIn('AllowedIPs = 10.77.0.53/32, 10.77.0.54/32, 198.18.0.0/15', first)
        self.assertNotIn('0.0.0.0/0', first)
        self.assertEqual(as_profiles.endpoint_exclusions(self.con), {
            'vpn.example.net', 'relay.example.net', 'old.example.net'})

    def upstream(self, query):
        reply = query.reply()
        name = str(query.q.qname)
        if name == 'alias.example.net.':
            reply.add_answer(RR(name, QTYPE.CNAME, ttl=300, rdata=CNAME('vpn.example.net.')))
            name = 'vpn.example.net.'
        if query.q.qtype == QTYPE.A:
            address = '10.0.0.1' if name == 'private.example.net.' else '1.1.1.1'
            reply.add_answer(RR(name, QTYPE.A, ttl=300, rdata=A(address)))
        if query.q.qtype == QTYPE.AAAA:
            reply.add_answer(RR(name, QTYPE.AAAA, ttl=300, rdata=AAAA('2606:4700::1111')))
        return reply

    def query(self, policy, name, kind='A', categories=None):
        compiled = as_profiles.Policy(policy, categories or {}, as_profiles.endpoint_exclusions(self.con))
        return as_service.resolve(DNSRecord.question(name, kind), compiled, self.upstream,
                                  lambda ip: '198.18.0.42')

    def test_domain_is_selected_only_after_save(self):
        policy = self.policy(domains='youtube.com')
        self.assertEqual(str(self.query(policy, 'video.youtube.com').rr[0].rdata), '198.18.0.42')
        self.assertEqual(str(self.query(policy, 'instagram.com').rr[0].rdata), '1.1.1.1')
        policy = self.policy(domains='youtube.com instagram.com')
        reply = self.query(policy, 'instagram.com')
        self.assertEqual(str(reply.rr[0].rdata), '198.18.0.42')
        self.assertEqual(reply.rr[0].ttl, 30)
        self.assertFalse(self.query(policy, 'instagram.com', 'AAAA').rr)

    def test_endpoint_and_alias_stay_direct_in_catchall_mode(self):
        policy = self.policy(mode='except-ru')
        for name in ('vpn.example.net', 'relay.example.net', 'alias.example.net', 'site.ru'):
            self.assertEqual(str(self.query(policy, name).rr[-1].rdata), '1.1.1.1')
        self.assertEqual(str(self.query(policy, 'elsewhere.com').rr[0].rdata), '198.18.0.42')
        self.assertFalse(self.query(policy, 'private.example.net').rr)

    def test_geosite_and_geoip_feed_types(self):
        categories = {'geosite:youtube': {'domain_suffix': ['googlevideo.com'], 'domain': ['exact.net']},
                      'geoip:sample': {'ip_cidr': ['1.1.1.0/24']}, 'geoip:ru': {'ip_cidr': ['1.1.1.0/24']}}
        policy = self.policy(geosite='youtube')
        self.assertEqual(str(self.query(policy, 'v.googlevideo.com', categories=categories).rr[0].rdata), '198.18.0.42')
        self.assertEqual(str(self.query(policy, 'sub.exact.net', categories=categories).rr[0].rdata), '1.1.1.1')
        self.assertEqual(str(self.query(self.policy(geoip='sample'), 'other.net', categories=categories).rr[0].rdata), '198.18.0.42')
        self.assertEqual(str(self.query(self.policy(mode='except-ru'), 'other.net', categories=categories).rr[0].rdata), '1.1.1.1')

    def test_explicit_vpn_rules_override_automatic_russian_exclusions(self):
        categories = {
            'geosite:selected': {'domain_suffix': ['service.ru']},
            'geosite:category-ru': {'domain_suffix': ['example.net']},
            'geoip:ru': {'ip_cidr': ['1.1.1.0/24']},
            'geoip:selected': {'ip_cidr': ['1.1.1.1/32']},
        }
        for mode in ('list', 'except-ru'):
            with self.subTest(mode=mode):
                policy = self.policy(mode=mode, domains='manual.ru example.net', geosite='selected',
                                     exclusions='direct.manual.ru outside.net')
                for domain in ('child.manual.ru', 'service.ru'):
                    result = self.query(policy, domain, categories=categories)
                    self.assertEqual(str(result.rr[0].rdata), '198.18.0.42')
                for domain in ('direct.manual.ru', 'outside.net', 'russia.ru', 'alias.example.net'):
                    result = self.query(policy, domain, categories=categories)
                    self.assertEqual(str(result.rr[-1].rdata), '1.1.1.1')
                result = self.query(self.policy(mode=mode, geoip='selected'), 'russia.ru', categories=categories)
                self.assertEqual(str(result.rr[0].rdata), '198.18.0.42')

    def test_openai_style_category_matches_domains_and_anchored_patterns(self):
        parsed = as_profiles.parse_category('geosite', json.dumps({'rules': [{
            'domain_suffix': ['chatgpt.com'], 'domain_keyword': 'oaistatic',
            'domain_regex': r'^chatgpt-async-webps-prod-\S+-\d+\.webpubsub\.azure\.com$',
        }]}))
        rules = as_profiles.Domains(['openai'], {'geosite:openai': parsed}, [])
        self.assertIn('auth.chatgpt.com', rules)
        self.assertIn('cdn-oaistatic.example.com', rules)
        self.assertIn('chatgpt-async-webps-prod-east-01.webpubsub.azure.com', rules)
        self.assertNotIn('chatgpt-async-webps-prod-east-01.webpubsub.azure.com.example.com', rules)

    def test_rejects_reserved_routes_and_unsafe_feed_names(self):
        for values in ({'ips': '0.0.0.0/0'}, {'ips': '198.18.1.0/24'}, {'geoip': '../../secret'}):
            with self.assertRaises(Problem):
                self.policy(**values)
        with self.assertRaises(Problem):
            as_profiles.check_networks([{'address': '10.77.0.1/24'}], '')
        self.assertFalse(as_service.available_address(ipaddress.ip_address('224.0.0.1')))


class ASExportAPITests(unittest.TestCase):
    setUp = fixtures.ApiTests.setUp
    tearDown = fixtures.ApiTests.tearDown
    post = fixtures.ApiTests.post

    def test_catalog_lists_compatible_categories(self):
        response = self.client.get('/api/as/catalog')
        self.addCleanup(response.close)
        self.assertEqual(response.status_code, 200)
        catalog = response.json
        self.assertTrue({'youtube', 'instagram', 'meta', 'telegram', 'openai'} <= set(catalog['geosite']))
        self.assertTrue({'facebook', 'telegram', 'ru'} <= set(catalog['geoip']))
        self.assertEqual(catalog['limit'], as_profiles.CATEGORY_LIMIT)
        self.assertEqual(self.client.application.test_client().get('/api/as/catalog').status_code, 401)

    def test_as_export_and_qr_use_selected_protocol_with_standard_export_unchanged(self):
        with patch.object(as_profiles, 'runtime_status', return_value='ready'):
            self.assertEqual(self.client.get('/api/summary').json['as_status'], 'off')
        wg = self.post('profiles', {'name': 'WG', 'protocol': 'wireguard',
                                    'endpoint': 'wg.example.net:51820', 'port': 51820})
        self.assertEqual(wg.status_code, 201, wg.json)
        settings = self.client.put('/api/as', json=as_profiles.DEFAULT | dict(mode='list', domains='youtube.com'),
                                   headers={'X-CSRF-Token': self.csrf})
        self.assertEqual(settings.status_code, 200, settings.json)
        endpoints = self.client.get('/api/as').json['endpoints']
        self.assertEqual(endpoints, ['vpn.example.com', 'wg.example.net'])
        summary = self.client.get('/api/summary').json
        for profile in summary['profiles']:
            with self.subTest(protocol=profile['protocol']):
                created = self.post('clients', dict(name='Test AZ', profile_id=profile['id']))
                self.assertEqual(created.status_code, 201, created.json)
                path = '/api/clients/' + str(created.json['ids'][0])
                with patch.object(as_profiles, 'runtime_status', return_value='ready'):
                    self.assertEqual(self.client.get('/api/summary').json['as_status'], 'ready')
                    full = self.client.get(path + '/config')
                    selective = self.client.get(path + '/config?mode=as')
                    self.assertEqual(selective.status_code, 200, selective.text)
                    ident = created.json['ids'][0]
                    self.assertEqual(full.headers['Content-Disposition'], f'attachment; filename="client-{ident}.conf"')
                    self.assertEqual(selective.headers['Content-Disposition'], f'attachment; filename="az-client-{ident}.conf"')
                    self.assertIn('0.0.0.0/0', full.text)
                    self.assertIn('198.18.0.0/15', selective.text)
                    self.assertEqual('Jc = ' in selective.text, profile['protocol'] == 'amneziawg')
                    qr = self.client.get(path + '/qr?mode=as')
                    self.assertEqual(qr.mimetype, 'image/png')
                    self.assertEqual(self.client.get(path + '/config').data, full.data)
