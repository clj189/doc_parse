"""CAD 建筑/施工领域行业词库（黑话/术语）加载与消费。

目标：缩小「用户自然语言问法 ↔ 图纸抽取内容 / 检索索引」之间的词汇鸿沟。
- **抽取侧**：``classify_block_name`` 把图块名（中文名 / M-C 编号）归类为人类可读的
  门/窗，并解码 ``M0921`` → 宽 900×高 2100，写入构件文本与元数据，让向量/BM25 能命中
  “门 900×2100”这类表达。
- **检索侧**：``ENTITY_HINTS`` 给结构化检索更全的实体同义词（防火门/飘窗/承重墙…）；
  ``expand_cad_query`` 在 BM25 query 上做同义词双向扩展。
- **生成侧**：``format_cad_glossary_for_prompt`` 把行业黑话注入 system，让 LLM 理解术语。

词库本体在 ``data/cad_terms.json``，可随时补充而无需改代码。
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

DEFAULT_CAD_TERMS_PATH = Path(__file__).resolve().parent.parent / "data" / "cad_terms.json"

# 图块前缀 → 人类可读类型（用于 M/C 编号解码）。长前缀优先匹配。
_DOOR_PREFIX: dict[str, str] = {
    "mfm": "木质防火门", "gfm": "钢质防火门", "bfm": "人防防火门",
    "tlm": "推拉门", "ytm": "阳台推拉门", "blm": "玻璃门", "dlm": "地弹门",
    "hm": "防盗门", "zm": "子母门", "fm": "防火门", "m": "门",
}
_WINDOW_PREFIX: dict[str, str] = {
    "tlc": "推拉窗", "ytc": "阳台推拉窗", "lc": "铝合金窗",
    "bc": "百叶窗", "fc": "防虫窗", "gc": "高窗", "c": "窗",
}
_PREFIX_KIND: dict[str, str] = {**_DOOR_PREFIX, **_WINDOW_PREFIX}
# 长前缀优先（mfm 须先于 m 命中）
_PREFIX_ORDER = sorted(_PREFIX_KIND, key=len, reverse=True)


@lru_cache(maxsize=4)
def load_cad_terms(path: str | None = None) -> dict:
    """加载 CAD 领域词库 json；缺失/损坏返回空 dict（不阻塞主流程）。"""
    p = Path(path) if path else DEFAULT_CAD_TERMS_PATH
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _terms(key: str) -> tuple[str, ...]:
    data = load_cad_terms()
    vals = data.get(key, [])
    return tuple(vals) if isinstance(vals, list) else ()


# ---- 导出词表（供抽取/检索/生成侧直接使用）----
ROOM_TERMS: frozenset[str] = frozenset(_terms("room_keywords"))
DOOR_TERMS: frozenset[str] = frozenset(_terms("door_terms"))
WINDOW_TERMS: frozenset[str] = frozenset(_terms("window_terms"))
WALL_TERMS: frozenset[str] = frozenset(_terms("wall_terms"))
# 工程多专业构件/系统术语（结构/给排水/电气/暖通），用于 BM25 扩展与生成侧黑话注入
STRUCTURAL_TERMS: frozenset[str] = frozenset(_terms("structural_terms"))
PLUMBING_TERMS: frozenset[str] = frozenset(_terms("plumbing_terms"))
ELECTRICAL_TERMS: frozenset[str] = frozenset(_terms("electrical_terms"))
HVAC_TERMS: frozenset[str] = frozenset(_terms("hvac_terms"))
MEP_TERMS: frozenset[str] = STRUCTURAL_TERMS | PLUMBING_TERMS | ELECTRICAL_TERMS | HVAC_TERMS

# 结构化检索实体意图词（仅含真实抽取出的实体类型：door/window/dimension/room）
_SYN = load_cad_terms().get("entity_synonyms", {})
ENTITY_HINTS: dict[str, tuple[str, ...]] = {
    "dimension": _terms("dimension_terms") or ("开间", "进深", "宽度", "尺寸", "层高"),
    "room": tuple(_SYN.get("room", ())),
    "door": tuple(_SYN.get("door", ())),
    "window": tuple(_SYN.get("window", ())),
}


def _build_syn_groups() -> list[list[str]]:
    """query_synonym_groups：每个 {key:[syns]} 展开为 [key, *syns] 的等价组。"""
    data = load_cad_terms()
    groups: list[list[str]] = []
    for entry in data.get("query_synonym_groups", []):
        if not isinstance(entry, dict):
            continue
        for k, v in entry.items():
            grp = [k]
            if isinstance(v, list):
                grp.extend(str(x) for x in v)
            groups.append(grp)
    return groups


_SYN_GROUPS: list[list[str]] = _build_syn_groups()


# =========================================================================== #
# 图块名分类 + 编号解码
# =========================================================================== #
_LETTERS_RE = re.compile(r"([A-Za-z]+)", re.IGNORECASE)
_DIGITS_RE = re.compile(r"(\d+)")


def decode_block_code(name: str) -> dict | None:
    """解析图块名中的前缀/等级/尺寸编号。

    - ``M0921`` → 门，宽 900×高 2100（编号按「分米」编码：前 2 位宽、后 2 位高，×100 得 mm）
    - ``FM甲1021`` → 防火门，等级「甲」，宽 1000×高 2100
    - ``C1518`` → 窗，宽 1500×高 1800
    仅 4 位编号按 2+2 解码（业界主流写法）；其它长度不臆造尺寸，仅回传前缀。
    """
    if not name:
        return None
    lm = _LETTERS_RE.match(name)
    dm = _DIGITS_RE.search(name)
    if not (lm and dm):
        return None
    prefix = lm.group(1).lower()
    digits = dm.group(1)
    # 前缀与数字之间的「等级」字符（如 FM甲1021 的「甲」）
    level_m = re.search(r"[A-Za-z]+([^\d]+?)\d", name, re.IGNORECASE)
    level = level_m.group(1).strip() if level_m else ""
    if not re.search(r"[一-鿿]", level):  # 仅保留中文等级，丢弃 '-' 之类噪声
        level = ""
    width = height = None
    if len(digits) == 4:
        try:
            width = int(digits[:2]) * 100
            height = int(digits[2:]) * 100
        except ValueError:
            width = height = None
    return {
        "prefix": prefix,
        "digits": digits,
        "level": level,
        "width_mm": width,
        "height_mm": height,
    }


def _prefix_kind(prefix: str) -> str | None:
    p = (prefix or "").lower()
    for k in _PREFIX_ORDER:
        if p == k or p.startswith(k):
            return _PREFIX_KIND[k]
    return None


def classify_block_name(name: str) -> tuple[str, str, dict]:
    """把 CAD 图块名归类为人类可读类型。

    返回 ``(entity_type, human_label, attrs)``：
    - ``entity_type``：``door`` / ``window`` / ``block``（墙通常非 INSERT，归 block 但 label=墙）
    - ``human_label``：中文可读名（含等级/尺寸，如「防火门甲级」「门 宽900×高2100」）
    - ``attrs``：``{prefix, level, width_mm, height_mm}``（有的字段可能为空）
    """
    if not name:
        return ("block", "图块", {})
    n = name.strip()
    # 门窗表/材料表/做法表是注记表格，不是真实构件
    if "表" in n and any(x in n for x in ("门窗", "材料", "做法", "构件")):
        return ("block", "图块", {})
    # 中文术语优先（名已可读，直接采用）
    if any(t in n for t in DOOR_TERMS):
        return ("door", n, {})
    if any(t in n for t in WINDOW_TERMS):
        return ("window", n, {})
    if any(t in n for t in WALL_TERMS):
        return ("block", n, {})
    # 桩号块（ZH1-YB / ZH1-Y：ZH=桩号，YB/Y 为桩型后缀；结构基础图平面布置常见）
    if re.match(r"^ZH[\d\-]", n, re.IGNORECASE):
        return ("block", "桩（桩号）", {"prefix": "zh"})
    # 编号型（M/C/LC/TLM/FM…）
    dec = decode_block_code(n)
    if dec:
        kind = _prefix_kind(dec["prefix"])
        if kind:
            level = dec["level"]
            dim = ""
            if dec["width_mm"] and dec["height_mm"]:
                dim = f"宽{dec['width_mm']}×高{dec['height_mm']}"
            human = kind + (f"{level}级" if level else "") + (f"（{dim}）" if dim else "")
            attrs = {
                "prefix": dec["prefix"],
                "level": level,
                "width_mm": dec["width_mm"],
                "height_mm": dec["height_mm"],
            }
            etype = "door" if "门" in kind else ("window" if "窗" in kind else "block")
            return (etype, human, attrs)
    return ("block", "图块", {})


# =========================================================================== #
# 检索侧：query 同义词扩展 / 具体图纸目标判定
# =========================================================================== #
def expand_cad_query(query: str) -> str:
    """BM25 query 同义词双向扩展：问句含组内任一词，则追加其余同义词。

    与 ``lang_utils.expand_query_with_glossary`` 一致——只增强关键词召回，
    向量检索仍用原 query（BGE-M3 已跨语）。无命中原样返回。
    """
    if not query or not query.strip():
        return query
    q = query
    extra: list[str] = []
    for grp in _SYN_GROUPS:
        if not grp:
            continue
        if any(t and t in q for t in grp):
            for t in grp:
                if t and t not in q and t not in extra:
                    extra.append(t)
    if not extra:
        return query
    return q + " " + " ".join(extra)


def query_has_specific_cad_target(query: str) -> bool:
    """问句是否点名了具体房间/实体（用于放行被 _NON_CAD_DOC_HINTS 误伤的图纸查询）。

    如「三年级(2)班教室建筑面积」含「教室」（具体房间词）→ 视为具体图纸目标，
    不应被「建筑面积」等公文词屏蔽；而「项目总建筑面积」无具体房间名 → 仍应被屏蔽。
    注意：仅以「具体房间名 / 门·窗·墙·尺寸 实体词」判定，不含泛化的「面积/户型」同义词，
    避免「项目总建筑面积」这类纯公文指标绕过屏蔽。
    """
    q = query or ""
    if any(r in q for r in ROOM_TERMS):
        return True
    concrete = (
        set(DOOR_TERMS) | set(WINDOW_TERMS) | set(WALL_TERMS)
        | set(_terms("dimension_terms")) | MEP_TERMS
    )
    return any(t and t in q for t in concrete)


# =========================================================================== #
# 生成侧：行业黑话注入 system
# =========================================================================== #
def format_cad_glossary_for_prompt(max_terms: int = 80) -> str:
    """把行业黑话与多专业术语格式化为注入 system 的规则文本（生成侧术语对齐）。空表返回 ``""``。"""
    data = load_cad_terms()
    jargon = data.get("jargon", {})
    if not jargon:
        return ""
    items = list(jargon.items())[:max_terms]
    pairs = "；".join(f"{k}={v}" for k, v in items)
    # 附带多专业构件/系统术语清单，让 LLM 知道这些词属于可识别的图纸领域
    domains = []
    for label, key in (
        ("结构", "structural_terms"), ("给排水", "plumbing_terms"),
        ("电气", "electrical_terms"), ("暖通", "hvac_terms"),
    ):
        vals = data.get(key, [])
        if vals:
            domains.append(f"{label}（如：{', '.join(vals[:12])}）")
    dom_line = "；".join(domains) if domains else ""
    head = (
        "建筑/施工/机电领域术语（回答涉及以下黑话或多专业构件时，按释义准确理解，"
        "必要时用通俗语言向用户解释）："
    )
    body = pairs + ("。" if not dom_line else f"；\n【多专业构件/系统术语】{dom_line}。")
    return head + body


# =========================================================================== #
# 图纸文本清洗 / 房间去污染（真实天正炸开图抽取质量治理）
# =========================================================================== #

# ---- AutoCAD 控制码解码 ----------------------------------------------------
# 天正/AutoCAD 单行文字用 `%%` 引入控制序列，常见：
#   %%d/%%D=°  %%p/%%P=±  %%c/%%C=Φ  %%%=%  %%u/%%U=下划线开关  %%o/%%O=上划线开关
#   %%140~%%143=上/下标开关（m%%1402 = m²，%%142 关）  %%130~%%133=钢筋符号
#   %%nnn=Unicode 字符 nnn。未识别的数字码统一剥离（它们是格式化标记）。
_CONTROL_CODE_RE = re.compile(r"%%(\d{1,3}|[a-zA-Z%])")
_CONTROL_CODE_MAP = {
    "d": "°", "D": "°",
    "p": "±", "P": "±",
    "c": "Φ", "C": "Φ",
    "%": "%",
    "o": "", "O": "",          # 上划线开关 → 去标记
    "u": "", "U": "",          # 下划线开关 → 去标记
    "140": "", "141": "", "142": "", "143": "",   # 上/下标开关 → 去标记（保留正文）
    "130": "", "131": "", "132": "", "133": "",   # 钢筋符号（无法渲染）→ 剥离
    "134": "≤", "135": "≥",
}
# 未知数字控制码（%%200/%%202 等）也按格式化标记剥离，避免把数字码残留进文本。


def decode_cad_control_codes(s: str) -> str:
    """把 AutoCAD 文字里的 ``%%`` 控制码还原为可读字符。

    ``m%%1402`` → ``m2``（m² 的等价 ASCII 表达）、``%%c20`` → ``Φ20``、
    ``-3.650`` 原样保留（非控制码）。无法识别的数字码整体剥离。
    返回清洗后的文本，供抽取与检索统一使用。
    """
    if not s:
        return s

    def _repl(m: re.Match) -> str:
        code = m.group(1)
        if code.isdigit():
            return _CONTROL_CODE_MAP.get(code, "")   # 已知映射或剥离
        ch = code
        return _CONTROL_CODE_MAP.get(ch, ch)          # 字母码：已知映射，未知保留

    out = _CONTROL_CODE_RE.sub(_repl, s)
    # DXF 文本偶发孤立 surrogate，后续 hash / LLM 会炸；此处统一可 UTF-8 化
    try:
        out.encode("utf-8")
    except UnicodeEncodeError:
        out = out.encode("utf-8", errors="replace").decode("utf-8")
    return out


# ---- 房间图层黑白名单 ------------------------------------------------------
# 闭合多段线是否为「房间」候选，首先看它落在哪一层：
#   房间/墙体/平面图层上的闭合多段线 → 强房间信号；
#   尺寸/轴线/文字/图框/视口/填充/引线图层上的闭合多段线 → 一率不是房间（是标注/图框/详图）。
# 置信度参考：AutoCAD 图纸普遍用图层区分语义（见联网调研：房间靠墙/平面层闭合多段线 + 房间名标注识别）。
_ROOM_LAYER_DENY = (
    "dim", "尺寸", "标注", "axis", "轴线", "center", "轴",
    "text", "文字", "note", "说明", "title", "图框", "图签", "border",
    "viewport", "视口", "hatch", "填充", "leader", "引线", "sym", "符号",
    "furn", "家具", "eqpm", "设备", "defpoints", "column", "柱",
)
_ROOM_LAYER_ALLOW = (
    "wall", "墙体", "room", "房间", "plan", "平面", "arch", "建筑",
    "area", "面积", "space", "partition", "户型", "单元",
)


def _layer_signal(layer: str) -> int:
    """图层房间信号：-1 命中黑名单(必非房间) / +1 命中白名单(强房间) / 0 中性。"""
    if not layer:
        return 0
    low = layer.lower()
    if any(tok in low for tok in _ROOM_LAYER_DENY):
        return -1
    if any(tok in low for tok in _ROOM_LAYER_ALLOW):
        return 1
    return 0


# ---- 图层名语义解析 ----------------------------------------------------------
# 结构/基础图里，构件类型与尺寸常写在「图层名」上（PILE-HATCH-500=桩径500填充、
# PILE_TEXT=桩顶标高标注、DECK_DIM=底板尺寸），而图层上的文字实体本身只是裸数字/代号。
# 抽取时把图层语义解出来拼进文本，才能让「桩径多大 / 梁尺寸多少」这类问题被检索命中。
_LAYER_ENTITY = (
    ("pile", "桩"),
    ("beam", "梁"),
    ("column", "柱"),
    ("deck", "底板"),
    ("slab", "楼板"),
    ("dj", "独立基础"),
    ("ct", "承台"),
    ("zt", "柱"),
    ("wall", "墙"),
    ("found", "基础"),
    ("rein", "钢筋"),
    ("hole", "洞口"),
)
_LAYER_ATTR = (
    ("hatch", "填充"),
    ("text", "标注"),
    ("note", "注记"),
    ("dim", "尺寸"),
    ("num", "编号"),
)


def _seg_match(seg: str, tok: str) -> bool:
    """图层段匹配：≥3 字母前缀匹配（DECK→deck_text），2 字母须整段相等（CT≠section）。"""
    if len(tok) >= 3:
        return seg.startswith(tok)
    return seg == tok


def decode_layer_semantics(layer: str) -> str:
    """解析图层名中的工程语义，返回如「桩·填充·桩径500mm」；无已知语义返回 ``""``。

    规则：按分隔符把图层名拆段 → 主实体（PILE/BEAM/DECK/DJ/CT/…）→ 属性（HATCH/TEXT/DIM…）
    → 数字仅在主实体为「桩」时按桩径解释（PILE-HATCH-500 → 桩径500mm），其它实体不臆断尺寸。
    """
    if not layer:
        return ""
    segs = [s for s in re.split(r"[-_\\/ ]+", layer.lower()) if s]
    if not segs:
        return ""
    entity = attr = digits = ""
    for s in segs:
        if not entity:
            for tok, label in _LAYER_ENTITY:
                if _seg_match(s, tok):
                    entity = label
                    break
        if not attr:
            for tok, label in _LAYER_ATTR:
                if _seg_match(s, tok):
                    attr = label
                    break
        if not digits and s.isdigit():
            digits = s
    if not entity:
        return ""
    parts = [entity]
    if attr:
        parts.append(attr)
    if entity == "桩" and digits:
        d = int(digits)
        if 100 <= d <= 1200:  # 桩径合理范围（mm）
            parts.append(f"桩径{d}mm")
    return "·".join(parts)


# ---- 房间标签合法性 --------------------------------------------------------
# 真实图纸里，房间 bbox 内会有尺寸值(-3.650)、半径(R3900)、面积标注(面积：123.52m²)、
# 家具注记(成品桌椅)、防护栏杆等噪声文字，它们不能被当成「房间名」。
# 只有像房间名的文字（含房间关键词 / 短中文短语）才合法。
_ROOM_LABEL_REJECT = [
    r"^[-+]?[\d.,]+\s*$",          # 纯数字 / 标高（-3.650 / 3.650 / ±0.000）
    r"^R\d",                        # 半径标注（R3900）
    r"面积|详见|做法|说明|图集|余同|参见|索引|编号|比例|洞号|引线|标注|栏杆|桌椅|洁具|设备|管",
    r"[±=:：]",
]
_REJECT_RE = re.compile("|".join(f"(?:{p})" for p in _ROOM_LABEL_REJECT))

# 房间名形态字（短中文短语须含其一才认作房间名，避免「防护栏杆」被误判）
_ROOM_SUFFIX = set("间室房厅梯台场库箱井道廊馆楼厂站所堂厦铺阁院仓棚厕")


def is_valid_room_label(t: str) -> bool:
    """判断一段图面文字是否像「房间名」（而非尺寸/标高/注记噪声）。"""
    if not t:
        return False
    t = t.strip()
    if len(t) > 20:                 # 房间名都很短
        return False
    if _REJECT_RE.search(t):        # 命中任一噪声模式 → 非房间名
        return False
    if any(k in t for k in ROOM_TERMS):   # 命中房间关键词（教室/卫生间/储藏…）
        return True
    # 短中文短语须含「房间形态字」（间/室/房/厅/梯…），否则只算普通注记
    # 例：楼梯间/配电间/门厅 认；防护栏杆/成品桌椅 不认。
    cjk = sum(1 for ch in t if "一" <= ch <= "鿿")
    if cjk >= 2 and len(t) <= 10 and any(ch in _ROOM_SUFFIX for ch in t):
        return True
    return False


# ---- 面积合理性 ------------------------------------------------------------
# CAD 以毫米绘制：面积 mm² ÷ 1e6 = ㎡。真实学校建筑平面图中，单间房极少超过此上限
# （体育馆/报告厅除外，属少数）；远超者几乎必是图框/外包络/整层轮廓，不应计入房间面积。
ROOM_AREA_HARD_MAX_SQM = 20_000.0


def is_room_area_sane(sqm: float | None) -> bool:
    """单间房面积是否合理（用于抽取与聚合两处兜底剔除包络/异常块）。"""
    if sqm is None:
        return False
    if sqm < 0.3:                   # 噪声下限（<0.3㎡）
        return False
    if sqm > ROOM_AREA_HARD_MAX_SQM:
        return False
    return True
