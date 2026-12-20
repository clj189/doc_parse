"""CAD 渲染、图框裁切与 DWG→DXF 转换。"""

from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from config import ROOT_DIR, Settings, get_settings

from parser.cad_lexicon import decode_cad_control_codes

logger = logging.getLogger(__name__)


def _resolve_converter_bin(name: str) -> str | None:
    """定位 DWG 转换器可执行文件，不依赖进程 PATH。

    搜索顺序：
    1. ``shutil.which``（PATH 已含的情形）
    2. 当前 Python 环境 ``<prefix>/Library/bin``、``<prefix>/bin``（conda/pixi 常见布局）
    3. base 环境（避免 venv 套壳后 prefix 与真实环境不一致）
    """
    found = shutil.which(name)
    if found:
        return found
    import sys
    candidates: list[Path] = []
    variants = [name, f"{name}.exe"] if os.name == "nt" else [name]
    for prefix in {sys.prefix, getattr(sys, "base_prefix", sys.prefix)}:
        p = Path(prefix)
        for sub in ("Library/bin", "bin", "Scripts"):
            for v in variants:
                candidates.append(p / sub / v)
    for c in candidates:
        if c.is_file():
            return str(c)
    return None



@dataclass(frozen=True)
class CadFrame:
    """Model 空间内一张施工图图框（世界坐标）。"""

    xmin: float
    ymin: float
    xmax: float
    ymax: float
    title: str = ""

    @property
    def width(self) -> float:
        return max(0.0, self.xmax - self.xmin)

    @property
    def height(self) -> float:
        return max(0.0, self.ymax - self.ymin)

    @property
    def area(self) -> float:
        return self.width * self.height

    def expand(self, margin_ratio: float = 0.03) -> CadFrame:
        mx = self.width * margin_ratio
        my = self.height * margin_ratio
        return CadFrame(
            self.xmin - mx,
            self.ymin - my,
            self.xmax + mx,
            self.ymax + my,
            title=self.title,
        )


def convert_dwg_to_dxf(
    dwg_path: str | Path,
    *,
    settings: Settings | None = None,
    out_dir: str | Path | None = None,
) -> Path:
    """将 DWG 转为 DXF；失败抛 ``RuntimeError``。"""
    settings = settings or get_settings()
    src = Path(dwg_path)
    if not src.is_file():
        raise FileNotFoundError(f"DWG 不存在: {src}")
    if src.suffix.lower() != ".dwg":
        raise ValueError(f"不是 DWG 文件: {src}")

    dest_dir = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="cad_dwg_"))
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_dxf = dest_dir / f"{src.stem}.dxf"

    backend = (settings.dwg_converter or "libredwg").strip().lower()
    custom = (settings.dwg_converter_bin or "").strip()
    errors: list[str] = []

    if backend in {"libredwg", "auto"}:
        try:
            return _run_libredwg(src, out_dxf, bin_path=custom or "dwg2dxf")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"libredwg: {exc}")
            if backend == "libredwg":
                raise RuntimeError(f"DWG→DXF 失败（libredwg）: {exc}") from exc

    if backend in {"oda", "auto"}:
        try:
            return _run_oda(src, dest_dir, out_dxf, bin_path=custom)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"oda: {exc}")
            if backend == "oda":
                raise RuntimeError(f"DWG→DXF 失败（ODA）: {exc}") from exc

    raise RuntimeError(
        "DWG→DXF 失败，请安装 LibreDWG(dwg2dxf) 或 ODA File Converter。"
        + (" 详情: " + "; ".join(errors) if errors else "")
    )


def _run_libredwg(src: Path, out_dxf: Path, *, bin_path: str) -> Path:
    exe = _resolve_converter_bin(bin_path) or bin_path
    cmd = [exe, "-o", str(out_dxf), str(src)]
    logger.info("dwg convert libredwg: %s", " ".join(cmd))
    # 用字节模式读取，避免 dwg2dxf 的 stderr 含非 UTF-8 字节（如 0xb9）触发 reader 线程解码异常
    proc = subprocess.run(cmd, capture_output=True, timeout=180)
    if proc.returncode != 0 or not out_dxf.is_file():
        raw = (proc.stderr or b"") + (proc.stdout or b"")
        err = raw.decode("utf-8", errors="replace").strip()[:500]
        raise RuntimeError(err or f"exit={proc.returncode}")
    return out_dxf


def _run_oda(src: Path, dest_dir: Path, out_dxf: Path, *, bin_path: str) -> Path:
    """ODA File Converter CLI：输入目录 → 输出目录，版本 ACAD2018 / DXF。"""
    exe_name = bin_path or "ODAFileConverter"
    exe = _resolve_converter_bin(exe_name) or exe_name
    in_dir = dest_dir / "_in"
    out_dir = dest_dir / "_out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    staged = in_dir / src.name
    if staged.resolve() != src.resolve():
        shutil.copy2(src, staged)
    cmd = [exe, str(in_dir), str(out_dir), "ACAD2018", "DXF", "0", "1"]
    logger.info("dwg convert oda: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    produced = out_dir / f"{src.stem}.dxf"
    if not produced.is_file():
        found = list(out_dir.glob("*.dxf"))
        if found:
            produced = found[0]
    if proc.returncode != 0 or not produced.is_file():
        err = (proc.stderr or proc.stdout or "").strip()[:500]
        raise RuntimeError(err or f"exit={proc.returncode}")
    if produced.resolve() != out_dxf.resolve():
        shutil.copy2(produced, out_dxf)
    return out_dxf


def detect_drawing_frames(
    layout,
    *,
    min_width: float = 3000.0,
    min_height: float = 2000.0,
    max_frames: int = 24,
) -> list[CadFrame]:
    """从大尺寸闭合/近似闭合 LWPOLYLINE 检测图框，贪心去重嵌套。"""
    candidates: list[CadFrame] = []
    try:
        polys = list(layout.query("LWPOLYLINE"))
    except Exception:  # noqa: BLE001
        polys = []

    for e in polys:
        try:
            pts = list(e.get_points("xy"))
            if len(pts) < 4:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            xmin, xmax = min(xs), max(xs)
            ymin, ymax = min(ys), max(ys)
            w, h = xmax - xmin, ymax - ymin
            if w < min_width or h < min_height:
                continue
            # 过滤极细长噪声
            if w / max(h, 1e-6) > 12 or h / max(w, 1e-6) > 12:
                continue
            title = _nearest_title(layout, xmin, ymin, xmax, ymax)
            candidates.append(CadFrame(xmin, ymin, xmax, ymax, title=title))
        except Exception:  # noqa: BLE001
            continue

    candidates.sort(key=lambda f: f.area, reverse=True)

    # 图框必须包含至少 1 个其他候选矩形，以区分"图纸外框"与"房间墙线"
    # 等内部闭合框。否则视为无图框（单图纸整图），退化为整图处理。
    def _nested_count(fr: CadFrame, cands: list[CadFrame]) -> int:
        return sum(1 for c in cands if c is not fr and _contains(fr, c))

    kept = [fr for fr in candidates if _nested_count(fr, candidates) >= 1]
    if not kept:
        return []

    final: list[CadFrame] = []
    for fr in sorted(kept, key=lambda f: f.area, reverse=True):
        if any(_iou(fr, k) > 0.55 or _contains(k, fr) for k in final):
            continue
        final.append(fr)
        if len(final) >= max_frames:
            break
    # 阅读顺序：上→下、左→右（CAD Y 向上）
    final.sort(key=lambda f: (-f.ymax, f.xmin))
    return final


def _contains(outer: CadFrame, inner: CadFrame) -> bool:
    return (
        outer.xmin <= inner.xmin
        and outer.ymin <= inner.ymin
        and outer.xmax >= inner.xmax
        and outer.ymax >= inner.ymax
        and outer.area > inner.area * 1.05
    )


def _iou(a: CadFrame, b: CadFrame) -> float:
    ix1, iy1 = max(a.xmin, b.xmin), max(a.ymin, b.ymin)
    ix2, iy2 = min(a.xmax, b.xmax), min(a.ymax, b.ymax)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    return inter / max(a.area + b.area - inter, 1e-9)


def _nearest_title(layout, xmin: float, ymin: float, xmax: float, ymax: float) -> str:
    """在图框内找带「图」或图号的文字作标题。"""
    best = ""
    best_score = -1
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    try:
        ents = list(layout.query("TEXT")) + list(layout.query("MTEXT"))
    except Exception:  # noqa: BLE001
        ents = []
    for e in ents:
        try:
            if e.dxftype() == "MTEXT" and hasattr(e, "plain_text"):
                text = decode_cad_control_codes(str(e.plain_text() or "").strip())
            else:
                text = decode_cad_control_codes(
                    str(getattr(e.dxf, "text", "") or "").strip()
                )
            if not text:
                continue
            insert = getattr(e.dxf, "insert", None)
            if insert is None:
                continue
            x, y = float(insert.x), float(insert.y)
            if not (xmin <= x <= xmax and ymin <= y <= ymax):
                continue
            score = 0
            if any(k in text for k in ("平面图", "立面图", "剖面图", "大样", "节点")):
                score += 5
            if "图" in text:
                score += 2
            if text.startswith("LA-") or text.startswith("A-"):
                score += 3
            # 偏下方标题栏加分
            if y < ymin + (ymax - ymin) * 0.25:
                score += 1
            dist = math.hypot(x - cx, y - cy)
            score += max(0.0, 2.0 - dist / max(xmax - xmin, 1.0))
            if score > best_score:
                best_score = score
                best = text.replace("\n", " ")[:80]
        except Exception:  # noqa: BLE001
            continue
    return best


def render_layout_png(
    dxf_path: str | Path,
    layout_name: str,
    out_png: str | Path,
    *,
    dpi: int | None = None,
    settings: Settings | None = None,
    frame: CadFrame | None = None,
) -> Path:
    """渲染 layout；若给 ``frame`` 则裁切到该图框（白底、黑线、加粗）。"""
    import ezdxf
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

    settings = settings or get_settings()
    dpi = int(dpi or settings.cad_render_dpi or 200)
    src = Path(dxf_path)
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.readfile(str(src))
    if layout_name == "Model" or layout_name == doc.modelspace().name:
        layout = doc.modelspace()
    else:
        try:
            layout = doc.layouts.get(layout_name)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"找不到 layout: {layout_name}") from exc

    # 按图框宽高比选画布，避免整图被压成细长条
    if frame is not None:
        fr = frame.expand(0.02)
        aspect = fr.width / max(fr.height, 1e-6)
        # 最长边约 16 inch @ dpi → 像素够 VLM 读标注
        if aspect >= 1:
            fig_w, fig_h = 16.0, max(6.0, 16.0 / aspect)
        else:
            fig_h, fig_w = 16.0, max(6.0, 16.0 * aspect)
    else:
        fig_w, fig_h = 16.0, 12.0

    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi, facecolor="white")
    ax = fig.add_axes([0.01, 0.01, 0.98, 0.98])
    ax.set_facecolor("white")
    ctx = RenderContext(doc)
    backend = MatplotlibBackend(ax)
    config = Configuration.defaults().with_changes(
        background_policy=BackgroundPolicy.WHITE,
        color_policy=ColorPolicy.BLACK,
        lineweight_scaling=2.0,
        min_lineweight=0.15,
    )
    try:
        Frontend(ctx, backend, config=config).draw_layout(layout, finalize=True)
        if frame is not None:
            fr = frame.expand(0.02)
            ax.set_xlim(fr.xmin, fr.xmax)
            ax.set_ylim(fr.ymin, fr.ymax)
            ax.set_aspect("equal", adjustable="box")
        ax.set_axis_off()
        fig.savefig(
            str(out),
            dpi=dpi,
            facecolor="white",
            edgecolor="none",
            bbox_inches="tight",
            pad_inches=0.05,
        )
    finally:
        plt.close(fig)

    if not out.is_file() or out.stat().st_size < 32:
        raise RuntimeError(f"渲染结果无效: {out}")
    logger.info(
        "cad render layout=%s frame=%s dpi=%s -> %s (%s bytes)",
        layout_name,
        bool(frame),
        dpi,
        out.name,
        out.stat().st_size,
    )
    return out


def cad_image_abs_path(image_ref: str, *, settings: Settings | None = None) -> Path | None:
    """解析 chunk.metadata.image_ref → 绝对路径；本地缺失时尝试 MinIO 回填。"""
    ref = (image_ref or "").strip()
    if not ref:
        return None
    p = Path(ref)
    if p.is_file():
        return p.resolve()
    settings = settings or get_settings()
    candidates = [
        ROOT_DIR / ref,
        Path(settings.cad_images_dir) / ref,
        ROOT_DIR / "data" / "cad_images" / ref,
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()

    # MinIO：image_ref 形如 data/cad_images/{space}/{file}.png
    try:
        from storage.object_store import cad_key, get_object_store

        store = get_object_store()
        if not store.enabled:
            return None
        parts = Path(ref.replace("\\", "/")).parts
        # .../cad_images/{space_id}/{fname}
        fname = parts[-1] if parts else ""
        space_id = parts[-2] if len(parts) >= 2 else "_default"
        if not fname:
            return None
        key = cad_key(space_id, fname)
        dest = Path(settings.cad_images_dir) / space_id / fname
        if store.fget_file(key, str(dest)) and dest.is_file():
            return dest.resolve()
    except Exception as exc:
        logger.warning("cad image minio fetch failed ref=%s: %s", ref[:80], exc)
    return None
