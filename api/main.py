"""doc_parser HTTP：异步解析任务。

支持的输入（``file`` 上传或 ``url`` 拉取，二选一）：
- 文本：``.txt`` / ``.md`` / ``.markdown`` / ``.csv`` — 整篇直出可读原文，不做结构拆分
- 办公：``.pdf`` / ``.docx`` / ``.xlsx`` / ``.xlsm`` /
  ``.pptx`` / ``.rtf`` / ``.odt`` / ``.ods`` / ``.odp`` / ``.epub``
- 图片：``.png`` / ``.jpg`` / ``.jpeg`` / ``.webp`` / ``.bmp`` / ``.tif`` / ``.tiff``
- URL：网页（``WebLoader``）
- CAD（``.dxf`` / ``.dwg``）暂未开放，上传会直接拒绝

类型是否分开处理：是。Worker 按真实字节嗅探（``format_sniffer``）优先，
嗅探失败再按后缀，经 ``dispatch.resolve_loader`` 路由到独立 Loader：
文本类只读出内容；PDF / Word / Excel / 图片各走专用解析；
pptx/epub/ODF/rtf 等走 ``AnyDocLoader``。

持久化：MySQL（``model_config`` 模型配置表 + ``upload_record`` 上传记录表）。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from config import runtime_settings
from db import dispose_engine, init_db
from db import model_config as model_cfg
from db import upload_record as uploads
from parser import jobs
from parser.ocr import ocr_available

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    try:
        yield
    finally:
        dispose_engine()


app = FastAPI(
    title="doc_parser",
    version="0.1",
    description=(
        "异步文档解析：上传文件或 URL → job；"
        "按格式分派独立 Loader（PDF/Word/Excel/图片/文本等）。CAD 暂未开放。"
    ),
    lifespan=lifespan,
)


@app.get("/health", summary="健康检查")
def health() -> dict:
    """探活；``checks.ocr`` 为 ``ok|fail:<backend>``。"""
    settings = runtime_settings()
    backend = (settings.ocr_backend or "").strip() or "none"
    ocr = "ok" if ocr_available() else "fail"
    return {
        "status": "ok",
        "checks": {"ocr": f"{ocr}:{backend}"},
    }


@app.post("/v1/parse/jobs", summary="创建解析任务", status_code=202)
async def create_parse_job(
    file: UploadFile | None = File(
        default=None,
        description="本地文件（与 url 二选一）。类型见模块 docstring。",
    ),
    url: str = Form(default="", description="网页 URL（与 file 二选一）"),
    filename: str = Form(
        default="",
        description="可选覆盖名；影响后缀分派（嗅探优先于后缀）",
    ),
    space_id: str = Form(default="", description="业务空间 id（CAD 等会写入元数据）"),
    doc_id: str = Form(default="", description="业务文档 id；空则用 job_id"),
    ocr_model_name: str = Form(
        default="",
        description="可选：指定 OCR model_name；空则用该 role 默认项",
    ),
    vlm_model_name: str = Form(
        default="",
        description="可选：指定 VLM（识图）model_name；空则用默认项",
    ),
):
    """提交异步解析任务。

    - multipart：``file`` 或 ``url`` 只能填一个。
    - 立即返回 ``202`` + ``job_id``；真正解析在 worker 里按文件类型分 Loader 执行。
    - 查询结果：``GET /v1/parse/jobs/{job_id}``。
    - 同时写入 ``upload_record`` 便于统计。
    """
    url = (url or "").strip()
    has_file = file is not None and bool(file.filename)
    if has_file and url:
        raise HTTPException(status_code=400, detail="file 与 url 只能二选一")
    if not has_file and not url:
        raise HTTPException(status_code=400, detail="需要 file 或 url")

    name_hint = filename or (file.filename if file else "") or ""
    if Path(name_hint).suffix.lower() in {".dxf", ".dwg"}:
        raise HTTPException(status_code=400, detail="CAD（.dxf / .dwg）暂未开放")

    job_id = jobs.create_job(
        filename=name_hint,
        url=url,
        space_id=space_id,
        doc_id=doc_id,
        ocr_model_name=ocr_model_name,
        vlm_model_name=vlm_model_name,
    )
    if has_file and file is not None:
        data = await file.read()
        if not data:
            jobs.delete_job(job_id)
            raise HTTPException(status_code=400, detail="空文件")
        name = name_hint or "upload.bin"
        jobs.save_input_file(job_id, name, data)

    return JSONResponse(
        status_code=202,
        content={"job_id": job_id, "status": "pending"},
    )


@app.get("/v1/parse/jobs/{job_id}", summary="查询解析任务")
def get_parse_job(job_id: str) -> dict:
    """返回任务状态；``succeeded`` 时附带 ``documents`` 与 ``assets`` 列表。"""
    meta = jobs.read_meta(job_id)
    if not meta:
        raise HTTPException(status_code=404, detail="job not found")
    body: dict = {
        "job_id": job_id,
        "status": meta.get("status"),
        "error_message": meta.get("error_message") or "",
        "filename": meta.get("filename") or "",
        "url": meta.get("url") or "",
    }
    if str(meta.get("status")) == "succeeded":
        result = jobs.read_result(job_id) or {}
        body["documents"] = result.get("documents") or []
        body["assets"] = result.get("assets") or []
    return body


@app.get("/v1/parse/jobs/{job_id}/assets/{name}", summary="下载解析产物图")
def get_asset(job_id: str, name: str):
    """下载任务生成的图片等资产（如 PDF/CAD 截图）；``name`` 仅取 basename。"""
    if not jobs.read_meta(job_id):
        raise HTTPException(status_code=404, detail="job not found")
    path = jobs.assets_dir(job_id) / Path(name).name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="asset not found")
    return FileResponse(path)


@app.delete("/v1/parse/jobs/{job_id}", summary="删除解析任务")
def drop_job(job_id: str) -> dict:
    """删除任务目录（输入、结果、assets）；上传记录标记为 deleted。"""
    if not jobs.delete_job(job_id):
        raise HTTPException(status_code=404, detail="job not found")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 统计 / 配置
# --------------------------------------------------------------------------- #


@app.get("/v1/models", summary="列出模型配置")
def list_models(role: str = "") -> dict:
    """``model_config``；``role=ocr|vlm`` 可筛选。api_key 脱敏。

    role：ocr=文字识别；vlm=识图。同 role 可多条，靠 ``model_name`` 区分。
    """
    return {"items": model_cfg.list_configs(role=role, mask_key=True)}


@app.put("/v1/models/{model_name}", summary="创建或更新模型配置")
def put_model(model_name: str, body: dict[str, Any]) -> dict:
    """按 ``model_name`` 唯一写入；body 需含 ``role``（ocr|vlm）。

    可选 ``expires_at``（``YYYY-MM-DD HH:MM:SS``）；传空字符串表示永不过期。
    """
    expires_raw = body.get("expires_at", ...)
    clear_expires = False
    expires_at: str | None = None
    if expires_raw is ...:
        pass
    elif expires_raw in (None, ""):
        clear_expires = True
    else:
        expires_at = str(expires_raw).strip()
    try:
        item = model_cfg.upsert_config(
            model_name=model_name,
            role=str(body.get("role") or ""),
            backend=body.get("backend"),
            base_url=body.get("base_url"),
            api_key=body.get("api_key"),
            enabled=body.get("enabled"),
            is_default=body.get("is_default"),
            expires_at=expires_at,
            clear_expires=clear_expires,
            extra=body.get("extra"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@app.post("/v1/models/{model_name}/default", summary="设为该 role 默认模型")
def set_default_model(model_name: str) -> dict:
    """切换默认：同 role 其它行 is_default 清零。"""
    try:
        item = model_cfg.set_default(model_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@app.get("/v1/uploads", summary="上传记录列表")
def list_uploads(status: str = "", limit: int = 50, offset: int = 0) -> dict:
    """``upload_record`` 分页列表，供统计/排查。"""
    return {
        "items": uploads.list_records(status=status, limit=limit, offset=offset),
    }


@app.get("/v1/uploads/stats", summary="上传统计汇总")
def upload_stats() -> dict:
    """按状态、后缀汇总。"""
    return uploads.stats_summary()
