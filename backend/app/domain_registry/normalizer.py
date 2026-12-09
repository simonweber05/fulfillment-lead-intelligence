from dataclasses import dataclass
import hashlib
import ipaddress
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import idna

from app.domain_registry.hosted_platforms import WebEntityType, resolve_web_entity_identity
from app.domain_registry.suffix_policy import resolve_public_suffix

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})

BLOCKED_EXACT_HOSTS: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})

BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".intranet",
    ".corp",
    ".home",
    ".lan",
    ".arpa",
)

TRACKING_PARAM_PREFIXES: tuple[str, ...] = ("utm_",)
TRACKING_PARAMS: frozenset[str] = frozenset({
    "fbclid",
    "gclid",
    "gbraid",
    "wbraid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "_ga",
    "_gl",
    "yclid",
    "igshid",
})


@dataclass(frozen=True)
class NormalizationResult:
    # DNS-Ebene (für registry.domains)
    registrable_domain: str
    ascii_domain: str
    unicode_domain: str
    top_level_domain: str

    # Website-/Shop-Entitäts-Ebene (für registry.web_entities ab Migration 0002)
    entity_type: WebEntityType
    canonical_host: str
    entity_key: str
    platform: str | None
    platform_tenant_id: str | None

    # URL-Ebene (für registry.domain_urls)
    host: str
    preferred_scheme: str
    canonical_url: str
    normalized_url: str
    url_hash: str
    path: str
    query_string: str | None


def _validate_host_safety(raw_host: str) -> None:
    if not raw_host:
        raise ValueError("URL enthält keinen Hostnamen.")

    if raw_host in BLOCKED_EXACT_HOSTS or raw_host.endswith(BLOCKED_HOST_SUFFIXES):
        raise ValueError(f"Lokale oder interne Hostnamen sind nicht zulässig: {raw_host}")

    # IPv4- und IPv6-Literale (inkl. Loopback, RFC1918, Link-Local) ablehnen
    try:
        ipaddress.ip_address(raw_host)
    except ValueError:
        pass
    else:
        raise ValueError(f"IP-Adressen sind als Domain nicht zulässig: {raw_host}")


def _validate_and_strip_port(parsed_port: int | None, scheme: str) -> None:
    if parsed_port is None:
        return
    if (scheme == "http" and parsed_port == 80) or (scheme == "https" and parsed_port == 443):
        return
    raise ValueError(f"Nicht unterstützter Port {parsed_port} für Schema {scheme}")


def normalize_url(raw_url: str) -> NormalizationResult:
    """
    Überführt eine beliebige Eingabe-URL deterministisch in ein validiertes
    NormalizationResult. Lehnt ungültige URLs, IPs, lokale Hosts und unerlaubte
    Schemas mit ValueError ab.
    """
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("URL darf nicht leer sein.")

    candidate = raw_url.strip()
    if "://" not in candidate:
        candidate = f"https://{candidate}"

    try:
        parsed = urlparse(candidate)
    except ValueError as exc:
        raise ValueError(f"Fehlerhafte URL-Syntax: {raw_url}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError(f"Nicht erlaubtes URL-Schema: {scheme}")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs mit eingebetteten Zugangsdaten sind nicht zulässig.")

    raw_host = (parsed.hostname or "").strip().rstrip(".").lower()
    _validate_host_safety(raw_host)

    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Ungültiger Port in URL: {raw_url}") from exc
    _validate_and_strip_port(port, scheme)

    try:
        ascii_host = idna.encode(raw_host).decode("ascii").lower()
    except idna.IDNAError as exc:
        raise ValueError(f"Ungültige IDNA-/Punycode-Domain: {raw_host}") from exc

    suffix_resolution = resolve_public_suffix(ascii_host)
    entity_identity = resolve_web_entity_identity(
        ascii_host=ascii_host,
        registrable_domain_ascii=suffix_resolution.registrable_domain_ascii,
    )

    # Tracking-Parameter nach definierter Policy entfernen, fachliche Query-Parameter erhalten
    kept_query_pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
        and not key.lower().startswith(TRACKING_PARAM_PREFIXES)
    ]
    clean_query = urlencode(kept_query_pairs)
    clean_path = parsed.path if parsed.path else "/"

    # Fragment wird bewusst verworfen
    normalized_url = urlunparse((scheme, ascii_host, clean_path, "", clean_query, ""))
    canonical_url = f"{scheme}://{entity_identity.canonical_host}/"
    url_hash = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()

    return NormalizationResult(
        registrable_domain=suffix_resolution.registrable_domain_ascii,
        ascii_domain=suffix_resolution.registrable_domain_ascii,
        unicode_domain=suffix_resolution.registrable_domain_unicode,
        top_level_domain=suffix_resolution.top_level_domain,
        entity_type=entity_identity.entity_type,
        canonical_host=entity_identity.canonical_host,
        entity_key=entity_identity.entity_key,
        platform=entity_identity.platform,
        platform_tenant_id=entity_identity.platform_tenant_id,
        host=ascii_host,
        preferred_scheme=scheme,
        canonical_url=canonical_url,
        normalized_url=normalized_url,
        url_hash=url_hash,
        path=clean_path,
        query_string=clean_query or None,
    )