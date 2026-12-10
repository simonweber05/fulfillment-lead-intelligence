import time
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel

from app.crawler.ssrf import (
    BlockedTargetError,
    DnsResolutionError,
    IpResolver,
    default_dns_resolver,
    validate_outbound_url,
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; FulfillmentLeadIntelligenceBot/0.1; "
    "+https://weber-simon.com/bot)"
)

ALLOWED_CONTENT_TYPES: tuple[str, ...] = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
)


class FetchError(Exception):
    """Basisfehler beim sicheren Abrufen einer Webseite."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TooManyRedirectsError(FetchError):
    def __init__(self, max_redirects: int) -> None:
        super().__init__("too_many_redirects", f"Mehr als {max_redirects} Weiterleitungen.")


class ResponseTooLargeError(FetchError):
    def __init__(self, max_bytes: int) -> None:
        super().__init__("response_too_large", f"Antwort überschreitet Limit von {max_bytes} Bytes.")


class UnsupportedContentTypeError(FetchError):
    def __init__(self, content_type: str) -> None:
        super().__init__("unsupported_content_type", f"Nicht unterstützter Content-Type: {content_type}")


class FetchResult(BaseModel):
    requested_url: str
    final_url: str
    status_code: int
    content_type: str | None
    text: str
    redirect_chain: list[str]
    duration_ms: int


class SafeHttpClient:
    """
    SSRF-geschützter HTTP-Client:
    - Validiert Ziel-Domain und aufgelöste IPs vor jedem Request und Redirect-Hop
    - Begrenzt Redirect-Tiefe, Timeout und maximale Payload-Größe
    """

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_seconds: float = 10.0,
        max_redirects: int = 5,
        max_bytes: int = 2_000_000,
        ip_resolver: IpResolver = default_dns_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._user_agent = user_agent
        self._timeout_seconds = timeout_seconds
        self._max_redirects = max_redirects
        self._max_bytes = max_bytes
        self._ip_resolver = ip_resolver
        self._transport = transport

    async def get_text(
        self,
        url: str,
        *,
        allowed_content_types: tuple[str, ...] = ALLOWED_CONTENT_TYPES,
    ) -> FetchResult:
        start_mono = time.monotonic()
        current_url = url.strip()
        redirect_chain: list[str] = []

        client_kwargs: dict[str, object] = {
            "follow_redirects": False,
            "timeout": self._timeout_seconds,
            "headers": {
                "User-Agent": self._user_agent,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
            },
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:  # type: ignore[arg-type]
            for _hop in range(self._max_redirects + 1):
                try:
                    validate_outbound_url(current_url, ip_resolver=self._ip_resolver)
                except BlockedTargetError as exc:
                    raise FetchError("ssrf_blocked", str(exc)) from exc
                except DnsResolutionError as exc:
                    raise FetchError("dns_error", str(exc)) from exc

                try:
                    async with client.stream("GET", current_url) as response:
                        status_code = response.status_code

                        if status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                raise FetchError(
                                    "invalid_redirect",
                                    f"HTTP {status_code} ohne Location-Header.",
                                )
                            redirect_chain.append(current_url)
                            current_url = urljoin(current_url, location.strip())
                            continue

                        raw_ct = response.headers.get("Content-Type")
                        mime_type = (
                            raw_ct.split(";")[0].strip().lower()
                            if raw_ct
                            else ""
                        )
                        if (
                            status_code < 400
                            and mime_type
                            and mime_type not in allowed_content_types
                        ):
                            raise UnsupportedContentTypeError(mime_type)

                        chunks: list[bytes] = []
                        total_bytes = 0
                        async for chunk in response.aiter_bytes():
                            total_bytes += len(chunk)
                            if total_bytes > self._max_bytes:
                                raise ResponseTooLargeError(self._max_bytes)
                            chunks.append(chunk)

                        raw_bytes = b"".join(chunks)
                        encoding = response.encoding or "utf-8"
                        decoded_text = raw_bytes.decode(encoding, errors="replace").replace("\x00", "")
                        duration_ms = int((time.monotonic() - start_mono) * 1000)

                        return FetchResult(
                            requested_url=url,
                            final_url=current_url,
                            status_code=status_code,
                            content_type=mime_type or None,
                            text=decoded_text,
                            redirect_chain=redirect_chain,
                            duration_ms=max(0, duration_ms),
                        )
                except FetchError:
                    raise
                except httpx.TimeoutException as exc:
                    raise FetchError("timeout", f"Zeitüberschreitung bei {current_url}") from exc
                except httpx.RequestError as exc:
                    raise FetchError(
                        "network_error",
                        f"Verbindungsfehler bei {current_url}: {exc}",
                    ) from exc

        raise TooManyRedirectsError(self._max_redirects)