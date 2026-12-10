from datetime import datetime, timezone
import json
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field
from redis.asyncio import Redis

JobType = Literal[
    "discovery.run_query",
    "discovery.dispatch_due",
    "crawler.crawl_entity",
    "extraction.extract_entity",
    "scoring.score_entity",
    "pipeline.enrich_entity",
]

JobStatus = Literal[
    "queued",
    "running",
    "completed",
    "retrying",
    "dead_letter",
    "cancelled",
]


class JobMessage(BaseModel):
    job_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    job_type: JobType
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None
    attempt: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1, le=10)
    enqueued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str | None = None


class JobRecord(BaseModel):
    job_id: uuid.UUID
    job_type: str
    status: JobStatus
    attempt: int
    max_attempts: int
    enqueued_at: str
    updated_at: str
    payload: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    last_error: str | None = None


class RedisJobQueue:
    """
    Zuverlässige Redis-Warteschlange auf Basis von BLMOVE, Idempotenz-Schlüsseln,
    verzögerter Wiederholung (ZSET) und Dead-Letter-Queue.
    """

    JOB_TTL_SECONDS = 7 * 24 * 3600
    IDEMPOTENCY_TTL_SECONDS = 3600

    def __init__(self, redis_client: Redis, *, namespace: str = "fli") -> None:
        self._redis = redis_client
        self._ns = namespace

    @property
    def pending_key(self) -> str:
        return f"{self._ns}:queue:pending"

    @property
    def processing_key(self) -> str:
        return f"{self._ns}:queue:processing"

    @property
    def delayed_key(self) -> str:
        return f"{self._ns}:queue:delayed"

    @property
    def dead_letter_key(self) -> str:
        return f"{self._ns}:queue:dead"

    def _job_key(self, job_id: uuid.UUID | str) -> str:
        return f"{self._ns}:job:{job_id}"

    def _idempotency_key(self, raw_key: str) -> str:
        return f"{self._ns}:idempotency:{raw_key}"

    def _heartbeat_key(self, worker_id: str) -> str:
        return f"{self._ns}:worker:heartbeat:{worker_id}"

    async def enqueue(
        self,
        job_type: JobType,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
        max_attempts: int = 3,
        correlation_id: str | None = None,
    ) -> tuple[JobRecord, bool]:
        clean_payload = payload or {}
        if idempotency_key:
            idem_redis_key = self._idempotency_key(idempotency_key)
            existing_job_id = await self._redis.get(idem_redis_key)
            if existing_job_id:
                existing_record = await self.get_job(existing_job_id)
                if existing_record is not None and existing_record.status in (
                    "queued",
                    "running",
                    "retrying",
                ):
                    return existing_record, False

        job = JobMessage(
            job_type=job_type,
            payload=clean_payload,
            idempotency_key=idempotency_key,
            attempt=1,
            max_attempts=max_attempts,
            correlation_id=correlation_id,
        )
        now_iso = job.enqueued_at.isoformat()

        if idempotency_key:
            acquired = await self._redis.set(
                self._idempotency_key(idempotency_key),
                str(job.job_id),
                nx=True,
                ex=self.IDEMPOTENCY_TTL_SECONDS,
            )
            if not acquired:
                existing_id = await self._redis.get(self._idempotency_key(idempotency_key))
                if existing_id:
                    existing_rec = await self.get_job(existing_id)
                    if existing_rec is not None:
                        return existing_rec, False

        mapping = {
            "job_id": str(job.job_id),
            "job_type": job.job_type,
            "status": "queued",
            "attempt": str(job.attempt),
            "max_attempts": str(job.max_attempts),
            "enqueued_at": now_iso,
            "updated_at": now_iso,
            "payload": json.dumps(job.payload),
            "result": "",
            "last_error": "",
        }
        job_key = self._job_key(job.job_id)
        await self._redis.hset(job_key, mapping=mapping)
        await self._redis.expire(job_key, self.JOB_TTL_SECONDS)
        await self._redis.lpush(self.pending_key, job.model_dump_json())

        return (
            JobRecord(
                job_id=job.job_id,
                job_type=job.job_type,
                status="queued",
                attempt=job.attempt,
                max_attempts=job.max_attempts,
                enqueued_at=now_iso,
                updated_at=now_iso,
                payload=job.payload,
            ),
            True,
        )

    async def promote_due_delayed(self, *, batch_size: int = 50) -> int:
        now_ts = datetime.now(timezone.utc).timestamp()
        due_items = await self._redis.zrangebyscore(
            self.delayed_key,
            min="-inf",
            max=now_ts,
            start=0,
            num=batch_size,
        )
        promoted = 0
        for raw_item in due_items:
            removed = await self._redis.zrem(self.delayed_key, raw_item)
            if removed:
                await self._redis.lpush(self.pending_key, raw_item)
                promoted += 1
        return promoted

    async def dequeue(self, *, timeout_seconds: int = 2) -> tuple[JobMessage, str] | None:
        raw_json = await self._redis.blmove(
            self.pending_key,
            self.processing_key,
            timeout_seconds,
            src="RIGHT",
            dest="LEFT",
        )
        if raw_json is None:
            return None

        job = JobMessage.model_validate_json(raw_json)
        current_status = await self._redis.hget(self._job_key(job.job_id), "status")
        if current_status == "cancelled":
            await self._redis.lrem(self.processing_key, 1, raw_json)
            return None

        now_iso = datetime.now(timezone.utc).isoformat()
        await self._redis.hset(
            self._job_key(job.job_id),
            mapping={
                "status": "running",
                "attempt": str(job.attempt),
                "updated_at": now_iso,
            },
        )
        return job, raw_json

    async def ack(
        self,
        job: JobMessage,
        raw_json: str,
        *,
        result_summary: dict[str, Any] | None = None,
    ) -> None:
        await self._redis.lrem(self.processing_key, 1, raw_json)
        now_iso = datetime.now(timezone.utc).isoformat()
        await self._redis.hset(
            self._job_key(job.job_id),
            mapping={
                "status": "completed",
                "updated_at": now_iso,
                "result": json.dumps(result_summary or {}),
                "last_error": "",
            },
        )
        if job.idempotency_key:
            await self._redis.delete(self._idempotency_key(job.idempotency_key))

    async def nack(
        self,
        job: JobMessage,
        raw_json: str,
        *,
        error: str,
        retryable: bool,
        retry_delay_seconds: int = 10,
    ) -> JobStatus:
        await self._redis.lrem(self.processing_key, 1, raw_json)
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        if retryable and job.attempt < job.max_attempts:
            next_job = job.model_copy(update={"attempt": job.attempt + 1})
            due_score = now.timestamp() + max(0, retry_delay_seconds)
            await self._redis.zadd(self.delayed_key, {next_job.model_dump_json(): due_score})
            await self._redis.hset(
                self._job_key(job.job_id),
                mapping={
                    "status": "retrying",
                    "attempt": str(next_job.attempt),
                    "updated_at": now_iso,
                    "last_error": error[:1000],
                },
            )
            return "retrying"

        dead_entry = json.dumps(
            {
                "job": job.model_dump(mode="json"),
                "failed_at": now_iso,
                "error": error[:1000],
                "retryable": retryable,
            }
        )
        await self._redis.lpush(self.dead_letter_key, dead_entry)
        await self._redis.hset(
            self._job_key(job.job_id),
            mapping={
                "status": "dead_letter",
                "updated_at": now_iso,
                "last_error": error[:1000],
            },
        )
        if job.idempotency_key:
            await self._redis.delete(self._idempotency_key(job.idempotency_key))
        return "dead_letter"

    async def get_job(self, job_id: uuid.UUID | str) -> JobRecord | None:
        raw = await self._redis.hgetall(self._job_key(job_id))
        if not raw:
            return None

        payload = json.loads(raw["payload"]) if raw.get("payload") else {}
        result = json.loads(raw["result"]) if raw.get("result") else None
        last_error = raw.get("last_error") or None

        return JobRecord(
            job_id=uuid.UUID(raw["job_id"]),
            job_type=raw["job_type"],
            status=raw["status"],  # type: ignore[arg-type]
            attempt=int(raw["attempt"]),
            max_attempts=int(raw["max_attempts"]),
            enqueued_at=raw["enqueued_at"],
            updated_at=raw["updated_at"],
            payload=payload,
            result=result,
            last_error=last_error,
        )

    async def record_worker_heartbeat(
        self,
        worker_id: str,
        *,
        ttl_seconds: int = 30,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        await self._redis.set(self._heartbeat_key(worker_id), now_iso, ex=ttl_seconds)

    async def count_active_workers(self) -> int:
        count = 0
        async for _ in self._redis.scan_iter(match=f"{self._ns}:worker:heartbeat:*"):
            count += 1
        return count

    async def cancel_queued_jobs(
        self,
        *,
        job_types: set[str] | None = None,
        job_ids: set[str] | None = None,
        query_public_ids: set[str] | None = None,
        reason: str = "Manuell abgebrochen",
    ) -> dict[str, Any]:
        """
        Entfernt wartende (pending) und verzögerte (delayed) Jobs atomar aus Redis,
        markiert sie als 'cancelled' und gibt Idempotency-Keys wieder frei.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        cancelled_ids: list[str] = []
        cancelled_pending = 0
        cancelled_delayed = 0

        def _matches(job: JobMessage) -> bool:
            if job_ids is not None and str(job.job_id) not in job_ids:
                return False
            if job_types is not None and job.job_type not in job_types:
                return False
            if query_public_ids is not None:
                raw_qid = job.payload.get("query_public_id")
                if raw_qid is None or str(raw_qid) not in query_public_ids:
                    return False
            return True

        async def _mark_cancelled(job: JobMessage) -> None:
            await self._redis.hset(
                self._job_key(job.job_id),
                mapping={
                    "status": "cancelled",
                    "updated_at": now_iso,
                    "last_error": reason[:1000],
                },
            )
            if job.idempotency_key:
                await self._redis.delete(self._idempotency_key(job.idempotency_key))
            cancelled_ids.append(str(job.job_id))

        pending_items = await self._redis.lrange(self.pending_key, 0, -1)
        for raw_item in pending_items:
            try:
                job = JobMessage.model_validate_json(raw_item)
            except Exception:
                continue
            if not _matches(job):
                continue
            removed = await self._redis.lrem(self.pending_key, 1, raw_item)
            if removed:
                cancelled_pending += 1
                await _mark_cancelled(job)

        delayed_items = await self._redis.zrange(self.delayed_key, 0, -1)
        for raw_item in delayed_items:
            try:
                job = JobMessage.model_validate_json(raw_item)
            except Exception:
                continue
            if not _matches(job):
                continue
            removed = await self._redis.zrem(self.delayed_key, raw_item)
            if removed:
                cancelled_delayed += 1
                await _mark_cancelled(job)

        return {
            "cancelled_count": len(cancelled_ids),
            "cancelled_from_pending": cancelled_pending,
            "cancelled_from_delayed": cancelled_delayed,
            "cancelled_job_ids": cancelled_ids,
        }

    async def cancel_all_queued(
        self,
        *,
        clear_processing: bool = True,
        reason: str = "Pipeline manuell gestoppt",
    ) -> dict[str, Any]:
        """
        Stoppt alle wartenden (pending/delayed) Jobs und bereinigt optional
        verwaiste processing-Einträge, damit der Queue-Banner sofort verschwindet.
        """
        res = await self.cancel_queued_jobs(reason=reason)
        cleared_processing = 0
        if clear_processing:
            now_iso = datetime.now(timezone.utc).isoformat()
            proc_items = await self._redis.lrange(self.processing_key, 0, -1)
            for raw_item in proc_items:
                removed = await self._redis.lrem(self.processing_key, 1, raw_item)
                if removed:
                    cleared_processing += 1
                    try:
                        job = JobMessage.model_validate_json(raw_item)
                        await self._redis.hset(
                            self._job_key(job.job_id),
                            mapping={
                                "status": "cancelled",
                                "updated_at": now_iso,
                                "last_error": reason[:1000],
                            },
                        )
                        if job.idempotency_key:
                            await self._redis.delete(self._idempotency_key(job.idempotency_key))
                        res["cancelled_job_ids"].append(str(job.job_id))
                    except Exception:
                        continue
            res["cancelled_count"] = int(res["cancelled_count"]) + cleared_processing
        res["cleared_processing"] = cleared_processing
        return res

    async def count_queued_by_types(self, job_types: set[str]) -> int:
        count = 0
        for raw_item in await self._redis.lrange(self.pending_key, 0, -1):
            try:
                if JobMessage.model_validate_json(raw_item).job_type in job_types:
                    count += 1
            except Exception:
                continue
        for raw_item in await self._redis.zrange(self.delayed_key, 0, -1):
            try:
                if JobMessage.model_validate_json(raw_item).job_type in job_types:
                    count += 1
            except Exception:
                continue
        return count

    async def reclaim_stale_processing(self) -> int:
        """
        Verschiebt verwaiste Jobs aus `processing` zurück nach `pending`
        (z. B. nach einem Worker-Neustart), damit keine Jobs hängen bleiben.
        """
        reclaimed = 0
        proc_items = await self._redis.lrange(self.processing_key, 0, -1)
        for raw_item in proc_items:
            removed = await self._redis.lrem(self.processing_key, 1, raw_item)
            if not removed:
                continue
            try:
                job = JobMessage.model_validate_json(raw_item)
                if job.job_type == "discovery.dispatch_due":
                    if job.idempotency_key:
                        await self._redis.delete(self._idempotency_key(job.idempotency_key))
                    continue
                await self._redis.lpush(self.pending_key, raw_item)
                await self._redis.hset(
                    self._job_key(job.job_id),
                    mapping={
                        "status": "queued",
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
                reclaimed += 1
            except Exception:
                continue
        return reclaimed

    async def queue_metrics(self) -> dict[str, int]:
        pending_discovery = await self.count_queued_by_types({"discovery.run_query"})
        return {
            "pending": int(await self._redis.llen(self.pending_key)),
            "pending_discovery": pending_discovery,
            "processing": int(await self._redis.llen(self.processing_key)),
            "delayed": int(await self._redis.zcard(self.delayed_key)),
            "dead_letter": int(await self._redis.llen(self.dead_letter_key)),
            "active_workers": await self.count_active_workers(),
        }