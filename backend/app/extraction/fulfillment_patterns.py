from decimal import Decimal
import re

CARRIER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DHL", re.compile(r"\b(DHL(?:\s+Paket|\s+Express|\s+Warenpost)?)\b", re.IGNORECASE)),
    ("Deutsche Post", re.compile(r"\b(Deutsche\s+Post)\b", re.IGNORECASE)),
    ("DPD", re.compile(r"\b(DPD)\b")),
    ("Hermes", re.compile(r"\b(Hermes)\b")),
    ("GLS", re.compile(r"\b(GLS)\b")),
    ("UPS", re.compile(r"\b(UPS)\b")),
    ("FedEx", re.compile(r"\b(FedEx)\b", re.IGNORECASE)),
)

FULFILLMENT_RULES: tuple[tuple[str, Decimal, re.Pattern[str]], ...] = (
    (
        "self_fulfillment_hint",
        Decimal("0.880"),
        re.compile(
            r"(aus\s+unserem\s+eigenen\s+lager|eigenlager|in\s+unserem\s+eigenen\s+lager|"
            r"aus\s+unserer\s+manufaktur|von\s+hand\s+verpackt|liebevoll\s+von\s+hand\s+gepackt|"
            r"direkt\s+aus\s+unserem\s+lager|versenden\s+wir\s+selbst|versand\s+direkt\s+ab\s+werk|"
            r"abholung\s+in\s+unserem\s+lager|selbstabholung\s+vor\s+ort)",
            re.IGNORECASE,
        ),
    ),
    (
        "external_3pl_hint",
        Decimal("0.880"),
        re.compile(
            r"(fulfillment[- ]?partner|fulfillment[- ]?dienstleister|logistikpartner|"
            r"versand\s+durch\s+amazon|amazon\s+fba|externes\s+logistikzentrum|"
            r"fulfillment\s+by\s+[a-z0-9äöüß-]+|\b3pl\b|"
            r"\b(?:warehousing1|alaiko|fiege\s+fulfillment|arvato\s+supply\s+chain|"
            r"dhl\s+fulfillment|jtl[- ]?ffn)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "fast_dispatch_hint",
        Decimal("0.800"),
        re.compile(
            r"(versand\s+innerhalb\s+von\s+24\s*h|noch\s+heute\s+versendet|"
            r"lieferzeit\s*1\s*[-–]\s*2\s*werktage|same[- ]?day[- ]?versand|"
            r"am\s+selben\s+tag\s+versendet)",
            re.IGNORECASE,
        ),
    ),
    (
        "international_shipping",
        Decimal("0.820"),
        re.compile(
            r"(eu[- ]?weiter\s+versand|weltweiter\s+versand|"
            r"lieferung\s+nach\s+österreich\s+und\s+in\s+die\s+schweiz|"
            r"versand\s+in\s+(?:die\s+gesamte\s+eu|über\s+\d+\s+länder))",
            re.IGNORECASE,
        ),
    ),
)

WAREHOUSE_OWN_PATTERN = re.compile(
    r"(eigenes\s+lager|eigenlager|aus\s+unserem\s+lager|lagerverkauf|ab\s+werk|"
    r"lagerhalle|versandlager)",
    re.IGNORECASE,
)

WAREHOUSE_HOME_PATTERN = re.compile(
    r"(aus\s+unserer\s+manufaktur|aus\s+unserem\s+atelier|aus\s+unserer\s+werkstatt|"
    r"kleine\s+manufaktur|von\s+hand\s+verpackt)",
    re.IGNORECASE,
)

RETURN_EXTERNAL_PATTERN = re.compile(
    r"(retourenzentrum|rücksendung\s+an\s+unseren?\s+(?:logistik|fulfillment)[- ]?partner|"
    r"retourenadresse\s*:?\s*[^.\n]{0,60}(?:logistik|fulfillment|gmbh\s+c/o|c/o))",
    re.IGNORECASE,
)

RETURN_INHOUSE_PATTERN = re.compile(
    r"(rücksendung(?:en)?\s+(?:bitte\s+)?an\s+(?:unsere\s+(?:firmen)?adresse|unser\s+lager|uns\s+zurück)|"
    r"retoure(?:n)?\s+(?:bitte\s+)?direkt\s+an\s+uns|"
    r"senden\s+sie\s+die\s+ware\s+an\s+uns\s+zurück)",
    re.IGNORECASE,
)

MARKETPLACE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Amazon",
        re.compile(
            r"(amazon\.de/(?:shops|stores|dp|s\?)|auch\s+auf\s+amazon|amazon\s+brand\s+store)",
            re.IGNORECASE,
        ),
    ),
    ("eBay", re.compile(r"(ebay\.de/(?:str|usr|itm)|unser\s+ebay[- ]?shop)", re.IGNORECASE)),
    ("Kaufland", re.compile(r"(kaufland\.de/(?:product|s/)|auch\s+auf\s+kaufland)", re.IGNORECASE)),
    ("Etsy", re.compile(r"(etsy\.com/(?:de/)?shop/|auch\s+auf\s+etsy)", re.IGNORECASE)),
    ("OTTO", re.compile(r"(otto\.de/shops/|auch\s+auf\s+otto\.de)", re.IGNORECASE)),
    ("Galaxus", re.compile(r"(galaxus\.(?:de|ch)/|auch\s+bei\s+galaxus)", re.IGNORECASE)),
    ("Zalando", re.compile(r"(zalando\.de/|auch\s+auf\s+zalando)", re.IGNORECASE)),
)

GROWTH_SIGNAL_RULES: tuple[tuple[str, str, Decimal, re.Pattern[str]], ...] = (
    (
        "hiring_logistics",
        "Sucht Lager-/Versandpersonal",
        Decimal("0.900"),
        re.compile(
            r"\b(lagermitarbeiter(?:in)?|kommissionierer(?:in)?|versandmitarbeiter(?:in)?|"
            r"lagerlogistik(?:er)?|packer(?:in)?\s+gesucht|mitarbeiter(?:in)?\s+(?:im\s+)?lager|"
            r"fulfillment[- ]?manager(?:in)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hiring_general",
        "Aktive Stellenangebote / Teamwachstum",
        Decimal("0.820"),
        re.compile(
            r"(wir\s+stellen\s+ein|offene\s+stellen|verstärkung\s+für\s+unser\s+team|"
            r"werde\s+teil\s+unseres\s+teams|aktuelle\s+stellenangebote)",
            re.IGNORECASE,
        ),
    ),
    (
        "b2b_wholesale",
        "B2B- / Großhandelskanal vorhanden",
        Decimal("0.840"),
        re.compile(
            r"\b(händleranfragen|b2b[- ]?(?:shop|kunden|portal)|großhandel(?:skunden)?|"
            r"wiederverkäufer\s+gesucht)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "international_expansion",
        "Internationaler Versand / Expansion",
        Decimal("0.820"),
        re.compile(
            r"(eu[- ]?weiter\s+versand|weltweiter\s+versand|"
            r"lieferung\s+nach\s+österreich\s+und\s+in\s+die\s+schweiz|"
            r"versand\s+in\s+über\s+\d+\s+länder)",
            re.IGNORECASE,
        ),
    ),
)

FREE_SHIPPING_PATTERN = re.compile(
    r"(?:versandkostenfrei|kostenloser\s+versand)\s+ab\s+(\d{1,3}(?:[,.]\d{2})?)\s*(?:€|eur)",
    re.IGNORECASE,
)

EXPLICIT_DAILY_PARCEL_PATTERN = re.compile(
    r"(?:über|mehr\s+als|rund|ca\.?)\s+(\d{2,5})\s+"
    r"(?:pakete|bestellungen|sendungen)\s+(?:pro\s+tag|täglich|am\s+tag)",
    re.IGNORECASE,
)

EXPLICIT_MONTHLY_ORDER_PATTERN = re.compile(
    r"(?:über|mehr\s+als|rund|ca\.?)\s+(\d{2,6})\s+"
    r"(?:pakete|bestellungen|sendungen)\s+(?:pro\s+monat|monatlich|im\s+monat)",
    re.IGNORECASE,
)

SKU_TEXT_COUNT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:von|aus)\s+(\d{1,5})\s+(?:produkten|artikeln|ergebnissen|products|items)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d{2,5})\s+(?:produkte|artikel|products)\s+(?:gefunden|verfügbar|im\s+sortiment|im\s+shop)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:über|mehr\s+als|rund)\s+(\d{2,5})\s+(?:verschiedene\s+)?(?:produkte|artikel|skus)\b",
        re.IGNORECASE,
    ),
    re.compile(r'"numberOfItems"\s*:\s*(\d{1,5})', re.IGNORECASE),
)

UNIQUE_PRODUCT_HREF_PATTERN = re.compile(
    r"""href\s*=\s*["']([^"'?#]*(?:/products/|/produkt/|/product/|/p/|/detail/|/artikel/)[^"'?#]+)["']""",
    re.IGNORECASE,
)

PRODUCT_URL_PATTERN = re.compile(
    r"(/products/|/produkt/|/product/|/p/|/detail/|/artikel/)",
    re.IGNORECASE,
)
