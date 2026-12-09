from app.crm.base import CrmConfigurationError, CrmConnector


class CrmConnectorRegistry:
    def __init__(self) -> None:
        self._connectors: dict[str, CrmConnector] = {}

    def register(self, connector: CrmConnector) -> None:
        self._connectors[connector.provider_code.strip().lower()] = connector

    def get(self, provider_code: str) -> CrmConnector:
        key = provider_code.strip().lower()
        connector = self._connectors.get(key)
        if connector is None:
            raise CrmConfigurationError(f"Unbekannter CRM-Provider: '{provider_code}'.")
        return connector
