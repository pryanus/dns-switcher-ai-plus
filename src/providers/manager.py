"""
ProviderManager: Coordinates multiple DNS/SNI providers, prioritizes results, handles caching.
"""

from typing import Dict, List, Optional
from pathlib import Path
from threading import RLock
import ipaddress
import time
from core.network import parallel
from core.validation import public_ip

from providers.base import BaseProvider, CandidateIP
from providers.geohide import GeoHideProvider
from providers.geodema import GeodemaDnsProvider
from providers.zapret import ZapretDnsProvider
from providers.pereval import PerevalDnsProvider
from providers.malw import MalwDnsProvider
from providers.magic import MagicDnsProvider
from providers.webshift import WebShiftDnsProvider
from providers.dns_ai import DnsAiProvider
from providers.custom import CustomProvider


class ProviderManager:
    PUBLIC_DNS_IDS = {'google-public-dns', 'cloudflare-dns', 'quad9-dns'}
    COOLDOWN_PROVIDER_IDS = {
        'pereval-dns', 'magic-dns', 'geodema-dns', 'zapret-dns', 'dns-ai', 'webshift-dns'
    }
    NATIVE_ORIGIN_NETS = tuple(ipaddress.ip_network(cidr) for cidr in (
        '142.250.0.0/15',   # Google
        '172.217.0.0/16',   # Google
        '209.85.128.0/17',  # Google
        '216.58.192.0/19',  # Google
        '108.177.0.0/17',   # Google
        '74.125.0.0/16',    # Google
        '35.186.224.0/24',  # Spotify GCP
        '151.101.0.0/16',   # Fastly CDN
        '146.75.0.0/16',    # Fastly CDN
        '199.232.0.0/16',   # Fastly CDN
        '52.142.124.0/24',  # DuckDuckGo Azure
        '40.114.177.0/24',  # DuckDuckGo Azure
    ))

    @classmethod
    def _is_native_origin(cls, ip_str: str, origin_ips: set) -> bool:
        if ip_str in origin_ips:
            return True
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if addr.version != 4:
            return False
        if any(addr in net for net in cls.NATIVE_ORIGIN_NETS):
            return True
        if origin_ips:
            prefix = ip_str.rsplit('.', 1)[0] + '.'
            if any(orig.startswith(prefix) for orig in origin_ips):
                return True
        return False

    def __init__(self, cache_dir: Optional[str] = None):
        self.operation_lock = RLock()
        self.cache_dir = cache_dir
        self._recent = {}
        self._provider_cooldown: Dict[str, float] = {}
        self.discovery = {}
        self.origin_ips: Dict[str, List[str]] = {}
        self.providers: Dict[str, BaseProvider] = {}
        self._init_default_providers()

    def _init_default_providers(self) -> None:
        defaults = [
            MagicDnsProvider(enabled=True, priority=22, cache_dir=self.cache_dir),
            PerevalDnsProvider(enabled=True, priority=21, cache_dir=self.cache_dir),
            GeodemaDnsProvider(enabled=True, priority=20, cache_dir=self.cache_dir),
            ZapretDnsProvider(enabled=True, priority=19, cache_dir=self.cache_dir),
            DnsAiProvider(enabled=True, priority=18, cache_dir=self.cache_dir),
            GeoHideProvider(region="RU", enabled=True, priority=16, cache_dir=self.cache_dir),
            GeoHideProvider(region="EU", enabled=True, priority=15, cache_dir=self.cache_dir),
            GeoHideProvider(region="US", enabled=True, priority=14, cache_dir=self.cache_dir),
            MalwDnsProvider(enabled=True, priority=13, cache_dir=self.cache_dir),
            WebShiftDnsProvider(enabled=True, priority=12, cache_dir=self.cache_dir),
            CustomProvider('cloudflare-dns', 'Cloudflare DNS (1.1.1.1 / 1.0.0.1 DoH)',
                           CustomProvider.TYPE_DOH, 'https://cloudflare-dns.com/dns-query',
                           enabled=True, priority=3, cache_dir=self.cache_dir),
            CustomProvider('quad9-dns', 'Quad9 DNS (9.9.9.9 DoH)',
                           CustomProvider.TYPE_DOH, 'https://dns.quad9.net/dns-query',
                           enabled=True, priority=2, cache_dir=self.cache_dir),
            CustomProvider('google-public-dns', 'Google Public DNS (8.8.8.8 DoH)',
                           CustomProvider.TYPE_DOH, 'https://dns.google/dns-query',
                           enabled=True, priority=1, cache_dir=self.cache_dir),
        ]
        for p in defaults:
            self.providers[p.id] = p

    def get_provider(self, provider_id: str) -> Optional[BaseProvider]:
        return self.providers.get(provider_id)

    def list_providers(self) -> List[BaseProvider]:
        return sorted(self.providers.values(), key=lambda p: p.priority, reverse=True)

    def add_custom_provider(self, provider: CustomProvider) -> None:
        self.providers[provider.id] = provider

    def remove_custom_provider(self, provider_id: str) -> bool:
        if provider_id in self.providers and isinstance(self.providers[provider_id], CustomProvider):
            del self.providers[provider_id]
            return True
        return False

    def set_provider_enabled(self, provider_id: str, enabled: bool) -> bool:
        p = self.get_provider(provider_id)
        if p:
            p.enabled = enabled
            return True
        return False

    def get_candidates(self, domain: str, cancellation=None, provider_id=None) -> List[CandidateIP]:
        """
        Retrieves candidate IPs for a domain across all enabled providers,
        sorted by provider priority, with duplicates eliminated.
        """
        candidates: List[CandidateIP] = []
        seen_ips = set()

        sorted_providers = sorted(
            [p for p in self.providers.values() if p.enabled and (provider_id is None or p.id == provider_id)],
            key=lambda p: p.priority,
            reverse=True
        )

        def fetch(provider):
            key = (provider.id, domain)
            now = time.monotonic()
            cached = self._recent.get(key)
            if cached and now - cached[0] < 60:
                return cached[1]
            if provider.id in self.COOLDOWN_PROVIDER_IDS:
                until = self._provider_cooldown.get(provider.id, 0.0)
                if now < until:
                    cached_ips = getattr(provider, '_ip_cache', {}).get(domain.strip().lower(), [])
                    return [CandidateIP(ip, provider.id, provider.name) for ip in cached_ips
                            if ip not in ('0.0.0.0', '127.0.0.1')]
            value = provider.fetch_candidates(domain)
            if provider.id in self.COOLDOWN_PROVIDER_IDS:
                err = (provider.last_error or '').lower()
                if not value and any(tok in err for tok in ('timed out', 'timeout', 'connect', 'winerror', 'getaddrinfo', 'eof')):
                    self._provider_cooldown[provider.id] = time.monotonic() + 90.0
                elif value:
                    self._provider_cooldown.pop(provider.id, None)
            self._recent[key] = (time.monotonic(), value)
            return value

        batches = parallel(sorted_providers, fetch, cancellation, timeout=12.0)
        # Обычный DNS нужен для сравнения. Его нативные адреса не являются GEO-прокси,
        # даже если другой резолвер вернул тот же IP и главная страница отвечает.
        origin_ips = {c.ip for p, batch in zip(sorted_providers, batches)
                      if p.id in self.PUBLIC_DNS_IDS for c in (batch or [])}
        clean_domain = domain.strip().lower()
        # Даже если пользователь отключил публичные DoH-резолверы в настройках,
        # сравниваем ответы сторонних DoH-провайдеров с эталонными публичными DNS.
        if (provider_id is None and not origin_ips and
                any(p.id in {'dns-ai', 'malw-dns', 'geodema-dns', 'zapret-dns', 'magic-dns',
                             'pereval-dns', 'webshift-dns'} for p in sorted_providers)):
            public_resolvers = [self.providers[pid] for pid in self.PUBLIC_DNS_IDS if pid in self.providers]
            if public_resolvers:
                extra_origins = parallel(
                    public_resolvers,
                    lambda p: p._resolve_doh(clean_domain) if hasattr(p, '_resolve_doh') else [],
                    cancellation,
                    timeout=8.0,
                )
                origin_ips = {ip for ips in extra_origins for ip in (ips or [])}
        if origin_ips:
            self.origin_ips[clean_domain] = sorted(origin_ips)
        from datetime import datetime
        def age(provider):
            try: return max(0, (datetime.now()-datetime.fromisoformat(provider.last_updated)).total_seconds())
            except (TypeError, ValueError): return None
        self.discovery[domain] = [dict(provider=p.name, ips=[c.ip for c in (batch or [])],
            cache_age_seconds=age(p), stale=age(p) is None or age(p) > 86400,
            state='SKIPPED' if batch is None else 'FOUND' if batch else 'SOURCE_ERROR' if p.last_error else 'UNSUPPORTED',
            excluded_ips=[c.ip for c in (batch or []) if p.id in self.PUBLIC_DNS_IDS or self._is_native_origin(c.ip, origin_ips)],
            filter_reason='Нативный DNS-ответ не подтверждает поддержку обхода',
            error=p.last_error, last_updated=p.last_updated) for p, batch in zip(sorted_providers, batches)]
        by_ip = {}
        for p, p_cands in zip(sorted_providers, batches):
            try:
                p_cands = p_cands or []
                for c in p_cands:
                    try:
                        c.ip = public_ip(c.ip)
                    except ValueError:
                        continue
                    if p.id in self.PUBLIC_DNS_IDS or self._is_native_origin(c.ip, origin_ips):
                        continue
                    if c.ip not in seen_ips:
                        seen_ips.add(c.ip)
                        item = CandidateIP(c.ip, c.provider_id, c.provider_name, c.region)
                        item.sources = [dict(id=c.provider_id, name=c.provider_name)]
                        by_ip[c.ip] = item
                        candidates.append(item)
                    elif c.ip in by_ip:
                        by_ip[c.ip].sources.append(dict(id=c.provider_id, name=c.provider_name))
            except Exception as e:
                p.last_error = str(e)

        return candidates

    def get_direct_candidates(self, domain: str, cancellation=None) -> List[CandidateIP]:
        """Returns native origin IPs (resolved via Cloudflare / Quad9 / Google DoH) for Direct Connection testing."""
        clean_domain = domain.strip().lower()
        ips = list(self.origin_ips.get(clean_domain, []))
        if not ips:
            for pid in ('cloudflare-dns', 'quad9-dns', 'google-public-dns'):
                resolver = self.providers.get(pid)
                if not resolver:
                    continue
                key = (resolver.id, clean_domain)
                cached = self._recent.get(key)
                if cached and time.monotonic() - cached[0] < 60:
                    batch = cached[1]
                else:
                    was_enabled = resolver.enabled
                    resolver.enabled = True
                    try:
                        batch = resolver.fetch_candidates(clean_domain)
                    finally:
                        resolver.enabled = was_enabled
                    self._recent[key] = (time.monotonic(), batch)
                for c in (batch or []):
                    try:
                        ip = public_ip(c.ip)
                        if ip not in ips:
                            ips.append(ip)
                    except ValueError:
                        continue
                if ips:
                    self.origin_ips[clean_domain] = ips
                    break
        results = []
        for ip in ips[:2]:
            item = CandidateIP(ip, 'direct', 'Прямое подключение', 'Direct')
            item.sources = [dict(id='direct', name='Прямое подключение')]
            results.append(item)
        return results

    def update_all_databases(self, cancellation=None) -> Dict[str, bool]:
        """Runs update for all enabled providers."""
        self._provider_cooldown.clear()
        providers = [p for p in self.providers.values() if p.enabled]
        def update(provider):
            try:
                return provider.update_database()
            except Exception as error:
                provider.last_error = str(error)
                return False
        results = parallel(providers, update, cancellation, timeout=30, limit=6)
        self._recent.clear()
        return {p.id: bool(result) for p, result in zip(providers, results)}
