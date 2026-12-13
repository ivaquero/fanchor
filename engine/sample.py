"""联调样例：从已有题库反推一份草稿，让「没有大模型」也能走完整条链路。

这不是生成器，也不参与线上质量基线 —— 它的唯一用途是让前端、渲染器与 PDF
在云端模型接通之前就能端到端跑一遍。返回的 `source` 字段写明取自哪份题库，
前端据此打上「示例」标记，避免把别人的题目当成刚生成的内容。"""

from __future__ import annotations

from pathlib import Path

from . import draft as draft_mod
from .corner_bank import load_bank
from .corner_config import ConfigError
from .profile import current

__all__ = ["mock_draft"]


def _bank_scenario(meta: dict, cfg, stem: str) -> str:
    """题库属于哪类场地。

    场馆题库写在 `meta.scenario`；按场地直接建的非场馆题库（`supermarket.json`）
    没有这个字段，但文件名首段就是场地 id —— 两者都要认，否则样例会把
    「超市购物」的题发给「户外行走」。"""
    explicit = str(meta.get("scenario") or "")
    if explicit:
        return explicit
    head = stem.split("-", 1)[0]
    return head if head in set(cfg.field_scenario_ids()) else ""


def _pick(cfg, answers: dict, profile) -> tuple[Path, dict] | None:
    """选出要反推的题库，返回 (路径, 已加载的题库)。

    返回已加载的题库，避免 `mock_draft` 再读一遍（同一文件读两次是纯粹的浪费）。
    匹配不到同场地的题库就返回 `None` —— 宁可让前端说「这场地没有样例」，
    也不拿别的场地的题顶上。"""
    files = sorted(profile.questions.glob("*.json"))
    if not files:
        return None
    # 题库文件名只有一种拼法：交给 `cfg.venue_bank_slug`。自己拼 `{场地}-{城市}-{馆}`
    # 看着等价，实际会在两处对不上——带大写的自填标签（`Louvre` vs `louvre`）和
    # 需要 slug 化的场地名。答案里的城市 / 场馆可能是自填文字，拼不出合法 slug 时
    # 当作「没有精确命中」，继续走按场地匹配。
    scenario = str((answers.get("scenario") or [""])[0])
    city = str((answers.get("city") or [""])[0])
    venue = str((answers.get("venue") or [""])[0])
    if scenario and city and venue:
        try:
            slug = cfg.venue_bank_slug(scenario, city, venue)
        except ConfigError:
            slug = ""
        hit = next((p for p in files if p.stem == slug), None) if slug else None
        if hit:
            return hit, load_bank(hit)
    field_ids = set(cfg.field_scenario_ids())
    want = "field_script" if scenario in field_ids else "corner_script"
    # 先按用户选的话题找：之前只按 kind 取第一份，选了「美食」也会拿到「旅行」题，
    # 前端虽标了来源，但样例与简报对不上仍让人困惑。话题命中不了再退回同场地的第一份。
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
        if want == "field_script" and _bank_scenario(meta, cfg, path.stem) != scenario:
            continue
        if by_kind is None:
            by_kind = (path, bank)
        if topics and meta.get("topic_id") in topics:
            return path, bank
    return by_kind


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
