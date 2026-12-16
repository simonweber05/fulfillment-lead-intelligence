import math
import time
import uuid

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.auth.rate_limit import SlidingWindowRateLimiter


class DistributedRateLimiter:
    """
    Verteilter Sliding-Window-Rate-Limiter über Redis Sorted Sets (containerübergreifend),
    mit automatischem In-Memory-Fallback falls Redis in isolierten Tests nicht erreichbar ist.
    """

    def __init__(self, *, prefix: str = "fli:saas:rl") -> None:
        self._prefix = prefix
        self._fallback = SlidingWindowRateLimiter()

    async def check(
        self,
        redis_client: Redis | None,
        bucket: str,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
    ) -> int | None:
        if redis_client is None:
            return self._fallback.check(
                bucket,
                key,
                max_requests=max_requests,
                window_seconds=window_seconds,
            )

        now = time.time()
        cutoff = now - float(window_seconds)
        redis_key = f"{self._prefix}:{bucket}:{key}"

        try:
            pipe = redis_client.pipeline(transaction=True)
            pipe.zremrangebyscore(redis_key, "-inf", cutoff)
            pipe.zcard(redis_key)
            pipe.zrange(redis_key, 0, 0, withscores=True)
            _, current_count, oldest_entries = await pipe.execute()

            if int(current_count) >= max_requests:
                oldest_ts = (
                    float(oldest_entries[0][1])
                    if oldest_entries
                    else now
                )
                return max(1, math.ceil(oldest_ts + float(window_seconds) - now))

            add_pipe = redis_client.pipeline(transaction=True)
            add_pipe.zadd(redis_key, {f"{now}:{uuid.uuid4().hex[:8]}": now})
            add_pipe.expire(redis_key, window_seconds + 5)
            await add_pipe.execute()
            return None
        except RedisError:
            return self._fallback.check(
                bucket,
                key,
                max_requests=max_requests,
                window_seconds=window_seconds,
            )

    def reset_fallback(self) -> None:
        self._fallback.reset()


saas_rate_limiter = DistributedRateLimiter()
