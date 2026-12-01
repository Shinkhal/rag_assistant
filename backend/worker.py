"""Durable PostgreSQL-backed ingestion worker; expired leases are recovered."""
import logging
import time
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from sqlalchemy import or_, and_
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from backend.config import get_settings
from backend.database import session_factory
from backend.models import IngestionJob, WorkerHeartbeat
from backend.services.ingestion import ingest
from backend.services import storage

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def heartbeat_session_factory():
    """Use a separate short-lived connection so heartbeats never block ingestion."""
    engine = create_engine(get_settings().database_url, poolclass=NullPool, pool_pre_ping=True)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def heartbeat(current_job_id=None):
    """Record that this worker process is alive and what it is processing."""
    factory = heartbeat_session_factory()
    with factory() as db:
        row = db.get(WorkerHeartbeat, 1)
        if row is None:
            row = WorkerHeartbeat(id=1)
            db.add(row)
        row.last_seen = datetime.now(timezone.utc)
        row.current_job_id = current_job_id
        db.commit()


def touch_job(job_id, attempt):
    """Renew the lease while a long embedding operation is in progress."""
    now = datetime.now(timezone.utc)
    factory = heartbeat_session_factory()
    with factory() as db:
        job = db.query(IngestionJob).filter_by(
            id=job_id, attempts=attempt, status="processing"
        ).first()
        if job:
            job.lease_until = now + timedelta(minutes=60)
            row = db.get(WorkerHeartbeat, 1)
            if row is None:
                row = WorkerHeartbeat(id=1)
                db.add(row)
            row.last_seen = now
            row.current_job_id = job_id
            db.commit()

def process_one() -> bool:
    heartbeat()
    now = datetime.now(timezone.utc)
    factory = session_factory()
    with factory() as db:
        job = db.query(IngestionJob).filter(
            or_(IngestionJob.status == "pending",
                and_(IngestionJob.status == "processing", IngestionJob.lease_until < now))
        ).order_by(IngestionJob.id).with_for_update(skip_locked=True).first()
        if not job:
            return False
        if job.attempts >= 3:
            job.status, job.payload, job.error = "failed", None, "Retry limit reached"
            db.commit()
            return True
        job.status = "processing"
        job.attempts += 1
        job.lease_until = now + timedelta(minutes=60)
        job_id, attempt, data, storage_key, filename, user_id = (
            job.id, job.attempts, job.payload, job.storage_key, job.filename, job.user_id
        )
        if user_id is None:
            job.status, job.payload = "failed", None
            job.error = "Document owner is unavailable; upload the document again"
            job.lease_until = None
            db.commit()
            return True
        db.commit()
    heartbeat(job_id)
    try:
        if storage_key:
            data = storage.download(storage_key)
        if not data:
            raise ValueError("The original document is unavailable in cloud storage")
        with factory() as db:
            document_id, count, duplicate = ingest(
                db, data, filename, user_id,
                on_batch=lambda *_: touch_job(job_id, attempt),
                storage_key=storage_key,
            )
        if duplicate and storage_key:
            try:
                storage.delete(storage_key)
            except Exception:
                logger.warning("Could not remove duplicate cloud upload for job %s", job_id, exc_info=True)
        with factory() as db:
            job = db.query(IngestionJob).filter_by(id=job_id, attempts=attempt, status="processing").first()
            if job:
                job.status, job.payload, job.document_id, job.chunk_count = "completed", None, document_id, count
                job.error, job.storage_key = None, None
                job.lease_until = None
                db.commit()
        heartbeat()
    except Exception as exc:
        logger.exception("Ingestion job %s failed", job_id)
        with factory() as db:
            job = db.query(IngestionJob).filter_by(id=job_id, attempts=attempt, status="processing").first()
            if job:
                final = isinstance(exc, ValueError) or attempt >= 3
                job.status = "failed" if final else "pending"
                job.error = str(exc) if isinstance(exc, ValueError) else "Document ingestion failed"
                if final:
                    job.payload = None
                job.lease_until = None
                db.commit()
        heartbeat()
    return True

def main():
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            if not process_one():
                time.sleep(2)
        except Exception:
            logger.exception("Worker unavailable; retrying")
            time.sleep(5)

if __name__ == "__main__":
    main()
