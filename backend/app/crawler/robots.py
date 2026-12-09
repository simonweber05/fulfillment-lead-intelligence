from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from app.crawler.safe_client import DEFAULT_USER_AGENT, FetchError, SafeHttpClient


class RobotsPolicyChecker:
    """
    Prüft Crawling-Erlaubnis anhand von /robots.txt über den SafeHttpClient.
    """

    def __init__(
        self,
        client: SafeHttpClient,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._client = client
        self._user_agent = user_agent
        self._cache: dict[str, RobotFileParser | None] = {}

    async def is_allowed(self, target_url: str) -> bool:
        parsed = urlparse(target_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"

        if origin not in self._cache:
            robots_url = f"{origin}/robots.txt"
            try:
                res = await self._client.get_text(
                    robots_url,
                    allowed_content_types=("text/plain", "text/html"),
                )
            except FetchError as exc:
                if exc.code == "ssrf_blocked":
                    return False
                # Nicht erreichbare robots.txt -> konservativ als erlaubt werten,
                # eigentlicher Seiten-Fetch prüft Erreichbarkeit direkt.
                self._cache[origin] = None
            else:
                if res.status_code == 200 and res.text.strip():
                    parser = RobotFileParser()
                    parser.parse(res.text.splitlines())
                    self._cache[origin] = parser
                elif 500 <= res.status_code <= 599:
                    # RFC 9309: Temporärer Serverfehler bei robots.txt -> Crawl pausieren
                    return False
                else:
                    # 404 / 4xx -> keine Einschränkung
                    self._cache[origin] = None

        cached_parser = self._cache.get(origin)
        if cached_parser is None:
            return True
        return cached_parser.can_fetch(self._user_agent, target_url)