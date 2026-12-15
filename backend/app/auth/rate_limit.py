from collections import defaultdict, deque
import math
import threading
import time


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(
        self,
        bucket: str,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
    ) -> int | None:
        """
        Prüft das Sliding-Window-Limit. Gibt None zurück, wenn erlaubt,
        oder die verbleibenden Sekunden (Retry-After), wenn blockiert.
        """
        composite_key = f"{bucket}:{key}"
        now = time.monotonic()
        cutoff = now - float(window_seconds)

        with self._lock:
            q = self._hits[composite_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_requests:
                retry_after = max(1, math.ceil(q[0] + float(window_seconds) - now))
                return retry_after
            q.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_rate_limiter = SlidingWindowRateLimiter()
