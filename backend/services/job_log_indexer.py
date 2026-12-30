"""Index completed Ansible job logs and a current fleet snapshot in Milvus.

The database remains the source of truth.  Milvus contains a derived, redacted
search index used by the NeMo Agent Toolkit chat workflow.  Writes are
idempotent so startup reconciliation can recover jobs missed while Milvus or
the embedding endpoint was unavailable.
"""

from __future__ import annotations

import json
import asyncio
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sqlalchemy.orm import defer
from nat.embedding_response import validate_embeddings

from backend.config import settings
from backend.database import SessionLocal
from backend.models import Host, Job
from backend.services.execution_state import TERMINAL_STATUSES

logger = logging.getLogger(__name__)

COLLECTION_NAME = "fleet_job_logs"
COLLECTION_ALIAS = "fleet_job_logs_indexer"
SNAPSHOT_JOB_ID = "__fleet_snapshot__"
EMBED_BATCH_SIZE = 16
MAX_CHUNK_CHARS = 3_500
MAX_INDEXED_LOG_CHARS = 200_000
RECENT_JOB_COUNT = 20
INDEX_LOOKUP_BATCH_SIZE = 500

_INDEX_LOCK = threading.Lock()
# Slow embedding/index writes must not occupy the shared executor used by SSH
# jobs and API streams. Index writes are serialized already.
_INDEX_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job-log-index")
_RECONCILE_LOCK = threading.Lock()
_reconcile_thread: threading.Thread | None = None

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_BEARER_RE = re.compile(r'''(?i)(authorization["']?\s*[:=]\s*["']?bearer\s+)[^\s,"';}]+''')
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b(?:[\w-]*[_-])?(?:password|passwd|passphrase|secret(?:[_-]?key)?|token|"
    r"api[_-]?key|private[_-]?key|(?:become|ssh|sudo)[_-]?pass)\b[\"']?\s*[:=]\s*)"
    r'''("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}]+)'''
)


@dataclass(frozen=True)
class IndexDocument:
    document_id: str
    source: str
    heading: str
    text: str
    job_id: str
    status: str
    finished_at: str


async def index_completed_job(job_id: str) -> bool:
    return await asyncio.get_running_loop().run_in_executor(_INDEX_EXECUTOR, ingest_completed_job, job_id)


def ingest_completed_job(job_id: str) -> bool:
    """Index one terminal job and refresh the latest-per-host fleet snapshot.

    Returns False when indexing is not configured or the job is not terminal.
    Operational failures raise so the caller can log them without changing the
    already-recorded Ansible outcome.
    """
    if not _embedding_api_configured():
        logger.info("Skipping job-log indexing because no embedding API is configured")
        return False

    with _INDEX_LOCK:
        # Build the snapshot while holding the write lock so concurrently
        # finishing jobs cannot overwrite a newer snapshot with stale data.
        db = SessionLocal()
        try:
            job = db.query(Job).filter(Job.job_id == job_id).first()
            if not job or job.status not in TERMINAL_STATUSES:
                return False
            documents = build_job_documents(job) + build_fleet_snapshot_documents(db)
        finally:
            db.close()
        _index_documents(documents)
    return True


def start_reconcile() -> bool:
    """Start a best-effort background backfill of terminal jobs missing in Milvus."""
    global _reconcile_thread
    if not _embedding_api_configured():
        return False
    with _RECONCILE_LOCK:
        if _reconcile_thread and _reconcile_thread.is_alive():
            return False
        _reconcile_thread = threading.Thread(
            target=_reconcile_with_retry,
            daemon=True,
            name="job-log-reconcile",
        )
        _reconcile_thread.start()
    return True


def reconcile_terminal_jobs() -> int:
    """Backfill terminal database jobs that do not yet exist in the index."""
    if not _embedding_api_configured():
        return 0

    with _INDEX_LOCK:
        with SessionLocal() as db:
            # Materialize only identifiers. Close SQLite before network calls.
            terminal = (
                db.query(Job.job_id)
                .filter(Job.status.in_(TERMINAL_STATUSES))
                .order_by(Job.finished_at.asc(), Job.created_at.asc())
            )
            job_ids = [job_id for (job_id,) in terminal]

        indexed = _indexed_job_ids(job_ids)
        missing = [job_id for job_id in job_ids if job_id not in indexed]
        for job_id in missing:
            with SessionLocal() as db:
                job = db.query(Job).options(defer(Job.extra_vars)).filter(Job.job_id == job_id).one()
                documents = build_job_documents(job)
            _index_documents(documents)
        with SessionLocal() as db:
            snapshot = build_fleet_snapshot_documents(db)
        _index_documents(snapshot)
    return len(missing)


def _chunk_id(job_id: str, index: int) -> str:
    return f"job-{job_id}-{index:04d}"


def build_job_documents(job: Job) -> list[IndexDocument]:
    """Convert a completed job into bounded, retrieval-friendly log chunks."""
    finished_at = _format_datetime(job.finished_at or job.created_at)
    status = job.status or "unknown"
    targets = job.target_hosts or "none recorded"
    metadata = "\n".join(
        [
            "Document type: completed Fleet Manager operation log",
            f"Job ID: {job.job_id}",
            f"Terminal status: {status}",
            f"Playbook: {job.playbook}",
            f"Target hosts: {targets}",
            f"Started at (UTC): {_format_datetime(job.started_at)}",
            f"Finished at (UTC): {finished_at}",
            f"Duration seconds: {job.duration_seconds if job.duration_seconds is not None else 'unknown'}",
            f"Triggered by: {job.triggered_by or 'unknown'}",
            f"Error summary: {_one_line(job.error_summary or 'none', 2_000)}",
            "Per-device outcomes:\n" + _bounded_field(_sanitize_text(json.dumps(job.device_results)), 2_000),
            f"Ansible recap:\n{_bounded_field(_sanitize_text(job.recap or 'not available'), 6_000)}",
        ]
    )
    output = _bounded_log(
        _sanitize_text(job.output_log or "No Ansible output was captured.")
    )
    chunks = _chunk_text(output)
    total = len(chunks)
    source = f"Fleet job {job.job_id}"
    documents = []
    for index, chunk in enumerate(chunks, start=1):
        text = f"{metadata}\n\nLog chunk {index} of {total}:\n{chunk}"
        documents.append(
            IndexDocument(
                document_id=_chunk_id(job.job_id, index),
                source=source,
                heading=f"{status.upper()} {job.playbook} on {targets} ({index}/{total})",
                text=text,
                job_id=job.job_id,
                status=status,
                finished_at=finished_at,
            )
        )
    return documents


def build_fleet_snapshot_documents(db) -> list[IndexDocument]:
    """Build a deterministic summary of the newest completed job per host."""
    hosts = db.query(Host.hostname, Host.status, Host.last_seen, Host.reboot_required).order_by(Host.hostname).all()
    # Scan narrow rows until we have the recent list and every host. An
    # unscanned host may require looking all the way back through history.
    latest_ids: dict[str, int] = {}
    recent_ids: list[int] = []
    registered = {host.hostname for host in hosts}
    history = (
        db.query(Job.id, Job.target_hosts)
        .filter(Job.status.in_(TERMINAL_STATUSES))
        .order_by(Job.finished_at.desc(), Job.created_at.desc(), Job.id.desc())
        .yield_per(128)
    )
    for row_id, targets in history:
        if len(recent_ids) < RECENT_JOB_COUNT:
            recent_ids.append(row_id)
        for hostname in _target_hostnames(targets):
            if hostname in registered:
                latest_ids.setdefault(hostname, row_id)
        if len(latest_ids) == len(hosts) and len(recent_ids) == RECENT_JOB_COUNT:
            break

    selected = set(recent_ids).union(latest_ids.values())
    jobs = {
        job.id: job
        for job in db.query(Job)
        .options(defer(Job.output_log), defer(Job.extra_vars))
        .filter(Job.id.in_(selected))
    }
    latest_by_host = {name: jobs[row_id] for name, row_id in latest_ids.items()}

    counts = {status: 0 for status in ("success", "failed", "unknown")}
    outcome_hosts: dict[str, list[str]] = {}
    outcomes_by_job: dict[str, dict[str, dict]] = {}
    no_job_count = 0
    no_job_hosts = []
    host_lines = []
    for host in hosts:
        job = latest_by_host.get(host.hostname)
        if not job:
            no_job_count += 1
            no_job_hosts.append(host.hostname)
            host_lines.append(
                f"- {host.hostname}: no completed job; recorded host state={host.status or 'unknown'}; "
                f"last seen={_format_datetime(host.last_seen)}; reboot required={bool(host.reboot_required)}"
            )
            continue
        if job.job_id not in outcomes_by_job:
            outcomes_by_job[job.job_id] = {item["hostname"]: item for item in job.device_results if "hostname" in item}
        outcome = outcomes_by_job[job.job_id].get(host.hostname, {})
        status = outcome.get("status") or "unknown"
        counts[status] = counts.get(status, 0) + 1
        outcome_hosts.setdefault(status, []).append(host.hostname)
        detail = _one_line(
            outcome.get("detail") or (
                "no per-device detail recorded" if outcome else "per-device outcome not recorded; inspect the job and recap"
            ), 500
        )
        host_lines.append(
            f"- {host.hostname}: latest job={job.status}; device outcome={status}; playbook={job.playbook}; "
            f"job_id={job.job_id}; finished={_format_datetime(job.finished_at or job.created_at)}; "
            f"recorded host state={host.status or 'unknown'}; last seen={_format_datetime(host.last_seen)}; "
            f"reboot required={bool(host.reboot_required)}; detail={detail}"
        )

    recent_lines = []
    for row_id in recent_ids:
        job = jobs[row_id]
        detail = _one_line(
            job.error_summary or job.recap or "no error or recap recorded", 700
        )
        recent_lines.append(
            f"- {_format_datetime(job.finished_at or job.created_at)} | {job.status} | {job.playbook} | "
            f"targets={job.target_hosts or 'none recorded'} | job_id={job.job_id} | {detail}"
        )

    generated_at = datetime.now(timezone.utc).isoformat()
    summary = "\n".join(
        [
            "Document type: current Fleet Manager device operation snapshot",
            f"Snapshot generated at (UTC): {generated_at}",
            (
                "Interpretation: For each registered host, the latest completed job that targeted that host is "
                "shown with its recorded per-device outcome. The overall job status can differ from that device's "
                "outcome. Missing per-device outcomes are unknown, not inferred from the job status. "
                "This is job outcome evidence, not a live health probe. Prefer newer timestamps over older log chunks."
            ),
            f"Registered hosts: {len(hosts)}",
            "Latest recorded per-device outcomes: " + ", ".join(
                f"{status}={counts[status]}" for status in sorted(counts)
            ) + f", no completed job={no_job_count}",
            *(f"Hosts whose latest device outcome was {status}: {_host_list(outcome_hosts[status])}"
              for status in sorted(outcome_hosts) if status != "success"),
            f"Hosts with no completed job: {_host_list(no_job_hosts)}",
            "",
            "Latest completed job per registered host:",
            *(host_lines or ["- No registered hosts."]),
            "",
            f"Most recent {len(recent_ids)} completed jobs:",
            *(recent_lines or ["- No completed jobs."]),
        ]
    )

    chunks = _chunk_text(summary)
    total = len(chunks)
    return [
        IndexDocument(
            document_id=f"fleet-snapshot-{index:04d}",
            source="Current fleet job status",
            heading=f"Latest completed jobs by host ({index}/{total})",
            text=chunk,
            job_id=SNAPSHOT_JOB_ID,
            status="snapshot",
            finished_at=generated_at,
        )
        for index, chunk in enumerate(chunks, start=1)
    ]


def _index_documents(documents: list[IndexDocument]) -> None:
    if not documents:
        return
    vectors = _embed_texts([document.text for document in documents])
    if not vectors:
        raise RuntimeError("Embedding endpoint returned no vectors for job logs")
    collection = _get_or_create_collection(len(vectors[0]))

    # A snapshot can change its chunk count, so remove all prior snapshot rows.
    # Normal job IDs and chunk IDs are immutable and safe to upsert directly.
    if any(document.job_id == SNAPSHOT_JOB_ID for document in documents):
        collection.delete(expr=f'job_id == "{SNAPSHOT_JOB_ID}"')

    data = [
        [document.document_id for document in documents],
        [_utf8_prefix(document.source, 256) for document in documents],
        [_utf8_prefix(document.heading, 512) for document in documents],
        [_utf8_prefix(document.text, 16_384) for document in documents],
        [document.job_id[:64] for document in documents],
        [document.status[:32] for document in documents],
        [document.finished_at[:64] for document in documents],
        vectors,
    ]
    # Writes are searchable in growing segments. Forcing a flush here
    # creates a tiny sealed segment for every job, even during backfill.
    collection.upsert(data)


def _indexed_job_ids(job_ids: list[str]) -> set[str]:
    # A failed read is not an empty index. Let the reconciliation retry
    # inspect it again before paying to re-embed the entire history.
    from pymilvus import Collection, connections, utility

    _connect(connections)
    if not utility.has_collection(COLLECTION_NAME, using=COLLECTION_ALIAS):
        return set()
    collection = Collection(COLLECTION_NAME, using=COLLECTION_ALIAS)
    collection.load()
    vector_field = next(
        field for field in collection.schema.fields if field.name == "vector"
    )
    existing_dim = int(vector_field.params["dim"])
    if settings.embed_dim and existing_dim != settings.embed_dim:
        return set()
    # Each job is upserted in one request with deterministic chunk IDs.
    # Probe just the first primary key per job, including unsealed writes.
    indexed = set()
    for start in range(0, len(job_ids), INDEX_LOOKUP_BATCH_SIZE):
        batch = job_ids[start : start + INDEX_LOOKUP_BATCH_SIZE]
        keys = [_chunk_id(job_id, 1) for job_id in batch]
        rows = collection.query(
            expr=f"id in {json.dumps(keys)}",
            output_fields=["job_id"],
            consistency_level="Strong",
        )
        indexed.update(row["job_id"] for row in rows)
    return indexed


def _get_or_create_collection(embed_dim: int):
    from pymilvus import (
        Collection,
        CollectionSchema,
        DataType,
        FieldSchema,
        connections,
        utility,
    )

    _connect(connections)
    if utility.has_collection(COLLECTION_NAME, using=COLLECTION_ALIAS):
        collection = Collection(COLLECTION_NAME, using=COLLECTION_ALIAS)
        vector_field = next(
            field for field in collection.schema.fields if field.name == "vector"
        )
        existing_dim = int(vector_field.params["dim"])
        if existing_dim != embed_dim:
            # This index is fully derived from the database and can be rebuilt.
            logger.warning(
                "Recreating %s because embedding dimension changed from %s to %s",
                COLLECTION_NAME,
                existing_dim,
                embed_dim,
            )
            utility.drop_collection(COLLECTION_NAME, using=COLLECTION_ALIAS)
        else:
            collection.load()
            return collection

    fields = [
        FieldSchema(name="id", dtype=DataType.VARCHAR, max_length=128, is_primary=True),
        FieldSchema(name="source", dtype=DataType.VARCHAR, max_length=256),
        FieldSchema(name="heading", dtype=DataType.VARCHAR, max_length=512),
        FieldSchema(name="text", dtype=DataType.VARCHAR, max_length=16_384),
        FieldSchema(name="job_id", dtype=DataType.VARCHAR, max_length=64),
        FieldSchema(name="status", dtype=DataType.VARCHAR, max_length=32),
        FieldSchema(name="finished_at", dtype=DataType.VARCHAR, max_length=64),
        FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=embed_dim),
    ]
    schema = CollectionSchema(
        fields, description="Redacted Fleet Manager completed operation logs"
    )
    collection = Collection(COLLECTION_NAME, schema, using=COLLECTION_ALIAS)
    collection.create_index(
        field_name="vector",
        index_params={
            "index_type": "IVF_FLAT",
            "metric_type": "L2",
            "params": {"nlist": 64},
        },
    )
    collection.load()
    return collection


def _connect(connections) -> None:
    if not connections.has_connection(COLLECTION_ALIAS):
        connections.connect(alias=COLLECTION_ALIAS, uri=settings.milvus_uri, timeout=5)


def _embed_texts(texts: list[str]) -> list[list[float]]:
    all_vectors: list[list[float]] = []
    api_key = settings.embed_api_key or settings.ai_helper_api_key
    base_url = settings.embed_base_url or settings.ai_helper_base_url
    dimension = settings.embed_dim
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        request = urllib.request.Request(
            base_url.rstrip("/") + "/embeddings",
            data=json.dumps(
                {
                    "model": settings.embed_model,
                    "input": batch,
                    "encoding_format": "float",
                    "input_type": "passage",
                }
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                result = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:1_000]
            raise RuntimeError(
                f"Job-log embedding request failed ({exc.code}): {body}"
            ) from exc
        vectors = validate_embeddings(result, len(batch), dimension)
        dimension = len(vectors[0])
        all_vectors.extend(vectors)
    return all_vectors


def _utf8_prefix(value: str, max_bytes: int) -> str:
    return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _embedding_api_configured() -> bool:
    return bool(
        settings.embed_model
        and (settings.embed_api_key or settings.ai_helper_api_key)
        and (settings.embed_base_url or settings.ai_helper_base_url)
    )


def _reconcile_with_retry() -> None:
    delays = (0, 5, 20, 60)
    for attempt, delay in enumerate(delays, start=1):
        if delay:
            time.sleep(delay)
        try:
            count = reconcile_terminal_jobs()
            logger.info("Job-log index reconciliation added %s missing jobs", count)
            return
        except Exception:
            logger.warning(
                "Job-log index reconciliation attempt %s/%s failed",
                attempt,
                len(delays),
                exc_info=True,
            )


def _chunk_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    text = text.strip()
    if not text:
        return ["No content recorded."]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines():
        segments = [
            line[index : index + max_chars] for index in range(0, len(line), max_chars)
        ] or [""]
        for segment in segments:
            candidate = f"{current}\n{segment}" if current else segment
            if current and len(candidate) > max_chars:
                chunks.append(current.strip())
                current = segment
            else:
                current = candidate
    if current.strip():
        chunks.append(current.strip())
    return chunks or ["No content recorded."]


def _bounded_log(text: str) -> str:
    if len(text) <= MAX_INDEXED_LOG_CHARS:
        return text
    head_chars = MAX_INDEXED_LOG_CHARS * 2 // 5
    tail_chars = MAX_INDEXED_LOG_CHARS - head_chars
    omitted = len(text) - MAX_INDEXED_LOG_CHARS
    return (
        text[:head_chars]
        + f"\n\n[... {omitted} log characters omitted from the retrieval index; full log remains in job history ...]\n\n"
        + text[-tail_chars:]
    )


def _sanitize_text(value: str) -> str:
    value = _PRIVATE_KEY_RE.sub("***REDACTED PRIVATE KEY***", value)
    value = _BEARER_RE.sub(r"\1***REDACTED***", value)
    return _SECRET_ASSIGNMENT_RE.sub(r"\1***REDACTED***", value)


def _target_hostnames(target_hosts: str | None) -> list[str]:
    return [
        hostname.strip()
        for hostname in (target_hosts or "").split(",")
        if hostname.strip()
    ]


def _format_datetime(value: datetime | None) -> str:
    if value is None:
        return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _one_line(value: str, max_chars: int) -> str:
    compact = " ".join(_sanitize_text(value).split())
    if len(compact) <= max_chars:
        return compact
    return compact[: max_chars - 3] + "..."


def _host_list(hostnames: list[str]) -> str:
    return ", ".join(hostnames) if hostnames else "none"


def _bounded_field(value: str, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    head_chars = max_chars // 3
    tail_chars = max_chars - head_chars
    return value[:head_chars] + "\n[... field truncated ...]\n" + value[-tail_chars:]
