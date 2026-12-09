from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field


class DiscoveryProviderError(Exception):
    """Basisklasse für alle Fehler externer oder interner Discovery-Provider."""

    def __init__(self, message: str, *, provider: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class DiscoveryProviderTimeoutError(DiscoveryProviderError):
    """Zeitüberschreitung bei der Anfrage an einen Discovery-Provider."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class DiscoveryRateLimitError(DiscoveryProviderError):
    """Rate-Limit (HTTP 429) beim Discovery-Provider erreicht."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.retry_after_seconds = retry_after_seconds


class DiscoveryUpstreamError(DiscoveryProviderError):
    """Server- oder Netzwerkfehler (z. B. HTTP 5xx) beim Discovery-Provider."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.status_code = status_code


class DiscoveryResponseFormatError(DiscoveryProviderError):
    """Fehlerhaftes JSON oder unerwartete Antwortstruktur des Discovery-Providers."""

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=False)


class DiscoveryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    region: str | None = Field(default=None, max_length=120)
    country_code: str = Field(default="DE", min_length=2, max_length=2)
    language_code: str = Field(default="de", min_length=2, max_length=10)
    depth: int = Field(default=10, ge=1, le=100)
    search_engine: str = Field(default="google", min_length=1, max_length=50)
    parameters: dict[str, Any] = Field(default_factory=dict)


class DiscoveryResult(BaseModel):
    url: str = Field(..., min_length=1)
    title: str | None = None
    snippet: str | None = None
    position: int | None = Field(default=None, ge=1)
    result_page: int | None = Field(default=None, ge=1)
    provider: str = Field(..., min_length=1)
    external_task_id: str | None = None
    source_reference: str | None = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class DiscoverySearchResponse(BaseModel):
    provider: str = Field(..., min_length=1)
    external_task_id: str | None = None
    results_received: int = Field(..., ge=0)
    request_cost: Decimal = Field(default=Decimal("0.000000"), ge=Decimal("0"))
    cost_currency: str = Field(default="EUR", min_length=3, max_length=3)
    results: list[DiscoveryResult] = Field(default_factory=list)
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class DiscoveryProvider(ABC):
    """Abstrakte Schnittstelle für austauschbare Domain-Discovery-Quellen."""

    @property
    @abstractmethod
    def provider_code(self) -> str:
        """Eindeutiger technischer Code (entspricht registry.discovery_providers.code)."""

    @abstractmethod
    async def search(self, request: DiscoveryRequest) -> DiscoverySearchResponse:
        """Führt eine Suchanfrage aus und liefert normalisierbare Treffer samt Kosten zurück."""