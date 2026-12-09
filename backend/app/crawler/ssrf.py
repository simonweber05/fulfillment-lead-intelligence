from collections.abc import Callable
import ipaddress
import socket
from urllib.parse import urlparse

ALLOWED_FETCH_SCHEMES: frozenset[str] = frozenset({"http", "https"})

BLOCKED_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})

BLOCKED_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".intranet",
    ".corp",
    ".home",
    ".lan",
    ".arpa",
)

CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

IpResolver = Callable[[str], list[str]]


class BlockedTargetError(ValueError):
    """Ziel-URL oder aufgelöste IP-Adresse verstößt gegen die SSRF-Richtlinie."""


class DnsResolutionError(ValueError):
    """Hostname konnte nicht per DNS aufgelöst werden (nicht erreichbare Domain)."""


def default_dns_resolver(hostname: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise DnsResolutionError(f"DNS-Auflösung fehlgeschlagen für '{hostname}': {exc}") from exc

    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            ip_str = str(sockaddr[0])
            if ip_str not in ips:
                ips.append(ip_str)
    if not ips:
        raise DnsResolutionError(f"Keine IP-Adresse für '{hostname}' aufgelöst.")
    return ips


def validate_public_ip(raw_ip: str) -> None:
    try:
        ip_obj = ipaddress.ip_address(raw_ip)
    except ValueError as exc:
        raise BlockedTargetError(f"Ungültige IP-Adresse: {raw_ip}") from exc

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise BlockedTargetError(f"Nicht-öffentliche Ziel-IP blockiert: {raw_ip}")

    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in CGNAT_NETWORK:
        raise BlockedTargetError(f"CGNAT-Ziel-IP blockiert: {raw_ip}")


def validate_outbound_url(
    url: str,
    *,
    ip_resolver: IpResolver = default_dns_resolver,
) -> tuple[str, list[str]]:
    """
    Prüft URL-Schema, Port, Hostname und alle aufgelösten IP-Adressen.
    Gibt (hostname, validated_public_ips) zurück.
    """
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_FETCH_SCHEMES:
        raise BlockedTargetError(f"Nicht erlaubtes URL-Schema: {scheme}")

    if parsed.username is not None or parsed.password is not None:
        raise BlockedTargetError("URLs mit eingebetteten Zugangsdaten sind blockiert.")

    hostname = (parsed.hostname or "").strip().rstrip(".").lower()
    if not hostname:
        raise BlockedTargetError("URL enthält keinen Hostnamen.")

    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_SUFFIXES):
        raise BlockedTargetError(f"Interner Hostname blockiert: {hostname}")

    try:
        port = parsed.port
    except ValueError as exc:
        raise BlockedTargetError(f"Ungültiger Port in URL: {url}") from exc

    if port is not None and port not in (80, 443):
        raise BlockedTargetError(f"Nicht erlaubter Zielport: {port}")

    # Direkte IP-Literale ablehnen
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise BlockedTargetError(f"Direkte IP-Literale sind nicht zulässig: {hostname}")

    resolved_ips = ip_resolver(hostname)
    if not resolved_ips:
        raise BlockedTargetError(f"Keine IP-Adresse für '{hostname}' gefunden.")

    for ip_str in resolved_ips:
        validate_public_ip(ip_str)

    return hostname, resolved_ips