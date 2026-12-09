from dataclasses import dataclass
from typing import Literal

WebEntityType = Literal["standalone_site", "hosted_shop"]

# Zuordnung gehosteter Plattform-Domains auf ihren technischen Plattform-Code
HOSTED_PLATFORM_DOMAINS: dict[str, str] = {
    "myshopify.com": "shopify",
    "wixsite.com": "wix",
    "square.site": "square",
    "bigcartel.com": "bigcartel",
}


@dataclass(frozen=True)
class HostedPlatformMatch:
    entity_type: WebEntityType
    canonical_host: str
    entity_key: str
    platform: str | None
    platform_tenant_id: str | None


def resolve_web_entity_identity(
    ascii_host: str,
    registrable_domain_ascii: str,
) -> HostedPlatformMatch:
    """
    Trennt eigenständige Websites (www.beispiel.de) von gehosteten
    Subdomain-Shops (shop-a.myshopify.com) für registry.web_entities.
    Die Plattform-Hauptdomain selbst (www.myshopify.com) gilt als standalone_site.
    """
    platform = HOSTED_PLATFORM_DOMAINS.get(registrable_domain_ascii)
    if platform is None:
        return HostedPlatformMatch(
            entity_type="standalone_site",
            canonical_host=ascii_host,
            entity_key=ascii_host,
            platform=None,
            platform_tenant_id=None,
        )

    if ascii_host in (registrable_domain_ascii, f"www.{registrable_domain_ascii}"):
        return HostedPlatformMatch(
            entity_type="standalone_site",
            canonical_host=ascii_host,
            entity_key=ascii_host,
            platform=None,
            platform_tenant_id=None,
        )

    host_without_www = ascii_host.removeprefix("www.")
    suffix = f".{registrable_domain_ascii}"
    if not host_without_www.endswith(suffix):
        return HostedPlatformMatch(
            entity_type="standalone_site",
            canonical_host=ascii_host,
            entity_key=ascii_host,
            platform=None,
            platform_tenant_id=None,
        )

    subdomain_labels = host_without_www[: -len(suffix)]
    if not subdomain_labels:
        return HostedPlatformMatch(
            entity_type="standalone_site",
            canonical_host=ascii_host,
            entity_key=ascii_host,
            platform=None,
            platform_tenant_id=None,
        )

    # Bei tiefen Subdomains (z. B. checkout.shop-a.myshopify.com) den Shop-Tenant isolieren
    tenant_id = subdomain_labels.split(".")[-1]
    tenant_host = f"{tenant_id}.{registrable_domain_ascii}"

    return HostedPlatformMatch(
        entity_type="hosted_shop",
        canonical_host=tenant_host,
        entity_key=tenant_host,
        platform=platform,
        platform_tenant_id=tenant_id,
    )