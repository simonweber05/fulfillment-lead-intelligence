import pytest

from app.domain_registry.normalizer import normalize_url


def test_normalizes_uppercase_port_tracking_and_fragment() -> None:
    res = normalize_url(
        "https://WWW.Beispiel.de:443/shop/?utm_source=test&category=kerzen#produkt"
    )
    assert res.host == "www.beispiel.de"
    assert res.registrable_domain == "beispiel.de"
    assert res.ascii_domain == "beispiel.de"
    assert res.unicode_domain == "beispiel.de"
    assert res.top_level_domain == "de"
    assert res.entity_type == "standalone_site"
    assert res.canonical_host == "www.beispiel.de"
    assert res.entity_key == "www.beispiel.de"
    assert res.platform is None
    assert res.platform_tenant_id is None
    assert res.normalized_url == "https://www.beispiel.de/shop/?category=kerzen"
    assert res.canonical_url == "https://www.beispiel.de/"


def test_normalizes_root_url_without_scheme_or_slash() -> None:
    res = normalize_url("EXAMPLE.DE")
    assert res.preferred_scheme == "https"
    assert res.registrable_domain == "example.de"
    assert res.normalized_url == "https://example.de/"


def test_strips_http_default_port_80() -> None:
    res = normalize_url("http://example.de:80/impressum")
    assert res.preferred_scheme == "http"
    assert res.normalized_url == "http://example.de/impressum"


def test_multi_part_public_suffix_co_uk() -> None:
    res = normalize_url("https://shop.example.co.uk/product/1")
    assert res.host == "shop.example.co.uk"
    assert res.registrable_domain == "example.co.uk"
    assert res.top_level_domain == "co.uk"
    assert res.entity_type == "standalone_site"


def test_subdomain_on_regular_domain() -> None:
    res = normalize_url("https://shop.example.de/katalog")
    assert res.host == "shop.example.de"
    assert res.registrable_domain == "example.de"
    assert res.canonical_host == "shop.example.de"
    assert res.entity_key == "shop.example.de"
    assert res.entity_type == "standalone_site"


def test_idna_internationalized_domain() -> None:
    res = normalize_url("https://www.müller-naturkosmetik.de/produkte?utm_campaign=spring")
    assert res.ascii_domain == "xn--mller-naturkosmetik-59b.de"
    assert res.registrable_domain == "xn--mller-naturkosmetik-59b.de"
    assert res.unicode_domain == "müller-naturkosmetik.de"
    assert res.host == "www.xn--mller-naturkosmetik-59b.de"
    assert res.normalized_url == "https://www.xn--mller-naturkosmetik-59b.de/produkte"


def test_hosted_platform_myshopify_separates_shops() -> None:
    shop_a = normalize_url("https://shop-a.myshopify.com/products/test?utm_source=google")
    shop_b = normalize_url("https://shop-b.myshopify.com/")

    assert shop_a.registrable_domain == "myshopify.com"
    assert shop_a.entity_type == "hosted_shop"
    assert shop_a.platform == "shopify"
    assert shop_a.platform_tenant_id == "shop-a"
    assert shop_a.canonical_host == "shop-a.myshopify.com"
    assert shop_a.entity_key == "shop-a.myshopify.com"
    assert shop_a.canonical_url == "https://shop-a.myshopify.com/"

    assert shop_b.registrable_domain == "myshopify.com"
    assert shop_b.platform_tenant_id == "shop-b"
    assert shop_b.entity_key == "shop-b.myshopify.com"
    assert shop_a.entity_key != shop_b.entity_key


def test_hosted_platform_deep_subdomain_isolates_tenant() -> None:
    res = normalize_url("https://checkout.shop-a.myshopify.com/checkouts/cn/123")
    assert res.registrable_domain == "myshopify.com"
    assert res.entity_type == "hosted_shop"
    assert res.platform_tenant_id == "shop-a"
    assert res.canonical_host == "shop-a.myshopify.com"
    assert res.entity_key == "shop-a.myshopify.com"


def test_hosted_platform_root_domain_is_not_treated_as_tenant_shop() -> None:
    root = normalize_url("https://www.myshopify.com/de")
    assert root.registrable_domain == "myshopify.com"
    assert root.entity_type == "standalone_site"
    assert root.platform is None
    assert root.platform_tenant_id is None


@pytest.mark.parametrize(
    "invalid_url",
    [
        "",
        "   ",
        "http://localhost",
        "http://localhost:8000/admin",
        "http://sub.localhost/",
        "http://service.internal/",
        "http://printer.local/",
        "http://127.0.0.1/test",
        "http://10.0.0.5/test",
        "http://192.168.1.10/test",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/test",
        "ftp://example.de/file.csv",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://example.de:8443/custom-port",
        "https://user:secret@example.de/",
        "https://not-a-valid-tld",
        "https://",
    ],
)
def test_rejects_invalid_local_ip_or_disallowed_urls(invalid_url: str) -> None:
    with pytest.raises(ValueError):
        normalize_url(invalid_url)