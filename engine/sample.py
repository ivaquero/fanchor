"""联调样例：从已有题库反推一份草稿，让「没有大模型」也能走完整条链路。

这不是生成器，也不参与线上质量基线 —— 它的唯一用途是让前端、渲染器与 PDF
在云端模型接通之前就能端到端跑一遍。返回的 `source` 字段写明取自哪份题库，
前端据此打上「示例」标记，避免把别人的题目当成刚生成的内容。
"""

from __future__ import annotations

from pathlib import Path

from . import draft as draft_mod
from .corner_bank import load_bank
from .profile import current

__all__ = ["mock_draft"]


def _venue_slug(cfg, answers: dict) -> str | None:
    scenario = (answers.get("scenario") or [""])[0]
    city = (answers.get("city") or [""])[0]
    venue = (answers.get("venue") or [""])[0]
    if scenario and city and venue:
        return f"{scenario}-{city}-{venue}"
    return None


def _pick(cfg, answers: dict, profile) -> tuple[Path, dict] | None:
    """选出要反推的题库，返回 (路径, 已加载的题库)。

    返回已加载的题库，避免 `mock_draft` 再读一遍（同一文件读两次是纯粹的浪费）。
    """
    files = sorted(profile.questions.glob("*.json"))
    if not files:
        return None
    slug = _venue_slug(cfg, answers)
    if slug:
        hit = next((p for p in files if p.stem == slug), None)
        if hit:
            return hit, load_bank(hit)
    scenario = (answers.get("scenario") or [""])[0]
    field_ids = set(cfg.field_scenario_ids())
    want = "field_script" if scenario in field_ids else "corner_script"
    # 先按用户选的话题找：之前只按 kind 取第一份，选了「美食」也会拿到「旅行」题，
    # 前端虽标了来源，但样例与简报对不上仍让人困惑。话题命中不了再退回 kind 匹配。
    topics = [str(t) for t in (answers.get("topics") or []) if t]
    by_kind: tuple[Path, dict] | None = None
    for path in files:
        try:
            bank = load_bank(path)
        except Exception:  # noqa: BLE001, S112 —— 坏文件跳过，联调不该被它卡住
            continue
        meta = bank.get("meta") or {}
        if meta.get("kind") != want:
            continue
        if by_kind is None:
            by_kind = (path, bank)
        if topics and meta.get("topic_id") in topics:
            return path, bank
    if by_kind is not None:
        return by_kind
    return files[0], load_bank(files[0])


def mock_draft(cfg, answers: dict, profile=None) -> dict | None:
    """返回 (draft, 说明) 里的 draft；没有可用题库时返回 None。"""
    profile = profile or current()
    picked = _pick(cfg, answers, profile)
    if picked is None:
        return None
    path, bank = picked
    draft = draft_mod.from_bank(bank)
    draft["_mock"] = {"source": path.stem, "lang": profile.lang}
    return draft
