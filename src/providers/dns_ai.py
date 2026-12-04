"""
DnsAiProvider: Adapter for DNS-AI specialized in unblocking AI platforms.
DoH Endpoint: https://dns.dns-ai.ru/dns-query
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import httpx
import dns.message
import dns.rdatatype

from providers.base import BaseProvider, CandidateIP


class DnsAiProvider(BaseProvider):
    DOH_URL = "https://dns.dns-ai.ru/dns-query"

    def __init__(
        self,
        enabled: bool = True,
        priority: int = 13,
        cache_dir: Optional[str] = None
    ):
        super().__init__(
            id="dns-ai",
            name="DNS-AI",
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
            return p / "dns_ai.json"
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

    def resolve_domain_doh(self, domain: str, timeout: float = 3.5) -> List[str]:
        clean_d = domain.strip().lower()
        query = dns.message.make_query(clean_d, dns.rdatatype.A)
        wire_data = query.to_wire()

        headers = {
            "Content-Type": "application/dns-message",
            "Accept": "application/dns-message",
            "User-Agent": "DNS-Switcher/1.0"
        }

        try:
            try:
                with httpx.Client(timeout=timeout, verify=True, http2=True) as client:
                    resp = client.post(self.DOH_URL, content=wire_data, headers=headers)
            except ImportError:
                with httpx.Client(timeout=timeout, verify=True, http2=False) as client:
                    resp = client.post(self.DOH_URL, content=wire_data, headers=headers)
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
                    self.last_error = 'DNS-AI не вернул A-запись для ' + clean_d
                return ips
            self.last_error = f"HTTP {resp.status_code} от DNS-AI"
        except Exception as e:
            self.last_error = str(e)
        return []

    def fetch_candidates(self, domain: str) -> List[CandidateIP]:
        if not self.enabled:
            return []

        clean_d = domain.strip().lower()
        cached = self._ip_cache.get(clean_d, [])
        ips = list(self.resolve_domain_doh(clean_d) or cached)
        # 31.31.207.68 подтверждён для cloudcode-pa/daily-cloudcode-pa, но проваливает TLS на aicode/antigravity-pa/antigravity.googleapis.com.
        if clean_d in ("cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com"):
            if "31.31.207.68" not in ips:
                ips.append("31.31.207.68")
        if ((clean_d == "cloudcode-pa.googleapis.com" or
             clean_d.endswith(("-cloudcode-pa.googleapis.com", "antigravity-pa.googleapis.com",
                               "antigravity.googleapis.com", "antigravity.google", "antigravity-unleash.goog")))
                and "31.58.216.201" not in ips):
            ips.append("31.58.216.201")

        results = []
        for ip in ips:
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
        """Tests connectivity and caches fresh AI queries."""
        ips = self.resolve_domain_doh("chatgpt.com")
        if ips:
            self.last_updated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._save_cache()
            return True
        return False
