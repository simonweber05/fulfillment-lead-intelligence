from fastapi import APIRouter, Depends, Response, status
from redis.asyncio import Redis
from sqlalchemy import text

from app.api.deps import get_redis_client
from app.db.session import SessionLocal
from app.workers.queue import RedisJobQueue

router = APIRouter(prefix="/health", tags=["health"])


def check_database_ready() -> bool:
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@router.get("/live")
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/ready")
def readiness(response: Response) -> dict[str, str]:
    if not check_database_ready():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "database": "unreachable"}

    return {"status": "ready", "database": "ok"}


@router.get("/worker")
async def worker_health(
    response: Response,
    redis_client: Redis = Depends(get_redis_client),
) -> dict[str, object]:
    try:
        await redis_client.ping()
        queue = RedisJobQueue(redis_client)
        metrics = await queue.queue_metrics()
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "redis": "unreachable", "active_workers": 0}

    if metrics["active_workers"] < 1:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "degraded", "redis": "ok", **metrics}

    return {"status": "ready", "redis": "ok", **metrics}