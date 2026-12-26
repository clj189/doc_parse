"""解析 worker：并发领取并执行本地任务。"""

from __future__ import annotations

import logging
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_settings  # noqa: E402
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


def _run_job(job_id: str) -> None:
    logger.info("parse start job=%s", job_id[:12])
    try:
        execute_job(job_id)
        logger.info("parse done job=%s", job_id[:12])
    except Exception as exc:  # noqa: BLE001
        logger.exception("parse failed job=%s", job_id[:12])
        jobs.mark_failed(job_id, str(exc))


def run_forever() -> None:
    _configure_logging()
    init_db()
    concurrency = max(1, int(get_settings().parse_concurrency or 2))
    logger.info(
        "parse worker started jobs_dir=%s concurrency=%d",
        jobs.jobs_root(),
        concurrency,
    )

    idle = 0
    inflight: set[Future[None]] = set()
    executor = ThreadPoolExecutor(
        max_workers=concurrency, thread_name_prefix="parse"
    )
    try:
        while True:
            try:
                # 回收已完成任务
                done = {f for f in inflight if f.done()}
                for fut in done:
                    inflight.discard(fut)
                    try:
                        fut.result()
                    except Exception:  # noqa: BLE001
                        logger.exception("parse future crashed")

                # 填满并发槽位
                while len(inflight) < concurrency:
                    job_id = jobs.claim_pending()
                    if not job_id:
                        break
                    inflight.add(executor.submit(_run_job, job_id))

                if not inflight:
                    idle += 1
                    if idle >= 30:
                        n = jobs.purge_expired()
                        if n:
                            logger.info("purged %d expired jobs", n)
                        idle = 0
                    time.sleep(1)
                else:
                    idle = 0
                    time.sleep(0.2)
            except Exception:  # noqa: BLE001
                logger.exception("worker loop error")
                time.sleep(2)
    finally:
        executor.shutdown(wait=True, cancel_futures=False)
        dispose_engine()


if __name__ == "__main__":
    run_forever()
