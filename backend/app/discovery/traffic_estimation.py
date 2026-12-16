from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from app.discovery.base import (
    DiscoveryProviderError,
    DiscoveryProviderTimeoutError,
    DiscoveryRateLimitError,
    DiscoveryResponseFormatError,
    DiscoveryUpstreamError,
)


@dataclass(frozen=True)
class DomainTrafficEstimate:
    """
    Ergebnis einer Domain-Traffic-Schätzung (z. B. DataForSEO Labs Bulk Traffic Estimation).
    Wird gezielt bei Shop-Freischaltung (unlock) oder gebündelten Enrichment-Jobs genutzt,
    niemals bei rohen Suchanfragen.
    """

    domain: str
    monthly_organic_etv: int | None
    monthly_paid_etv: int | None
    raw_metrics: dict[str, Any]
    fetched_at: datetime


@dataclass(frozen=True)
class BulkTrafficEstimationResponse:
    estimates_by_domain: dict[str, DomainTrafficEstimate]
    request_cost_usd: Decimal
    external_task_id: str | None = None


class TrafficEstimationProvider(Protocol):
    @property
    def provider_code(self) -> str: ...

    async def estimate_bulk_traffic(
        self,
        domains: list[str],
        *,
        country_code: str = "DE",
        language_code: str = "de",
    ) -> BulkTrafficEstimationResponse: ...


class NoopTrafficEstimationProvider:
    """
    Kostenfreier Default-/Fallback-Provider (0,00 USD), falls DataForSEO Labs
    nicht aktiviert oder für Tests deaktiviert ist.
    """

    @property
    def provider_code(self) -> str:
        return "noop"

    async def estimate_bulk_traffic(
        self,
        domains: list[str],
        *,
        country_code: str = "DE",
        language_code: str = "de",
    ) -> BulkTrafficEstimationResponse:
        _ = (domains, country_code, language_code)
        return BulkTrafficEstimationResponse(
            estimates_by_domain={},
            request_cost_usd=Decimal("0.000000"),
            external_task_id=None,
        )


COUNTRY_TO_LOCATION_NAME: dict[str, str] = {
    "DE": "Germany",
    "AT": "Austria",
    "CH": "Switzerland",
}


class DataForSEOBulkTrafficAdapter:
    """
    Optionale Enrichment-Schnittstelle für DataForSEO Labs Bulk Traffic Estimation
    (/v3/dataforseo_labs/google/bulk_traffic_estimation/live).
    Erlaubt bis zu 1.000 Domains pro Request und wird erst beim Shop-Unlock
    oder in gebündelten Hintergrund-Batches ausgelöst.
    """

    ENDPOINT_PATH = "/v3/dataforseo_labs/google/bulk_traffic_estimation/live"
    MAX_TARGETS_PER_CALL = 1000

    def __init__(
        self,
        *,
        login: str | None,
        password: str | None,
        base_url: str = "https://api.dataforseo.com",
        timeout_seconds: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._login = (login or "").strip()
        self._password = (password or "").strip()
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._external_client = client

    @property
    def provider_code(self) -> str:
        return "dataforseo_labs"

    @property
    def is_configured(self) -> bool:
        return bool(self._login and self._password)

    def _ensure_credentials(self) -> tuple[str, str]:
        if not self._login or not self._password:
            raise DiscoveryProviderError(
                "DataForSEO Zugangsdaten fehlen für Bulk Traffic Estimation.",
                provider=self.provider_code,
                retryable=False,
            )
        return self._login, self._password

    @staticmethod
    def _parse_cost(raw_cost: Any) -> Decimal:
        if raw_cost is None:
            return Decimal("0.000000")
        try:
            val = Decimal(str(raw_cost)).quantize(Decimal("0.000001"))
            return val if val >= Decimal("0") else Decimal("0.000000")
        except InvalidOperation:
            return Decimal("0.000000")

    @staticmethod
    def _safe_round_etv(raw_etv: Any) -> int | None:
        if raw_etv is None:
            return None
        try:
            val = float(raw_etv)
            return max(0, round(val))
        except (TypeError, ValueError):
            return None

    async def estimate_bulk_traffic(
        self,
        domains: list[str],
        *,
        country_code: str = "DE",
        language_code: str = "de",
    ) -> BulkTrafficEstimationResponse:
        cleaned_targets = list(
            dict.fromkeys(
                d.strip().lower().rstrip(".")
                for d in domains
                if isinstance(d, str) and d.strip()
            )
        )[: self.MAX_TARGETS_PER_CALL]

        if not cleaned_targets:
            return BulkTrafficEstimationResponse(
                estimates_by_domain={},
                request_cost_usd=Decimal("0.000000"),
                external_task_id=None,
            )

        auth = self._ensure_credentials()
        location_name = COUNTRY_TO_LOCATION_NAME.get(country_code.upper(), "Germany")
        payload = [
            {
                "targets": cleaned_targets,
                "location_name": location_name,
                "language_code": language_code.lower(),
                "item_types": ["organic", "paid"],
            }
        ]
        url = f"{self._base_url}{self.ENDPOINT_PATH}"

        try:
            if self._external_client is not None:
                resp = await self._external_client.post(
                    url,
                    json=payload,
                    auth=auth,
                    timeout=self._timeout_seconds,
                )
            else:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(
                        url,
                        json=payload,
                        auth=auth,
                        timeout=self._timeout_seconds,
                    )
        except httpx.TimeoutException as exc:
            raise DiscoveryProviderTimeoutError(
                "DataForSEO Labs Bulk Traffic Timeout.",
                provider=self.provider_code,
            ) from exc
        except httpx.TransportError as exc:
            raise DiscoveryUpstreamError(
                f"DataForSEO Labs Netzwerkfehler: {exc}",
                provider=self.provider_code,
            ) from exc

        if resp.status_code == 429:
            raise DiscoveryRateLimitError(
                "DataForSEO Labs Rate-Limit (HTTP 429).",
                provider=self.provider_code,
            )
        if 500 <= resp.status_code <= 599:
            raise DiscoveryUpstreamError(
                f"DataForSEO Labs Serverfehler HTTP {resp.status_code}.",
                provider=self.provider_code,
                status_code=resp.status_code,
            )
        if resp.status_code >= 400:
            raise DiscoveryProviderError(
                f"DataForSEO Labs Anfrage abgelehnt (HTTP {resp.status_code}).",
                provider=self.provider_code,
                retryable=False,
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise DiscoveryResponseFormatError(
                "DataForSEO Labs lieferte ungültiges JSON.",
                provider=self.provider_code,
            ) from exc

        if not isinstance(body, dict) or body.get("status_code") != 20000:
            raise DiscoveryProviderError(
                f"DataForSEO Labs Fehlerstatus: {body.get('status_code') if isinstance(body, dict) else 'invalid'}",
                provider=self.provider_code,
                retryable=False,
            )

        tasks = body.get("tasks") or []
        if not isinstance(tasks, list) or not tasks or not isinstance(tasks[0], dict):
            raise DiscoveryResponseFormatError(
                "DataForSEO Labs Antwort enthält keinen gültigen Task.",
                provider=self.provider_code,
            )

        task = tasks[0]
        if task.get("status_code") != 20000:
            raise DiscoveryProviderError(
                f"DataForSEO Labs Task-Fehler {task.get('status_code')}: {task.get('status_message')}",
                provider=self.provider_code,
                retryable=False,
            )

        fetched_at = datetime.now(timezone.utc)
        external_task_id = str(task["id"]) if task.get("id") is not None else None
        cost = self._parse_cost(task.get("cost") if task.get("cost") is not None else body.get("cost"))

        estimates: dict[str, DomainTrafficEstimate] = {}
        for result_block in task.get("result") or []:
            if not isinstance(result_block, dict):
                continue
            for item in result_block.get("items") or []:
                if not isinstance(item, dict):
                    continue
                target = str(item.get("target") or "").strip().lower()
                if not target:
                    continue
                metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
                organic = metrics.get("organic") if isinstance(metrics.get("organic"), dict) else {}
                paid = metrics.get("paid") if isinstance(metrics.get("paid"), dict) else {}
                estimates[target] = DomainTrafficEstimate(
                    domain=target,
                    monthly_organic_etv=self._safe_round_etv(organic.get("etv")),
                    monthly_paid_etv=self._safe_round_etv(paid.get("etv")),
                    raw_metrics=metrics,
                    fetched_at=fetched_at,
                )

        return BulkTrafficEstimationResponse(
            estimates_by_domain=estimates,
            request_cost_usd=cost,
            external_task_id=external_task_id,
        )
