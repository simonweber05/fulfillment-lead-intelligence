import asyncio
import logging
import os
import signal
import socket
import time

from redis.asyncio import from_url as redis_from_url

from app.api.deps import build_discovery_provider_registry
from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import SessionLocal
from app.workers.handlers import JobExecutionContext, RetryableJobError, execute_job
from app.workers.queue import JobMessage, RedisJobQueue

configure_logging(settings.log_level)
logger = logging.getLogger("fli.worker")


async def _process_job(
    job: JobMessage,
    raw_json: str,
    ctx: JobExecutionContext,
) -> None:
    logger.info(
        "Job gestartet: job_id=%s type=%s attempt=%s/%s",
        job.job_id,
        job.job_type,
        job.attempt,
        job.max_attempts,
    )
    try:
        result = await asyncio.wait_for(execute_job(job, ctx), timeout=120.0)
    except TimeoutError:
        next_status = await ctx.queue.nack(
            job,
            raw_json,
            error="Job-Timeout nach 120 Sekunden überschritten",
            retryable=True,
            retry_delay_seconds=15 * job.attempt,
        )
        logger.warning(
            "Job Timeout: job_id=%s type=%s status=%s",
            job.job_id,
            job.job_type,
            next_status,
        )
    except RetryableJobError as exc:
        next_status = await ctx.queue.nack(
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
        next_status = await ctx.queue.nack(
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
        await ctx.queue.ack(job, raw_json, result_summary=result)
        logger.info(
            "Job abgeschlossen: job_id=%s type=%s result=%s",
            job.job_id,
            job.job_type,
            result,
        )


async def _heartbeat_loop(
    queue: RedisJobQueue,
    worker_id: str,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            await queue.record_worker_heartbeat(worker_id, ttl_seconds=90)
        except Exception:
            logger.exception("Worker-Heartbeat fehlgeschlagen: worker_id=%s", worker_id)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=10.0)
        except TimeoutError:
            continue


async def run_worker_loop(
    *,
    stop_event: asyncio.Event | None = None,
    enable_periodic_dispatch: bool = False,
    concurrency: int | None = None,
) -> None:
    shutdown_event = stop_event or asyncio.Event()
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    max_concurrency = max(1, concurrency or settings.worker_concurrency)

    redis_client = redis_from_url(settings.redis_url, decode_responses=True)
    queue = RedisJobQueue(redis_client)
    provider_registry = build_discovery_provider_registry()
    ctx = JobExecutionContext(
        session_factory=SessionLocal,
        provider_registry=provider_registry,
        queue=queue,
        max_job_attempts=settings.worker_max_job_attempts,
    )

    last_dispatch_monotonic = 0.0
    active_tasks: set[asyncio.Task[None]] = set()

    if await queue.count_active_workers() == 0:
        reclaimed = await queue.reclaim_stale_processing()
        if reclaimed > 0:
            logger.info("Verwaiste processing-Jobs zurück in Queue verschoben: count=%s", reclaimed)
        await queue.cancel_queued_jobs(
            job_types={"discovery.dispatch_due"},
            reason="Automatischer Scheduler-Job bereinigt",
        )

    heartbeat_task = asyncio.create_task(_heartbeat_loop(queue, worker_id, shutdown_event))

    logger.info(
        "Worker gestartet: worker_id=%s concurrency=%s",
        worker_id,
        max_concurrency,
    )

    try:
        while not shutdown_event.is_set():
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

            if len(active_tasks) >= max_concurrency:
                _done, active_tasks = await asyncio.wait(
                    active_tasks,
                    timeout=0.5,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                continue

            item = await queue.dequeue(timeout_seconds=settings.worker_poll_timeout_seconds)
            if item is None:
                continue

            job, raw_json = item
            task = asyncio.create_task(_process_job(job, raw_json, ctx))
            active_tasks.add(task)
            task.add_done_callback(active_tasks.discard)
    finally:
        if active_tasks:
            logger.info("Warte auf %s laufende Jobs vor Shutdown...", len(active_tasks))
            await asyncio.gather(*active_tasks, return_exceptions=True)
        shutdown_event.set()
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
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
