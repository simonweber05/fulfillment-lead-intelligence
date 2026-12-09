from app.extraction.fulfillment_extractor import extract_fulfillment_signals
from app.extraction.imprint_extractor import extract_company_identity
from app.extraction.shop_detector import detect_shop_and_platform
from app.extraction.types import PageSnapshotInput


def test_detects_shopify_shop_with_evidence() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=1,
            page_category="homepage",
            url="https://www.pfalz-roesterei.de/",
            title="Pfalz Rösterei - Spezialitätenkaffee",
            meta_description="Frisch gerösteter Kaffee",
            text_content="Spezialitätenkaffee 14,90 € inkl. MwSt. In den Warenkorb Zur Kasse",
            html_snapshot='<script src="https://cdn.shopify.com/s/files/1/shop.js"></script>',
        )
    ]

    res = detect_shop_and_platform(pages)
    assert res.is_ecommerce_shop is True
    assert res.detected_platform == "shopify"
    assert any(ev.signal_category == "platform" and ev.signal_value == "shopify" for ev in res.evidences)


def test_distinguishes_non_shop_corporate_site() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=2,
            page_category="homepage",
            url="https://www.steuerberatung-speyer.de/",
            title="Steuerberatung Speyer",
            meta_description="Kanzlei für Mittelstand",
            text_content="Wir beraten Unternehmen bei Jahresabschlüssen und Lohnbuchhaltung.",
            html_snapshot="<html><body><h1>Willkommen in unserer Kanzlei</h1></body></html>",
        )
    ]

    res = detect_shop_and_platform(pages)
    assert res.is_ecommerce_shop is False
    assert res.detected_platform is None


def test_extracts_german_imprint_company_identity() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=3,
            page_category="imprint",
            url="https://www.pfalz-roesterei.de/impressum",
            title="Impressum",
            meta_description=None,
            text_content=(
                "Angaben gemäß § 5 DDG: Pfalz Rösterei GmbH, Maximilianstraße 10, "
                "67346 Speyer. Registergericht: Amtsgericht Ludwigshafen, HRB 68123. "
                "USt-IdNr.: DE312456789. Telefon: +49 6232 123456, "
                "E-Mail: kontakt@pfalz-roesterei.de"
            ),
            html_snapshot="<html><body>Impressum</body></html>",
        )
    ]

    res = extract_company_identity(pages, top_level_domain="de")
    assert res.legal_name == "Pfalz Rösterei GmbH"
    assert res.legal_form == "GmbH"
    assert res.vat_id == "DE312456789"
    assert res.registration_court == "Amtsgericht Ludwigshafen"
    assert res.registration_number == "HRB 68123"
    assert res.postal_code == "67346"
    assert res.city == "Speyer"
    assert res.country_code == "DE"
    assert res.is_german_relevant is True
    assert "kontakt@pfalz-roesterei.de" in res.contact_emails
    assert "+49 6232 123456" in res.contact_phones


def test_extracts_carriers_and_fulfillment_indicators() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=4,
            page_category="shipping",
            url="https://www.pfalz-roesterei.de/versand",
            title="Versand & Lieferung",
            meta_description=None,
            text_content=(
                "Wir versenden alle Bestellungen direkt aus unserem eigenen Lager per DHL "
                "und DPD. Versandkostenfrei ab 49,00 €. Lieferung nach Österreich und in die Schweiz."
            ),
            html_snapshot="<html><body>Versand</body></html>",
        )
    ]

    res = extract_fulfillment_signals(pages)
    assert res.shipping_carriers == ["DHL", "DPD"]
    assert res.fulfillment_signals["self_fulfillment_hint"] is True
    assert res.fulfillment_signals["international_shipping"] is True
    assert res.fulfillment_signals["free_shipping_threshold_eur"] == 49.0