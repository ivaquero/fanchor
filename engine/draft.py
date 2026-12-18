"""草稿契约：大模型只输出结构化 JSON，编号与计数一律由渲染器补。

为什么不让模型直接写 Markdown：题号、`question_count`、`question_ids`、等级前缀
这些「抄一遍就会错」的东西，一旦交给模型，校验失败时你分不清是内容不对还是格式
不对。这里把契约收窄成「一题一句话 + 等级 + 提示词」，其余全部由 `render.py` 推导。

模块只依赖标准库，也不引用语言身份：同一份草稿在法语与西语下走同一套规则，语言
差异全部来自配置（`cfg`）与语言档案（`Profile`）。"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .corner_bank import CJK, KINDS, RANK

__all__ = [
    "DraftError",
    "from_bank",
    "normalize",
    "slugify",
    "validate",
]

# 只允许「小写字母 / 数字 / 连字符」，与题库文件名一致 —— 文件名就是 slug。
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# CJK 直接从 corner_bank 导入：草稿层与题库闸门必须守同一条底线。曾有两套正则，
# 草稿层的窄一截（漏 \u2e80-\u2fff 与 \u3000-\u303f），让全角标点过得了草稿校验、
# 却在渲染后的题库自检里才炸 —— 错误分类从「可回传模型重试」变成「要人看」。

# 提示词条数：配置里叫 `hint_count_range`，默认 3–5。
DEFAULT_HINTS = (3, 5)


class DraftError(Exception):
    """草稿不合契约。`errors` 逐条对应字段路径，前端可原样回传给模型重试。"""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


def slugify(text: str) -> str:
    """把话题名压成文件名：去重音、转小写、非字母数字压成单个连字符。"""
    folded = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(c for c in folded if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_only.lower()).strip("-")
    return slug or "script"


def _text(value: object) -> str:
    """折叠空白：题文 / 提示词 / 标题里的换行与连续空白一律收成单个空格。

    模型在 JSON 字符串里写 `\\n` 很常见；不折叠的话 md 的题面行会被拆断，
    `verify_md_text` 回查必然报「文稿与题库不一致」，整次生成在最后一步 422。"""
    return " ".join(str(value or "").split())


def _as_hints(value: object, errors: list[str], where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{where}.hints 应为字符串数组")
        return []
    out: list[str] = []
    for i, hint in enumerate(value):
        # `·` 是 md 里提示词的分隔符（`question_lines` 用 " · " 拼接、回查按它拆），
        # 提示词本身带着它会让一条变两条，回查必红 —— 换成连字符。
        word = _text(hint).replace("·", "-")
        if not word:
            errors.append(f"{where}.hints[{i}] 为空")
            continue
        if CJK.search(word):
            errors.append(f"{where}.hints[{i}] 含非目标语言字符：{word!r}")
            continue
        out.append(word)
    # 重复词条只会让提示行变长，不去重就等着同一行出现两次同一个词。
    return list(dict.fromkeys(out))


def _clean_question(raw: object) -> object:
    """题目文本层的收敛：折叠题文 / 提示词空白、替换 `·`。

    只处理对象项；非对象原样返回，留给 `validate` 报「应为对象」。`normalize` 之后
    的草稿就是 `build_bank` / `question_lines` 的输入，所以收敛必须发生在这一层，
    否则 md 里仍是带换行的原样文本。"""
    if not isinstance(raw, dict):
        return raw
    out = dict(raw)
    out["text"] = _text(raw.get("text"))
    hints = raw.get("hints")
    if isinstance(hints, list):
        out["hints"] = [_text(h).replace("·", "-") for h in hints]
    return out


def _question(raw: object, where: str, errors: list[str], default_cefr: str) -> dict:
    if not isinstance(raw, dict):
        errors.append(f"{where} 应为对象")
        return {"text": "", "cefr": default_cefr, "hints": []}
    text = _text(raw.get("text"))
    if not text:
        errors.append(f"{where}.text 为空")
    elif CJK.search(text):
        errors.append(f"{where}.text 含非目标语言字符：{text[:40]!r}")
    cefr = _text(raw.get("cefr")).upper() or default_cefr
    if cefr not in RANK:
        errors.append(f"{where}.cefr={cefr!r} 不在 {'/'.join(RANK)}")
    return {
        "text": text,
        "cefr": cefr,
        "hints": _as_hints(raw.get("hints"), errors, where),
    }


def normalize(raw: object) -> dict:
    """把模型给的松散对象收成契约形状：去空白、补默认值、去重。

    **只做无争议的收敛**：不替模型补题目、不改题文、不猜等级。补一个默认等级
    看起来「更宽容」，实际是把「这段没写等级」这件事藏起来，等闸门在别处报错。"""
    if not isinstance(raw, dict):
        raise DraftError(["草稿顶层应为对象"])
    meta_raw = raw.get("meta")
    meta = meta_raw if isinstance(meta_raw, dict) else {}
    topic_label = _text(meta.get("topic_label"))
    slug = _text(meta.get("slug")).lower() or slugify(topic_label)
    kind = _text(meta.get("kind")) or "corner_script"
    host_raw = raw.get("host")
    host_raw = host_raw if isinstance(host_raw, dict) else {}
    host: dict[str, Any] = {}
    for key in ("ouverture", "theme", "cloture"):
        value = _text(host_raw.get(key))
        if value:
            host[key] = value
    ice = host_raw.get("brise_glace")
    if isinstance(ice, str):
        ice = {"text": ice}
    if isinstance(ice, dict):
        host["brise_glace"] = ice

    parts_raw = raw.get("parts")
    parts_in: list[Any] = parts_raw if isinstance(parts_raw, list) else []
    parts: list[dict] = []
    for i, part in enumerate(parts_in):
        if not isinstance(part, dict):
            continue
        qs_raw = part.get("questions")
        parts.append(
            {
                "label": _text(part.get("label")),
                "intro": _text(part.get("intro")),
                "questions": [
                    _clean_question(q)
                    for q in (qs_raw if isinstance(qs_raw, list) else [])
                ],
            }
        )

    vocab: list[dict] = []
    vocab_raw = raw.get("vocab")
    for item in vocab_raw if isinstance(vocab_raw, list) else []:
        if not isinstance(item, dict):
            continue
        word = _text(item.get("word"))
        if not word:
            continue
        vocab.append(
            {
                "pos": _text(item.get("pos")),
                "word": word,
                "example": _text(item.get("example")),
            }
        )

    grammar_raw = meta.get("grammar")
    grammar = (
        [_text(g) for g in grammar_raw if _text(g)]
        if isinstance(grammar_raw, list)
        else []
    )
    top_raw = raw.get("questions")
    return {
        "meta": {
            "slug": slug,
            "kind": kind,
            "topic_label": topic_label,
            "title": _text(meta.get("title")) or topic_label,
            "grammar": grammar,
        },
        "host": host,
        "parts": parts,
        "questions": [
            _clean_question(q) for q in (top_raw if isinstance(top_raw, list) else [])
        ],
        "vocab": vocab,
    }


def _pair(value: object, default: tuple[int, int]) -> tuple[int, int]:
    """配置里的 `[下限, 上限]`：形状不对就退回默认值。

    直接 `tuple(...) or default` 会让 `per_part: [8]` 这类坏配置通过，然后在
    校验里 `rng[1]` 抛 IndexError —— 那是渲染层的崩溃，不是能给模型的反馈。"""
    got = value if isinstance(value, (list, tuple)) else ()
    return (int(got[0]), int(got[1])) if len(got) == 2 else default


def _limits(cfg, structure: dict | None) -> dict:
    """结构约束：优先取语言档案的 `structure`，缺省回落到通用值。"""
    st = dict(structure or {})
    hint_range = DEFAULT_HINTS
    if cfg is not None:
        rng = getattr(getattr(cfg, "constraints", None), "hint_words_range", None)
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            hint_range = (int(rng[0]), int(rng[1]))
    return {
        "corner_parts": int(st.get("corner_parts") or 3),
        "corner_total": int(st.get("corner_total") or 30),
        "corner_tolerance": int(st.get("corner_tolerance") or 2),
        "per_part": _pair(st.get("per_part"), (8, 12)),
        "hint_range": hint_range,
        "stations": int(st.get("stations") or 0),
        "per_station": _pair(st.get("per_station"), (0, 0)),
    }


def validate(draft: dict, cfg=None, structure: dict | None = None) -> list[str]:
    """按契约逐层检查，返回可直接回传给模型的错误清单（空列表即通过）。"""
    errors: list[str] = []
    meta = draft.get("meta") or {}
    kind = _text(meta.get("kind"))
    slug = _text(meta.get("slug"))
    label = _text(meta.get("topic_label"))

    if kind not in KINDS:
        errors.append(f"meta.kind={kind!r} 不在 {sorted(KINDS)}")
    if not SLUG_RE.match(slug):
        errors.append(f"meta.slug={slug!r} 只能由小写字母 / 数字 / 连字符组成")
    if not label:
        errors.append("meta.topic_label 为空")
    elif CJK.search(label):
        errors.append(f"meta.topic_label 含非目标语言字符：{label!r}")
    title = _text(meta.get("title"))
    if title and CJK.search(title):
        errors.append(f"meta.title 含非目标语言字符：{title!r}")

    lim = _limits(cfg, structure)
    host = draft.get("host") or {}
    ice = host.get("brise_glace") or {}
    parts = draft.get("parts") or []

    if kind == "corner_script":
        if len(parts) != lim["corner_parts"]:
            errors.append(f"parts 应为 {lim['corner_parts']} 部分，实际 {len(parts)}")
        if not _text(ice.get("text")):
            errors.append("host.brise_glace.text 为空（圆桌脚本必须有破冰题）")
    elif kind == "field_script":
        want = lim["stations"] or 5
        if not 1 <= len(parts) <= want:
            errors.append(f"parts 应为 1–{want} 个站点，实际 {len(parts)}")
    elif kind == "drill":
        if parts:
            errors.append("drill 不分段：请把题目放进顶层 questions，parts 留空")
        if not draft.get("questions"):
            errors.append("drill 的顶层 questions 为空")

    # 破冰题的等级：缺省取本稿第一道写了等级的题（drill 没有 parts，取顶层题目），
    # 全都没写时用 B1。
    pool = parts or [{"questions": draft.get("questions") or []}]
    fallback_cefr = next(
        (
            _text(q.get("cefr")).upper()
            for part in pool
            for q in part.get("questions") or []
            if isinstance(q, dict) and _text(q.get("cefr")).upper() in RANK
        ),
        "B1",
    )

    texts: dict[str, str] = {}
    lo_h, hi_h = lim["hint_range"]

    def per_question(qs: list, tag: str) -> None:
        """逐题三查：结构合法、题文不与本稿别处重复、提示词条数在区间内。

        `tag` 只决定报错前缀，分段题与 drill 的顶层题走同一套判据 —— 以前
        drill 只查结构，重复题与提示词条数一路放行到渲染才炸。"""
        for qi, raw in enumerate(qs):
            spot = f"{tag}[{qi}]"
            q = _question(raw, spot, errors, fallback_cefr)
            if not q["text"]:
                continue
            key = " ".join(q["text"].split()).casefold()
            if key in texts:
                errors.append(f"{spot} 与 {texts[key]} 题文重复")
            else:
                texts[key] = spot
            if q["hints"] and not (lo_h <= len(q["hints"]) <= hi_h):
                errors.append(
                    f"{spot} 提示词 {len(q['hints'])} 条，应为 {lo_h}–{hi_h} 条"
                )

    total = 1 if _text(ice.get("text")) else 0
    for pi, part in enumerate(parts):
        where = f"parts[{pi}]"
        if not _text(part.get("label")):
            errors.append(f"{where}.label 为空")
        elif CJK.search(_text(part.get("label"))):
            errors.append(f"{where}.label 含非目标语言字符")
        qs = part.get("questions") or []
        if not qs:
            errors.append(f"{where}.questions 为空")
        # 每段题量区间：圆桌看 per_part，实地看 per_station（没配下限即不检查）
        rng = lim["per_part"] if kind == "corner_script" else lim["per_station"]
        if qs and rng[0] and not (rng[0] <= len(qs) <= rng[1]):
            errors.append(f"{where} 有 {len(qs)} 题，应在 {rng[0]}–{rng[1]} 之间")
        total += len(qs)
        per_question(qs, f"{where}.questions")

    total_target = lim["corner_total"]
    tolerance = lim["corner_tolerance"]
    if kind == "corner_script" and not (
        total_target - tolerance <= total <= total_target + tolerance
    ):
        head = "含破冰" if _text(ice.get("text")) else "不含破冰（破冰题还没写）"
        errors.append(
            f"总题数 {total}（{head}）应为 {total_target} ± {tolerance}；"
            f"先调各部分题量，别去改这个总数"
        )

    ice_q = _question(ice, "host.brise_glace", errors, fallback_cefr) if ice else None
    if ice_q and ice_q["hints"] and not (lo_h <= len(ice_q["hints"]) <= hi_h):
        errors.append(f"host.brise_glace 提示词应为 {lo_h}–{hi_h} 条")

    if kind == "drill":
        per_question(draft.get("questions") or [], "questions")

    style = getattr(cfg, "style", None) or {}
    pos_groups = list(style.get("pos_groups") or []) if isinstance(style, dict) else []
    for vi, item in enumerate(draft.get("vocab") or []):
        word = _text(item.get("word"))
        if not word:
            errors.append(f"vocab[{vi}].word 为空")
        elif CJK.search(word):
            errors.append(f"vocab[{vi}].word 含非目标语言字符")
        pos = _text(item.get("pos"))
        if pos_groups and pos and pos not in pos_groups:
            errors.append(f"vocab[{vi}].pos={pos!r} 不在 {pos_groups}")

    return errors


def from_bank(bank: dict, *, keep_meta: bool = True) -> dict:
    """把已有题库反向摊成草稿：用于题库复用、联调样例与「改一题再渲染」。

    只搬与草稿同构的字段；`id` / `src_no` / 计数一概不搬 —— 它们是渲染器的产物，
    搬过去只会在下一次渲染时被覆盖，反而让人误以为改得动。"""
    meta = bank.get("meta") or {}
    kind = meta.get("kind") or "corner_script"
    qs = [q for q in bank.get("questions") or [] if isinstance(q, dict)]

    def ref(q: dict) -> dict:
        """题库题 → 草稿题：只留与草稿同构的三个字段。"""
        return {
            "text": q.get("text", ""),
            "cefr": q.get("cefr"),
            "hints": list(q.get("hints") or []),
        }

    # 破冰题 = 唯一那道不分段的题。drill 整份都不分段：把首题挪进 host.brise_glace
    # 等于让它出现两次（破冰一次、清单一次），而下方的重复题文检查原本也看不见它。
    ice = (
        None
        if kind == "drill"
        else next((q for q in qs if q.get("part") is None), None)
    )
    host: dict[str, Any] = {"brise_glace": ref(ice)} if ice else {}
    parts: list[dict] = []
    for part in bank.get("parts") or []:
        idx = part.get("index")
        parts.append(
            {
                "label": part.get("label") or "",
                "intro": "",
                "questions": [ref(q) for q in qs if q.get("part") == idx],
            }
        )
    draft: dict[str, Any] = {
        "meta": {
            "slug": meta.get("slug") or "",
            "kind": kind,
            "topic_label": meta.get("topic_label") or "",
            "title": meta.get("title") or "",
            "grammar": list(meta.get("grammar") or []),
        },
        "host": host,
        "parts": parts,
        "vocab": [],
    }
    if kind == "drill":
        # drill：题目全在顶层。
        draft["questions"] = [ref(q) for q in qs]
    if not keep_meta:
        draft["meta"]["slug"] = ""
    return draft
