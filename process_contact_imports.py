"""
Background worker for large contact CSV imports (see utils/contact_import.py).

Run with pm2 (cronjobs.config.js -> 'contact-import-worker'). Several workers can
run at once: jobs are claimed atomically in MongoDB.
"""
import os
import sys
import time
import traceback

import django

# settings.py reads ./env from the current directory, so always run from the project root.
os.chdir(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "UnderdogCrew.settings")
django.setup()

from UnderdogCrew.settings import redis_client
from utils import contact_import

# How long to block on Redis before re-checking MongoDB for queued/stale jobs.
WAKEUP_TIMEOUT_SECONDS = 10


def wait_for_wakeup():
    try:
        redis_client.brpop(contact_import.IMPORT_WAKEUP_QUEUE, timeout=WAKEUP_TIMEOUT_SECONDS)
    except Exception as exc:
        print(f"Redis wake-up wait failed ({type(exc).__name__}: {exc}); falling back to polling")
        time.sleep(WAKEUP_TIMEOUT_SECONDS)


def run_worker():
    print("Contact import worker started")
    contact_import.register_worker()
    contact_import.ensure_indexes()
    while True:
        try:
            contact_import.touch_worker()
            job = contact_import.claim_next_job()
            if job is None:
                wait_for_wakeup()
                continue
            started = time.time()
            print(f"Processing contact import {job['_id']} for user {job['user_id']} "
                  f"(~{job.get('total_rows')} rows, resuming at {job.get('processed_rows', 0)})")
            contact_import.run_job_safely(job)
            print(f"Contact import {job['_id']} finished in {time.time() - started:.1f}s")
        except Exception as exc:
            line_number = sys.exc_info()[-1].tb_lineno
            print(f"Worker loop error on line {line_number}: {type(exc).__name__} {exc}")
            traceback.print_exc()
            time.sleep(5)


if __name__ == "__main__":
    run_worker()
