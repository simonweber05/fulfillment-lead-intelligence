from app.dtos.integrations import IntegrationCatalogItem

INTEGRATION_CATALOG: tuple[IntegrationCatalogItem, ...] = (
    IntegrationCatalogItem(
        provider="dataforseo",
        display_name="DataForSEO (Shop-Suche)",
        category="Discovery",
        description="Findet echte E-Commerce-Shops über Google-Suchergebnisse – direkt ohne .env konfigurierbar.",
        requires_login=True,
        login_label="DataForSEO Login (E-Mail)",
        login_placeholder="user@firma.de",
        credential_label="DataForSEO API-Passwort",
        credential_placeholder="API-Passwort aus DataForSEO Dashboard",
        supports_live_sync=True,
    ),
    IntegrationCatalogItem(
        provider="hubspot",
        display_name="HubSpot CRM",
        category="CRM",
        description="Synchronisiert qualifizierte Leads inkl. Bestellungen/Monat, SKUs und Umsatzpotenzial direkt als Companies.",
        credential_label="Private App Access Token",
        credential_placeholder="pat-eu1-...",
        supports_live_sync=True,
    ),
    IntegrationCatalogItem(
        provider="pipedrive",
        display_name="Pipedrive",
        category="CRM",
        description="API-Token hinterlegen, um Leads als Organisationen & Deals zu übertragen.",
        credential_label="API Token",
        credential_placeholder="Pipedrive API Token",
        supports_live_sync=False,
    ),
    IntegrationCatalogItem(
        provider="slack",
        display_name="Slack Benachrichtigungen",
        category="Benachrichtigung",
        description="Incoming Webhook URL für Benachrichtigungen bei neuen Tier-A-Leads.",
        credential_label="Webhook URL",
        credential_placeholder="https://hooks.slack.com/services/...",
        supports_live_sync=False,
    ),
    IntegrationCatalogItem(
        provider="webhook",
        display_name="Custom Webhook (Make / Zapier / n8n)",
        category="Automation",
        description="Ziel-URL für automatisierte Übergabe an eigene Workflows.",
        credential_label="Webhook URL / Secret",
        credential_placeholder="https://hook.eu2.make.com/...",
        supports_live_sync=False,
    ),
)

CATALOG_BY_PROVIDER: dict[str, IntegrationCatalogItem] = {
    item.provider: item for item in INTEGRATION_CATALOG
}
