import unittest
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from providers.base import CandidateIP
from providers.geohide import GeoHideProvider
from providers.custom import CustomProvider
from providers.manager import ProviderManager


class TestProviders(unittest.TestCase):
    def test_duplicate_ips_keep_all_source_names(self):
        manager = ProviderManager()
        for p in manager.list_providers(): p.enabled = False
        for pid in ('first', 'second'):
            manager.add_custom_provider(CustomProvider(pid, pid, 'manual', '', {'example.com': '1.1.1.1'}))
        pool = manager.get_candidates('example.com')
        self.assertEqual(len(pool), 1)
        self.assertEqual({s['id'] for s in pool[0].sources}, {'first', 'second'})

    def test_update_requeries_persistent_doh_cache_and_invalidates_manager_cache(self):
        manager = ProviderManager()
        for p in manager.list_providers(): p.enabled = False
        provider = CustomProvider('test', 'test', 'doh', 'https://example.com/dns-query')
        provider._ip_cache = {'example.com': ['1.1.1.1']}
        provider.last_updated = '2000-01-01 00:00:00'
        manager.add_custom_provider(provider)
        manager._recent[('test', 'example.com')] = (0, [])
        with patch.object(provider, '_resolve_doh', return_value=['8.8.4.4']) as resolve:
            self.assertTrue(manager.update_all_databases()['test'])
            resolve.assert_called_once_with('example.com')
        self.assertEqual(manager._recent, {})
        self.assertEqual([c.ip for c in manager.get_candidates('example.com')], ['8.8.4.4'])

    def test_builtin_catalog_is_backed_by_published_provider_lists(self):
        import json
        from core.catalog import Catalog
        from core.validation import parse_hosts
        from providers.magic import MagicDnsProvider
        assets = Path(__file__).resolve().parents[1] / 'src/assets'
        known = set(parse_hosts((assets / 'malw_hosts.txt').read_text(encoding='utf-8')))
        known.update(MagicDnsProvider.WARMUP_DOMAINS)
        for region in ('ru', 'eu', 'us'):
            known.update(parse_hosts((assets / f'geohide_{region}.txt').read_text(encoding='utf-8')))
        zapret_rows = json.loads((assets / 'zapret_services.json').read_text(encoding='utf-8'))
        declared = {row['name'].casefold() for row in zapret_rows}
        declared_domains = {row.get('domain', '').casefold() for row in zapret_rows}
        aliases = {'sora': 'chatgpt & sora (openai)', 'adobe': 'adobe ai'}
        for service in Catalog().list_all():
            self.assertTrue(
                service.primary_domain in known
                or service.primary_domain in declared_domains
                or service.name.casefold() in declared
                or aliases.get(service.id) in declared,
                service.id
            )

    def test_full_geohide_pool_and_google_fallback_are_available(self):
        manager = ProviderManager()
        ips = {c.ip for p in manager.list_providers() if p.id.startswith('geohide-')
               for c in p.fetch_candidates('chatgpt.com')}
        self.assertGreaterEqual(len(ips), 15)
        google = manager.get_provider('google-public-dns')
        self.assertEqual(google.endpoint_or_ip, 'https://dns.google/dns-query')
        self.assertLess(google.priority, manager.get_provider('dns-ai').priority)

    def test_required_auxiliary_checks_exist_in_published_provider_hosts(self):
        from core.catalog import Catalog
        from core.service_checks import checks_for
        from core.validation import parse_hosts
        assets = Path(__file__).resolve().parents[1] / 'src/assets'
        known = set()
        for filename in ('malw_hosts.txt', 'geohide_ru.txt', 'geohide_eu.txt', 'geohide_us.txt'):
            known.update(parse_hosts((assets / filename).read_text(encoding='utf-8')))
        for service in Catalog().list_all():
            for domain, *_ in checks_for(service):
                if domain != service.primary_domain:
                    self.assertIn(domain, known, f'{service.id}: invented required endpoint {domain}')

    def test_geohide_regional_candidates(self):
        p_ru = GeoHideProvider(region="RU")
        p_eu = GeoHideProvider(region="EU")
        p_us = GeoHideProvider(region="US")

        ru_cands = p_ru.fetch_candidates("chatgpt.com")
        eu_cands = p_eu.fetch_candidates("chatgpt.com")
        us_cands = p_us.fetch_candidates("chatgpt.com")

        self.assertTrue(len(ru_cands) > 0)
        self.assertTrue(len(eu_cands) > 0)
        self.assertTrue(len(us_cands) > 0)

        # RU contains 193.233.112.68
        ru_ips = [c.ip for c in ru_cands]
        self.assertIn("193.233.112.68", ru_ips)

        # EU contains 5.175.161.40
        eu_ips = [c.ip for c in eu_cands]
        self.assertIn("5.175.161.40", eu_ips)

    def test_public_dns_and_matching_origin_addresses_are_not_bypass_routes(self):
        manager = ProviderManager()
        google = manager.get_provider('google-public-dns')
        smart = manager.get_provider('dns-ai')
        for provider in manager.list_providers():
            provider.enabled = provider in (google, smart)
        with patch.object(google, 'fetch_candidates', return_value=[CandidateIP('8.8.8.8', google.id, google.name)]), \
             patch.object(smart, 'fetch_candidates', return_value=[CandidateIP('8.8.8.8', smart.id, smart.name), CandidateIP('1.1.1.1', smart.id, smart.name)]):
            self.assertEqual([c.ip for c in manager.get_candidates('example.com')], ['1.1.1.1'])

    def test_provider_scoped_candidates_do_not_lose_shared_ip_to_another_provider(self):
        manager = ProviderManager()
        first = CustomProvider('first', 'First', 'manual', '', {'example.com': '1.1.1.1'})
        second = CustomProvider('second', 'Second', 'manual', '', {'example.com': '1.1.1.1'})
        for p in manager.list_providers(): p.enabled = False
        manager.add_custom_provider(first)
        manager.add_custom_provider(second)
        self.assertEqual(manager.get_candidates('example.com', provider_id='second')[0].provider_id, 'second')
        self.assertEqual(manager.get_candidates('unknown.example', provider_id='second'), [])

    def test_provider_manager_dedup_and_priority(self):
        manager = ProviderManager()
        with patch.object(GeoHideProvider, 'fetch_candidates', return_value=[CandidateIP('1.1.1.1', 'geohide-ru', 'GeoHide')]), \
             patch('providers.malw.MalwDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.magic.MagicDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.pereval.PerevalDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.webshift.WebShiftDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.geodema.GeodemaDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.zapret.ZapretDnsProvider.fetch_candidates', return_value=[]), \
             patch('providers.dns_ai.DnsAiProvider.fetch_candidates', return_value=[]), \
             patch.object(CustomProvider, '_resolve_doh', return_value=[]):
            cands = manager.get_candidates("example.com")
        self.assertTrue(len(cands) > 0)

        # Verify no duplicate IPs
        ips = [c.ip for c in cands]
        self.assertEqual(len(ips), len(set(ips)))

    def test_custom_provider_manual(self):
        cp = CustomProvider(
            id="test-custom",
            name="My Custom",
            provider_type=CustomProvider.TYPE_MANUAL,
            endpoint_or_ip="",
            static_mappings={"myservice.org": "198.51.100.1"}
        )
        cands = cp.fetch_candidates("myservice.org")
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].ip, "198.51.100.1")
        self.assertEqual(cands[0].provider_name, "My Custom")

    def test_geodema_and_zapret_providers_are_registered_and_update_db(self):
        from providers.geodema import GeodemaDnsProvider
        from providers.zapret import ZapretDnsProvider
        from core.verifier import ServiceVerifier, ServiceStatus
        manager = ProviderManager()
        zapret = manager.get_provider('zapret-dns')
        self.assertIsInstance(zapret, ZapretDnsProvider)
        geodema = manager.get_provider('geodema-dns')
        self.assertIsInstance(geodema, GeodemaDnsProvider)
        with patch.object(geodema, 'resolve_domain_doh', return_value=['179.236.130.10']):
            ips = [c.ip for c in geodema.fetch_candidates('api.openai.com')]
            self.assertEqual(ips, ['179.236.130.10', '179.236.130.11'])
            self.assertTrue(geodema.update_database())
            self.assertIsNotNone(geodema.last_updated)
        with patch.object(geodema, 'resolve_domain_doh', return_value=['142.251.153.2']):
            ips = [c.ip for c in geodema.fetch_candidates('gemini.google.com')]
            self.assertEqual(ips, ['142.251.153.2'])
        with patch.object(zapret, 'resolve_domain_doh', return_value=['161.104.89.59']):
            self.assertEqual([c.ip for c in zapret.fetch_candidates('gemini.google.com')], ['161.104.89.59'])
            self.assertTrue(zapret.update_database())
            self.assertIsNotNone(zapret.last_updated)
        with patch('socket.socket'), patch('ssl.create_default_context') as ctx:
            ctx.return_value.wrap_socket.return_value.recv.side_effect = [
                b'HTTP/1.1 403 Forbidden\r\n\r\n{"error":{"code":403,"message":"Permission denied on the service."}}',
                b''
            ]
            ok_res = ServiceVerifier.verify_candidate('161.104.89.59', 'generativelanguage.googleapis.com', path='/v1beta/models', accepted_codes=(401,))
            self.assertEqual(ok_res.status, ServiceStatus.OK)
        with patch('socket.socket'), patch('ssl.create_default_context') as ctx:
            ctx.return_value.wrap_socket.return_value.recv.side_effect = [
                b'HTTP/1.1 403 Forbidden\r\n\r\n{"error":{"code":403,"message":"User location is not supported for the API use."}}',
                b''
            ]
            geo_res = ServiceVerifier.verify_candidate('161.104.89.59', 'generativelanguage.googleapis.com', path='/v1beta/models', accepted_codes=(401,))
            self.assertEqual(geo_res.status, ServiceStatus.DEAD)

    def test_dns_ai_antigravity_candidates_are_scoped_per_domain(self):
        manager = ProviderManager()
        dns_ai = manager.get_provider('dns-ai')
        with patch.object(dns_ai, 'resolve_domain_doh', return_value=[]):
            self.assertIn('31.31.207.68', [c.ip for c in dns_ai.fetch_candidates('daily-cloudcode-pa.googleapis.com')])
            self.assertIn('31.31.207.68', [c.ip for c in dns_ai.fetch_candidates('cloudcode-pa.googleapis.com')])
            for excluded in ('aicode.googleapis.com', 'antigravity-pa.googleapis.com', 'antigravity.googleapis.com'):
                self.assertNotIn('31.31.207.68', [c.ip for c in dns_ai.fetch_candidates(excluded)])

    def test_origin_ips_filtered_even_when_public_dns_providers_are_disabled(self):
        manager = ProviderManager()
        for pid in manager.PUBLIC_DNS_IDS:
            manager.set_provider_enabled(pid, False)
        for pid in ('geohide-ru', 'geohide-eu', 'geohide-us', 'zapret-dns', 'malw-dns', 'magic-dns', 'pereval-dns', 'webshift-dns'):
            manager.set_provider_enabled(pid, False)
        manager.set_provider_enabled('geodema-dns', True)
        manager.set_provider_enabled('dns-ai', True)
        geodema = manager.get_provider('geodema-dns')
        dns_ai = manager.get_provider('dns-ai')
        with patch.object(CustomProvider, '_resolve_doh', return_value=['172.217.112.4']), \
             patch.object(geodema, 'fetch_candidates', return_value=[CandidateIP('172.217.112.4', 'geodema-dns', 'Geodema DNS')]), \
             patch.object(dns_ai, 'resolve_domain_doh', return_value=[]):
            cands = manager.get_candidates('daily-cloudcode-pa.googleapis.com')
        self.assertNotIn('172.217.112.4', [c.ip for c in cands])
        self.assertEqual([c.ip for c in cands], ['31.31.207.68', '31.58.216.201'])

    def test_magic_dns_provider_is_registered_and_updates_db(self):
        from providers.magic import MagicDnsProvider
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            manager = ProviderManager(cache_dir=tmp)
            magic = manager.get_provider('magic-dns')
            self.assertIsInstance(magic, MagicDnsProvider)
            self.assertTrue(magic.enabled)
            with patch.object(magic, 'resolve_domain_doh', return_value=['109.120.187.249', '0.0.0.0']):
                ips = [c.ip for c in magic.fetch_candidates('chatgpt.com')]
                self.assertEqual(ips, ['109.120.187.249'])
                self.assertTrue(magic.update_database())
                self.assertIsNotNone(magic.last_updated)

    def test_pereval_and_webshift_providers_are_registered_and_update_db(self):
        from providers.pereval import PerevalDnsProvider
        from providers.webshift import WebShiftDnsProvider
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            manager = ProviderManager(cache_dir=tmp)
            pereval = manager.get_provider('pereval-dns')
            webshift = manager.get_provider('webshift-dns')
            self.assertIsInstance(pereval, PerevalDnsProvider)
            self.assertIsInstance(webshift, WebShiftDnsProvider)
            self.assertTrue(pereval.enabled)
            self.assertTrue(webshift.enabled)
            with patch.object(pereval, 'resolve_domain_doh', return_value=['45.91.138.24', '0.0.0.0']):
                self.assertEqual([c.ip for c in pereval.fetch_candidates('gemini.google.com')], ['45.91.138.24'])
                self.assertTrue(pereval.update_database())
                self.assertIsNotNone(pereval.last_updated)
            with patch.object(webshift, 'resolve_domain_udp', return_value=['31.31.207.68', '127.0.0.1']):
                self.assertEqual([c.ip for c in webshift.fetch_candidates('open.spotify.com')], ['31.31.207.68'])
                self.assertTrue(webshift.update_database())
                self.assertIsNotNone(webshift.last_updated)

    def test_native_origin_cidr_and_subnet_filtering_and_cooldown(self):
        manager = ProviderManager()
        for p in manager.list_providers():
            p.enabled = False
        magic = manager.get_provider('magic-dns')
        webshift = manager.get_provider('webshift-dns')
        magic.enabled = True
        webshift.enabled = True

        # Native Google/DuckDuckGo/Fastly CIDRs and /24 match of origin are filtered out
        fake_batch = [
            CandidateIP('209.85.233.101', 'magic-dns', 'MagicDNS'),
            CandidateIP('52.142.124.215', 'magic-dns', 'MagicDNS'),
            CandidateIP('151.101.195.42', 'magic-dns', 'MagicDNS'),
            CandidateIP('198.51.100.77', 'magic-dns', 'MagicDNS'),
            CandidateIP('109.120.187.249', 'magic-dns', 'MagicDNS'),
        ]

        def timeout_fetch(_domain):
            webshift.last_error = 'The DNS operation timed out.'
            return []

        with patch.object(CustomProvider, '_resolve_doh', return_value=['198.51.100.12']), \
             patch.object(magic, 'fetch_candidates', return_value=fake_batch), \
             patch.object(webshift, 'fetch_candidates', side_effect=timeout_fetch) as ws_fetch:
            cands = manager.get_candidates('labs.google.com')
            self.assertEqual([c.ip for c in cands], ['109.120.187.249'])
            self.assertEqual(ws_fetch.call_count, 1)
            # Second domain should skip webshift immediately due to cooldown
            manager.get_candidates('duck.ai')
            self.assertEqual(ws_fetch.call_count, 1)


if __name__ == "__main__":
    unittest.main()
