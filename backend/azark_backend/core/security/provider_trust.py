"""Provider trust registry for AZARK OS v1.2 data-sovereignty gate.

Providers are classified as loopback (always permitted for D0-D3) or external.
External providers are unapproved by default; they must be explicitly registered
and approved with the data classes they may receive. The EU-hosted open-weight
template below is disabled by default and never permits D3_RESTRICTED.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, Mapping, Optional, Tuple

from core.security.data_classification import DataClass

__all__ = [
    "ProviderTrustRecord",
    "ProviderTrustRegistry",
    "DEFAULT_PROVIDER_RECORDS",
    "is_loopback_endpoint",
    "loopback_provider_ids",
]


def is_loopback_endpoint(endpoint_url: Optional[str]) -> bool:
    if not endpoint_url:
        return False
    host = ""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(endpoint_url if "://" in endpoint_url else f"//{endpoint_url}")
        host = (parsed.hostname or "").lower()
    except Exception:
        host = ""
    if not host:
        host = endpoint_url.split("/")[0].split(":")[0].lower()
    return host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"} or host.startswith("127.")


def loopback_provider_ids() -> frozenset:
    return frozenset({"ollama", "local", "airllm", "local-airllm", "lmstudio", "llamafile"})


@dataclass(frozen=True)
class ProviderTrustRecord:
    provider_id: str
    endpoint_url: str = ""
    region: str = ""
    zdr_claimed: bool = False
    no_training_claimed: bool = False
    allowed_data_classes: Tuple[DataClass, ...] = (
        DataClass.D0_PUBLIC,
        DataClass.D1_INTERNAL,
        DataClass.D2_CONFIDENTIAL,
        DataClass.D3_RESTRICTED,
    )
    approved: bool = False
    last_reviewed_at: Optional[str] = None
    notes: str = ""

    def allows_class(self, data_class: DataClass) -> bool:
        return data_class in self.allowed_data_classes

    def to_dict(self) -> Dict[str, object]:
        return {
            "provider_id": self.provider_id,
            "endpoint_url": self.endpoint_url,
            "region": self.region,
            "zdr_claimed": self.zdr_claimed,
            "no_training_claimed": self.no_training_claimed,
            "allowed_data_classes": [c.value for c in self.allowed_data_classes],
            "approved": self.approved,
            "last_reviewed_at": self.last_reviewed_at,
            "notes": self.notes,
        }


DEFAULT_PROVIDER_RECORDS: Tuple[ProviderTrustRecord, ...] = (
    ProviderTrustRecord(
        provider_id="ollama",
        endpoint_url="http://localhost:11434",
        region="local",
        zdr_claimed=True,
        no_training_claimed=True,
        allowed_data_classes=(
            DataClass.D0_PUBLIC,
            DataClass.D1_INTERNAL,
            DataClass.D2_CONFIDENTIAL,
            DataClass.D3_RESTRICTED,
        ),
        approved=True,
        last_reviewed_at="2026-12-18",
        notes="Local loopback Ollama; D0-D3 permitted.",
    ),
    ProviderTrustRecord(
        provider_id="local",
        endpoint_url="http://localhost",
        region="local",
        zdr_claimed=True,
        no_training_claimed=True,
        allowed_data_classes=(
            DataClass.D0_PUBLIC,
            DataClass.D1_INTERNAL,
            DataClass.D2_CONFIDENTIAL,
            DataClass.D3_RESTRICTED,
        ),
        approved=True,
        last_reviewed_at="2026-12-18",
        notes="Local in-process provider; D0-D3 permitted.",
    ),
    ProviderTrustRecord(
        provider_id="airllm",
        endpoint_url="http://localhost",
        region="local",
        zdr_claimed=True,
        no_training_claimed=True,
        allowed_data_classes=(
            DataClass.D0_PUBLIC,
            DataClass.D1_INTERNAL,
            DataClass.D2_CONFIDENTIAL,
            DataClass.D3_RESTRICTED,
        ),
        approved=True,
        last_reviewed_at="2026-12-18",
        notes="Local AirLLM worker; D0-D3 permitted.",
    ),
    ProviderTrustRecord(
        provider_id="hetzner-eu-openweight-zdr",
        endpoint_url="https://eu-inference.example-openweight.internal/v1",
        region="eu-central-1",
        zdr_claimed=True,
        no_training_claimed=True,
        allowed_data_classes=(
            DataClass.D0_PUBLIC,
            DataClass.D1_INTERNAL,
            DataClass.D2_CONFIDENTIAL,
        ),
        approved=False,
        last_reviewed_at="2026-12-18",
        notes=(
            "DISABLED TEMPLATE: EU-hosted open-weight inference with ZDR/no-training claims. "
            "D0-D1 always allowed; D2 only with explicit operator opt-in AND reversible "
            "pseudonymization; D3_RESTRICTED NEVER permitted. Requires registry approval "
            "before use."
        ),
    ),
)


class ProviderTrustRegistry:
    """Fail-closed provider trust registry with loopback exemptions."""

    def __init__(self, records: Optional[Iterable[ProviderTrustRecord]] = None) -> None:
        self._records: Dict[str, ProviderTrustRecord] = {}
        for record in DEFAULT_PROVIDER_RECORDS:
            self._records[record.provider_id] = record
        if records:
            for record in records:
                self.register(record)

    def register(self, record: ProviderTrustRecord) -> ProviderTrustRecord:
        self._records[record.provider_id] = record
        return record

    def revoke(self, provider_id: str) -> Optional[ProviderTrustRecord]:
        existing = self._records.get(provider_id)
        if existing is None:
            return None
        updated = replace(existing, approved=False)
        self._records[provider_id] = updated
        return updated

    def get(self, provider_id: str) -> Optional[ProviderTrustRecord]:
        return self._records.get(provider_id)

    def is_approved(self, provider_id: str) -> bool:
        record = self._records.get(provider_id)
        return bool(record and record.approved)

    def is_loopback(self, provider_id: str, endpoint_url: Optional[str] = None) -> bool:
        if provider_id in loopback_provider_ids():
            return True
        record = self._records.get(provider_id)
        endpoint = endpoint_url or (record.endpoint_url if record else "")
        return is_loopback_endpoint(endpoint)

    def allows_class(self, provider_id: str, data_class: DataClass) -> bool:
        if self.is_loopback(provider_id):
            return True
        record = self._records.get(provider_id)
        if record is None or not record.approved:
            return False
        return record.allows_class(data_class)

    def require_approved(self, provider_id: str) -> ProviderTrustRecord:
        record = self._records.get(provider_id)
        if record is None:
            raise KeyError(f"Provider '{provider_id}' is not registered in the trust registry.")
        if not record.approved:
            raise PermissionError(f"Provider '{provider_id}' is not approved (revoked or unlisted).")
        return record

    def snapshot(self) -> Dict[str, ProviderTrustRecord]:
        return dict(self._records)


def build_registry_from_env() -> ProviderTrustRegistry:
    """Optionally add trusted external providers from AZARK_TRUSTED_PROVIDERS JSON."""
    registry = ProviderTrustRegistry()
    raw = os.getenv("AZARK_TRUSTED_PROVIDERS", "").strip()
    if not raw:
        return registry
    import json

    try:
        payload = json.loads(raw)
    except Exception:
        return registry
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, Mapping):
                continue
            try:
                registry.register(
                    ProviderTrustRecord(
                        provider_id=str(item.get("provider_id", "")),
                        endpoint_url=str(item.get("endpoint_url", "")),
                        region=str(item.get("region", "")),
                        zdr_claimed=bool(item.get("zdr_claimed", False)),
                        no_training_claimed=bool(item.get("no_training_claimed", False)),
                        allowed_data_classes=tuple(
                            DataClass(str(c)) for c in item.get("allowed_data_classes", [])
                        )
                        or (DataClass.D0_PUBLIC,),
                        approved=bool(item.get("approved", False)),
                        last_reviewed_at=item.get("last_reviewed_at"),
                        notes=str(item.get("notes", "")),
                    )
                )
            except Exception:
                continue
    return registry