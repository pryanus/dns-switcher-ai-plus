"""
PerevalDnsProvider: Adapter for Pereval Smart DNS using RFC 8484 DNS-over-HTTPS (DoH).
Primary DoH Endpoint: https://free.pereval.top/dns-query
Fallback DoH Endpoint: https://pereval.portbuddy.tech/dns-query
Website: https://pereval.top/
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import httpx
import dns.message
import dns.rdatatype

from providers.base import BaseProvider, CandidateIP


class PerevalDnsProvider(BaseProvider):
    DOH_URLS = (
        "https://free.pereval.top/dns-query",
        "https://pereval.portbuddy.tech/dns-query",
    )
    WARMUP_DOMAINS = (
        "chatgpt.com",
        "api.openai.com",
        "gemini.google.com",
        "aistudio.google.com",
        "flow.google.com",
        "aisandbox-pa.googleapis.com",
        "daily-cloudcode-pa.googleapis.com",
        "claude.ai",
        "cursor.com",
        "www.deepl.com",
        "copilot.microsoft.com",
        "miro.com",
    )

    def __init__(
        self,
        enabled: bool = True,
        priority: int = 15,
        cache_dir: Optional[str] = None
    ):
        super().__init__(
            id="pereval-dns",
            name="Перевал DNS",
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
            return p / "pereval_dns.json"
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

    def resolve_domain_doh(self, domain: str, timeout: float = 4.0) -> List[str]:
        """Sends an RFC 8484 DoH query to Pereval DNS with fallback endpoint."""
        clean_d = domain.strip().lower()
        query = dns.message.make_query(clean_d, dns.rdatatype.A)
        wire_data = query.to_wire()

        headers = {
            "Content-Type": "application/dns-message",
            "Accept": "application/dns-message",
            "User-Agent": "DNS-Switcher/1.2"
        }

        last_err = None
        for url in self.DOH_URLS:
            try:
                try:
                    with httpx.Client(timeout=timeout, verify=True, http2=True) as client:
                        resp = client.post(url, content=wire_data, headers=headers)
                except ImportError:
                    with httpx.Client(timeout=timeout, verify=True, http2=False) as client:
                        resp = client.post(url, content=wire_data, headers=headers)
                if resp.status_code == 200:
                    answer_msg = dns.message.from_wire(resp.content)
                    ips = []
                    for rrset in answer_msg.answer:
                        if rrset.rdtype == dns.rdatatype.A:
                            for item in rrset:
                                ips.append(item.address)
                    if ips:
                        self.last_error = None
                        self._ip_cache[clean_d] = ips
                        self._save_cache()
                    else:
                        self.last_error = "Перевал DNS не вернул A-запись для " + clean_d
                    return ips
                last_err = f"HTTP {resp.status_code} от Перевал DNS"
            except Exception as e:
                last_err = str(e)
        if last_err:
            self.last_error = last_err
        return []

    def fetch_candidates(self, domain: str) -> List[CandidateIP]:
        if not self.enabled:
            return []

        clean_d = domain.strip().lower()
        cached_ips = self._ip_cache.get(clean_d, [])
        resolved_ips = self.resolve_domain_doh(clean_d) or cached_ips

        results = []
        for ip in resolved_ips:
            if ip in ("0.0.0.0", "127.0.0.1"):
                continue
            results.append(CandidateIP(
                ip=ip,
                provider_id=self.id,
                provider_name=self.name,
                region="RU/AI"
            ))
        return results

    def update_database(self) -> bool:
        """Verifies endpoint health and refreshes cached Pereval DoH mappings."""
        domains = list(dict.fromkeys(list(self.WARMUP_DOMAINS) + list(self._ip_cache.keys())))
        updated_any = False
        for domain in domains[:20]:
            if self.resolve_domain_doh(domain):
                updated_any = True
        if updated_any:
            self.last_updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._save_cache()
            return True
        return False
