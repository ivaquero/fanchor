"""草稿 → 题库 → Markdown 的确定性渲染。

分工只有一句话：**模型负责「问什么」，这里负责「怎么排」**。题号、等级前缀、
`question_count`、`question_ids`、阶段计数、时间表全部在服务端推导，模型改不动，
所以同一份草稿每次渲染出的题库与文稿逐字节相同。

渲染器自己也是闸门的一部分：出稿前先跑 `validate_bank_dict`（结构）与
`verify_md_text`（md 与题库逐条对齐）。任何一条失败都抛 `RenderError`，不带病出稿 ——
用户下载到的文件必须已经是能过 `corner_bank check` 的那种。
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from . import draft as draft_mod
from .corner_bank import (
    RANK,
    build_skeleton,
    question_lines,
    validate_bank_dict,
    verify_md_text,
)
from .profile import current

__all__ = [
    "RenderError",
    "Rendered",
    "build_bank",
    "build_markdown",
    "render_draft",
    "structure_of",
]

DEFAULT_STRUCTURE: dict[str, Any] = {
    "corner_parts": 3,
    "corner_total": 30,
    # 题量允许 ±2 的浮动：题库里已有 31 题的脚本（3 部分 10/10/10 加破冰），
    # 把总数卡死会让「复用旧题库」直接失败 —— 那不是质量问题，是历史事实。
    "corner_tolerance": 2,
    "per_part": (8, 12),
}

# 档案里没写标签时的兜底（英文）：宁可版面上出现一个通用词，也不要空标题。
FALLBACK_LABELS = {
    "part": "Part",
    "station": "Station",
    "level": "Level",
    "duration": "Duration",
    "grammar": "Grammar",
    "topics": "Topics",
    "format": "Format",
    "hint": "Keywords",
    "time": "Agenda",
    "stage": "Stage",
    "minutes": "Minutes",
    "vocab": "Vocabulary",
}


class RenderError(Exception):
    """渲染失败：`errors` 是给人看的条目，`warnings` 是不阻断的提醒。"""

    def __init__(self, errors: list[str], warnings: list[str] | None = None) -> None:
        self.errors = errors
        self.warnings = list(warnings or [])
        super().__init__("\n".join(errors))


@dataclass
class Rendered:
    bank: dict
    markdown: str
    stats: dict
    warnings: list[str] = field(default_factory=list)


def structure_of(profile=None) -> dict[str, Any]:
    """语言档案里的结构约束；缺项按通用值补齐，保证渲染器永远有数可用。"""
    profile = profile or current()
    raw = dict(getattr(profile, "structure", None) or {})
    out = dict(DEFAULT_STRUCTURE)
    out.update({k: v for k, v in raw.items() if v is not None})
    for key in ("per_part",):
        value = out.get(key)
        if isinstance(value, list) and len(value) == 2:
            out[key] = (int(value[0]), int(value[1]))
    return out


def _labels(profile=None) -> dict[str, str]:
    profile = profile or current()
    out = dict(FALLBACK_LABELS)
    out.update(
        {str(k): str(v) for k, v in (getattr(profile, "labels", None) or {}).items()}
    )
    return out


def _family_by_band(cfg) -> dict[str, str]:
    """档位 → 考试家族前缀，取自配置 `exam.levels`（DELF / DELE / …）。"""
    exam = getattr(cfg, "exam", None) or {}
    out: dict[str, str] = {}
    for level in exam.get("levels") or []:
        text = str(level)
        if "→" in text or "->" in text:
            continue
        words = text.split()
        band = re.search(r"[A-C][12]", text)
        if band and len(words) >= 2:
            out.setdefault(band.group(0), words[0])
    return out


def _phase_labels(cfg) -> dict[str, str]:
    style = getattr(cfg, "style", None) or {}
    labels = style.get("phase_labels") if isinstance(style, dict) else None
    return {str(k): str(v) for k, v in (labels or {}).items()}


def _minutes(cfg, kind: str) -> int:
    if kind == "field_script":
        slots = (getattr(cfg, "field_visit", None) or {}).get("time_allocation") or []
    else:
        slots = list(cfg.time_allocation or [])
    total = 0
    for slot in slots:
        if isinstance(slot, dict):
            total += int(slot.get("minutes") or 0)
        else:
            total += int(getattr(slot, "minutes", 0) or 0)
    return total


def build_bank(
    draft: dict,
    cfg,
    *,
    structure: dict | None = None,
    profile=None,
) -> tuple[dict, list[str]]:
    """按草稿生成题库对象；返回 (bank, warnings)。结构问题交给 `validate_bank_dict`。"""
    warnings: list[str] = []
    profile = profile or current()
    labels = _labels(profile)
    phases_known = _phase_labels(cfg)
    meta_in = draft["meta"]
    kind = meta_in["kind"]
    slug = meta_in["slug"]
    bank = build_skeleton(slug, cfg, kind=kind)
    meta = bank["meta"]

    label = meta_in.get("topic_label") or meta.get("topic_label")
    if meta.get("topic_id") is not None:
        # 入池话题的文案以配置为准：题库校验会逐字对，这里若照抄草稿必红。
        if label and label != meta.get("topic_label"):
            warnings.append(
                f"话题在池中，沿用配置文案「{meta.get('topic_label')}」"
                f"（草稿写的是「{label}」）"
            )
    else:
        meta["topic_label"] = label
    meta["title"] = meta_in.get("title") or meta["topic_label"]
    meta["grammar"] = list(meta_in.get("grammar") or [])

    # ── 分段 ────────────────────────────────────────────────
    prefix = labels["station"] if kind == "field_script" else labels["part"]
    parts_in = draft.get("parts") or []
    parts = list(bank["parts"])[: len(parts_in)]
    for i, (part, spec) in enumerate(zip(parts, parts_in), 1):
        part["index"] = i
        part["label"] = spec["label"]
        part["heading"] = f"{prefix} {i} — {spec['label']}"
        part["question_ids"] = []
    bank["parts"] = parts

    # ── 阶段 ────────────────────────────────────────────────
    host = draft.get("host") or {}
    ice = host.get("brise_glace") or {}
    if isinstance(ice, str):
        ice = {"text": ice}
    ice_text = str(ice.get("text") or "").strip()
    phases: list[dict[str, Any]] = []
    if ice_text and kind == "corner_script":
        phases.append(
            {
                "id": "brise_glace",
                "label": phases_known.get("brise_glace", "Icebreaker"),
                "order": 1,
                "question_count": 0,
            }
        )
    primary = dict(bank["phases"][0])
    primary["order"] = len(phases) + 1
    phases.append(primary)
    bank["phases"] = phases
    primary_id = primary["id"]

    # ── 题目 ────────────────────────────────────────────────
    questions: list[dict[str, Any]] = []

    def add(
        text: str, cefr: str | None, hints: list[str], phase: str, part: int | None
    ) -> None:
        questions.append(
            {
                "id": len(questions) + 1,
                "src_no": None,
                "phase": phase,
                "part": part,
                "text": text,
                "cefr": cefr if cefr in RANK else "B1",
                "hints": [h for h in hints if str(h).strip()],
            }
        )

    if ice_text:
        add(
            ice_text,
            str(ice.get("cefr") or "").upper() or None,
            list(ice.get("hints") or []),
            "brise_glace" if kind == "corner_script" else primary_id,
            None,
        )
    for i, spec in enumerate(parts_in, 1):
        for raw in spec.get("questions") or []:
            add(
                str(raw.get("text") or "").strip(),
                str(raw.get("cefr") or "").upper() or None,
                list(raw.get("hints") or []),
                primary_id,
                i,
            )
    if kind == "drill":
        for raw in draft.get("questions") or []:
            add(
                str(raw.get("text") or "").strip(),
                str(raw.get("cefr") or "").upper() or None,
                list(raw.get("hints") or []),
                primary_id,
                None,
            )

    # 提示词标签缺失时宁可不写提示词：题库校验要求「有提示词必须有标签」。
    hint_label = labels.get("hint") or ""
    if not hint_label and any(q["hints"] for q in questions):
        warnings.append("语言档案没给提示词标签，已丢弃草稿里的提示词")
        for q in questions:
            q["hints"] = []

    # ── 等级标签与 meta 计数 ────────────────────────────────
    bands = sorted({q["cefr"] for q in questions}, key=lambda c: RANK.get(c, 99))
    family = _family_by_band(cfg)
    levels = [f"{family.get(b, 'CEFR')} {b}" for b in bands]
    span = f"{bands[0]}–{bands[-1]}" if bands else ""
    meta.update(
        {
            "levels": levels,
            "level_span": span,
            "cefr_span": span,
            "exam_family": "/".join(
                dict.fromkeys(family.get(b, "CEFR") for b in bands)
            ),
            "hint_label": hint_label,
            "hint_count_range": list(
                getattr(getattr(cfg, "constraints", None), "hint_words_range", (3, 5))
            ),
            "source_doc": f"docs/{profile.lang}-{slug}.md",
            "source_title": f"{profile.skill_name} — {meta['title']}",
            "extracted_on": date.today().isoformat(),  # noqa: DTZ011 —— 抄录日期按本地日历
            "question_count": len(questions),
            "part_count": len(parts),
        }
    )
    for phase in phases:
        phase["question_count"] = sum(1 for q in questions if q["phase"] == phase["id"])
    for part in parts:
        part["question_ids"] = [
            q["id"] for q in questions if q["part"] == part["index"]
        ]
    bank["questions"] = questions

    # 等级递进：配置的 exam.rules 要求「避免连续同档」，这里只提醒、不拦 ——
    # 同一档连排三题有时是刻意的（例如都在追问同一段经历）。
    for part in parts:
        seq = [q["cefr"] for q in questions if q["part"] == part["index"]]
        runs = [len(list(g)) for _, g in itertools.groupby(seq)]
        # 阈值取 5：题库里成段的 B1 是常态，卡 3 会把正常脚本全标成「有问题」。
        if runs and max(runs) >= 5:
            warnings.append(f"「{part['label']}」连续 {max(runs)} 题同档，建议错开")

    return bank, warnings


def _vocab_blocks(draft: dict, cfg, labels: dict[str, str]) -> list[str]:
    style = getattr(cfg, "style", None) or {}
    order = list(style.get("pos_groups") or []) if isinstance(style, dict) else []
    groups: dict[str, list[dict]] = {}
    for item in draft.get("vocab") or []:
        pos = str(item.get("pos") or "").strip() or (order[-1] if order else "")
        groups.setdefault(pos, []).append(item)
    if not groups:
        return []
    out = [f"## {labels['vocab']}", ""]
    ordered = [p for p in order if p in groups] + [p for p in groups if p not in order]
    for pos in ordered:
        out.append(f"### {pos}")
        out.append("")
        for item in groups[pos]:
            word = str(item.get("word") or "").strip()
            example = str(item.get("example") or "").strip()
            out.append(f"- **{word}** — {example}" if example else f"- **{word}**")
        out.append("")
    return out


def _time_table(
    cfg, kind: str, labels: dict[str, str], phase_labels: dict[str, str]
) -> list[str]:
    if kind == "field_script":
        slots = (getattr(cfg, "field_visit", None) or {}).get("time_allocation") or []
    else:
        slots = list(cfg.time_allocation or [])
    if not slots:
        return []
    rows = [f"| {labels['stage']} | {labels['minutes']} |", "| --- | --- |"]
    for slot in slots:
        if isinstance(slot, dict):
            phase = str(slot.get("phase") or "")
            minutes = int(slot.get("minutes") or 0)
        else:
            phase = str(getattr(slot, "phase", ""))
            minutes = int(getattr(slot, "minutes", 0) or 0)
        rows.append(f"| {phase_labels.get(phase, phase)} | {minutes} min |")
    return [f"## {labels['time']}", "", *rows, ""]


def build_markdown(
    bank: dict,
    draft: dict,
    cfg,
    *,
    answers: dict | None = None,
    profile=None,
    labels: dict[str, str] | None = None,
) -> str:
    """题库 + 草稿里的主持词 → 完整 md。题目行只由 `question_lines` 产出。"""
    profile = profile or current()
    labels = labels or _labels(profile)
    meta = bank["meta"]
    phase_labels = _phase_labels(cfg)
    host = draft.get("host") or {}
    out: list[str] = [f"# {meta['title']}", ""]

    rows: list[tuple[str, str]] = []
    if meta.get("level_span"):
        rows.append((labels["level"], meta["level_span"]))
    grammar = [g for g in meta.get("grammar") or [] if str(g).strip()]
    if grammar:
        rows.append((labels["grammar"], ", ".join(str(g) for g in grammar)))
    topics = [str(t) for t in ((answers or {}).get("topics") or []) if str(t).strip()]
    if topics:
        rows.append((labels["topics"], ", ".join(topics)))
    minutes = _minutes(cfg, meta["kind"])
    if minutes:
        rows.append((labels["duration"], f"{minutes} min"))
    for key, value in rows:
        out.append(f"- **{key}** : {value}")
    out.append("")

    def section(title: str, body: str) -> None:
        if body.strip():
            out.extend([f"## {title}", "", body.strip(), ""])

    if meta["kind"] == "field_script":
        section(
            phase_labels.get("accueil", phase_labels.get("ouverture", "Accueil")),
            host.get("ouverture", ""),
        )
    else:
        section(phase_labels.get("ouverture", "Ouverture"), host.get("ouverture", ""))

    ice = next((q for q in bank["questions"] if q.get("part") is None), None)
    if ice is not None:
        out.append(f"## {phase_labels.get('brise_glace', 'Brise-glace')}")
        out.append("")
        out.extend(question_lines(ice, meta))
        out.append("")

    if meta["kind"] != "field_script":
        section(phase_labels.get("theme", "Thème"), host.get("theme", ""))

    intro_by_part = {
        i: str(spec.get("intro") or "").strip()
        for i, spec in enumerate(draft.get("parts") or [], 1)
    }
    for part in bank["parts"]:
        out.append(f"## {part['heading']}")
        out.append("")
        intro = intro_by_part.get(part["index"])
        if intro:
            out.extend([intro, ""])
        for q in bank["questions"]:
            if q.get("part") == part["index"]:
                out.extend(question_lines(q, meta))
        out.append("")

    section(phase_labels.get("cloture", "Clôture"), host.get("cloture", ""))
    out.extend(_time_table(cfg, meta["kind"], labels, phase_labels))
    out.extend(_vocab_blocks(draft, cfg, labels))
    return "\n".join(out).rstrip() + "\n"


def render_draft(
    draft: dict,
    cfg,
    *,
    answers: dict | None = None,
    structure: dict | None = None,
    profile=None,
) -> Rendered:
    """一次完整渲染：校验草稿 → 建题库 → 出 md → 双向复核。"""
    profile = profile or current()
    clean = draft_mod.normalize(draft)
    errors = draft_mod.validate(clean, cfg, structure or structure_of(profile))
    if errors:
        # 契约错误与渲染故障分开报：前者可直接回传给模型重试，后者要人看。
        raise draft_mod.DraftError(errors)

    bank, warnings = build_bank(clean, cfg, structure=structure, profile=profile)
    fails = validate_bank_dict(bank, cfg)
    if fails:
        raise RenderError([f"题库自检未过：{f}" for f in fails], warnings)

    markdown = build_markdown(bank, clean, cfg, answers=answers, profile=profile)
    drift = verify_md_text(bank, markdown, name=f"{clean['meta']['slug']}.md")
    if drift:
        raise RenderError([f"文稿与题库不一致：{d}" for d in drift], warnings)

    counts: dict[str, int] = {}
    for q in bank["questions"]:
        counts[q["cefr"]] = counts.get(q["cefr"], 0) + 1
    stats = {
        "questions": len(bank["questions"]),
        "parts": len(bank["parts"]),
        "levels": counts,
        "minutes": _minutes(cfg, clean["meta"]["kind"]),
        "vocab": len(clean.get("vocab") or []),
        "words": sum(len(str(q["text"]).split()) for q in bank["questions"]),
    }
    if not clean.get("vocab"):
        warnings.append("草稿没有生词表，结果页会少一节")
    return Rendered(bank=bank, markdown=markdown, stats=stats, warnings=warnings)
