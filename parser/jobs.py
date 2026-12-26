"""本地任务目录：data/jobs/{job_id}/meta.json + input + assets + result.json。"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from config import get_settings

logger = logging.getLogger(__name__)

STATUSES = ("pending", "running", "succeeded", "failed")
_claim_lock = threading.Lock()


def jobs_root() -> Path:
    p = Path(get_settings().jobs_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


def job_dir(job_id: str) -> Path:
    return jobs_root() / job_id


def meta_path(job_id: str) -> Path:
    return job_dir(job_id) / "meta.json"


def result_path(job_id: str) -> Path:
    return job_dir(job_id) / "result.json"


def assets_dir(job_id: str) -> Path:
    d = job_dir(job_id) / "assets"
    d.mkdir(parents=True, exist_ok=True)
    return d


def input_dir(job_id: str) -> Path:
    d = job_dir(job_id) / "input"
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_meta(job_id: str) -> dict[str, Any] | None:
    p = meta_path(job_id)
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def write_meta(job_id: str, meta: dict[str, Any]) -> None:
    meta["updated_at"] = time.time()
    job_dir(job_id).mkdir(parents=True, exist_ok=True)
    tmp = meta_path(job_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(meta_path(job_id))


def read_result(job_id: str) -> dict[str, Any] | None:
    p = result_path(job_id)
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def write_result(job_id: str, payload: dict[str, Any]) -> None:
    tmp = result_path(job_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(result_path(job_id))


def create_job(
    *,
    filename: str = "",
    url: str = "",
    space_id: str = "",
    doc_id: str = "",
    ocr_model_name: str = "",
    vlm_model_name: str = "",
) -> str:
    job_id = uuid.uuid4().hex
    now = time.time()
    ocr_model_name = (ocr_model_name or "").strip()
    vlm_model_name = (vlm_model_name or "").strip()
    # 未指定时记录当前默认模型名，便于统计
    try:
        from db.model_config import get_active

        if not ocr_model_name:
            active = get_active("ocr", mask_key=True)
            ocr_model_name = str((active or {}).get("model_name") or "")
        if not vlm_model_name:
            active = get_active("vlm", mask_key=True)
            vlm_model_name = str((active or {}).get("model_name") or "")
    except Exception:  # noqa: BLE001
        logger.exception("resolve model_name failed")

    write_meta(
        job_id,
        {
            "job_id": job_id,
            "status": "pending",
            "filename": filename or "",
            "url": url or "",
            "space_id": space_id or "",
            "doc_id": doc_id or "",
            "ocr_model_name": ocr_model_name,
            "vlm_model_name": vlm_model_name,
            "error_message": "",
            "created_at": now,
            "updated_at": now,
            "started_at": 0.0,
        },
    )
    try:
        from db.upload_record import create_record

        create_record(
            job_id=job_id,
            source_type="url" if (url or "").strip() else "file",
            filename=filename or "",
            url=url or "",
            space_id=space_id or "",
            doc_id=doc_id or "",
            ocr_model_name=ocr_model_name,
            vlm_model_name=vlm_model_name,
        )
    except Exception:  # noqa: BLE001
        logger.exception("upload_record create failed job=%s", job_id[:12])
    return job_id


def save_input_file(job_id: str, filename: str, data: bytes) -> Path:
    name = Path(filename or "upload.bin").name or "upload.bin"
    dest = input_dir(job_id) / name
    dest.write_bytes(data)
    meta = read_meta(job_id) or {}
    meta["filename"] = name
    write_meta(job_id, meta)
    try:
        from db.upload_record import update_file_meta

        update_file_meta(job_id, filename=name, file_size=len(data))
    except Exception:  # noqa: BLE001
        logger.exception("upload_record file meta failed job=%s", job_id[:12])
    return dest


def _fail_stale_jobs() -> None:
    """超时 running → failed（MySQL + 本地 meta）。"""
    stale = float(get_settings().job_stale_seconds)
    now = time.time()
    try:
        from db.upload_record import fail_stale_running

        for job_id in fail_stale_running(stale_seconds=stale):
            meta = read_meta(job_id)
            if not meta:
                continue
            if str(meta.get("status") or "") == "running":
                meta["status"] = "failed"
                meta["error_message"] = "解析超时"
                write_meta(job_id, meta)
    except Exception:  # noqa: BLE001
        logger.exception("mysql fail_stale_running failed")

    for meta_file in jobs_root().glob("*/meta.json"):
        job_id = meta_file.parent.name
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        status = str(meta.get("status") or "")
        started = float(meta.get("started_at") or 0)
        if status == "running" and started and now - started > stale:
            mark_failed(job_id, "解析超时")


def _mark_meta_running(job_id: str) -> bool:
    meta = read_meta(job_id)
    if not meta:
        return False
    meta["status"] = "running"
    meta["started_at"] = time.time()
    meta["error_message"] = ""
    write_meta(job_id, meta)
    return True


def claim_pending() -> str | None:
    """取一个 pending → running；优先 MySQL 原子领取，失败再回退本地。"""
    _fail_stale_jobs()

    try:
        from db.upload_record import claim_one_pending, mark_status

        job_id = claim_one_pending()
        if job_id:
            if not _mark_meta_running(job_id):
                mark_status(job_id, "failed", error_message="任务目录缺失")
                logger.error("claimed job missing on disk job=%s", job_id[:12])
                return None
            return job_id
    except Exception:  # noqa: BLE001
        logger.exception("mysql claim failed; fallback to disk")

    # 进程内加锁，保证同 worker 多线程不抢同一本地任务
    with _claim_lock:
        now = time.time()
        for meta_file in jobs_root().glob("*/meta.json"):
            job_id = meta_file.parent.name
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            if str(meta.get("status") or "") != "pending":
                continue
            meta["status"] = "running"
            meta["started_at"] = now
            meta["error_message"] = ""
            write_meta(job_id, meta)
            try:
                from db.upload_record import mark_status

                mark_status(job_id, "running")
            except Exception:  # noqa: BLE001
                logger.exception("upload_record running failed job=%s", job_id[:12])
            return job_id
    return None


def mark_failed(job_id: str, message: str) -> None:
    meta = read_meta(job_id) or {"job_id": job_id}
    meta["status"] = "failed"
    meta["error_message"] = (message or "解析失败")[:2000]
    write_meta(job_id, meta)
    try:
        from db.upload_record import mark_status

        mark_status(job_id, "failed", error_message=str(meta["error_message"]))
    except Exception:  # noqa: BLE001
        logger.exception("upload_record failed sync job=%s", job_id[:12])


def mark_succeeded(
    job_id: str, *, doc_count: int = 0, asset_count: int = 0
) -> None:
    meta = read_meta(job_id) or {"job_id": job_id}
    meta["status"] = "succeeded"
    meta["error_message"] = ""
    write_meta(job_id, meta)
    try:
        from db.upload_record import mark_status

        mark_status(
            job_id,
            "succeeded",
            doc_count=doc_count,
            asset_count=asset_count,
        )
    except Exception:  # noqa: BLE001
        logger.exception("upload_record succeeded sync job=%s", job_id[:12])


def delete_job(job_id: str) -> bool:
    d = job_dir(job_id)
    if not d.is_dir():
        return False
    shutil.rmtree(d, ignore_errors=True)
    try:
        from db.upload_record import mark_status

        mark_status(job_id, "deleted")
    except Exception:  # noqa: BLE001
        logger.exception("upload_record delete sync job=%s", job_id[:12])
    return True


def purge_expired() -> int:
    ttl = float(get_settings().job_ttl_hours) * 3600
    now = time.time()
    n = 0
    for meta_file in jobs_root().glob("*/meta.json"):
        job_id = meta_file.parent.name
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        updated = float(meta.get("updated_at") or meta.get("created_at") or 0)
        status = str(meta.get("status") or "")
        if status in {"succeeded", "failed"} and now - updated > ttl:
            delete_job(job_id)
            n += 1
    return n
