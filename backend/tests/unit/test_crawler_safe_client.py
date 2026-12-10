import asyncio

import httpx
import pytest

from app.crawler.link_extractor import parse_html_document
from app.crawler.robots import RobotsPolicyChecker
from app.crawler.safe_client import FetchError, ResponseTooLargeError, SafeHttpClient
from app.crawler.ssrf import BlockedTargetError, DnsResolutionError, validate_outbound_url


@pytest.mark.parametrize(
    "blocked_ip",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.16.0.1",
        "192.168.178.1",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fc00::1",
        "fe80::1",
    ],
)
def test_ssrf_blocks_non_public_resolved_ips(blocked_ip: str) -> None:
    with pytest.raises(BlockedTargetError):
        validate_outbound_url(
            "https://evil-rebind.example.de/",
            ip_resolver=lambda _host: [blocked_ip],
        )


def test_safe_client_blocks_redirect_to_internal_ip() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public-shop.de":
            return httpx.Response(
                302,
                headers={"Location": "http://internal-admin.de/secret"},
            )
        return httpx.Response(200, text="secret")

    def fake_dns(host: str) -> list[str]:
        if host == "public-shop.de":
            return ["93.184.216.34"]
        return ["10.0.0.12"]

    client = SafeHttpClient(
        ip_resolver=fake_dns,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(FetchError) as exc_info:
        asyncio.run(client.get_text("https://public-shop.de/"))

    assert exc_info.value.code == "ssrf_blocked"


def test_safe_client_enforces_max_response_bytes() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            content=b"x" * 2048,
        )

    client = SafeHttpClient(
        max_bytes=512,
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ResponseTooLargeError):
        asyncio.run(client.get_text("https://large-page.de/"))


def test_robots_checker_respects_disallow_rules() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/plain"},
                text="User-agent: *\nDisallow: /private/\n",
            )
        return httpx.Response(200, text="ok")

    client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )
    checker = RobotsPolicyChecker(client)

    assert asyncio.run(checker.is_allowed("https://shop.de/")) is True
    assert asyncio.run(checker.is_allowed("https://shop.de/private/data")) is False


def test_html_extractor_finds_imprint_shipping_contact_and_filters_external_links() -> None:
    html = """
    <!doctype html>
    <html>
      <head>
        <title>Pfalz Kerzen Manufaktur - Handgemacht</title>
        <meta name="description" content="Sojakerzen aus Speyer mit schnellem DHL Versand." />
        <script>var secret = "ignore me";</script>
      </head>
      <body>
        <h1>Willkommen im Onlineshop</h1>
        <footer>
          <a href="/impressum">Impressum</a>
          <a href="https://www.pfalz-kerzen.de/versand-und-lieferung">Versand &amp; Lieferung</a>
          <a href="/kontakt">Kontakt</a>
          <a href="https://instagram.com/pfalzkerzen">Instagram</a>
        </footer>
      </body>
    </html>
    """
    parsed = parse_html_document(
        html,
        base_url="https://www.pfalz-kerzen.de/",
        allowed_registrable_domain="pfalz-kerzen.de",
        allowed_canonical_host="www.pfalz-kerzen.de",
        is_hosted_shop=False,
    )

    assert parsed.title == "Pfalz Kerzen Manufaktur - Handgemacht"
    assert parsed.meta_description == "Sojakerzen aus Speyer mit schnellem DHL Versand."
    assert "ignore me" not in parsed.text_content
    assert "Willkommen im Onlineshop" in parsed.text_content

    by_cat = {link.category: link.url for link in parsed.links}
    assert by_cat["imprint"] == "https://www.pfalz-kerzen.de/impressum"
    assert by_cat["shipping"] == "https://www.pfalz-kerzen.de/versand-und-lieferung"
    assert by_cat["contact"] == "https://www.pfalz-kerzen.de/kontakt"
    assert all("instagram.com" not in link.url for link in parsed.links)


def test_safe_client_distinguishes_dns_error_from_ssrf_block() -> None:
    def failing_dns(host: str) -> list[str]:
        raise DnsResolutionError(f"NXDOMAIN: {host}")

    client = SafeHttpClient(
        ip_resolver=failing_dns,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
    )

    with pytest.raises(FetchError) as exc_info:
        asyncio.run(client.get_text("https://does-not-exist-xyz.de/"))

    assert exc_info.value.code == "dns_error"

    checker = RobotsPolicyChecker(client)
    # DNS-Fehler bei robots.txt wird nicht als robots_disallowed fehlklassifiziert
    assert asyncio.run(checker.is_allowed("https://does-not-exist-xyz.de/")) is True


def test_safe_client_and_html_parser_strip_nul_bytes() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            content=(
                b"<html><head>"
                b"<title>Shop\x00Title &#0;Test</title>"
                b'<meta name="description" content="Desc\x00&#x00;ription" />'
                b"</head><body>"
                b"<p>Hallo\x00Welt &#0;Shop</p>"
                b'<a href="/impressum">Impres\x00sum&#0;</a>'
                b"</body></html>"
            ),
        )

    client = SafeHttpClient(
        ip_resolver=lambda _host: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
    )
    res = asyncio.run(client.get_text("https://nul-shop.de/"))
    assert "\x00" not in res.text

    parsed = parse_html_document(
        res.text,
        base_url="https://nul-shop.de/",
        allowed_registrable_domain="nul-shop.de",
        allowed_canonical_host="nul-shop.de",
        is_hosted_shop=False,
    )
    assert parsed.title is not None and "\x00" not in parsed.title
    assert parsed.meta_description is not None and "\x00" not in parsed.meta_description
    assert "\x00" not in parsed.text_content
    assert parsed.links and all("\x00" not in lk.anchor_text and "\x00" not in lk.url for lk in parsed.links)
