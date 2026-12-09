import csv
from datetime import datetime, timezone
from decimal import Decimal
import io

from app.scoring.export import (
    LEAD_EXPORT_COLUMNS,
    LeadExportRow,
    serialize_leads_to_csv,
)


def test_serializes_leads_with_comma_delimiter_and_top_3_reasons() -> None:
    scored_at = datetime(2026, 12, 9, 18, 30, 0, tzinfo=timezone.utc)
    row = LeadExportRow(
        tier="A",
        total_score=Decimal("94.00"),
        registrable_domain="pfalz-kerzen-shop.de",
        canonical_url="https://www.pfalz-kerzen-shop.de/",
        legal_name="Pfalz Kerzen Manufaktur UG (haftungsbeschränkt)",
        legal_form="UG (haftungsbeschränkt)",
        detected_platform="shopify",
        postal_code="67346",
        city="Speyer",
        country_code="DE",
        contact_emails=["info@pfalz-kerzen-shop.de", "sales@pfalz-kerzen-shop.de"],
        contact_phones=["+49 6232 987654"],
        decision_makers=[{"name": "Simon Weber", "role": "Geschäftsführer"}],
        shipping_carriers=["DHL", "Hermes"],
        self_fulfillment_hint=True,
        vat_id="DE321654987",
        score_reasons=[
            {"dimension": "geo_legal_fit", "code": "dach", "points": 6.0, "reason": "DACH-Bezug"},
            {
                "dimension": "platform_fit",
                "code": "core_wms",
                "points": 20.0,
                "reason": "Kern-WMS-Plattform Shopify",
            },
            {
                "dimension": "shop_fit",
                "code": "verified_shop",
                "points": 15.0,
                "reason": "Verifizierter Onlineshop",
            },
            {
                "dimension": "fulfillment_need",
                "code": "self_fulfillment",
                "points": 12.0,
                "reason": "Eigenversand erkannt",
            },
        ],
        scored_at=scored_at,
    )

    csv_text = serialize_leads_to_csv([row], delimiter=",")
    reader = csv.DictReader(io.StringIO(csv_text), delimiter=",")
    assert tuple(reader.fieldnames or ()) == LEAD_EXPORT_COLUMNS

    parsed = list(reader)
    assert len(parsed) == 1
    item = parsed[0]
    assert item["tier"] == "A"
    assert item["total_score"] == "94.00"
    assert item["registrable_domain"] == "pfalz-kerzen-shop.de"
    assert item["contact_email"] == "info@pfalz-kerzen-shop.de"
    assert item["contact_phone"] == "+49 6232 987654"
    assert item["decision_maker_name"] == "Simon Weber"
    assert item["decision_maker_role"] == "Geschäftsführer"
    assert item["shipping_carriers"] == "DHL|Hermes"
    assert item["self_fulfillment_hint"] == "true"
    assert item["vat_id"] == "DE321654987"
    assert item["top_reasons"] == (
        "Kern-WMS-Plattform Shopify|Verifizierter Onlineshop|Eigenversand erkannt"
    )
    assert item["scored_at"] == scored_at.isoformat()


def test_serializes_leads_with_semicolon_delimiter_and_special_characters() -> None:
    row = LeadExportRow(
        tier="B",
        total_score=Decimal("68.50"),
        registrable_domain="spezial-kaffee.de",
        canonical_url="https://spezial-kaffee.de/",
        legal_name='Müller, "Röst-Haus"; Speyer GmbH',
        legal_form="GmbH",
        detected_platform="shopware",
        postal_code="67346",
        city="Speyer",
        country_code="DE",
        contact_emails=["kontakt@spezial-kaffee.de"],
        contact_phones=[],
        shipping_carriers=["DHL", "DPD", "GLS"],
        self_fulfillment_hint=False,
        vat_id=None,
        score_reasons=[
            {"dimension": "platform_fit", "code": "core", "points": 20.0, "reason": "Shopware; WMS"},
        ],
        scored_at=datetime(2026, 12, 9, 19, 0, 0, tzinfo=timezone.utc),
    )

    csv_text = serialize_leads_to_csv([row], delimiter=";")
    assert '"Müller, ""Röst-Haus""; Speyer GmbH"' in csv_text
    reader = csv.DictReader(io.StringIO(csv_text), delimiter=";")
    parsed = list(reader)
    assert len(parsed) == 1
    assert parsed[0]["legal_name"] == 'Müller, "Röst-Haus"; Speyer GmbH'
    assert parsed[0]["shipping_carriers"] == "DHL|DPD|GLS"
    assert parsed[0]["self_fulfillment_hint"] == "false"
    assert parsed[0]["top_reasons"] == "Shopware; WMS"


def test_serializes_empty_optional_fields_and_empty_dataset() -> None:
    empty_csv = serialize_leads_to_csv([], delimiter=",")
    lines = empty_csv.strip().splitlines()
    assert len(lines) == 1
    assert lines[0] == ",".join(LEAD_EXPORT_COLUMNS)

    minimal_row = LeadExportRow(
        tier="D",
        total_score=Decimal("25.00"),
        registrable_domain="minimal-shop.de",
        canonical_url="https://minimal-shop.de/",
    )
    csv_text = serialize_leads_to_csv([minimal_row], delimiter=",")
    parsed = list(csv.DictReader(io.StringIO(csv_text), delimiter=","))
    assert len(parsed) == 1
    item = parsed[0]
    assert item["legal_name"] == ""
    assert item["legal_form"] == ""
    assert item["detected_platform"] == ""
    assert item["contact_email"] == ""
    assert item["contact_phone"] == ""
    assert item["decision_maker_name"] == ""
    assert item["decision_maker_role"] == ""
    assert item["shipping_carriers"] == ""
    assert item["self_fulfillment_hint"] == "false"
    assert item["vat_id"] == ""
    assert item["top_reasons"] == ""
    assert item["scored_at"] == ""
