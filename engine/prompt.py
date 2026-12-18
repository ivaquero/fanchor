"""生成提示词：模板 + 配置 + 已答参数 → 三段式 prompt。

为什么拆三段（大纲 / 单部分题目 / 生词表）：一次要 30 题加提示词，输出很容易截断，
而且一处不合格就得整篇重来。按部分生成能把重试压到单部分，成本与等待都更可控。

模板里的 `${...}` 占位符一律用 `Template.substitute` 填 —— 漏填会当场抛
`KeyError`，不会把 `${count}` 原样发给模型。这是模板类 bug 最常见的形态：模型
收到一个没被替换的变量名，然后「合理地」把它当成内容写进题里。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from string import Template
from typing import Any

from .corner_bank import RANK
from .profile import current

__all__ = [
    "Prompt",
    "assemble",
    "draft_schema",
    "outline",
    "part",
    "scene_kind",
    "vocab",
]


@dataclass(frozen=True)
class Prompt:
    """一段可直接发给模型的请求；`schema` 给结构化输出用。"""

    stage: str
    system: str
    user: str
    schema: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict)


SYSTEM = """你是${language}外语角（cercle de conversation）的主持脚本作者。
读者是主持人，参与者是成年学习者；语气自然、口语化，像朋友聊天，不像课堂练习。

硬性要求：
1. 只输出一个 JSON 对象，不要 Markdown、不要代码围栏、不要任何解释。
2. 所有内容一律用${language}书写；**不得出现中文**（包括全角标点）。
3. 题目是开放问题：一句话，能展开聊两三分钟；避免是非题、避免「你觉得……吗」式封闭问法。
4. 每题给 ${hint_lo}–${hint_hi} 个关键词作提示（单词或短语，不是句子），供主持人递话用。
5. 等级用 ${level_list}；同一部分内由易到难，不要连续三题同档。
6. 不要复述已有题目，不要给题目编号。
"""

OUTLINE_USER = """下面是这位主持人的简报（已定场景、水平、语法点与话题）：

${brief}

请先给出整体骨架：
- 分 ${part_count} 个部分，形成递进：个人经验 → 比较与分析 → 抽象观点或社会议题。
- 每部分给一个简短标题（名词短语，${language}，6 词以内）和一句给主持人的引导语（1–2 句）。
- 破冰题 1 道：轻松、人人可答，等级取最低档。
- 主持词三段：开场（欢迎与规则，2–3 句）、话题引入（为什么值得聊，2–4 句）、结语（收束与一句带走的话，2–3 句）。

${structure_hint}

输出 JSON，形状如下：
{"host": {"ouverture": "...", "theme": "...", "cloture": "...",
          "brise_glace": {"text": "...", "cefr": "B1", "hints": ["...", "..."]}},
 "parts": [{"label": "...", "intro": "..."}]}
"""

PART_USER = """简报：

${brief}

整体骨架：
${outline}

现在只写第 ${index} 部分「${label}」的题目，共 ${count} 道。
- 引导语（供参考，不要重复进题目）：${intro}
- 本部分要练的语法点：${grammar}
- 难度：从 ${cefr_lo} 起步，逐步到 ${cefr_hi}；不要连续三题同档。

${avoid_block}

输出 JSON：{"questions": [{"text": "...", "cefr": "B1", "hints": ["...", "..."]}]}
"""

OUTLINE_FIELD_USER = """下面是这位主持人的简报（已定场地、水平、语法点与话题）：

${brief}

请先给出这条实地路线的骨架：
- 分 ${station_count} 个站点，按空间顺路排（入口 → 深处 → 出口），不按难度递进。
- 每站给一个简短站名（名词短语，${language}，6 词以内）和一句给主持人的引导语（1–2 句）。
- 主持词两段：集合与讲介（欢迎、路线、现场礼仪，2–3 句）、收尾（回到终点，复述与预告，2–3 句）。
- **不要破冰题**：实地稿没有破冰环节。

${structure_hint}

输出 JSON，形状如下：
{"host": {"ouverture": "...", "cloture": "..."},
 "parts": [{"label": "...", "intro": "..."}]}
"""

PART_FIELD_USER = """简报：

${brief}

整体骨架：
${outline}

现在只写第 ${index} 站「${label}」的题目，共 ${count} 道。
- 引导语（供参考，不要重复进题目）：${intro}
- 这一站要练的语法点：${grammar}
- 难度：从 ${cefr_lo} 起步，逐步到 ${cefr_hi}；不要连续三题同档。

${avoid_block}

输出 JSON：{"questions": [{"text": "...", "cefr": "B1", "hints": ["...", "..."]}]}
"""

VOCAB_USER = """简报：

${brief}

本场脚本的部分标题：${parts}

请给出 ${vocab_lo}–${vocab_hi} 个本场会用到的${language}词条，按词性分组，只收
B1–C1 学习者可能卡住的词（不要收基础虚词）。每条给一个短例句，例句要贴着本场话题。

可用词性：${pos_groups}

输出 JSON：{"vocab": [{"pos": "Noms", "word": "...", "example": "..."}]}
"""


def _fill(template: str, values: dict[str, Any], stage: str) -> str:
    try:
        return Template(template).substitute(values)
    except KeyError as exc:  # 模板写错时立刻炸，而不是把 ${x} 发给模型
        raise RuntimeError(f"prompt 模板 {stage} 缺占位符 {exc}") from exc


def _language_name(profile) -> str:
    labels = getattr(profile, "labels", None) or {}
    return str(labels.get("language") or profile.lang)


def _level_list(cfg) -> str:
    levels = [str(lv) for lv in (getattr(cfg, "exam", {}) or {}).get("levels", [])]
    return " / ".join(levels) if levels else "/".join(RANK)


def _target_cefr(cfg, answers: dict) -> tuple[str, str]:
    """本场难度区间：取答题里的水平；混合水平按 B1→C1 处理。"""
    picked = (answers.get("level") or [""])[0]
    allowed = [
        c
        for c in RANK
        if c in " ".join(str(x) for x in (cfg.exam or {}).get("levels", []))
    ]
    allowed = allowed or list(RANK)
    if picked in RANK:
        idx = allowed.index(picked) if picked in allowed else 0
        hi = allowed[min(idx + 1, len(allowed) - 1)]
        return picked, hi
    return allowed[0], allowed[min(2, len(allowed) - 1)]


def _vocab_target(cfg, answers: dict) -> tuple[int, int]:
    targets = getattr(cfg, "vocab_targets", None) or {}
    picked = (answers.get("level") or [""])[0]
    pair = targets.get(picked) or targets.get("mixed") or [25, 40]
    return int(pair[0]), int(pair[1])


def _grammar(cfg, answers: dict) -> str:
    ids = [str(g) for g in (answers.get("grammar_primary") or [])]
    labels: list[str] = []
    for gid in ids:
        try:
            labels.append(str(cfg.label_of_grammar_any(gid)))
        except Exception:  # noqa: BLE001 —— 提示词生成不该因一个未知 id 失败
            labels.append(gid)
    return "、".join(labels) or "自然口语（不预设语法点）"


def _brief(cfg, answers: dict) -> str:
    """简报正文。答题没答完就**抛**，不再编一句「请自行判断」蒙混过去。

    以前这里吞掉所有异常并返回一句占位文案：`/api/generate` 收到半套参数时，
    模型照样被调用 5–6 次，产出一份无场景、无语法点、无规模的稿子。调用方
    （`server/app.py`）现在会先校验 intake 是否完成，所以走到这里的
    `ConfigError` 一定是真配置问题 —— 让它带着题号冒上去，由全局处理器转 400。"""
    return str(cfg.build_markdown_brief(answers)).strip()


def _system(cfg, answers: dict) -> str:
    profile = current()
    lo, hi = getattr(getattr(cfg, "constraints", None), "hint_words_range", None) or (
        3,
        5,
    )
    return _fill(
        SYSTEM,
        {
            "language": _language_name(profile),
            "hint_lo": lo,
            "hint_hi": hi,
            "level_list": _level_list(cfg),
        },
        "system",
    )


def scene_kind(cfg, answers: dict) -> str:
    """这一场是圆桌稿还是实地稿 —— 只看配置与所选场地。

    模型不该决定这件事：它会照着提示词里的字面数字写 `parts`，一旦把场地判断也
    交给它，用户选了「超市购物」却可能收到一份 30 题围坐稿。所以这里是唯一判据，
    提示词、骨架校验与最终 `meta` 都用它。"""
    scenario = str((answers.get("scenario") or [""])[0])
    is_field = bool(scenario) and cfg.is_field_scenario(scenario)
    return "field_script" if is_field else "corner_script"


def outline(cfg, answers: dict, *, structure: dict | None = None) -> Prompt:
    """第一段：整篇骨架（部分 / 站点标题、主持词；圆桌另有破冰题）。"""
    profile = current()
    st = structure or (getattr(profile, "structure", None) or {})
    if scene_kind(cfg, answers) == "field_script":
        stations = int(st.get("stations") or 5)
        user = _fill(
            OUTLINE_FIELD_USER,
            {
                "brief": _brief(cfg, answers),
                "station_count": stations,
                "language": _language_name(profile),
                "structure_hint": (
                    f"全篇共 {stations} 站：每站先观察再讨论，站点之间不摊题量，"
                    "每站题数由后续单独给。"
                ),
            },
            "outline",
        )
        return Prompt(
            stage="outline",
            system=_system(cfg, answers),
            user=user,
            schema=_outline_schema(),
            meta={"parts": stations, "total": stations},
        )

    part_count = int(st.get("corner_parts") or 3)
    total = int(st.get("corner_total") or 30)
    user = _fill(
        OUTLINE_USER,
        {
            "brief": _brief(cfg, answers),
            "part_count": part_count,
            "language": _language_name(profile),
            "structure_hint": (
                f"全篇共 {total} 题（含破冰）：破冰 1 题 + {part_count} 个部分合计 {total - 1} 题。"
            ),
        },
        "outline",
    )
    return Prompt(
        stage="outline",
        system=_system(cfg, answers),
        user=user,
        schema=_outline_schema(),
        meta={"parts": part_count, "total": total},
    )


def _parts_of(outline_data: dict) -> list[dict[str, Any]]:
    """骨架里的 `parts`：只取对象项。非列表（外部客户端可传任意 JSON）按空处理 ——
    否则 `for p in 5` 会抛 TypeError，在 `/api/prompt` 冒成 500。"""
    raw = outline_data.get("parts")
    return [p for p in raw if isinstance(p, dict)] if isinstance(raw, list) else []


def part(
    cfg,
    answers: dict,
    outline_data: dict,
    index: int,
    count: int,
    *,
    previous: list[str] | None = None,
) -> Prompt:
    """第二段：单部分（或单站）题目。`previous` 是已经写好的题文，用来去重。"""
    parts = _parts_of(outline_data)
    spec = parts[index - 1] if 0 < index <= len(parts) else {}
    lo, hi = _target_cefr(cfg, answers)
    field = scene_kind(cfg, answers) == "field_script"
    avoid = [q for q in (previous or []) if q][-12:]
    avoid_block = (
        "已经写过的题（不要重复，也不要换个说法重复）：\n"
        + "\n".join(f"- {q}" for q in avoid)
        if avoid
        else (
            "这一站是第一站，没有前文需要避开。"
            if field
            else "这是第一部分，没有前文需要避开。"
        )
    )
    skeleton = json.dumps(
        [{"label": p.get("label", ""), "intro": p.get("intro", "")} for p in parts],
        ensure_ascii=False,
    )
    user = _fill(
        PART_FIELD_USER if field else PART_USER,
        {
            "brief": _brief(cfg, answers),
            "outline": skeleton,
            "index": index,
            "label": spec.get("label")
            or (f"Station {index}" if field else f"Part {index}"),
            "intro": spec.get("intro") or "—",
            "count": count,
            "grammar": _grammar(cfg, answers),
            "cefr_lo": lo,
            "cefr_hi": hi,
            "avoid_block": avoid_block,
        },
        "part",
    )
    return Prompt(
        stage="part",
        system=_system(cfg, answers),
        user=user,
        schema=draft_schema()["properties"]["parts"]["items"]["properties"][
            "questions"
        ],
        meta={"index": index, "count": count},
    )


def vocab(cfg, answers: dict, outline_data: dict) -> Prompt:
    """第三段：生词表。"""
    profile = current()
    lo, hi = _vocab_target(cfg, answers)
    style = getattr(cfg, "style", None) or {}
    groups = list(style.get("pos_groups") or []) if isinstance(style, dict) else []
    labels = [str(p.get("label") or "") for p in _parts_of(outline_data)]
    user = _fill(
        VOCAB_USER,
        {
            "brief": _brief(cfg, answers),
            "parts": "、".join(x for x in labels if x) or "—",
            "vocab_lo": lo,
            "vocab_hi": hi,
            "language": _language_name(profile),
            "pos_groups": " / ".join(groups) or "Noms / Verbes / Adjectifs / Autres",
        },
        "vocab",
    )
    return Prompt(
        stage="vocab",
        system=_system(cfg, answers),
        user=user,
        schema=draft_schema()["properties"]["vocab"],
        meta={"min": lo, "max": hi},
    )


def assemble(outline_data: dict, parts: list[dict], vocab_items: list[dict]) -> dict:
    """把三段输出拼成一份草稿（`meta.slug` 由调用方补或从话题名推）。

    `host` / `meta` 不是对象时当空对象处理：外部客户端按 `/api/prompt` 拼草稿时
    可能传任意 JSON，这里不该让 `dict("…")` 冒成 500。"""
    raw_host = outline_data.get("host")
    host = dict(raw_host) if isinstance(raw_host, dict) else {}
    ice = outline_data.get("brise_glace") or host.get("brise_glace")
    if ice and "brise_glace" not in host:
        host["brise_glace"] = ice
    raw_meta = outline_data.get("meta")
    return {
        "meta": dict(raw_meta) if isinstance(raw_meta, dict) else {},
        "host": host,
        "parts": [
            {
                "label": p.get("label", ""),
                "intro": p.get("intro", ""),
                "questions": list(p.get("questions") or []),
            }
            for p in parts
        ],
        "vocab": list(vocab_items),
    }


def _outline_schema() -> dict[str, Any]:
    full = draft_schema()
    # 骨架段只要求模型给出各部分的 label / intro，题目由后续「逐部分」段生成，
    # 所以这里的 parts 项不能用完整草稿 schema（它要求每项带 questions）。
    outline_part = {
        "type": "object",
        "required": ["label"],
        "properties": {
            "label": {"type": "string"},
            "intro": {"type": "string"},
        },
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "required": ["host", "parts"],
        "properties": {
            "host": full["properties"]["host"],
            "parts": {
                "type": "array",
                "minItems": 1,
                "items": outline_part,
            },
        },
        "additionalProperties": False,
    }


def draft_schema() -> dict[str, Any]:
    """草稿 v2 的 JSON Schema（与 `data/draft.schema.v2.json` 同一份内容）。"""
    q = {
        "type": "object",
        "required": ["text", "cefr"],
        "properties": {
            "text": {"type": "string", "minLength": 1},
            "cefr": {"type": "string", "enum": list(RANK)},
            "hints": {
                "type": "array",
                "minItems": 3,
                "maxItems": 5,
                "items": {"type": "string"},
            },
        },
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "required": ["meta", "host", "parts"],
        "properties": {
            "meta": {
                "type": "object",
                "required": ["slug", "kind", "topic_label"],
                "properties": {
                    "slug": {"type": "string", "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$"},
                    "kind": {
                        "type": "string",
                        "enum": ["corner_script", "field_script", "drill"],
                    },
                    "topic_label": {"type": "string"},
                    "title": {"type": "string"},
                    "grammar": {"type": "array", "items": {"type": "string"}},
                },
                "additionalProperties": False,
            },
            "host": {
                "type": "object",
                "properties": {
                    "ouverture": {"type": "string"},
                    "theme": {"type": "string"},
                    "cloture": {"type": "string"},
                    "brise_glace": q,
                },
                "additionalProperties": False,
            },
            "parts": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["label", "questions"],
                    "properties": {
                        "label": {"type": "string"},
                        "intro": {"type": "string"},
                        "questions": {"type": "array", "minItems": 1, "items": q},
                    },
                    "additionalProperties": False,
                },
            },
            "vocab": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["pos", "word"],
                    "properties": {
                        "pos": {"type": "string"},
                        "word": {"type": "string"},
                        "example": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
            },
        },
        "additionalProperties": False,
    }
