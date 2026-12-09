import asyncio
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.discovery.base import (
    DiscoveryProvider,
    DiscoveryProviderError,
    DiscoveryProviderTimeoutError,
    DiscoveryRateLimitError,
    DiscoveryRequest,
    DiscoveryResponseFormatError,
    DiscoveryResult,
    DiscoverySearchResponse,
    DiscoveryUpstreamError,
)
from app.domain_registry.normalizer import normalize_url

COUNTRY_TO_LOCATION_NAME: dict[str, str] = {
    "DE": "Germany",
    "AT": "Austria",
    "CH": "Switzerland",
}

COUNTRY_TO_SE_DOMAIN: dict[str, str] = {
    "DE": "google.de",
    "AT": "google.at",
    "CH": "google.ch",
}

ACCEPTED_TASK_STATUS_CODES: frozenset[int] = frozenset({20000, 40106})
RETRYABLE_TASK_STATUS_CODES: frozenset[int] = frozenset({40101, 40102})

EXCLUDED_DISCOVERY_DOMAINS: frozenset[str] = frozenset(
    {
        # Suchmaschinen
        "google.com",
        "google.de",
        "google.at",
        "google.ch",
        "bing.com",
        "yahoo.com",
        "duckduckgo.com",
        # Social / Video / Nachschlagewerke
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "instagram.com",
        "tiktok.com",
        "linkedin.com",
        "pinterest.com",
        "pinterest.de",
        "twitter.com",
        "x.com",
        "reddit.com",
        "wikipedia.org",
        # Mega-Marktplätze, Vergleichs- & Bewertungsportale (keine 3PL-Leads)
        "amazon.de",
        "amazon.com",
        "amazon.at",
        "ebay.de",
        "ebay.com",
        "ebay.at",
        "aliexpress.com",
        "temu.com",
        "shein.com",
        "etsy.com",
        "otto.de",
        "kaufland.de",
        "zalando.de",
        "idealo.de",
        "geizhals.de",
        "billiger.de",
        "check24.de",
        "testberichte.de",
        "trustpilot.com",
        "kleinanzeigen.de",
        "willhaben.at",
        "ricardo.ch",
        "galaxus.de",
        "galaxus.ch",
        "digitec.ch",
        "mediamarkt.de",
        "saturn.de",
        "lidl.de",
        "aldi-onlineshop.de",
        "rossmann.de",
        "dm.de",
        "mydealz.de",
    }
)

DOMAIN_LIKE_PATTERN = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$",
    re.IGNORECASE,
)


class DataForSEOAdapter(DiscoveryProvider):
    """
    Adapter für die DataForSEO Google Organic SERP API (Live Advanced).
    Kapselt Authentifizierung, Timeouts, exponentiellen Backoff und Kosten-Parsing.
    """

    ENDPOINT_PATH = "/v3/serp/google/organic/live/advanced"

    def __init__(
        self,
        *,
        login: str | None,
        password: str | None,
        base_url: str = "https://api.dataforseo.com",
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.5,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._login = (login or "").strip()
        self._password = (password or "").strip()
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._backoff_base_seconds = max(0.0, backoff_base_seconds)
        self._external_client = client

    @property
    def provider_code(self) -> str:
        return "dataforseo"

    def _ensure_credentials(self) -> tuple[str, str]:
        if not self._login or not self._password:
            raise DiscoveryProviderError(
                "DataForSEO Zugangsdaten (DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD) fehlen.",
                provider=self.provider_code,
                retryable=False,
            )
        return self._login, self._password

    def _build_payload(self, request: DiscoveryRequest) -> list[dict[str, Any]]:
        country = request.country_code.upper()
        location_name = (
            request.parameters.get("location_name")
            or COUNTRY_TO_LOCATION_NAME.get(country, "Germany")
        )
        se_domain = (
            request.parameters.get("se_domain")
            or COUNTRY_TO_SE_DOMAIN.get(country, "google.de")
        )
        task_payload: dict[str, Any] = {
            "keyword": request.query,
            "location_name": location_name,
            "language_code": request.language_code.lower(),
            "se_domain": se_domain,
            "depth": request.depth,
        }
        if "device" in request.parameters:
            task_payload["device"] = request.parameters["device"]
        return [task_payload]

    async def _post_with_retry(
        self,
        client: httpx.AsyncClient,
        url: str,
        payload: list[dict[str, Any]],
        auth: tuple[str, str],
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = await client.post(
                    url,
                    json=payload,
                    auth=auth,
                    timeout=self._timeout_seconds,
                )
            except httpx.TimeoutException as exc:
                if attempt >= self._max_retries:
                    raise DiscoveryProviderTimeoutError(
                        f"DataForSEO Timeout nach {attempt + 1} Versuch(en).",
                        provider=self.provider_code,
                    ) from exc
                await self._sleep_backoff(attempt)
                attempt += 1
                continue
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise DiscoveryUpstreamError(
                        f"DataForSEO Netzwerkfehler: {exc}",
                        provider=self.provider_code,
                    ) from exc
                await self._sleep_backoff(attempt)
                attempt += 1
                continue

            if response.status_code == 429:
                retry_after = self._parse_retry_after(response.headers.get("Retry-After"))
                if attempt >= self._max_retries:
                    raise DiscoveryRateLimitError(
                        "DataForSEO Rate-Limit (HTTP 429) erreicht.",
                        provider=self.provider_code,
                        retry_after_seconds=retry_after,
                    )
                delay = (
                    float(retry_after)
                    if retry_after is not None
                    else self._backoff_base_seconds * (2**attempt)
                )
                await asyncio.sleep(delay)
                attempt += 1
                continue

            if 500 <= response.status_code <= 599:
                if attempt >= self._max_retries:
                    raise DiscoveryUpstreamError(
                        f"DataForSEO Serverfehler HTTP {response.status_code}.",
                        provider=self.provider_code,
                        status_code=response.status_code,
                    )
                await self._sleep_backoff(attempt)
                attempt += 1
                continue

            if response.status_code >= 400:
                raise DiscoveryProviderError(
                    f"DataForSEO Anfrage abgelehnt (HTTP {response.status_code}).",
                    provider=self.provider_code,
                    retryable=False,
                )

            return response

    async def _sleep_backoff(self, attempt: int) -> None:
        if self._backoff_base_seconds > 0:
            await asyncio.sleep(self._backoff_base_seconds * (2**attempt))

    @staticmethod
    def _parse_retry_after(header_value: str | None) -> int | None:
        if not header_value:
            return None
        try:
            seconds = int(header_value.strip())
            return seconds if seconds >= 0 else None
        except ValueError:
            return None

    @staticmethod
    def _parse_cost(raw_cost: Any) -> Decimal:
        if raw_cost is None:
            return Decimal("0.000000")
        try:
            value = Decimal(str(raw_cost)).quantize(Decimal("0.000001"))
            return value if value >= Decimal("0") else Decimal("0.000000")
        except InvalidOperation:
            return Decimal("0.000000")

    @staticmethod
    def _is_google_wrapper_url(url: str) -> bool:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        return host == "google.com" or host.endswith(".google.com") or bool(
            re.match(r"^(?:www\.)?google\.[a-z]{2,3}$", host)
        )

    @classmethod
    def _extract_url_from_text_candidate(cls, candidate: Any) -> str | None:
        if not isinstance(candidate, str):
            return None
        cleaned = candidate.strip()
        if not cleaned:
            return None

        # Breadcrumbs trennen Host und Pfadsegmente oft per "›"
        head = cleaned.split("›", 1)[0].strip()
        # Abgeschnittene Ellipsen entfernen
        if head.endswith("...") or head.endswith("…"):
            head = head.rstrip(".…").strip()
            # Falls Query-String abgeschnitten wurde, sauber bei '?' kappen
            if "?" in head:
                head = head.split("?", 1)[0]

        if head.lower().startswith(("http://", "https://")):
            if not cls._is_google_wrapper_url(head):
                return head
            return None

        # Fallback: nackter Hostname (z. B. website_name="shopsphereco.com")
        bare = head.split("/", 1)[0].strip().lower()
        if DOMAIN_LIKE_PATTERN.match(bare):
            candidate_url = f"https://{bare}/"
            if not cls._is_google_wrapper_url(candidate_url):
                return candidate_url
        return None

    @classmethod
    def _resolve_organic_url(cls, item: dict[str, Any]) -> str | None:
        raw_url = item.get("url")
        if isinstance(raw_url, str) and raw_url.strip():
            url_str = raw_url.strip()
            if not cls._is_google_wrapper_url(url_str):
                return url_str

        # Bei Google EU/DMA Redirect-URLs (https://google.com/goto?url=...) echte Ziel-URL auflösen
        for field_name in ("title", "breadcrumb", "website_name"):
            resolved = cls._extract_url_from_text_candidate(item.get(field_name))
            if resolved:
                return resolved

        return None

    @staticmethod
    def _iter_organic_items(items: list[Any]) -> Iterator[dict[str, Any]]:
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "organic":
                yield item
            elif item_type == "results_container":
                nested_items = item.get("items")
                if isinstance(nested_items, list):
                    for nested in nested_items:
                        if isinstance(nested, dict) and nested.get("type") == "organic":
                            yield nested

    @staticmethod
    def _is_excluded_domain(url: str) -> bool:
        try:
            norm = normalize_url(url)
        except ValueError:
            return True
        return norm.registrable_domain in EXCLUDED_DISCOVERY_DOMAINS

    def _parse_response(
        self,
        response: httpx.Response,
        request: DiscoveryRequest,
    ) -> DiscoverySearchResponse:
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise DiscoveryResponseFormatError(
                "DataForSEO lieferte kein gültiges JSON.",
                provider=self.provider_code,
            ) from exc

        if not isinstance(body, dict):
            raise DiscoveryResponseFormatError(
                "DataForSEO Antwort ist kein JSON-Objekt.",
                provider=self.provider_code,
            )

        top_status = body.get("status_code")
        if top_status != 20000:
            msg = body.get("status_message", "Unbekannter API-Fehler")
            if top_status == 40202:
                raise DiscoveryRateLimitError(
                    f"DataForSEO Limit/Kontingent: {msg}",
                    provider=self.provider_code,
                )
            retryable = isinstance(top_status, int) and top_status >= 50000
            raise DiscoveryProviderError(
                f"DataForSEO Status {top_status}: {msg}",
                provider=self.provider_code,
                retryable=retryable,
            )

        tasks = body.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            raise DiscoveryResponseFormatError(
                "DataForSEO Antwort enthält keine Tasks.",
                provider=self.provider_code,
            )

        task = tasks[0]
        if not isinstance(task, dict):
            raise DiscoveryResponseFormatError(
                "DataForSEO Task-Eintrag ist ungültig.",
                provider=self.provider_code,
            )

        task_status = task.get("status_code")
        if task_status not in ACCEPTED_TASK_STATUS_CODES:
            task_msg = task.get("status_message", "Task fehlgeschlagen")
            if task_status == 40202:
                raise DiscoveryRateLimitError(
                    f"DataForSEO Task Rate-Limit: {task_msg}",
                    provider=self.provider_code,
                )
            retryable = isinstance(task_status, int) and (
                task_status >= 50000 or task_status in RETRYABLE_TASK_STATUS_CODES
            )
            raise DiscoveryProviderError(
                f"DataForSEO Task-Status {task_status}: {task_msg}",
                provider=self.provider_code,
                retryable=retryable,
            )

        external_task_id = str(task["id"]) if task.get("id") is not None else None
        raw_cost = task.get("cost") if task.get("cost") is not None else body.get("cost")
        request_cost = self._parse_cost(raw_cost)

        task_results = task.get("result") or []
        if not isinstance(task_results, list):
            raise DiscoveryResponseFormatError(
                "DataForSEO task.result ist keine Liste.",
                provider=self.provider_code,
            )

        extracted: list[DiscoveryResult] = []
        for result_block in task_results:
            if not isinstance(result_block, dict):
                continue
            items = result_block.get("items") or []
            if not isinstance(items, list):
                continue

            for item in self._iter_organic_items(items):
                resolved_url = self._resolve_organic_url(item)
                if not resolved_url or self._is_excluded_domain(resolved_url):
                    continue

                rank_raw = item.get("rank_absolute") or item.get("rank_group")
                position = int(rank_raw) if isinstance(rank_raw, int) and rank_raw > 0 else None
                page_raw = item.get("page")
                result_page = int(page_raw) if isinstance(page_raw, int) and page_raw > 0 else 1

                extracted.append(
                    DiscoveryResult(
                        url=resolved_url,
                        title=item.get("title"),
                        snippet=item.get("description"),
                        position=position,
                        result_page=result_page,
                        provider=self.provider_code,
                        external_task_id=external_task_id,
                        source_reference=request.query,
                        provider_metadata={
                            "domain": item.get("domain"),
                            "breadcrumb": item.get("breadcrumb"),
                            "website_name": item.get("website_name"),
                            "rank_group": item.get("rank_group"),
                            "checks": item.get("checks"),
                        },
                    )
                )

        return DiscoverySearchResponse(
            provider=self.provider_code,
            external_task_id=external_task_id,
            results_received=len(extracted),
            request_cost=request_cost,
            cost_currency="USD",
            results=extracted,
            raw_metadata={
                "status_code": top_status,
                "task_status_code": task_status,
                "partial": task_status == 40106,
                "tasks_count": len(tasks),
            },
        )

    async def search(self, request: DiscoveryRequest) -> DiscoverySearchResponse:
        auth = self._ensure_credentials()
        url = f"{self._base_url}{self.ENDPOINT_PATH}"
        payload = self._build_payload(request)

        if self._external_client is not None:
            response = await self._post_with_retry(self._external_client, url, payload, auth)
            return self._parse_response(response, request)

        async with httpx.AsyncClient() as client:
            response = await self._post_with_retry(client, url, payload, auth)
            return self._parse_response(response, request)