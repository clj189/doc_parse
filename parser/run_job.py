"""执行一个解析任务：文件或 URL → result.json + assets。"""

from __future__ import annotations

import logging
from pathlib import Path

from config import get_settings
from parser.base import Document
from parser.cleaners import clean_documents
from parser.dispatch import ParseCategory, loader_for, resolve_category
from parser import jobs

logger = logging.getLogger(__name__)


def _docs_to_json(docs: list[Document]) -> list[dict]:
    out = []
    for d in docs:
        out.append(
            {
                "content": d.content or "",
                "content_class": d.content_class,
                "metadata": dict(d.metadata or {}),
            }
        )
    return out


def _rewrite_image_refs(docs: list[Document], assets: Path) -> list[dict]:
    assets = assets.resolve()
    listed: list[dict] = []
    seen: set[str] = set()
    for d in docs:
        ref = str((d.metadata or {}).get("image_ref") or "").strip()
        if not ref:
            continue
        p = Path(ref)
        if not p.is_file():
            cand = assets / p.name
            p = cand if cand.is_file() else p
        if not p.is_file():
            d.metadata["image_ref"] = ""
            continue
        resolved = p.resolve()
        try:
            resolved.relative_to(assets)
            in_assets = True
        except ValueError:
            in_assets = False
        if not in_assets:
            # 原图已由调用方持有，不随结果再传
            d.metadata["image_ref"] = ""
            continue
        name = resolved.name
        d.metadata["image_ref"] = name
        if name not in seen:
            seen.add(name)
            listed.append(
                {
                    "name": name,
                    "content_type": "image/png",
                    "size": resolved.stat().st_size,
                }
            )
    for extra in assets.iterdir():
        if not extra.is_file() or extra.name in seen:
            continue
        seen.add(extra.name)
        listed.append(
            {
                "name": extra.name,
                "content_type": "image/png",
                "size": extra.stat().st_size,
            }
        )
    return listed


def execute_job(job_id: str) -> None:
    meta = jobs.read_meta(job_id)
    if not meta:
        raise FileNotFoundError(f"job not found: {job_id}")
    settings = get_settings().model_copy(update={"cad_images_dir": str(jobs.assets_dir(job_id))})
    asset_root = Path(settings.cad_images_dir)

    url = str(meta.get("url") or "").strip()
    filename = str(meta.get("filename") or "")

    if url:
        category = ParseCategory.WEB
        docs = loader_for(category)().load(url)
    else:
        inp = jobs.input_dir(job_id)
        files = [p for p in inp.iterdir() if p.is_file()]
        if not files:
            raise ValueError("任务没有输入文件")
        path = files[0]
        suffix = Path(filename or path.name).suffix.lower()
        category = resolve_category(path, suffix)
        docs = loader_for(category)().load(str(path))

    # 按类型清洗（通用收尾 + 各类专项逻辑）
    docs = clean_documents(category, docs)

    if not docs:
        raise ValueError("解析结果为空")

    # 统一补 parse_category（免解析 Loader 已写；其它类型在此兜底）
    for d in docs:
        d.metadata.setdefault("parse_category", category.value)

    assets = _rewrite_image_refs(docs, asset_root)
    jobs.write_result(
        job_id,
        {
            "documents": _docs_to_json(docs),
            "assets": assets,
        },
    )
    jobs.mark_succeeded(job_id, doc_count=len(docs), asset_count=len(assets))
    logger.info(
        "parse ok job=%s category=%s docs=%d assets=%d",
        job_id[:12],
        category.value,
        len(docs),
        len(assets),
    )
