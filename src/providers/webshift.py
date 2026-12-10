"""
WebShiftDnsProvider: Adapter for WebShift Smart DNS using Plain DNS (UDP 53).
Server IP: 31.31.207.68
Website: https://dns.webshiftvpn.ru/
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import dns.message
import dns.query
import dns.rdatatype

from providers.base import BaseProvider, CandidateIP


class WebShiftDnsProvider(BaseProvider):
    DNS_HOST = "31.31.207.68"
    DNS_PORT = 53
    WARMUP_DOMAINS = (
        "open.spotify.com",
        "api.spotify.com",
        "flow.google.com",
        "aisandbox-pa.googleapis.com",
        "daily-cloudcode-pa.googleapis.com",
        "cloudcode-pa.googleapis.com",
        "claude.ai",
        "www.deepl.com",
        "chatgpt.com",
        "gemini.google.com",
        "miro.com",
    )

    def __init__(
        self,
        enabled: bool = True,
        priority: int = 12,
        cache_dir: Optional[str] = None
    ):
        super().__init__(
            id="webshift-dns",
            name="WebShift DNS",
            enabled=enabled,
            priority=priority,
            cache_dir=cache_dir
        )
        self._ip_cache: Dict[str, List[str]] = {}
        self._load_cache()

    @property
    def _cache_file(self) -> Optional[Path]:
        if self.cache_dir:
            p = Path(self.cache_dir)
            p.mkdir(parents=True, exist_ok=True)
            return p / "webshift_dns.json"
        return None

    def _load_cache(self) -> None:
        cache_p = self._cache_file
        if cache_p and cache_p.exists():
            try:
                data = json.loads(cache_p.read_text(encoding="utf-8"))
                self.last_updated = data.get("last_updated")
                self._ip_cache = data.get("resolved_ips", {})
            except Exception as e:
                self.last_error = f"Cache error: {e}"

    def _save_cache(self) -> None:
        cache_p = self._cache_file
        if cache_p:
            with self._cache_lock:
                data = {
                    "last_updated": self.last_updated,
                    "resolved_ips": dict(self._ip_cache),
                }
            self._write_json_atomic(cache_p, data)

    def resolve_domain_udp(self, domain: str, timeout: float = 3.5) -> List[str]:
        """Queries WebShift DNS over UDP/53."""
        clean_d = domain.strip().lower()
        try:
            query = dns.message.make_query(clean_d, dns.rdatatype.A)
            resp = dns.query.udp(query, self.DNS_HOST, port=self.DNS_PORT, timeout=timeout)
            ips = []
            for rrset in resp.answer:
                if rrset.rdtype == dns.rdatatype.A:
                    for item in rrset:
                        ips.append(item.address)
            if ips:
                self.last_error = None
                self._ip_cache[clean_d] = ips
                self._save_cache()
            else:
                self.last_error = "WebShift DNS не вернул A-запись для " + clean_d
            return ips
        except Exception as e:
            self.last_error = str(e)
        return []

    def fetch_candidates(self, domain: str) -> List[CandidateIP]:
        if not self.enabled:
            return []

        clean_d = domain.strip().lower()
        cached_ips = self._ip_cache.get(clean_d, [])
        resolved_ips = self.resolve_domain_udp(clean_d) or cached_ips

        results = []
        for ip in resolved_ips:
            if ip in ("0.0.0.0", "127.0.0.1"):
                continue
            results.append(CandidateIP(
                ip=ip,
                provider_id=self.id,
                provider_name=self.name,
                region="RU/EU"
            ))
        return results

    def update_database(self) -> bool:
        """Verifies endpoint health and refreshes cached WebShift DNS mappings."""
        domains = list(dict.fromkeys(list(self.WARMUP_DOMAINS) + list(self._ip_cache.keys())))
        updated_any = False
        for domain in domains[:20]:
            if self.resolve_domain_udp(domain):
                updated_any = True
        if updated_any:
            self.last_updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._save_cache()
            return True
        return False
