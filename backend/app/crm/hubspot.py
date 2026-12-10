import httpx

from app.crawler.ssrf import (
    BlockedTargetError,
    IpResolver,
    default_dns_resolver,
    validate_outbound_url,
)
from app.crm.base import (
    CrmConfigurationError,
    CrmConnector,
    CrmLeadPayload,
    CrmSyncError,
    CrmUpsertResult,
)
from app.crm.field_mapping import PROTECTED_CRM_FIELDS


class HubSpotCrmAdapter(CrmConnector):
    """
    HubSpot CRM v3 Companies Adapter mit Domain-Deduplizierung
    (POST /crm/v3/objects/companies/search -> PATCH oder POST).
    """

    provider_code = "hubspot"

    def __init__(
        self,
        *,
        access_token: str | None,
        base_url: str = "https://api.hubapi.com",
        timeout_seconds: float = 15.0,
        ip_resolver: IpResolver = default_dns_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._access_token = (access_token or "").strip() or None
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._ip_resolver = ip_resolver
        self._transport = transport

    def validate_configuration(self) -> None:
        self._validate_configuration()

    def _validate_configuration(self) -> tuple[str, str]:
        if not self._access_token:
            raise CrmConfigurationError(
                "HUBSPOT_ACCESS_TOKEN ist nicht konfiguriert."
            )
        try:
            validate_outbound_url(self._base_url, ip_resolver=self._ip_resolver)
        except BlockedTargetError as exc:
            raise CrmConfigurationError(f"Ungültige HubSpot Base-URL: {exc}") from exc
        return self._base_url, self._access_token

    @staticmethod
    def _build_company_properties(payload: CrmLeadPayload) -> dict[str, str]:
        description_parts = [
            f"ICP Tier: {payload.tier} ({payload.total_score:.2f}/100)",
            f"Plattform: {payload.detected_platform or 'unbekannt'}",
            f"Fulfillment: {payload.fulfillment_status} ({payload.lead_type})",
            f"Eigenversand-Hinweis: {'ja' if payload.self_fulfillment_hint else 'nein'}",
        ]
        if payload.fit_score is not None and payload.intent_score is not None and payload.confidence_score is not None:
            description_parts.append(
                f"Scores: Fit {payload.fit_score:.0f} / Intent {payload.intent_score:.0f} / Confidence {payload.confidence_score:.0f}"
            )
        if payload.estimated_monthly_orders is not None:
            description_parts.append(f"Bestellungen/Monat: ~{payload.estimated_monthly_orders}")
        elif payload.monthly_order_range != "unknown":
            description_parts.append(f"Bestellungen/Monat: {payload.monthly_order_range}")
        if payload.estimated_sku_count is not None:
            description_parts.append(f"Unterschiedliche SKUs: ~{payload.estimated_sku_count}")
        if payload.estimated_monthly_revenue_eur is not None:
            description_parts.append(
                f"Gesch. Monatsumsatz: {payload.estimated_monthly_revenue_eur:.2f} EUR"
            )
        if payload.shipping_carriers:
            description_parts.append(f"Carrier: {', '.join(payload.shipping_carriers)}")
        if payload.decision_maker_name:
            dm_label = payload.decision_maker_name
            if payload.decision_maker_role:
                dm_label = f"{dm_label} ({payload.decision_maker_role})"
            description_parts.append(f"Entscheider: {dm_label}")
        if payload.contact_email:
            description_parts.append(f"E-Mail: {payload.contact_email}")
        if payload.vat_id:
            description_parts.append(f"USt-IdNr.: {payload.vat_id}")
        if payload.top_reasons:
            description_parts.append(f"Top-Gründe: {' | '.join(payload.top_reasons)}")

        props: dict[str, str] = {}
        if payload.mapped_properties:
            for key, val in payload.mapped_properties.items():
                if key.strip().lower() not in PROTECTED_CRM_FIELDS and val:
                    props[key.strip()] = val
            props.setdefault("domain", payload.registrable_domain)
            props.setdefault("name", payload.legal_name or payload.registrable_domain)
            if payload.include_summary_description:
                props["description"] = " | ".join(description_parts)
            return props

        props = {
            "name": payload.legal_name or payload.registrable_domain,
            "domain": payload.registrable_domain,
            "website": payload.canonical_url,
        }
        if payload.include_summary_description:
            props["description"] = " | ".join(description_parts)
        if payload.city:
            props["city"] = payload.city
        if payload.postal_code:
            props["zip"] = payload.postal_code
        if payload.country_code:
            props["country"] = payload.country_code
        if payload.contact_phone:
            props["phone"] = payload.contact_phone
        return props

    async def upsert_lead(self, payload: CrmLeadPayload) -> CrmUpsertResult:
        base_url, token = self._validate_configuration()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        properties = self._build_company_properties(payload)

        try:
            async with httpx.AsyncClient(
                base_url=base_url,
                headers=headers,
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                search_resp = await client.post(
                    "/crm/v3/objects/companies/search",
                    json={
                        "filterGroups": [
                            {
                                "filters": [
                                    {
                                        "propertyName": "domain",
                                        "operator": "EQ",
                                        "value": payload.registrable_domain,
                                    }
                                ]
                            }
                        ],
                        "limit": 1,
                    },
                )
                if search_resp.status_code >= 400:
                    raise CrmSyncError(
                        f"HubSpot Search fehlgeschlagen (HTTP {search_resp.status_code}): "
                        f"{search_resp.text[:300]}"
                    )

                results = search_resp.json().get("results") or []
                if results:
                    existing_id = str(results[0]["id"])
                    patch_resp = await client.patch(
                        f"/crm/v3/objects/companies/{existing_id}",
                        json={"properties": properties},
                    )
                    if patch_resp.status_code >= 400:
                        raise CrmSyncError(
                            f"HubSpot Update fehlgeschlagen (HTTP {patch_resp.status_code}): "
                            f"{patch_resp.text[:300]}"
                        )
                    return CrmUpsertResult(external_object_id=existing_id, action="updated")

                create_resp = await client.post(
                    "/crm/v3/objects/companies",
                    json={"properties": properties},
                )
                if create_resp.status_code >= 400:
                    raise CrmSyncError(
                        f"HubSpot Create fehlgeschlagen (HTTP {create_resp.status_code}): "
                        f"{create_resp.text[:300]}"
                    )
                created_id = str(create_resp.json()["id"])
                return CrmUpsertResult(external_object_id=created_id, action="created")
        except httpx.HTTPError as exc:
            raise CrmSyncError(f"HubSpot Netzwerkfehler: {exc}") from exc
