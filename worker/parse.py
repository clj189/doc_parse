"""解析 worker：扫描本地任务目录。"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db import dispose_engine, init_db  # noqa: E402
from parser import jobs  # noqa: E402
from parser.run_job import execute_job  # noqa: E402

logger = logging.getLogger("worker.parse")


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )


def run_forever() -> None:
    _configure_logging()
    init_db()
    logger.info("parse worker started jobs_dir=%s", jobs.jobs_root())
    idle = 0
    try:
        while True:
            try:
                if idle >= 30:
                    n = jobs.purge_expired()
                    if n:
                        logger.info("purged %d expired jobs", n)
                    idle = 0
                job_id = jobs.claim_pending()
                if not job_id:
                    idle += 1
                    time.sleep(1)
                    continue
                idle = 0
                logger.info("parse start job=%s", job_id[:12])
                try:
                    execute_job(job_id)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("parse failed job=%s", job_id[:12])
                    jobs.mark_failed(job_id, str(exc))
            except Exception:  # noqa: BLE001
                logger.exception("worker loop error")
                time.sleep(2)
    finally:
        dispose_engine()


if __name__ == "__main__":
    run_forever()
