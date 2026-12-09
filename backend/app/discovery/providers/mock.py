from decimal import Decimal
from typing import Literal

from app.discovery.base import (
    DiscoveryProvider,
    DiscoveryProviderTimeoutError,
    DiscoveryRateLimitError,
    DiscoveryRequest,
    DiscoveryResponseFormatError,
    DiscoveryResult,
    DiscoverySearchResponse,
    DiscoveryUpstreamError,
)

MockFailureMode = Literal[
    "timeout",
    "rate_limit",
    "upstream_error",
    "malformed_json",
]


class MockDiscoveryProvider(DiscoveryProvider):
    """
    Deterministischer In-Memory-Provider für Tests ohne externe API-Kosten.
    """

    def __init__(
        self,
        *,
        code: str = "mock",
        cost_per_request: Decimal = Decimal("0.000600"),
        cost_currency: str = "EUR",
        canned_results: dict[str, list[DiscoveryResult]] | None = None,
    ) -> None:
        self._code = code
        self._cost_per_request = cost_per_request
        self._cost_currency = cost_currency
        self._canned_results: dict[str, list[DiscoveryResult]] = (
            {k.strip().lower(): v for k, v in canned_results.items()}
            if canned_results
            else {}
        )
        self._failure_modes: dict[str, MockFailureMode] = {}
        self.recorded_requests: list[DiscoveryRequest] = []

    @property
    def provider_code(self) -> str:
        return self._code

    def set_results_for_query(self, query: str, results: list[DiscoveryResult]) -> None:
        self._canned_results[query.strip().lower()] = results

    def set_failure_for_query(self, query: str, mode: MockFailureMode | None) -> None:
        key = query.strip().lower()
        if mode is None:
            self._failure_modes.pop(key, None)
        else:
            self._failure_modes[key] = mode

    async def search(self, request: DiscoveryRequest) -> DiscoverySearchResponse:
        self.recorded_requests.append(request)
        key = request.query.strip().lower()

        failure_mode = self._failure_modes.get(key)
        if failure_mode == "timeout":
            raise DiscoveryProviderTimeoutError(
                f"Simulierter Timeout für Query '{request.query}'",
                provider=self._code,
            )
        if failure_mode == "rate_limit":
            raise DiscoveryRateLimitError(
                f"Simuliertes HTTP 429 Rate Limit für Query '{request.query}'",
                provider=self._code,
                retry_after_seconds=30,
            )
        if failure_mode == "upstream_error":
            raise DiscoveryUpstreamError(
                f"Simulierter HTTP 502 Upstream-Fehler für Query '{request.query}'",
                provider=self._code,
                status_code=502,
            )
        if failure_mode == "malformed_json":
            raise DiscoveryResponseFormatError(
                f"Simuliertes fehlerhaftes JSON für Query '{request.query}'",
                provider=self._code,
            )

        task_id = f"mock-task-{len(self.recorded_requests):04d}"
        matched = self._canned_results.get(key, [])
        sliced = matched[: request.depth]

        normalized_results = [
            item.model_copy(
                update={
                    "provider": self._code,
                    "external_task_id": item.external_task_id or task_id,
                    "position": item.position or idx,
                    "result_page": item.result_page or 1,
                }
            )
            for idx, item in enumerate(sliced, start=1)
        ]

        return DiscoverySearchResponse(
            provider=self._code,
            external_task_id=task_id,
            results_received=len(normalized_results),
            request_cost=self._cost_per_request,
            cost_currency=self._cost_currency,
            results=normalized_results,
            raw_metadata={
                "query": request.query,
                "country_code": request.country_code,
                "language_code": request.language_code,
            },
        )