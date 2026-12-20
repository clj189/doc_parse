"""模型配置表：model_name 唯一；role 标记用途（ocr / vlm）。

- ocr：文字识别
- vlm：识图/多模态
默认取同 role 下 is_default=1 且 enabled=1 的一条。
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import text

from config import Settings, get_settings, invalidate_runtime_settings
from db import connect

ROLES = ("ocr", "vlm")
_MODEL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._\-]{1,126}$")


def list_configs(
    *,
    role: str = "",
    mask_key: bool = True,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM model_config"
    params: dict[str, Any] = {}
    if role:
        sql += " WHERE role = :role"
        params["role"] = role.strip().lower()
    sql += " ORDER BY role, is_default DESC, id"
    with connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [_row_to_dict(r, mask_key=mask_key) for r in rows]


def get_by_model_name(
    model_name: str, *, mask_key: bool = False
) -> dict[str, Any] | None:
    model_name = (model_name or "").strip()
    if not model_name:
        return None
    with connect() as conn:
        row = conn.execute(
            text("SELECT * FROM model_config WHERE model_name = :model_name"),
            {"model_name": model_name},
        ).mappings().first()
    if not row:
        return None
    return _row_to_dict(row, mask_key=mask_key)


_NOT_EXPIRED = "(expires_at IS NULL OR expires_at > NOW())"


def _is_expired(item: dict[str, Any] | None) -> bool:
    if not item:
        return True
    # list/get 已把 expires_at 转成 str；过期判断在 SQL 选型时为主，这里做兜底
    exp = item.get("expires_at")
    if exp in (None, "", "None"):
        return False
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(str(exp).replace(" ", "T", 1))
    except ValueError:
        return False
    return dt <= datetime.now()


def get_active(
    role: str, *, model_name: str = "", mask_key: bool = False
) -> dict[str, Any] | None:
    """选型：指定 model_name → 默认项 → 任意 enabled；均跳过已过期。"""
    role = (role or "").strip().lower()
    model_name = (model_name or "").strip()
    if model_name:
        item = get_by_model_name(model_name, mask_key=mask_key)
        if (
            item
            and item.get("role") == role
            and item.get("enabled")
            and not _is_expired(item)
        ):
            return item
        return None
    with connect() as conn:
        row = conn.execute(
            text(
                f"""
                SELECT * FROM model_config
                WHERE role = :role AND enabled = 1 AND is_default = 1
                  AND {_NOT_EXPIRED}
                ORDER BY id LIMIT 1
                """
            ),
            {"role": role},
        ).mappings().first()
        if not row:
            row = conn.execute(
                text(
                    f"""
                    SELECT * FROM model_config
                    WHERE role = :role AND enabled = 1
                      AND {_NOT_EXPIRED}
                    ORDER BY id LIMIT 1
                    """
                ),
                {"role": role},
            ).mappings().first()
    if not row:
        return None
    return _row_to_dict(row, mask_key=mask_key)


def upsert_config(
    *,
    model_name: str,
    role: str,
    backend: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    enabled: bool | None = None,
    is_default: bool | None = None,
    expires_at: str | None = None,
    clear_expires: bool = False,
    extra: dict | None = None,
) -> dict[str, Any]:
    model_name = (model_name or "").strip()
    role = (role or "").strip().lower()
    if not _MODEL_NAME_RE.match(model_name):
        raise ValueError("model_name 格式无效")
    if role not in ROLES:
        raise ValueError(f"unsupported role: {role}（仅 ocr|vlm）")

    existing = get_by_model_name(model_name, mask_key=False)
    cur = existing or {
        "model_name": model_name,
        "role": role,
        "backend": "",
        "base_url": "",
        "api_key": "",
        "enabled": True,
        "is_default": False,
        "expires_at": None,
        "extra": {},
    }
    if existing is None:
        cur["role"] = role
    if backend is not None:
        cur["backend"] = backend
    if base_url is not None:
        cur["base_url"] = base_url
    if api_key is not None:
        cur["api_key"] = api_key
    if enabled is not None:
        cur["enabled"] = bool(enabled)
    if is_default is not None:
        cur["is_default"] = bool(is_default)
    if clear_expires:
        cur["expires_at"] = None
    elif expires_at is not None:
        cur["expires_at"] = (expires_at or "").strip() or None
    if extra is not None:
        cur["extra"] = extra

    payload = {
        "model_name": model_name,
        "role": cur["role"],
        "backend": cur["backend"] or "",
        "base_url": cur["base_url"] or "",
        "api_key": cur["api_key"] or "",
        "enabled": 1 if cur["enabled"] else 0,
        "is_default": 1 if cur["is_default"] else 0,
        "expires_at": cur.get("expires_at"),
        "extra_json": json.dumps(cur.get("extra") or {}, ensure_ascii=False),
    }
    with connect() as conn:
        if payload["is_default"]:
            conn.execute(
                text(
                    """
                    UPDATE model_config
                    SET is_default = 0
                    WHERE role = :role AND model_name <> :model_name
                    """
                ),
                {"role": payload["role"], "model_name": model_name},
            )
        conn.execute(
            text(
                """
                INSERT INTO model_config
                  (role, model_name, backend, base_url, api_key,
                   enabled, is_default, expires_at, extra_json)
                VALUES
                  (:role, :model_name, :backend, :base_url, :api_key,
                   :enabled, :is_default, :expires_at, CAST(:extra_json AS JSON))
                AS new
                ON DUPLICATE KEY UPDATE
                  backend=new.backend,
                  base_url=new.base_url,
                  api_key=new.api_key,
                  enabled=new.enabled,
                  is_default=new.is_default,
                  expires_at=new.expires_at,
                  extra_json=new.extra_json
                """
            ),
            payload,
        )
    invalidate_runtime_settings()
    out = get_by_model_name(model_name, mask_key=True)
    assert out is not None
    return out


def set_default(model_name: str) -> dict[str, Any]:
    item = get_by_model_name(model_name, mask_key=False)
    if not item:
        raise ValueError(f"model not found: {model_name}")
    if not item.get("enabled"):
        raise ValueError(f"model disabled: {model_name}")
    if _is_expired(item):
        raise ValueError(f"model expired: {model_name}")
    with connect() as conn:
        conn.execute(
            text("UPDATE model_config SET is_default = 0 WHERE role = :role"),
            {"role": item["role"]},
        )
        conn.execute(
            text(
                "UPDATE model_config SET is_default = 1 WHERE model_name = :model_name"
            ),
            {"model_name": model_name},
        )
    invalidate_runtime_settings()
    out = get_by_model_name(model_name, mask_key=True)
    assert out is not None
    return out


def apply_to_settings(
    settings: Settings | None = None,
    *,
    ocr_model_name: str = "",
    vlm_model_name: str = "",
) -> Settings:
    """用库中激活的 ocr/vlm 覆盖 Settings；库空则保留 .env。"""
    base = settings or get_settings()
    updates: dict[str, Any] = {}

    ocr = get_active("ocr", model_name=ocr_model_name, mask_key=False)
    if ocr and ocr.get("enabled"):
        if ocr.get("model_name"):
            updates["ocr_model"] = ocr["model_name"]
        if ocr.get("backend"):
            updates["ocr_backend"] = ocr["backend"]
        if ocr.get("base_url"):
            updates["ocr_base_url"] = ocr["base_url"]
        if ocr.get("api_key"):
            updates["ocr_api_key"] = ocr["api_key"]
        updates["ocr_enabled"] = True
        extra = ocr.get("extra") or {}
        if "ocr_http_url" in extra:
            updates["ocr_http_url"] = str(extra.get("ocr_http_url") or "")
        if "ocr_http_mode" in extra:
            updates["ocr_http_mode"] = str(extra.get("ocr_http_mode") or "multipart")
        if "ocr_timeout_s" in extra:
            try:
                updates["ocr_timeout_s"] = float(extra["ocr_timeout_s"])
            except (TypeError, ValueError):
                pass

    vlm = get_active("vlm", model_name=vlm_model_name, mask_key=False)
    if vlm and vlm.get("enabled"):
        if vlm.get("model_name"):
            updates["vlm_model"] = vlm["model_name"]
        if vlm.get("base_url"):
            updates["vlm_base_url"] = vlm["base_url"]
        if vlm.get("api_key"):
            updates["vlm_api_key"] = vlm["api_key"]
        extra = vlm.get("extra") or {}
        if "vlm_for_scanned" in extra:
            updates["vlm_for_scanned"] = bool(extra.get("vlm_for_scanned"))

    if not updates:
        return base
    return base.model_copy(update=updates)


def _row_to_dict(row: Any, *, mask_key: bool) -> dict[str, Any]:
    d = dict(row)
    key = str(d.get("api_key") or "")
    if mask_key and key:
        d["api_key"] = (key[:4] + "…" + key[-4:]) if len(key) > 8 else "****"
    raw_extra = d.get("extra_json")
    if isinstance(raw_extra, (dict, list)):
        extra = raw_extra if isinstance(raw_extra, dict) else {}
    else:
        try:
            extra = json.loads(raw_extra or "{}")
        except (TypeError, json.JSONDecodeError):
            extra = {}
    d["extra"] = extra if isinstance(extra, dict) else {}
    d.pop("extra_json", None)
    d["enabled"] = bool(d.get("enabled"))
    d["is_default"] = bool(d.get("is_default"))
    for ts in ("created_at", "updated_at", "expires_at"):
        if d.get(ts) is not None:
            d[ts] = str(d[ts])
    d["expired"] = _is_expired(
        {**d, "expires_at": d.get("expires_at")}
    )
    return d
