import asyncio
import sys

from redis.asyncio import from_url as redis_from_url

from app.core.config import settings
from app.workers.queue import RedisJobQueue


async def _check() -> int:
    client = redis_from_url(settings.redis_url, decode_responses=True)
    try:
        pong = await client.ping()
        if not pong:
            return 1
        queue = RedisJobQueue(client)
        workers = await queue.count_active_workers()
        return 0 if workers >= 1 else 1
    except Exception:
        return 1
    finally:
        await client.aclose()


def main() -> None:
    sys.exit(asyncio.run(_check()))


if __name__ == "__main__":
    main()