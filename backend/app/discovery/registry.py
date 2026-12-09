from app.discovery.base import DiscoveryProvider


class ProviderNotRegisteredError(KeyError):
    """Ausnahme, wenn ein angeforderter Discovery-Provider nicht registriert ist."""


class DiscoveryProviderRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, DiscoveryProvider] = {}

    def register(self, provider: DiscoveryProvider) -> None:
        code = provider.provider_code.strip().lower()
        if not code:
            raise ValueError("provider_code darf nicht leer sein.")
        self._providers[code] = provider

    def get(self, provider_code: str) -> DiscoveryProvider:
        normalized = provider_code.strip().lower()
        provider = self._providers.get(normalized)
        if provider is None:
            raise ProviderNotRegisteredError(
                f"Discovery-Provider '{provider_code}' ist nicht registriert."
            )
        return provider

    def list_codes(self) -> list[str]:
        return sorted(self._providers.keys())