"""文件/URL 上传解析记录：供状态同步与统计。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import text

from db import connect


def create_record(
    *,
    job_id: str,
    source_type: str,
    filename: str = "",
    url: str = "",
    space_id: str = "",
    doc_id: str = "",
    file_size: int = 0,
    ocr_model_name: str = "",
    vlm_model_name: str = "",
) -> None:
    name = filename or ""
    suffix = Path(name).suffix.lower() if name else ""
    with connect() as conn:
        conn.execute(
            text(
                """
                INSERT INTO upload_record (
                  job_id, source_type, filename, url, suffix, file_size,
                  space_id, doc_id, ocr_model_name, vlm_model_name,
                  status, error_message, doc_count, asset_count
                ) VALUES (
                  :job_id, :source_type, :filename, :url, :suffix, :file_size,
                  :space_id, :doc_id, :ocr_model_name, :vlm_model_name,
                  'pending', '', 0, 0
                )
                AS new
                ON DUPLICATE KEY UPDATE
                  source_type=new.source_type,
                  filename=new.filename,
                  url=new.url,
                  suffix=new.suffix,
                  file_size=new.file_size,
                  space_id=new.space_id,
                  doc_id=new.doc_id,
                  ocr_model_name=new.ocr_model_name,
                  vlm_model_name=new.vlm_model_name
                """
            ),
            {
                "job_id": job_id,
                "source_type": source_type,
                "filename": name,
                "url": url or "",
                "suffix": suffix,
                "file_size": int(file_size or 0),
                "space_id": space_id or "",
                "doc_id": doc_id or "",
                "ocr_model_name": ocr_model_name or "",
                "vlm_model_name": vlm_model_name or "",
            },
        )


def update_file_meta(job_id: str, *, filename: str, file_size: int) -> None:
    suffix = Path(filename).suffix.lower() if filename else ""
    with connect() as conn:
        conn.execute(
            text(
                """
                UPDATE upload_record
                SET filename = :filename, suffix = :suffix, file_size = :file_size
                WHERE job_id = :job_id
                """
            ),
            {
                "filename": filename or "",
                "suffix": suffix,
                "file_size": int(file_size or 0),
                "job_id": job_id,
            },
        )


def claim_one_pending() -> str | None:
    """原子领取一条 pending → running（``FOR UPDATE SKIP LOCKED``）。

    多线程 / 多进程下不会抢到同一任务；无 pending 返回 None。
    """
    with connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT job_id FROM upload_record
                WHERE status = 'pending'
                ORDER BY created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """
            )
        ).mappings().first()
        if not row:
            return None
        job_id = str(row["job_id"])
        result = conn.execute(
            text(
                """
                UPDATE upload_record
                SET status = 'running',
                    started_at = CURRENT_TIMESTAMP,
                    error_message = ''
                WHERE job_id = :job_id AND status = 'pending'
                """
            ),
            {"job_id": job_id},
        )
        if not result.rowcount:
            return None
        return job_id


def fail_stale_running(*, stale_seconds: float) -> list[str]:
    """将超时仍 running 的记录标 failed，返回受影响 job_id 列表。"""
    sec = max(60, int(stale_seconds or 1800))
    with connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT job_id FROM upload_record
                WHERE status = 'running'
                  AND started_at IS NOT NULL
                  AND started_at < DATE_SUB(NOW(), INTERVAL :sec SECOND)
                """
            ),
            {"sec": sec},
        ).mappings().all()
        job_ids = [str(r["job_id"]) for r in rows]
        if not job_ids:
            return []
        conn.execute(
            text(
                """
                UPDATE upload_record
                SET status = 'failed',
                    error_message = '解析超时',
                    finished_at = CURRENT_TIMESTAMP
                WHERE status = 'running'
                  AND started_at IS NOT NULL
                  AND started_at < DATE_SUB(NOW(), INTERVAL :sec SECOND)
                """
            ),
            {"sec": sec},
        )
    return job_ids


def mark_status(
    job_id: str,
    status: str,
    *,
    error_message: str = "",
    doc_count: int | None = None,
    asset_count: int | None = None,
) -> None:
    sets = ["status = :status", "error_message = :error_message"]
    params: dict[str, Any] = {
        "status": status,
        "error_message": (error_message or "")[:2000],
        "job_id": job_id,
    }
    if status == "running":
        sets.append("started_at = CURRENT_TIMESTAMP")
    if status in {"succeeded", "failed", "deleted"}:
        sets.append("finished_at = CURRENT_TIMESTAMP")
    if doc_count is not None:
        sets.append("doc_count = :doc_count")
        params["doc_count"] = int(doc_count)
    if asset_count is not None:
        sets.append("asset_count = :asset_count")
        params["asset_count"] = int(asset_count)
    with connect() as conn:
        conn.execute(
            text(f"UPDATE upload_record SET {', '.join(sets)} WHERE job_id = :job_id"),
            params,
        )


def get_record(job_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            text("SELECT * FROM upload_record WHERE job_id = :job_id"),
            {"job_id": job_id},
        ).mappings().first()
    return _normalize(dict(row)) if row else None


def list_records(
    *,
    status: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))
    sql = "SELECT * FROM upload_record"
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if status:
        sql += " WHERE status = :status"
        params["status"] = status
    sql += " ORDER BY created_at DESC LIMIT :limit OFFSET :offset"
    with connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [_normalize(dict(r)) for r in rows]


def stats_summary() -> dict[str, Any]:
    """按状态 / 后缀汇总，便于简单统计。"""
    with connect() as conn:
        by_status = {
            str(r["status"]): int(r["n"])
            for r in conn.execute(
                text(
                    "SELECT status, COUNT(*) AS n FROM upload_record GROUP BY status"
                )
            ).mappings()
        }
        by_suffix = [
            {"suffix": r["suffix"] or "(none)", "count": int(r["n"])}
            for r in conn.execute(
                text(
                    """
                    SELECT suffix, COUNT(*) AS n FROM upload_record
                    WHERE status != 'deleted'
                    GROUP BY suffix
                    ORDER BY n DESC
                    LIMIT 20
                    """
                )
            ).mappings()
        ]
        total = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) AS n FROM upload_record WHERE status != 'deleted'"
                )
            ).mappings().first()["n"]
        )
    return {"total": total, "by_status": by_status, "by_suffix": by_suffix}


def _normalize(d: dict[str, Any]) -> dict[str, Any]:
    for key in ("created_at", "updated_at", "started_at", "finished_at"):
        if d.get(key) is not None:
            d[key] = str(d[key])
    return d
