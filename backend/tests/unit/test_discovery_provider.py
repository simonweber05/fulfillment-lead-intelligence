import asyncio
from decimal import Decimal

import pytest

from app.discovery import (
    DiscoveryProviderRegistry,
    DiscoveryProviderTimeoutError,
    DiscoveryRateLimitError,
    DiscoveryRequest,
    DiscoveryResponseFormatError,
    DiscoveryResult,
    DiscoveryUpstreamError,
    ProviderNotRegisteredError,
)
from app.discovery.providers import MockDiscoveryProvider


def test_registry_registers_and_resolves_providers() -> None:
    registry = DiscoveryProviderRegistry()
    mock_provider = MockDiscoveryProvider(code="mock")
    registry.register(mock_provider)

    assert registry.list_codes() == ["mock"]
    assert registry.get("MOCK") is mock_provider

    with pytest.raises(ProviderNotRegisteredError):
        registry.get("unknown_provider")


def test_mock_provider_returns_deterministic_results_and_cost() -> None:
    provider = MockDiscoveryProvider(cost_per_request=Decimal("0.001200"))
    provider.set_results_for_query(
        "Naturkosmetik Mannheim Onlineshop",
        [
            DiscoveryResult(
                url="https://www.naturseife-mannheim.de/shop",
                title="Naturseife Mannheim",
                snippet="Handgemachte Seifen",
                provider="mock",
            ),
            DiscoveryResult(
                url="https://www.naturseife-mannheim.de/impressum",
                title="Impressum - Naturseife Mannheim",
                provider="mock",
            ),
            DiscoveryResult(
                url="https://www.naturseife-mannheim.de/shop",
                title="Doppelter Treffer",
                provider="mock",
            ),
        ],
    )

    request = DiscoveryRequest(
        query="Naturkosmetik Mannheim Onlineshop",
        region="Mannheim",
        depth=10,
    )
    response = asyncio.run(provider.search(request))

    assert response.provider == "mock"
    assert response.external_task_id == "mock-task-0001"
    assert response.results_received == 3
    assert response.request_cost == Decimal("0.001200")
    assert response.cost_currency == "EUR"
    assert [r.position for r in response.results] == [1, 2, 3]
    assert all(r.result_page == 1 for r in response.results)
    assert len(provider.recorded_requests) == 1


def test_mock_provider_handles_empty_results() -> None:
    provider = MockDiscoveryProvider()
    response = asyncio.run(provider.search(DiscoveryRequest(query="unbekannte nische 123")))

    assert response.results == []
    assert response.results_received == 0
    assert response.request_cost == Decimal("0.000600")


@pytest.mark.parametrize(
    ("failure_mode", "expected_exc", "expected_retryable"),
    [
        ("timeout", DiscoveryProviderTimeoutError, True),
        ("rate_limit", DiscoveryRateLimitError, True),
        ("upstream_error", DiscoveryUpstreamError, True),
        ("malformed_json", DiscoveryResponseFormatError, False),
    ],
)
def test_mock_provider_simulates_error_cases(
    failure_mode: str,
    expected_exc: type[Exception],
    expected_retryable: bool,
) -> None:
    provider = MockDiscoveryProvider()
    provider.set_failure_for_query("test query", failure_mode)  # type: ignore[arg-type]

    with pytest.raises(expected_exc) as exc_info:
        asyncio.run(provider.search(DiscoveryRequest(query="test query")))

    assert exc_info.value.retryable is expected_retryable