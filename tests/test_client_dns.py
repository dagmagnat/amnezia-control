import json
import unittest
from unittest.mock import patch

import test_api as fixtures
import client_dns
import portable_backup


class ClientDnsTests(unittest.TestCase):
    setUp = fixtures.ApiTests.setUp
    tearDown = fixtures.ApiTests.tearDown
    post = fixtures.ApiTests.post

    def settings(self, payload):
        return self.client.patch('/api/settings', json=payload, headers={'X-CSRF-Token': self.csrf})

    def create_client(self):
        result = self.post('clients', {'profile_id': self.profile['id'], 'name': 'DNS test'})
        self.assertEqual(result.status_code, 201, result.json)
        return result.json['ids'][0]

    def test_global_dns_covers_config_qr_and_additional_versions(self):
        ident = self.create_client()
        self.assertEqual(self.settings({'client_dns': '10.77.0.1,8.8.8.8'}).status_code, 200)
        response = self.client.get(f'/api/clients/{ident}/config')
        self.assertIn('DNS = 10.77.0.1, 8.8.8.8', response.text)
        with patch('qrcode.make') as make:
            self.client.get(f'/api/clients/{ident}/qr')
            self.assertEqual(make.call_args.args[0], response.text)
        added = self.post('clients/add-version', {'ids': [ident], 'version': '2.0'})
        self.assertIn(added.status_code, (200, 201), added.json)
        variants = self.client.get('/api/clients').json['clients'][0]['versions']
        variant = next(v['id'] for v in variants if v['id'])
        self.assertIn('DNS = 10.77.0.1, 8.8.8.8',
                      self.client.get(f'/api/clients/{ident}/config?variant={variant}').text)

    def test_selective_import_keeps_routes_and_original_dns_when_cleared(self):
        ident = self.create_client()
        original = self.client.get(f'/api/clients/{ident}/config').text.replace(
            'AllowedIPs = 0.0.0.0/0', 'AllowedIPs = 203.0.113.0/24')
        with fixtures.state.connection() as con:
            con.execute('UPDATE clients SET config=? WHERE id=?', (original, ident))
        self.assertEqual(self.settings({'client_dns': '10.77.0.1, 8.8.8.8'}).status_code, 200)
        text = self.client.get(f'/api/clients/{ident}/config').text
        self.assertIn('AllowedIPs = 203.0.113.0/24, 10.77.0.1/32, 8.8.8.8/32', text)
        self.assertEqual(self.settings({'client_dns': ''}).status_code, 200)
        self.assertEqual(fixtures.core.parse_config(self.client.get(f'/api/clients/{ident}/config').text),
                         fixtures.core.parse_config(original))

    def test_invalid_settings_roll_back_endpoint_and_dns_changes(self):
        for payload in [
            {'client_dns': 'dns.example.com'}, {'client_dns': '::1'},
            {'dns_internal': '8.8.8.8'}, {'dns_internal': '10.77.1.2'},
            {'dns_internal': '10.77.0.1', 'dns_upstreams': '10.77.0.1'},
            {'dns_upstreams': ''}, {'dns_internal': '10.77.0.1, 10.77.0.2'},
        ]:
            result = self.settings(payload | {'vpn_host': 'new.example.com'})
            self.assertEqual(result.status_code, 400, result.json)
        with fixtures.state.connection() as con:
            self.assertEqual(fixtures.state.value(con, 'vpn_host'), '')
            self.assertEqual(client_dns.config(con), client_dns.DEFAULTS)

    def test_portable_dns_roundtrip_and_old_backups(self):
        ident = self.create_client()
        with fixtures.state.connection() as con:
            for name, value in {'client_dns': '10.77.0.1', 'dns_internal': '10.77.0.1'}.items():
                fixtures.state.put(con, name, value)
        data = json.loads(portable_backup.export())
        portable_backup.validate(data)
        self.assertEqual(data['settings']['client_dns'], '10.77.0.1')
        self.assertEqual(data['settings']['dns_internal'], '10.77.0.1')
        for name in client_dns.DEFAULTS:
            del data['settings'][name]
        portable_backup.validate(data)
        self.assertEqual({name: data['settings'][name] for name in client_dns.DEFAULTS}, client_dns.DEFAULTS)
        with fixtures.state.connection() as con:
            con.execute('DELETE FROM clients WHERE id=?', (ident,))
            con.execute('DELETE FROM profiles')
            portable_backup.insert_rows(con, data)
            self.assertEqual(client_dns.config(con), client_dns.DEFAULTS)
