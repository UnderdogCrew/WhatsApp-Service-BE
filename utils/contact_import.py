"""
Large contact (CSV) import pipeline.

Flow
----
1. API (`contacts/import`) streams the uploaded CSV to disk, validates the
   header and creates a job document in `contact_import_jobs`.
2. Small files are processed inline (same request); large files are queued
   and the API returns 202 with a `job_id` immediately.
3. `process_contact_imports.py` (pm2 worker) claims queued jobs from MongoDB
   (Redis is only used as a wake-up signal) and processes them.
4. Rows are read as a stream and written with `bulk_write` in batches of
   BATCH_SIZE upserts, so 2 lakh rows = ~200 round trips instead of ~4 lakh.
5. Progress is checkpointed after every batch; a crashed / restarted job
   resumes from the last checkpoint (upserts are idempotent anyway).
6. Clients poll `contacts/import/<job_id>` for progress and errors.
"""
import csv
import io
import os
import socket
import threading
import traceback
import uuid
from datetime import datetime, timedelta, timezone

from bson.objectid import ObjectId
from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import BulkWriteError, OperationFailure

from UnderdogCrew import settings
from utils.database import MongoDB

JOBS_COLLECTION = "contact_import_jobs"
CUSTOMERS_COLLECTION = "customers"

# Redis list used only to wake the worker up instantly; MongoDB is the queue.
IMPORT_WAKEUP_QUEUE = "whatsapp:contact_import_wakeup"

BATCH_SIZE = int(os.getenv("CONTACT_IMPORT_BATCH_SIZE", "1000"))
# Files with up to this many rows are processed inside the request.
INLINE_MAX_ROWS = int(os.getenv("CONTACT_IMPORT_INLINE_MAX_ROWS", "5000"))
MAX_ROWS = int(os.getenv("CONTACT_IMPORT_MAX_ROWS", "1000000"))
MAX_STORED_ERRORS = 200
# A "processing" job whose heartbeat is older than this is considered dead.
STALE_JOB_AFTER = timedelta(minutes=int(os.getenv("CONTACT_IMPORT_STALE_MINUTES", "10")))

IMPORT_DIR = os.getenv(
    "CONTACT_IMPORT_DIR",
    os.path.join(str(settings.BASE_DIR), "media", "contact_imports"),
)

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

REQUIRED_HEADERS = ("name", "number")


class ImportValidationError(Exception):
    """Raised for problems that should be returned to the client as 400."""


def _now():
    return datetime.now(timezone.utc)


def _jobs():
    return MongoDB().get_collection(JOBS_COLLECTION)


def _customers():
    return MongoDB().get_collection(CUSTOMERS_COLLECTION)


_indexes_ready = False


def ensure_indexes():
    """Indexes the import depends on. Safe to call repeatedly."""
    global _indexes_ready
    if _indexes_ready:
        return
    try:
        # Without this every upsert is a full collection scan.
        _customers().create_index([("user_id", 1), ("number", 1)], name="user_id_1_number_1")
    except OperationFailure as exc:
        # An equivalent index may already exist with a different name/options.
        print(f"customers index not created: {exc}")
    try:
        _jobs().create_index([("status", 1), ("created_at", 1)])
        _jobs().create_index([("user_id", 1), ("created_at", -1)])
    except OperationFailure as exc:
        print(f"contact_import_jobs index not created: {exc}")
    _indexes_ready = True


# --------------------------------------------------------------------------- #
# Phone / row parsing
# --------------------------------------------------------------------------- #
def normalize_phone(raw):
    """
    Return (phone, error). Phone is in +91XXXXXXXXXX form.
    Accepts 9876543210, 09876543210, 919876543210, +91 98765-43210.
    """
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) < 10:
        return None, "too short"
    if len(digits) != 10:
        return None, "incorrect format"
    return f"+91{digits}", None


def _open_csv(path):
    """Open the stored CSV as a text stream (BOM-safe UTF-8, then Latin-1)."""
    with open(path, "rb") as fh:
        sample = fh.read(64 * 1024)
    try:
        sample.decode("utf-8-sig")
        encoding = "utf-8-sig"
    except UnicodeDecodeError as exc:
        # A multi-byte char cut at the 64KB boundary is fine.
        if exc.start >= len(sample) - 3:
            encoding = "utf-8-sig"
        else:
            encoding = "latin-1"
    return open(path, "r", encoding=encoding, errors="replace", newline="")


def _header_map(fieldnames):
    """Map lower-cased, stripped header -> original header."""
    return {(h or "").strip().lower(): h for h in (fieldnames or [])}


def validate_csv_header(path):
    with _open_csv(path) as fh:
        reader = csv.DictReader(fh)
        header = _header_map(reader.fieldnames)
    missing = [h for h in REQUIRED_HEADERS if h not in header]
    if missing:
        found = ", ".join(k for k in header if k)
        raise ImportValidationError(
            f'CSV must contain columns: {", ".join(REQUIRED_HEADERS)}. Found: {found}'
        )


def iter_rows(path, skip_rows=0):
    """
    Yield (row_num, name, number_raw) lazily. row_num matches the line number
    users see in Excel (header is row 1).
    """
    with _open_csv(path) as fh:
        reader = csv.DictReader(fh)
        header = _header_map(reader.fieldnames)
        name_key, number_key = header["name"], header["number"]
        for idx, row in enumerate(reader):
            if idx < skip_rows:
                continue
            name = (row.get(name_key) or "").strip()
            number = (row.get(number_key) or "").strip()
            if not name and not number and not any(
                isinstance(v, str) and v.strip() for v in row.values()
            ):
                # Row like ",,": ignore silently.
                yield idx + 2, None, None
                continue
            yield idx + 2, name, number


# --------------------------------------------------------------------------- #
# Upload handling (API side)
# --------------------------------------------------------------------------- #
def save_upload(uploaded_file):
    """Stream the uploaded file to disk. Returns (path, approx_row_count)."""
    os.makedirs(IMPORT_DIR, exist_ok=True)
    path = os.path.join(IMPORT_DIR, f"{uuid.uuid4().hex}.csv")
    newlines = 0
    last_byte = b"\n"
    with open(path, "wb") as out:
        for chunk in uploaded_file.chunks(chunk_size=1024 * 1024):
            out.write(chunk)
            newlines += chunk.count(b"\n")
            last_byte = chunk[-1:] or last_byte
    if last_byte != b"\n":
        newlines += 1
    approx_rows = max(newlines - 1, 0)  # minus header
    return path, approx_rows


def create_job(user_id, file_name, file_path, approx_rows):
    doc = {
        "user_id": user_id,
        "file_name": file_name,
        "file_path": file_path,
        "status": STATUS_QUEUED,
        "total_rows": approx_rows,
        "processed_rows": 0,
        "inserted_count": 0,
        "updated_count": 0,
        "failed_count": 0,
        "duplicate_count": 0,
        "errors": [],
        "created_at": _now(),
        "updated_at": _now(),
    }
    result = _jobs().insert_one(doc)
    doc["_id"] = result.inserted_id
    return doc


def wake_worker(job_id):
    try:
        settings.redis_client.lpush(IMPORT_WAKEUP_QUEUE, str(job_id))
    except Exception as exc:
        # Not fatal: the worker also polls MongoDB.
        print(f"Could not push contact import wake-up to Redis: {exc}")


# --------------------------------------------------------------------------- #
# Worker liveness: lets the API fall back to a thread if no worker is running.
# --------------------------------------------------------------------------- #
WORKERS_COLLECTION = "contact_import_workers"
WORKER_ALIVE_WINDOW = timedelta(seconds=90)
_worker_name = None


def register_worker():
    """Called once by process_contact_imports.py."""
    global _worker_name
    _worker_name = f"{socket.gethostname()}:{os.getpid()}"
    touch_worker()


def touch_worker():
    if not _worker_name:
        return
    try:
        MongoDB().get_collection(WORKERS_COLLECTION).update_one(
            {"_id": _worker_name},
            {"$set": {"heartbeat_at": _now(), "host": socket.gethostname()}},
            upsert=True,
        )
    except Exception as exc:
        print(f"Could not update contact import worker heartbeat: {exc}")


def worker_alive():
    # Only a worker on this host can read the file this API saved to disk.
    return MongoDB().get_collection(WORKERS_COLLECTION).find_one({
        "host": socket.gethostname(),
        "heartbeat_at": {"$gte": _now() - WORKER_ALIVE_WINDOW},
    }) is not None


def dispatch_job(job_id):
    """
    Hand a queued job to the pm2 worker if one is alive on this host,
    otherwise process it in a background thread of the API process.
    Returns "worker" or "thread".
    """
    try:
        alive = worker_alive()
    except Exception as exc:
        print(f"Could not check contact import worker heartbeat: {exc}")
        alive = False
    if alive:
        wake_worker(job_id)
        return "worker"

    print(f"No contact import worker alive on {socket.gethostname()}; processing {job_id} in a thread")

    def _run():
        job = claim_job(job_id)
        if job:
            run_job_safely(job)

    threading.Thread(target=_run, name=f"contact-import-{job_id}", daemon=True).start()
    return "thread"


def get_job(job_id, user_id):
    try:
        oid = ObjectId(job_id)
    except Exception:
        return None
    return _jobs().find_one({"_id": oid, "user_id": user_id})


def serialize_job(job):
    total = job.get("total_rows") or 0
    processed = job.get("processed_rows") or 0
    if job.get("status") == STATUS_COMPLETED:
        progress = 100
    else:
        progress = min(99, int(processed * 100 / total)) if total else 0

    def iso(value):
        return value.isoformat() if isinstance(value, datetime) else value

    imported = (job.get("inserted_count") or 0) + (job.get("updated_count") or 0)
    return {
        "job_id": str(job["_id"]),
        "status": job.get("status"),
        "file_name": job.get("file_name"),
        "progress": progress,
        "total_rows": total,
        "processed_rows": processed,
        "imported_count": imported,
        "inserted_count": job.get("inserted_count", 0),
        "updated_count": job.get("updated_count", 0),
        "failed_count": job.get("failed_count", 0),
        "duplicate_count": job.get("duplicate_count", 0),
        "errors": (job.get("errors") or [])[:50],
        "error_message": job.get("error_message"),
        "created_at": iso(job.get("created_at")),
        "started_at": iso(job.get("started_at")),
        "completed_at": iso(job.get("completed_at")),
    }


# --------------------------------------------------------------------------- #
# Processing (worker side, or inline for small files)
# --------------------------------------------------------------------------- #
def claim_next_job():
    """Atomically take one queued (or stale processing) job."""
    now = _now()
    return _jobs().find_one_and_update(
        {
            "$or": [
                {"status": STATUS_QUEUED},
                {"status": STATUS_PROCESSING, "heartbeat_at": {"$lt": now - STALE_JOB_AFTER}},
            ]
        },
        {
            "$set": {
                "status": STATUS_PROCESSING,
                "worker": f"{socket.gethostname()}:{os.getpid()}",
                "heartbeat_at": now,
                "updated_at": now,
            },
        },
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )


def claim_job(job_id):
    """Claim a specific queued job (used for inline processing)."""
    now = _now()
    return _jobs().find_one_and_update(
        {"_id": ObjectId(job_id), "status": STATUS_QUEUED},
        {"$set": {"status": STATUS_PROCESSING, "worker": "inline", "heartbeat_at": now, "updated_at": now}},
        return_document=ReturnDocument.AFTER,
    )


def _flush_batch(user_id, batch):
    """batch: dict number -> (row_num, name). Returns (inserted, updated, errors)."""
    if not batch:
        return 0, 0, []
    now = _now()
    ops = [
        UpdateOne(
            {"user_id": user_id, "number": number},
            {
                "$set": {"name": name, "updated_at": now},
                "$setOnInsert": {
                    "user_id": user_id,
                    "number": number,
                    "source": "import",
                    "tags": "imported",
                    "status": 1,
                    "created_at": now,
                },
            },
            upsert=True,
        )
        for number, (_row_num, name) in batch.items()
    ]
    row_nums = [row_num for (row_num, _name) in batch.values()]
    try:
        result = _customers().bulk_write(ops, ordered=False)
        return result.upserted_count, result.matched_count, []
    except BulkWriteError as bwe:
        details = bwe.details or {}
        errors = [
            {"row": row_nums[e.get("index", 0)], "error": e.get("errmsg", "write error")}
            for e in details.get("writeErrors", [])
        ]
        return details.get("nUpserted", 0), details.get("nMatched", 0), errors


def process_job(job):
    job_id = job["_id"]
    user_id = job["user_id"]
    path = job["file_path"]
    jobs = _jobs()
    ensure_indexes()

    if not os.path.exists(path):
        jobs.update_one(
            {"_id": job_id},
            {"$set": {"status": STATUS_FAILED, "error_message": "Uploaded file not found on server",
                      "completed_at": _now(), "updated_at": _now()}},
        )
        return

    skip = job.get("processed_rows") or 0  # resume support
    if not job.get("started_at"):
        jobs.update_one({"_id": job_id}, {"$set": {"started_at": _now()}})

    stored_errors = len(job.get("errors") or [])
    batch = {}
    pending = {"processed": 0, "inserted": 0, "updated": 0, "failed": 0, "duplicate": 0}
    pending_errors = []

    def add_error(row_num, message):
        nonlocal stored_errors
        pending["failed"] += 1
        if stored_errors + len(pending_errors) < MAX_STORED_ERRORS:
            pending_errors.append({"row": row_num, "error": message})

    def checkpoint():
        nonlocal batch, pending_errors, stored_errors
        touch_worker()
        inserted, updated, write_errors = _flush_batch(user_id, batch)
        pending["inserted"] += inserted
        pending["updated"] += updated
        for err in write_errors:
            add_error(err["row"], err["error"])
        update = {
            "$inc": {
                "processed_rows": pending["processed"],
                "inserted_count": pending["inserted"],
                "updated_count": pending["updated"],
                "failed_count": pending["failed"],
                "duplicate_count": pending["duplicate"],
            },
            "$set": {"heartbeat_at": _now(), "updated_at": _now()},
        }
        if pending_errors:
            update["$push"] = {"errors": {"$each": pending_errors}}
            stored_errors += len(pending_errors)
        jobs.update_one({"_id": job_id}, update)
        batch = {}
        pending_errors = []
        for key in pending:
            pending[key] = 0

    rows_seen = skip
    for row_num, name, number_raw in iter_rows(path, skip_rows=skip):
        rows_seen += 1
        pending["processed"] += 1
        if rows_seen > MAX_ROWS:
            add_error(row_num, f"Row limit of {MAX_ROWS} exceeded")
            continue
        if name is None and number_raw is None:
            pass  # blank line
        elif not name or not number_raw:
            add_error(row_num, "Missing name or number")
        else:
            phone, err = normalize_phone(number_raw)
            if err:
                add_error(row_num, f"Invalid phone number '{number_raw}' - {err}")
            else:
                if phone in batch:
                    pending["duplicate"] += 1  # same number twice: last one wins
                batch[phone] = (row_num, name[:200])
        if pending["processed"] >= BATCH_SIZE:
            checkpoint()

    checkpoint()
    jobs.update_one(
        {"_id": job_id},
        {"$set": {"status": STATUS_COMPLETED, "total_rows": rows_seen,
                  "completed_at": _now(), "updated_at": _now()}},
    )
    try:
        os.remove(path)
    except OSError:
        pass


def run_job_safely(job):
    try:
        process_job(job)
    except Exception as exc:
        traceback.print_exc()
        _jobs().update_one(
            {"_id": job["_id"]},
            {"$set": {"status": STATUS_FAILED, "error_message": f"{type(exc).__name__}: {exc}",
                      "completed_at": _now(), "updated_at": _now()}},
        )
