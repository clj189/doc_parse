"""CAD Loader：DXF/DWG → 构件/房间级结构化 Document（P-CAD-1 重构）。

设计目标（见 DEVELOPMENT_PLAN.md §21）：把"结构化图纸拍扁成纯文本"的错误路线，
改为按构件/房间聚合抽取，尺寸关联到它所指实体，并产出可过滤的结构化元数据。
每个构件/房间 → 一个短 Document（<512 字符，天然不被通用切分器切碎），
chunk 元数据下沉 entity_type / room_name / layer / measurement_mm / belongs_to / bbox。
"""

from __future__ import annotations

import hashlib
import logging
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import ROOT_DIR, Settings, get_settings

from parser.base import BaseLoader, Document
from parser.cad_lexicon import (
    ROOM_TERMS as _ROOM_KEYWORDS,
)
from parser.cad_lexicon import (
    _layer_signal,
    classify_block_name,
    decode_cad_control_codes,
    decode_layer_semantics,
    is_room_area_sane,
    is_valid_room_label,
)

logger = logging.getLogger(__name__)

_SAFE_SHEET = re.compile(r"[^\w\-]+", re.UNICODE)

# 房间/区域命名关键词（从领域词库加载，见 ingestion/cad_lexicon.ROOM_TERMS）
# 用于从图面文字中识别房间标签；词库可在 data/cad_terms.json 持续补充。


@dataclass
class CadComponent:
    """一个 CAD 构件/房间的结构化表示——抽取层与检索元数据之间的契约。"""

    entity_type: str  # room | door | window | dimension | note | block
    layer: str
    label: str  # 人类可读名/标题
    text: str  # 可检索的自然语言描述（同时含结构化信息）
    belongs_to: str = ""  # 所属房间/区域名（尺寸/门/注记归属）
    measurement: float | None = None  # 数值（绘制单位，通常 mm）
    unit: str = ""  # mm | m | "" 
    bbox: tuple[float, float, float, float] | None = None  # (xmin, ymin, xmax, ymax)
    meta: dict = field(default_factory=dict)  # 额外字段（block_name / area_sqm ...）


class CadLoader(BaseLoader):
    """建筑施工图 CAD → Document 列表。

    - ``.dxf``：ezdxf 直接解析
    - ``.dwg``：先转 DXF 再解析（需 LibreDWG/ODA）
    - Model 空间若检出多个图框 → **每图框一个渲染图 + 一组构件 Document**
    - 否则退化为每 layout 一组构件 Document
    """

    def __init__(
        self,
        *,
        space_id: str = "",
        doc_id: str = "",
        settings: Settings | None = None,
        render: bool = True,
        caption: bool | None = None,
    ) -> None:
        self.space_id = (space_id or "_default").strip() or "_default"
        self.doc_id = (doc_id or "").strip()
        self.settings = settings or get_settings()
        self.render = render
        self.caption = (
            bool(self.settings.cad_ingest_caption) if caption is None else bool(caption)
        )

    def load(self, source: str) -> list[Document]:
        if not self.settings.cad_enabled:
            raise ValueError("CAD 摄入未启用（CAD_ENABLED=false）")

        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"cad file not found: {source}")

        suffix = path.suffix.lower()
        if suffix not in {".dxf", ".dwg"}:
            raise ValueError(f"unsupported CAD type: {suffix}")

        dxf_path = path
        tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        try:
            if suffix == ".dwg":
                from parser.cad_render import convert_dwg_to_dxf

                tmp_dir = tempfile.TemporaryDirectory(prefix="cad_dwg_")
                dxf_path = convert_dwg_to_dxf(
                    path, settings=self.settings, out_dir=tmp_dir.name
                )

            return self._load_dxf(dxf_path, source_path=path)
        finally:
            if tmp_dir is not None:
                tmp_dir.cleanup()

    def _load_dxf(self, dxf_path: Path, *, source_path: Path) -> list[Document]:
        import ezdxf

        from parser.cad_render import detect_drawing_frames

        doc = ezdxf.readfile(str(dxf_path))
        layouts = list(doc.layouts)
        if not layouts:
            layouts = [doc.modelspace()]

        stem_id = self.doc_id or _safe_token(source_path.stem)
        layers = _list_layers(doc)
        docs: list[Document] = []

        for layout in layouts:
            name = getattr(layout, "name", None) or "Model"
            frames = []
            if name == "Model" or name == doc.modelspace().name:
                logger.info("cad detect frames layout=%s file=%s", name, source_path.name)
                frames = detect_drawing_frames(
                    layout,
                    min_width=float(getattr(self.settings, "cad_frame_min_width", 3000)),
                    min_height=float(getattr(self.settings, "cad_frame_min_height", 2000)),
                    max_frames=int(getattr(self.settings, "cad_max_frames", 24)),
                )

            if frames:
                logger.info(
                    "cad frames detected n=%d file=%s", len(frames), source_path.name
                )
                all_comps: list[CadComponent] = []
                for i, fr in enumerate(frames, start=1):
                    sheet = fr.title or f"{name}_图框{i}"
                    bbox = (fr.xmin, fr.ymin, fr.xmax, fr.ymax)
                    comps = extract_cad_components(
                        doc, layout, sheet=sheet, bbox=bbox, layers=layers
                    )
                    all_comps.extend(comps)
                # 跨图框去重：重叠/假图框会导致同一几何被抽多遍（房间面积被放大 N 倍）
                all_comps = _dedupe_comps(all_comps)
                image_ref = ""
                if self.render:
                    image_ref = self._try_render(
                        dxf_path,
                        sheet=name,
                        stem_id=stem_id,
                        tag=_safe_token(name),
                    )
                self._emit_components(
                    docs, all_comps, doc=doc, layout=layout,
                    source_path=source_path, sheet=name,
                    layers=layers, image_ref=image_ref, frame_index=0,
                )
            else:
                sheet = name
                comps = extract_cad_components(
                    doc, layout, sheet=sheet, bbox=None, layers=layers
                )
                comps = _dedupe_comps(comps)
                if not comps:
                    logger.info(
                        "cad skip empty layout=%s file=%s", name, source_path.name
                    )
                    continue
                image_ref = ""
                if self.render:
                    image_ref = self._try_render(
                        dxf_path, sheet=name, stem_id=stem_id, tag=_safe_token(name)
                    )
                self._emit_components(
                    docs, comps, doc=doc, layout=layout,
                    source_path=source_path, sheet=sheet,
                    layers=layers, image_ref=image_ref, frame_index=0,
                )

        if not docs:
            raise ValueError(f"CAD 未提取到可用构件: {source_path.name}")
        return docs

    def _emit_components(
        self,
        docs: list[Document],
        comps: list[CadComponent],
        *,
        doc: Any,
        layout: Any,
        source_path: Path,
        sheet: str,
        layers: list[str],
        image_ref: str,
        frame_index: int,
    ) -> None:
        # 1) 每个构件 → 一个结构化 Document（短文本，天然不被切分器切碎）
        for c in comps:
            docs.append(
                self._component_doc(
                    c,
                    source_path=source_path,
                    sheet=sheet,
                    layers=layers,
                    image_ref=image_ref,
                    frame_index=frame_index,
                )
            )
        # 2) 全图结构化摘要 Document（供 VLM caption / 兜底检索；不含拍扁的裸文本）
        # 摘要为空时复用已打开的 DXF doc/layout 抽文本；勿对 source_path（可能是 .dwg）再 readfile
        overview = components_summary_text(comps)
        if not overview.strip():
            overview = _extract_layout_text(
                doc, layout, sheet=sheet, layers=layers
            )
        docs.append(
            self._make_doc(
                overview,
                source_path=source_path,
                sheet=sheet,
                layers=layers,
                image_ref=image_ref,
                frame_index=frame_index,
                caption_this=self.caption,
                component_view=True,
            )
        )

    def _component_doc(
        self,
        c: CadComponent,
        *,
        source_path: Path,
        sheet: str,
        layers: list[str],
        image_ref: str,
        frame_index: int,
    ) -> Document:
        meta: dict[str, Any] = {
            "source": str(source_path),
            "doc_type": "cad",
            "content_class": "drawing",  # §23.9.5：显式收敛到 DRAWING 策略（不再仅依赖 doc_type 推断）
            "pre_chunked": True,
            "sheet": sheet,
            "layers": layers[:80],
            "image_ref": image_ref,
            "frame_index": frame_index,
            "entity_type": c.entity_type,
            "layer": c.layer or "",
            "belongs_to": c.belongs_to or "",
            "cad_caption": False,
        }
        if c.measurement is not None:
            meta["measurement_mm"] = round(float(c.measurement), 2)
            meta["unit"] = c.unit or "mm"
        if c.bbox is not None:
            meta["bbox"] = [round(v, 2) for v in c.bbox]
        meta.update({k: v for k, v in (c.meta or {}).items()})
        if c.entity_type == "room":
            meta["room_name"] = c.label
        if c.entity_type in {"door", "window", "block"}:
            meta["block_name"] = c.meta.get("block_name", "")
        return Document(content=c.text.strip(), metadata=meta)

    def _make_doc(
        self,
        text_body: str,
        *,
        source_path: Path,
        sheet: str,
        layers: list[str],
        image_ref: str,
        frame_index: int,
        caption_this: bool = False,
        component_view: bool = False,
    ) -> Document:
        caption = ""
        if caption_this and image_ref:
            caption = self._try_caption(image_ref)
        parts: list[str] = []
        if caption:
            parts.append(f"【图纸摘要】{caption}")
        parts.append(text_body)
        return Document(
            content="\n\n".join(parts).strip(),
            metadata={
                "source": str(source_path),
                "doc_type": "cad",
                "content_class": "drawing",  # §23.9.5：显式收敛到 DRAWING 策略
                "pre_chunked": True,
                "sheet": sheet,
                "layers": layers[:80],
                "image_ref": image_ref,
                "cad_caption": bool(caption),
                "frame_index": frame_index,
                "entity_type": "sheet_overview" if component_view else "cad_text",
                "layer": "",
                "belongs_to": "",
            },
        )

    def _try_render(
        self,
        dxf_path: Path,
        *,
        sheet: str,
        stem_id: str,
        tag: str,
        frame=None,
    ) -> str:
        try:
            from parser.cad_render import render_layout_png

            out_dir = Path(self.settings.cad_images_dir) / self.space_id
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{stem_id}_{tag}.png"
            out_png = out_dir / fname
            render_layout_png(
                dxf_path,
                sheet,
                out_png,
                dpi=self.settings.cad_render_dpi,
                settings=self.settings,
                frame=frame,
            )
            # 生产：同步上传 MinIO（本地仍保留作 VLM 缓存）
            try:
                from storage.object_store import cad_key, get_object_store

                store = get_object_store()
                if store.enabled and out_png.is_file():
                    store.put_file(
                        cad_key(self.space_id, fname),
                        str(out_png),
                        content_type="image/png",
                    )
            except Exception as exc:
                logger.warning("cad minio upload skipped: %s", exc)
            try:
                rel = out_png.resolve().relative_to(ROOT_DIR.resolve())
                return rel.as_posix()
            except ValueError:
                return str(out_png.resolve())
        except Exception as exc:  # noqa: BLE001
            logger.warning("cad render failed sheet=%s tag=%s: %s", sheet, tag, exc)
            return ""

    def _try_caption(self, image_ref: str) -> str:
        """VLM 摘要；超时/失败不阻断索引。"""
        timeout_s = float(getattr(self.settings, "cad_caption_timeout_s", 60) or 60)
        try:
            from concurrent.futures import ThreadPoolExecutor
            from concurrent.futures import TimeoutError as FuturesTimeout

            from generation.vlm import caption_cad_image

            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(
                    caption_cad_image, image_ref, settings=self.settings
                )
                try:
                    return fut.result(timeout=timeout_s) or ""
                except FuturesTimeout:
                    logger.warning(
                        "cad caption timeout %.0fs ref=%s", timeout_s, image_ref[:80]
                    )
                    fut.cancel()
                    return ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("cad caption skipped: %s", exc)
            return ""


# --------------------------------------------------------------------------- #
# 结构化抽取
# --------------------------------------------------------------------------- #

def _safe_token(name: str) -> str:
    s = _SAFE_SHEET.sub("_", (name or "sheet").strip()) or "sheet"
    return s[:80]


def _list_layers(doc) -> list[str]:
    try:
        return [layer.dxf.name for layer in doc.layers]
    except Exception:  # noqa: BLE001
        return []


def _point_in_bbox(
    x: float, y: float, bbox: tuple[float, float, float, float] | None
) -> bool:
    if bbox is None:
        return True
    xmin, ymin, xmax, ymax = bbox
    return xmin <= x <= xmax and ymin <= y <= ymax


def _bbox_of_points(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _shoelace_area(points: list[tuple[float, float]]) -> float:
    """多边形面积（绘制单位平方，通常 mm²）。"""
    n = len(points)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _looks_like_room_label(t: str) -> bool:
    return any(k in t for k in _ROOM_KEYWORDS)


def _materialize(layout) -> list[tuple[object, tuple | None]]:
    """物化 layout 实体并预计算每块包围盒，**只算一次**后挂回 layout 对象。

    真实大图（如 96MB 蓝图、30 万实体）每次 ``list(layout)`` 都要上百秒，
    而 ``_iter_entities`` 会被每个图框、每一遍抽取反复调用（24 帧 × 2 遍 ≈ 48 次），
    直接把整张图卡死/被系统强杀。把物化结果与实体包围盒缓存到 layout 上，
    后续调用只做 O(1) 的 bbox 相交判断，代价从 ~48×136s 降到 ~1×136s。

    返回的每项是 ``(entity, ent_bbox_or_None)``，``ent_bbox`` 为
    ``(minx, miny, maxx, maxy)``，计算失败则为 ``None``（不过滤、照常产出）。
    """
    cache = getattr(layout, "_rag_prepared", None)
    if cache is not None:
        return cache
    try:
        ents = list(layout)
    except Exception:  # noqa: BLE001
        ents = []
    prepared: list[tuple[object, tuple | None]] = []
    for e in ents:
        ebbox = None
        try:
            eb = e.bbox()
            if eb is not None:
                ebbox = (
                    float(eb.extmin[0]),
                    float(eb.extmin[1]),
                    float(eb.extmax[0]),
                    float(eb.extmax[1]),
                )
        except Exception:  # noqa: BLE001
            ebbox = None
        prepared.append((e, ebbox))
    try:
        layout._rag_prepared = prepared  # 随 ezdxf 文档对象一同销毁，不跨文档泄漏
    except Exception:
        pass
    return prepared


def _iter_entities(layout, bbox):
    for e, ebbox in _materialize(layout):
        if bbox is not None and ebbox is not None:
            # 实体包围盒与图框 bbox 不相交 → 直接跳过，避免后续昂贵的锚点/归属计算
            if (
                ebbox[2] < bbox[0]
                or ebbox[0] > bbox[2]
                or ebbox[3] < bbox[1]
                or ebbox[1] > bbox[3]
            ):
                continue
        yield e


def _anchor_of(e) -> tuple[float, float] | None:
    """取实体的空间锚点（用于归属到房间）。

    ⚠️ DIMENSION 的 ``dxf.insert`` 在 ezdxf 中默认是 ``(0,0)`` 的占位原点，
    不可作为其空间位置；必须改用 ``defpoint``/``defpoint2`` 的中点。故 DIMENSION
    优先于通用 ``insert`` 逻辑处理，否则所有尺寸锚点都会塌到 (0,0)、被错误归入
    含原点的房间（典型即第一间房）。
    """
    dxftype = (e.dxftype() or "").upper()
    if dxftype.startswith("DIMENSION"):
        try:
            p1 = getattr(e.dxf, "defpoint", None)
            p2 = getattr(e.dxf, "defpoint2", None)
            if p1 is not None and p2 is not None:
                return ((float(p1.x) + float(p2.x)) / 2, (float(p1.y) + float(p2.y)) / 2)
        except Exception:  # noqa: BLE001
            pass
    for attr in ("insert", "defpoint", "location", "center"):
        v = getattr(e.dxf, attr, None)
        if v is not None:
            try:
                return (float(v.x), float(v.y))
            except Exception:  # noqa: BLE001
                continue
    return None


def _text_of(e) -> str:
    dxftype = e.dxftype().upper()
    if dxftype == "MTEXT":
        try:
            return decode_cad_control_codes(str(e.plain_text() or "").strip())
        except Exception:  # noqa: BLE001
            return decode_cad_control_codes(str(getattr(e.dxf, "text", "") or "").strip())
    if dxftype == "TEXT":
        return decode_cad_control_codes(str(getattr(e.dxf, "text", "") or "").strip())
    return ""


def _find_room(
    point: tuple[float, float] | None,
    rooms: list[dict],
) -> str:
    """返回包含锚点的房间名；否则最近房间；无则空串。"""
    if not rooms or point is None:
        return ""
    x, y = point
    inside = [r for r in rooms if _point_in_bbox(x, y, r["bbox"])]
    if inside:
        return inside[0]["name"]
    # 最近（质心距离）
    best, best_d = "", 1e18
    for r in rooms:
        cx, cy = r["centroid"]
        d = (cx - x) ** 2 + (cy - y) ** 2
        if d < best_d:
            best_d, best = d, r["name"]
    return best


def extract_cad_components(
    doc,
    layout,
    *,
    sheet: str,
    bbox: tuple[float, float, float, float] | None = None,
    layers: list[str] | None = None,
) -> list[CadComponent]:
    """按构件/房间聚合抽取，尺寸关联到它所指实体。

    返回构件级结构化记录（room / dimension / door / window / note / block）。
    """
    rooms: list[dict] = []
    consumed_text_ids: set[str] = set()

    # ---------- 第一遍：识别房间/区域（闭合 LWPOLYLINE） ----------
    for e in _iter_entities(layout, bbox):
        try:
            if e.dxftype() != "LWPOLYLINE":
                continue
            if not (int(getattr(e.dxf, "flags", 0)) & 1):
                continue  # 非闭合
            layer = str(getattr(e.dxf, "layer", "") or "")
            # 图层黑名单：尺寸/轴线/文字/图框/视口/填充/引线层上的闭合多段线
            # 一律不是房间（是标注框/图框/详图碎线），直接跳过，避免噪声污染。
            if _layer_signal(layer) == -1:
                continue
            pts = [tuple(p[:2]) for p in e.get_points("xy")]
            if len(pts) < 4:
                continue
            rb = _bbox_of_points(pts)
            area_mm2 = _shoelace_area(pts)
            # 过滤图框本身 & 过小噪声
            if bbox is not None:
                fx0, fy0, fx1, fy1 = bbox
                farea = max(1.0, (fx1 - fx0) * (fy1 - fy0))
                if area_mm2 > 0.85 * farea:
                    continue
            if area_mm2 < 300_000:  # <0.3㎡ 视为噪声（图框内细碎多段线/标注碎线）
                # 注：阈值原定 4㎡，会把缩放后或本身偏小的合法房间
                # （卫生间/阳台/储藏间/衣帽间常 <4㎡）误删；真实噪声
                # （标注线、碎多段线）通常远小于 0.3㎡，故下调。
                continue
            centroid = ((rb[0] + rb[2]) / 2, (rb[1] + rb[3]) / 2)
            # 在房间内找标签与面积（几何面积为主，标签需像房间名）
            label, area_sqm, label_handle = _room_label_and_area(
                layout, rb, centroid, area_mm2
            )
            if label_handle:
                consumed_text_ids.add(label_handle)
            # 是否为「房间」取决于：标签像房间名，或落在墙体/平面白名单图层。
            # 二者皆否 → 该闭合多段线只是中性层上的普通封闭区域，不视为房间，跳过。
            label_valid = is_valid_room_label(label)
            allow_layer = _layer_signal(layer) == 1
            if not (label_valid or allow_layer):
                continue
            if not label_valid:
                # 白名单图层但图内无像样的房间名 → 用几何坐标占位名，不把噪声文字当房名
                label = f"区域{int(centroid[0])}_{int(centroid[1])}"
            if not is_room_area_sane(area_sqm):
                # 单间面积超硬上限（图框/外包络/整层轮廓）→ 不计入房间
                continue
            rooms.append(
                {
                    "label": label,
                    "name": _clean_room_name(label),
                    "bbox": rb,
                    "centroid": centroid,
                    "layer": layer,
                    "area_sqm": area_sqm,
                    "ent_id": id(e),
                }
            )
        except Exception:  # noqa: BLE001
            continue

    # 外包络剔除：最大闭合多段线若远大于次大者且包围其余（整层/建筑轮廓），
    # 它不是「房间」，从房间清单移除，避免聚合出「全屋 38642㎡」这类荒谬面积。
    rooms = _exclude_envelope(rooms)

    # ---------- 第二遍：分类其余实体 ----------
    components: list[CadComponent] = []

    # 先发房间组件
    for idx, r in enumerate(rooms, start=1):
        area_sqm = r["area_sqm"]
        txt = (
            f"房间/区域：{r['label']}（图层 {r['layer'] or '默认'}）。"
            f"几何范围 X={r['bbox'][0]:.0f}~{r['bbox'][2]:.0f}，"
            f"Y={r['bbox'][1]:.0f}~{r['bbox'][3]:.0f}，"
            f"面积≈{area_sqm:.1f}㎡。"
        )
        components.append(
            CadComponent(
                entity_type="room",
                layer=r["layer"],
                label=r["label"],
                text=txt,
                measurement=area_sqm,
                unit="sqm",
                bbox=r["bbox"],
                meta={"area_sqm": round(area_sqm, 2), "room_index": idx},
            )
        )

    for e in _iter_entities(layout, bbox):
        try:
            dxftype = (e.dxftype() or "").upper()
            ent_handle = str(getattr(e.dxf, "handle", "") or "")
            anchor = _anchor_of(e)
            if anchor is not None and bbox is not None and not _point_in_bbox(
                anchor[0], anchor[1], bbox
            ):
                continue
            belongs = _find_room(anchor, rooms)

            if dxftype.startswith("DIMENSION") or dxftype in {
                "ALIGNED_DIMENSION",
                "LINEAR_DIMENSION",
                "RADIAL_DIMENSION",
                "DIAMETER_DIMENSION",
                "ANGULAR_DIMENSION",
            }:
                raw = None
                try:
                    raw = e.get_measurement()
                except Exception:  # noqa: BLE001
                    raw = None
                override = decode_cad_control_codes(
                    str(getattr(e.dxf, "text", "") or "").strip()
                )
                # ezdxf 默认用 "<>" 作测量值占位符，需回退到实测值
                label = override if override and override != "<>" else (
                    f"{raw:.0f}" if raw is not None else ""
                )
                if not label:
                    continue
                layer = str(getattr(e.dxf, "layer", "") or "")
                sem = decode_layer_semantics(layer)
                txt = (
                    f"尺寸标注：{label}。"
                    f"测量值 {raw:.0f}mm（图层 {layer}{('，' + sem) if sem else ''}），"
                    f"所属构件/房间：{belongs or '未归属'}。"
                )
                components.append(
                    CadComponent(
                        entity_type="dimension",
                        layer=layer,
                        label=label,
                        text=txt,
                        belongs_to=belongs,
                        measurement=float(raw) if raw is not None else None,
                        unit="mm",
                        bbox=None,
                        meta={"dim_raw": label},
                    )
                )
            elif dxftype == "INSERT":
                bname = str(getattr(e.dxf, "name", "") or "").strip()
                if not bname:
                    continue
                layer = str(getattr(e.dxf, "layer", "") or "")
                etype, human, attrs = classify_block_name(bname)
                dim_txt = ""
                if attrs.get("width_mm") and attrs.get("height_mm"):
                    dim_txt = f"（宽{attrs['width_mm']}×高{attrs['height_mm']}）"
                sem = decode_layer_semantics(layer)
                txt = (
                    f"{human}{dim_txt}：图块 {bname}（图层 {layer}{('，' + sem) if sem else ''}），"
                    f"位于 {belongs or '未归属'}。"
                )
                components.append(
                    CadComponent(
                        entity_type=etype,
                        layer=layer,
                        label=human,
                        text=txt,
                        belongs_to=belongs,
                        meta={"block_name": bname, **{k: v for k, v in attrs.items() if v}},
                    )
                )
            elif dxftype in {"TEXT", "MTEXT"}:
                if ent_handle in consumed_text_ids:
                    continue
                t = _text_of(e)
                if not t:
                    continue
                if anchor is not None and bbox is not None and not _point_in_bbox(
                    anchor[0], anchor[1], bbox
                ):
                    continue
                layer = str(getattr(e.dxf, "layer", "") or "")
                sem = decode_layer_semantics(layer)
                txt = f"文字注记：{t}（图层 {layer}{('，' + sem) if sem else ''}），位于 {belongs or '未归属'}。"
                components.append(
                    CadComponent(
                        entity_type="note",
                        layer=layer,
                        label=t[:40],
                        text=txt,
                        belongs_to=belongs,
                    )
                )
        except Exception:  # noqa: BLE001
            continue

    return components


def _parse_area_sqm(t: str) -> float | None:
    """从文本解析面积（㎡ / m² / m2 / 平方米），返回平方米数值；否则 None。"""
    for pat in (
        r"([\d.]+)\s*㎡",
        r"([\d.]+)\s*m²",
        r"([\d.]+)\s*m2",
        r"([\d.]+)\s*平方米",
    ):
        m = re.search(pat, t, re.IGNORECASE)
        if m:
            return float(m.group(1))
    return None


def _clean_room_name(label: str) -> str:
    """剥离面积/单位后缀，得到干净房间名（"主卧 15.1㎡"→"主卧"）。"""
    s = re.sub(r"[\d.]+\s*(㎡|m²|m2|平方米)", "", label or "")
    s = re.sub(r"[\s()（）\-]+", "", s)
    return s or (label or "").strip()


def _room_label_and_area(
    layout, rb, centroid, area_mm2
) -> tuple[str, float, str | None]:
    """在房间 bbox 内挑一个「像房间名」的标签，并解析面积。

    返回 ``(label, area_sqm, label_handle)``；``label_handle`` 是被选为标签的
    文本实体 handle，供主循环跳过避免重复成 note。

    设计（治理抽取噪声）：
    - **面积以几何面积为主**：图纸上的「面积：123.52m²」文字标签常与真实多边形
      几何面积不符（是标注/图框残留），且会污染聚合，故几何面积优先；仅当文字
      面积与几何面积数量级一致（[0.3, 3×]）时才用更精确的图面标注值。
    - **标签优先选「合法房间名」**：尺寸值(-3.650)、半径(R3900)、面积标注、
      家具注记等噪声文字评分最低，不应成为房间名。
    """
    fallback_area = area_mm2 / 1_000_000.0
    cands: list[tuple[str, str]] = []  # (handle, text)
    area_from_text: float | None = None
    for e in _iter_entities(layout, rb):
        try:
            if e.dxftype() not in {"TEXT", "MTEXT"}:
                continue
            t = _text_of(e)
            if not t:
                continue
            ins = getattr(e.dxf, "insert", None)
            if ins is None:
                continue
            if not _point_in_bbox(float(ins.x), float(ins.y), rb):
                continue
            h = str(getattr(e.dxf, "handle", "") or "")
            cands.append((h, t))
            # 面积优先从第一个含面积单位的文字解析（仅作几何面积的交叉校验源）
            if area_from_text is None:
                m = _parse_area_sqm(t)
                if m is not None:
                    area_from_text = m
        except Exception:  # noqa: BLE001
            continue

    if not cands:
        return f"区域{int(centroid[0])}_{int(centroid[1])}", fallback_area, None

    # 选最佳标签：合法房间名(强) > 含房间关键词 > 短
    best = None
    best_score = -1
    for h, t in cands:
        score = 0
        if is_valid_room_label(t):
            score += 10
        elif _looks_like_room_label(t):
            score += 4
        if len(t) <= 8:
            score += 1
        if score > best_score:
            best_score, best = score, (h, t)
    h_label, t_label = best

    # 面积：几何为主；若文字面积与几何数量级一致，用更精确的图面标注值
    area_sqm = fallback_area
    if area_from_text is not None and 0.3 * fallback_area <= area_from_text <= 3.0 * fallback_area:
        area_sqm = area_from_text
    return t_label.replace("\n", " ")[:40], area_sqm, h_label


def _exclude_envelope(rooms: list[dict]) -> list[dict]:
    """剔除「外包络 / 整层轮廓」这类最大闭合多段线（它不是房间）。

    判定：按面积降序，若最大者 > 5× 次大者，且最大者 bbox 包围次大者质心
    （即它是包含其余房间的总轮廓）→ 移除最大者。可能递归一层（嵌套轮廓）。
    """
    if len(rooms) < 2:
        return rooms
    ordered = sorted(rooms, key=lambda r: r.get("area_sqm", 0.0) or 0.0, reverse=True)
    top, second = ordered[0], ordered[1]
    top_area = top.get("area_sqm", 0.0) or 0.0
    snd_area = second.get("area_sqm", 0.0) or 0.0
    if snd_area > 0 and top_area > 5.0 * snd_area:
        tb = top.get("bbox")
        sc = second.get("centroid")
        if tb and sc and _point_in_bbox(sc[0], sc[1], tb):
            return ordered[1:]  # 丢弃最大轮廓，返回其余
    return rooms


_PLACEHOLDER_ROOM_RE = re.compile(r"^区域-?\d+[-_]\d+$")


def _is_placeholder_room(c: CadComponent) -> bool:
    """房间标签是「坐标占位名」（区域<x>_<y>，未匹配到真实房间名）。"""
    return c.entity_type == "room" and bool(_PLACEHOLDER_ROOM_RE.match(c.label or ""))


def _stable_hash(s: str) -> str:
    return hashlib.md5((s or "").encode("utf-8", "replace")).hexdigest()[:12]


def _dedupe_comps(comps: list[CadComponent]) -> list[CadComponent]:
    """跨图框去重：同一几何实体（相同 bbox+类型）在多个重叠图框内被重复抽取时只留一份。

    - 有 bbox 的实体（房间/部分构件）用 ``(entity_type, 四舍五入bbox)`` 作键；
      相同多边形在重叠图框中 bbox 完全一致 → 自然合并。
    - 无 bbox 的实体（尺寸/注记/块）用 ``(entity_type, label, 文本哈希)`` 作键，
      避免把相似但不同的注记误并。
    - 合并冲突时优先保留「有真实房间名」的一份（占位名被更具体的覆盖）。
    """
    seen: dict[tuple, int] = {}
    out: list[CadComponent] = []
    for c in comps:
        if c.bbox is not None:
            key = (c.entity_type, tuple(round(v, 1) for v in c.bbox))
        else:
            key = (c.entity_type, c.label, _stable_hash(c.text))
        if key in seen:
            existing = out[seen[key]]
            # 占位名 → 真实名：用更具体的一份替换
            if _is_placeholder_room(existing) and not _is_placeholder_room(c):
                out[seen[key]] = c
            continue
        seen[key] = len(out)
        out.append(c)
    return out


def components_summary_text(comps: list[CadComponent]) -> str:
    """全图结构化摘要（供 VLM caption / 兜底检索），不再拍扁裸文本。"""
    if not comps:
        return ""
    lines: list[str] = ["【CAD图纸结构化摘要】"]
    rooms = [c for c in comps if c.entity_type == "room"]
    dims = [c for c in comps if c.entity_type == "dimension"]
    doors = [c for c in comps if c.entity_type == "door"]
    wins = [c for c in comps if c.entity_type == "window"]
    notes = [c for c in comps if c.entity_type == "note"]

    if rooms:
        lines.append("房间/区域：" + " / ".join(r.label for r in rooms))
    if dims:
        lines.append("尺寸标注（按归属）：")
        by_room: dict[str, list[str]] = {}
        for d in dims:
            by_room.setdefault(d.belongs_to or "未归属", []).append(d.label)
        for rn, vals in by_room.items():
            lines.append(f"  - {rn}：{', '.join(vals)}")
    if doors:
        lines.append("门：" + ", ".join(f"{d.belongs_to or '?'}-{d.label}" for d in doors))
    if wins:
        lines.append("窗：" + ", ".join(f"{w.belongs_to or '?'}-{w.label}" for w in wins))
    if notes:
        lines.append("文字注记：" + " / ".join(n.label for n in notes[:60]))
    return "\n".join(lines).strip()


def _extract_layout_text(
    doc,
    layout,
    *,
    sheet: str,
    bbox: tuple[float, float, float, float] | None = None,
    layers: list[str] | None = None,
) -> str:
    """兜底：旧版平铺抽取（仅在组件为空时用于 overview）。"""
    lines: list[str] = [f"【CAD图纸】sheet={sheet}"]
    layer_names = layers if layers is not None else _list_layers(doc)
    if layer_names:
        lines.append("图层: " + ", ".join(layer_names[:80]))

    texts: list[str] = []
    dims: list[str] = []
    blocks: Counter[str] = Counter()

    entities = list(layout) if layout is not None else []
    for e in entities:
        dxftype = (e.dxftype() or "").upper()
        try:
            if dxftype == "TEXT":
                t = decode_cad_control_codes(str(getattr(e.dxf, "text", "") or "").strip())
                if t:
                    texts.append(t)
            elif dxftype == "MTEXT":
                t = ""
                if hasattr(e, "plain_text"):
                    t = decode_cad_control_codes(str(e.plain_text() or "").strip())
                if not t:
                    t = str(getattr(e.dxf, "text", "") or "").strip()
                if t:
                    texts.append(t)
            elif dxftype.startswith("DIMENSION"):
                raw = ""
                if hasattr(e, "get_measurement"):
                    try:
                        raw = str(e.get_measurement())
                    except Exception:  # noqa: BLE001
                        raw = ""
                label = str(getattr(e.dxf, "text", "") or "").strip() or raw
                if label:
                    dims.append(label)
            elif dxftype == "INSERT":
                bname = str(getattr(e.dxf, "name", "") or "").strip()
                if bname:
                    blocks[bname] += 1
        except Exception:
            continue

    if texts:
        seen: set[str] = set()
        uniq: list[str] = []
        for t in texts:
            if t not in seen:
                seen.add(t)
                uniq.append(t)
        lines.append("图面文字:")
        lines.extend(f"- {t}" for t in uniq[:200])
    if dims:
        lines.append("尺寸标注:")
        lines.extend(f"- {d}" for d in dims[:200])
    if blocks:
        lines.append("块参照:")
        for name, cnt in blocks.most_common(80):
            lines.append(f"- {name} x{cnt}")
    return "\n".join(lines).strip()
