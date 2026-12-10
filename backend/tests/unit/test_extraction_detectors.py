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


def test_extracts_decision_makers_from_imprint_and_about_pages() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=5,
            page_category="imprint",
            url="https://www.pfalz-roesterei.de/impressum",
            title="Impressum",
            meta_description=None,
            text_content=(
                "Pfalz Rösterei GmbH, 67346 Speyer. "
                "Geschäftsführer: Simon Weber, Dr. Anna-Lena Becker. "
                "Vertreten durch: Pfalz Verwaltungs GmbH. "
                "Registergericht: Amtsgericht Ludwigshafen, HRB 68123."
            ),
            html_snapshot="<html><body>Impressum</body></html>",
        ),
        PageSnapshotInput(
            fetched_page_id=6,
            page_category="contact",
            url="https://www.pfalz-roesterei.de/ueber-uns",
            title="Über uns",
            meta_description=None,
            text_content="Gründer: Lukas Hartmann und Simon Weber. Wir rösten seit 2019.",
            html_snapshot="<html><body>Über uns</body></html>",
        ),
    ]

    res = extract_company_identity(pages, top_level_domain="de")
    assert res.decision_makers == [
        {"name": "Simon Weber", "role": "Geschäftsführer"},
        {"name": "Dr. Anna-Lena Becker", "role": "Geschäftsführer"},
        {"name": "Lukas Hartmann", "role": "Gründer"},
    ]
    dm_evidences = [ev for ev in res.evidences if ev.signal_key == "decision_maker"]
    assert len(dm_evidences) == 3
    assert dm_evidences[0].signal_category == "company_identity"
    assert dm_evidences[0].signal_value == "Simon Weber (Geschäftsführer)"


def test_extracts_inhaber_and_vorstand_decision_makers() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=7,
            page_category="imprint",
            url="https://www.manufaktur-rhein.de/impressum",
            title="Impressum",
            meta_description=None,
            text_content="Inhaber: Peter Klein. Vorstand: Prof. Dr. Klaus Bergmann.",
            html_snapshot="<html><body>Impressum</body></html>",
        )
    ]

    res = extract_company_identity(pages, top_level_domain="de")
    assert res.decision_makers == [
        {"name": "Peter Klein", "role": "Inhaber"},
        {"name": "Prof. Dr. Klaus Bergmann", "role": "Vorstand"},
    ]


def test_carrier_alone_does_not_infer_self_fulfillment_or_volume() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=10,
            page_category="shipping",
            url="https://www.beispiel-shop.de/versand",
            title="Versand",
            meta_description=None,
            text_content="Wir versenden mit DHL Paket innerhalb Deutschlands.",
            html_snapshot="<html><body>Versand mit DHL</body></html>",
        )
    ]

    res = extract_fulfillment_signals(pages)
    assert res.shipping_carriers == ["DHL"]
    assert res.fulfillment_status == "unknown"
    assert res.fulfillment_status_evidence_type == "unknown"
    assert res.parcel_volume_range == "unknown"
    assert res.parcel_volume_evidence_type == "unknown"
    assert res.daily_parcel_volume is None
    assert all(ev.evidence_type == "verified" for ev in res.evidences)


def test_classifies_self_fulfillment_marketplaces_growth_and_returns() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=11,
            page_category="shipping",
            url="https://www.kaffee-speyer.de/versand",
            title="Versand & Retouren",
            meta_description=None,
            text_content=(
                "Versand direkt aus unserem eigenen Lager mit DHL und DPD. "
                "Lieferzeit 1-2 Werktage. Rücksendungen bitte an unsere Firmenadresse. "
                "Wir versenden über 35 Pakete täglich."
            ),
            html_snapshot=(
                '<a href="/produkt/a">A</a>' * 15
                + '<a href="https://www.amazon.de/shops/kaffee-speyer">Amazon</a>'
                + '<a href="https://www.ebay.de/str/kaffee-speyer">eBay</a>'
            ),
        ),
        PageSnapshotInput(
            fetched_page_id=12,
            page_category="careers",
            url="https://www.kaffee-speyer.de/karriere",
            title="Karriere",
            meta_description=None,
            text_content="Wir stellen ein: Lagermitarbeiter (m/w/d) in Vollzeit gesucht. B2B-Shop für Händleranfragen.",
            html_snapshot="<html><body>Karriere</body></html>",
        ),
    ]

    res = extract_fulfillment_signals(pages)
    assert res.fulfillment_status == "self_fulfilled"
    assert res.fulfillment_status_evidence_type == "verified"
    assert res.warehouse_type == "own_warehouse"
    assert res.return_process == "inhouse"
    assert res.daily_parcel_volume == 35
    assert res.parcel_volume_range == "25-50"
    assert res.parcel_volume_evidence_type == "verified"
    assert "Amazon" in res.marketplaces
    assert "eBay" in res.marketplaces
    growth_keys = {g["key"] for g in res.growth_signals}
    assert {"hiring_logistics", "hiring_general", "b2b_wholesale"} <= growth_keys


def test_classifies_mixed_and_external_3pl_fulfillment_statuses() -> None:
    mixed_pages = [
        PageSnapshotInput(
            fetched_page_id=13,
            page_category="shipping",
            url="https://www.hybrid-shop.de/versand",
            title="Versand",
            meta_description=None,
            text_content=(
                "Kleinserien kommen aus unserem eigenen Lager, Standardartikel über Amazon FBA."
            ),
            html_snapshot="<html><body>Versand</body></html>",
        )
    ]
    mixed = extract_fulfillment_signals(mixed_pages)
    assert mixed.fulfillment_status == "mixed"
    assert mixed.fulfillment_status_evidence_type == "inferred"

    ext_pages = [
        PageSnapshotInput(
            fetched_page_id=14,
            page_category="returns",
            url="https://www.extern-shop.de/retoure",
            title="Retouren",
            meta_description=None,
            text_content="Unser Fulfillment-Partner übernimmt Versand und Retourenzentrum.",
            html_snapshot="<html><body>Retoure</body></html>",
        )
    ]
    ext = extract_fulfillment_signals(ext_pages)
    assert ext.fulfillment_status == "3pl"
    assert ext.fulfillment_status_evidence_type == "verified"
    assert ext.warehouse_type == "external"
    assert ext.return_process == "external"


def test_extracts_verified_sku_count_and_monthly_orders() -> None:
    pages = [
        PageSnapshotInput(
            fetched_page_id=15,
            page_category="shop_catalog",
            url="https://www.tee-manufaktur.de/shop",
            title="Tee Shop",
            meta_description=None,
            text_content=(
                "Zeige 1-24 von 185 Produkten. "
                "Wir versenden über 1200 Bestellungen pro Monat aus unserem eigenen Lager."
            ),
            html_snapshot="<html><body>Shop</body></html>",
        )
    ]

    res = extract_fulfillment_signals(pages)
    assert res.estimated_sku_count == 185
    assert res.sku_count_evidence_type == "verified"
    assert res.estimated_sku_bucket == "small_26_250"
    assert res.estimated_monthly_orders == 1200
    assert res.monthly_order_range == "500_1500"
    assert res.monthly_order_evidence_type == "verified"
