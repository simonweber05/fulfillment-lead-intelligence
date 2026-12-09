import asyncio
import logging
import os
import signal
import socket
import time

from redis.asyncio import from_url as redis_from_url

from app.api.deps import get_discovery_provider_registry
from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.workers.handlers import JobExecutionContext, RetryableJobError, execute_job
from app.workers.queue import RedisJobQueue

configure_logging(settings.log_level)
logger = logging.getLogger("fli.worker")


async def run_worker_loop(
    *,
    stop_event: asyncio.Event | None = None,
    enable_periodic_dispatch: bool = True,
) -> None:
    shutdown_event = stop_event or asyncio.Event()
    worker_id = f"{socket.gethostname()}-{os.getpid()}"

    redis_client = redis_from_url(settings.redis_url, decode_responses=True)
    queue = RedisJobQueue(redis_client)
    provider_registry = get_discovery_provider_registry()
    ctx = JobExecutionContext(
        session_factory=SessionLocal,
        provider_registry=provider_registry,
        queue=queue,
        max_job_attempts=settings.worker_max_job_attempts,
    )

    last_dispatch_monotonic = 0.0
    logger.info("Worker gestartet: worker_id=%s", worker_id)

    try:
        while not shutdown_event.is_set():
            await queue.record_worker_heartbeat(worker_id, ttl_seconds=30)
            await queue.promote_due_delayed()

            now_mono = time.monotonic()
            if (
                enable_periodic_dispatch
                and settings.worker_scheduler_interval_seconds > 0
                and (now_mono - last_dispatch_monotonic)
                >= settings.worker_scheduler_interval_seconds
            ):
                last_dispatch_monotonic = now_mono
                await queue.enqueue(
                    "discovery.dispatch_due",
                    {"limit": 10, "depth": 10},
                    idempotency_key="scheduler:dispatch_due",
                    max_attempts=1,
                )

            item = await queue.dequeue(timeout_seconds=settings.worker_poll_timeout_seconds)
            if item is None:
                continue

            job, raw_json = item
            logger.info(
                "Job gestartet: job_id=%s type=%s attempt=%s/%s",
                job.job_id,
                job.job_type,
                job.attempt,
                job.max_attempts,
            )
            try:
                result = await execute_job(job, ctx)
            except RetryableJobError as exc:
                next_status = await queue.nack(
                    job,
                    raw_json,
                    error=str(exc),
                    retryable=True,
                    retry_delay_seconds=10 * job.attempt,
                )
                logger.warning(
                    "Job wiederholbar fehlgeschlagen: job_id=%s status=%s error=%s",
                    job.job_id,
                    next_status,
                    exc,
                )
            except Exception as exc:
                next_status = await queue.nack(
                    job,
                    raw_json,
                    error=str(exc),
                    retryable=False,
                )
                logger.exception(
                    "Job dauerhaft fehlgeschlagen: job_id=%s status=%s",
                    job.job_id,
                    next_status,
                )
            else:
                await queue.ack(job, raw_json, result_summary=result)
                logger.info(
                    "Job abgeschlossen: job_id=%s type=%s result=%s",
                    job.job_id,
                    job.job_type,
                    result,
                )
    finally:
        await redis_client.aclose()
        logger.info("Worker sauber beendet: worker_id=%s", worker_id)


def main() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    stop_event = asyncio.Event()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        loop.run_until_complete(run_worker_loop(stop_event=stop_event))
    finally:
        loop.close()


if __name__ == "__main__":
    main()