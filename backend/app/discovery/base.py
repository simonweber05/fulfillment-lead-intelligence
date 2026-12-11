from abc import ABC, abstractmethod

from app.dtos.discovery import DiscoveryRequest, DiscoveryResult, DiscoverySearchResponse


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


class DiscoveryProvider(ABC):
    """Abstrakte Schnittstelle für austauschbare Domain-Discovery-Quellen."""

    @property
    @abstractmethod
    def provider_code(self) -> str:
        """Eindeutiger technischer Code (entspricht registry.discovery_providers.code)."""

    @abstractmethod
    async def search(self, request: DiscoveryRequest) -> DiscoverySearchResponse:
        """Führt eine Suchanfrage aus und liefert normalisierbare Treffer samt Kosten zurück."""


__all__ = [
    "DiscoveryProvider",
    "DiscoveryProviderError",
    "DiscoveryProviderTimeoutError",
    "DiscoveryRateLimitError",
    "DiscoveryRequest",
    "DiscoveryResponseFormatError",
    "DiscoveryResult",
    "DiscoverySearchResponse",
    "DiscoveryUpstreamError",
]