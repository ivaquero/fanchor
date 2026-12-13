#!/usr/bin/env python3
"""Fork-parity gate for the language-corner packages.

WHY THIS EXISTS
    fanchor-french/ and fanchor-spanish/ are distributed as self-contained forks so each
    skill keeps working when copied onto another machine. The cost used to be drift: a
    fix landing in one fork silently missing the other. That cost is no longer paid in
    the repository -- `<fork>/scripts/` and `<fork>/assets/` are build products of
    `tools/build_packages.py`, byte-identical to a single master by construction, and
    `tools/sync_core.py --check` is the gate that proves it. What still genuinely drifts
    is the part a human writes per language, so that is all this script compares.

DESIGN
    It never imports the skill code and never touches the network -- it is pure
    filesystem + hashing + regex, so it is deterministic and offline. Two tiers:

      1. doc-parity      : the forks' SKILL.md skeletons. Section levels and the
                           indexed `references/*.md` set must match, so a section
                           cannot be added to one copy and forgotten in the other.
                           Heading wording is not compared (each fork names its
                           language in a heading); deliberate absences are
                           recorded in DOC_DIVERGENCES and reported, never silent.
      2. config-shape    : the shape of each language's corner-config.json, read from
                           the MASTER (`data/<lang>/assets/`), not from the fork copy.
                           Values are per-language and must differ; the *shape* (which
                           keys and which per-question flags exist) must not. This is
                           what catches "allow_random was dropped from one language".

    WHY NOT A BYTE-IDENTICAL TIER ANY MORE
        Comparing fork copies against each other used to be the point. Once those files
        are generated, the tier is tautological -- and worse, silently vacuous: a missing
        file read as b'' hashes the same as any other missing file, so on an unbuilt
        clone (or after a file is deleted everywhere) every fork "agrees" and the gate
        goes green. A check that passes when its inputs are absent is not a gate. The
        master-to-fork direction is covered by sync_core --check, which compares against
        a real file instead of against an empty string.

    Run from the repo root:  python tools/parity_check.py
    Exit 0 clean, 1 on any hard failure. Exit 0 with warnings still means the
    tree matches the recorded baseline.

Exit-code contract (mirrors the skills themselves): 0 = parity holds, 1 = drift."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from packages import PACKAGES
from sync_core import SyncError, data_sources

ROOT = Path(__file__).resolve().parent.parent
# 包清单来自 data/*/profile.json（见 packages.py）；目录名 == SKILL.md 的 name
# == identity.SKILL_NAME == profile.json 的 skill_name。


def _read(rel: str) -> str:
    """Read a repo-relative file as text; return '' if unreadable.

    捕获 OSError 而不是 FileNotFoundError/IsADirectoryError：后者只覆盖 POSIX 的
    行为，Windows 上读目录抛 PermissionError，会让本脚本在两种平台上给出不同结论
    （一台崩、一台悄悄绿）。调用方自己负责把「读不到」判成失败。"""
    try:
        return (ROOT / rel).read_text(encoding="utf-8")
    except OSError:
        return ""


def _forks() -> list[str]:
    return [name for name in PACKAGES if (ROOT / name / "scripts").is_dir()]


# --------------------------------------------------------------------------- #
# Tier 1 — document parity: the forks' skeletons must not drift
# --------------------------------------------------------------------------- #
# family -> (declared members, expected count). Members are listed by name rather
# than matched by prefix, because the forks no longer share one.
DOC_PARITY_FAMILIES: dict[str, tuple[tuple[str, ...], int]] = {
    "corner": (PACKAGES, len(PACKAGES))
}

# Headings a fork may legitimately lack, family -> heading text -> why. Everything
# else in the skeleton is compared; an entry here is reported on every run so it
# cannot become a silent hole.
DOC_DIVERGENCES: dict[str, dict[str, str]] = {
    # Empty: both forks carry the same section skeleton (the field-visit scenario
    # and the per-venue hint table are ported to spanish).
}

# Reference files one fork is allowed to index beyond what the others index.
# (family, fork) -> (paths, why). The comparison subtracts these before diffing,
# so the entry cannot quietly excuse a different file going missing.
REF_DIVERGENCES: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {}

HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$")
REF_MENTION_RE = re.compile(r"references/[A-Za-z0-9._-]+\.md")


def _skeleton(text: str, drop: set[str]) -> list[str]:
    """Heading levels in document order, minus any heading recorded as divergent."""
    levels: list[str] = []
    for line in text.splitlines():
        match = HEADING_RE.match(line)
        if match and match.group(2) not in drop:
            levels.append(match.group(1))
    return levels


def check_doc_parity(forks: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Compare each family's section skeleton and indexed reference set.

    Heading wording is deliberately out of scope: each fork names its own language
    in a heading. What must not drift is the shape -- a fork that gains or loses a
    section changes the level sequence -- and the set of `references/*.md` each
    SKILL.md indexes, which is what keeps a sunk section reachable in every copy."""
    failures: list[str] = []
    warnings: list[str] = []
    info: list[str] = []
    for family, (declared, expected) in DOC_PARITY_FAMILIES.items():
        members = [f for f in forks if f in declared]
        if len(members) != expected:
            failures.append(
                f"[doc-parity] {family}: expected {expected} forks, found "
                f"{len(members)} ({', '.join(members) or 'none'}) -- a fork that "
                f"disappeared is drift too"
            )
            continue
        recorded = DOC_DIVERGENCES.get(family, {})
        # 存在性闸门：SKILL.md 全缺时骨架同为空，比较照样「通过」。一个在输入缺失时
        # 仍通过的检查不是闸门，所以缺文件先报错，再把该成员剔出比较集。
        absent = [m for m in members if not (ROOT / m / "SKILL.md").is_file()]
        if absent:
            failures.append(
                f"[doc-parity] {family}: missing SKILL.md in {', '.join(absent)} "
                f"-- an empty skeleton matching an empty skeleton proves nothing; "
                f"the document has to be there before its shape can hold"
            )
        members = [m for m in members if m not in absent]
        if len(members) < 2:
            continue
        drop = set(recorded)
        info.extend(
            f"[doc-parity] {family}: '{heading}' may be absent ({reason})"
            for heading, reason in recorded.items()
        )
        baseline = members[0]
        base_levels = _skeleton(_read(f"{baseline}/SKILL.md"), drop)
        base_refs = set(REF_MENTION_RE.findall(_read(f"{baseline}/SKILL.md")))
        base_extra, base_why = REF_DIVERGENCES.get((family, baseline), ((), ""))
        if base_extra:
            base_refs -= set(base_extra)
            info.append(
                f"[doc-parity] {family}: {baseline} may index "
                f"{', '.join(base_extra)} ({base_why})"
            )
        for fork in members[1:]:
            levels = _skeleton(_read(f"{fork}/SKILL.md"), drop)
            if levels != base_levels:
                failures.append(
                    f"[doc-parity] {family}: {fork} has a different section skeleton "
                    f"from {baseline} ({len(levels)} vs {len(base_levels)} headings: "
                    f"{','.join(levels)} vs {','.join(base_levels)}) -- a section was "
                    f"added, dropped or re-levelled in one copy only"
                )
            refs = set(REF_MENTION_RE.findall(_read(f"{fork}/SKILL.md")))
            extra, why = REF_DIVERGENCES.get((family, fork), ((), ""))
            if extra:
                refs -= set(extra)
                info.append(
                    f"[doc-parity] {family}: {fork} may index "
                    f"{', '.join(extra)} ({why})"
                )
            if refs != base_refs:
                failures.append(
                    f"[doc-parity] {family}: {fork} indexes a different reference set "
                    f"than {baseline} (only in {fork}: {sorted(refs - base_refs)}; "
                    f"only in {baseline}: {sorted(base_refs - refs)})"
                )
    return failures, warnings, info


# --------------------------------------------------------------------------- #
# Tier 2 — config-shape parity: same structure, per-language values
# --------------------------------------------------------------------------- #
# 读主源 `data/<lang>/assets/`，不读包内副本：副本已是构建产物，读它等于隔一层
# 且在未构建的 clone 里空过（见模块 docstring）。映射复用 sync_core.data_sources()。
CONFIG_GLOB = "*-corner-config.json"

# Paths whose *keys* are language-specific identifiers
# (`grammar_points.indicatif` / `.indicativo`, phase labels, level bands): the key
# text is masked to `.*` so only "this layer exists and has a fixed inner shape"
# is compared. Add a path here only when the divergence is genuinely the language.
ID_KEYED_PATHS = frozenset({"grammar_points", "style.phase_labels", "vocab_targets"})

# `style.pure_french` / `style.pure_spanish`: one purity switch, named after the
# target language. Same field, so both normalise to `style.pure_*`.
PURE_FLAG_RE = re.compile(r"^pure_[a-z]+$")


def _rel(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _master_config(lang_dir: Path) -> tuple[Path | None, str]:
    """主源配置文件；找不到时给出点名原因（缺目录 / 缺文件 / 多份）。"""
    if not lang_dir.is_dir():
        return None, f"{_rel(lang_dir)}: 主源目录不存在"
    hits = sorted(lang_dir.glob(CONFIG_GLOB))
    if not hits:
        return None, f"{_rel(lang_dir)}: 没有 {CONFIG_GLOB}，配置形状无从比对"
    if len(hits) > 1:
        names = ", ".join(h.name for h in hits)
        return None, f"{_rel(lang_dir)}: 有 {len(hits)} 份配置（{names}），无法确定主源"
    return hits[0], ""


def _shape(node: object, prefix: str = "") -> set[str]:
    """Set of key paths; a layer named in ID_KEYED_PATHS collapses to `.*`."""
    out: set[str] = set()
    if isinstance(node, dict):
        for key, val in node.items():
            if prefix == "style" and PURE_FLAG_RE.match(key):
                child = "style.pure_*"
            elif prefix in ID_KEYED_PATHS:
                child = f"{prefix}.*"
            else:
                child = f"{prefix}.{key}" if prefix else key
            out.add(child)
            out |= _shape(val, child)
    elif isinstance(node, list):
        for item in node:
            out |= _shape(item, f"{prefix}[]")
    return out


def check_config_shape(sources: dict[str, Path]) -> list[str]:
    """Compare each language's config structure, ignoring per-language values.

    Two levels: the global key-path set, and per-question attribute sets keyed by
    the question id (Q1..Qn are stable across the forks). The per-question compare
    exists because a union over list items would hide a flag present on Q7 of one
    fork and absent on Q7 of the other.

    A config that cannot be located or parsed is a failure, not a skip: silently
    narrowing the comparison set is exactly how a dropped key escapes the gate."""
    failures: list[str] = []
    loaded: dict[str, tuple[str, dict]] = {}
    for pkg in sorted(sources):
        path, why = _master_config(sources[pkg])
        if path is None:
            failures.append(f"[config-shape] {why}")
            continue
        rel = _rel(path)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            failures.append(f"[config-shape] {rel}: 读不出合法 JSON（{exc}）")
            continue
        if not isinstance(doc, dict):
            failures.append(f"[config-shape] {rel}: 顶层不是对象，无法比较形状")
            continue
        loaded[pkg] = (rel, doc)
    if len(loaded) < 2:
        if not failures:  # 只有一份可比：闸门变短不等于通过，必须报
            failures.append(
                f"[config-shape] 只有 {len(loaded)} 个语言有配置可比，至少需要 2 个"
            )
        return failures
    base = min(loaded)
    base_rel, base_cfg = loaded[base]
    base_shape = _shape(base_cfg)
    base_plan = {
        str(q.get("id")): tuple(sorted(q)) for q in base_cfg.get("question_plan") or []
    }
    for pkg in sorted(loaded):
        if pkg == base:
            continue
        rel, cfg = loaded[pkg]
        shape = _shape(cfg)
        extra = sorted(shape - base_shape)
        missing = sorted(base_shape - shape)
        if extra or missing:
            failures.append(
                f"[config-shape] {rel} differs from {base_rel} "
                f"in key structure (only in {pkg}: {extra or '-'}; "
                f"only in {base}: {missing or '-'}) -- every language must carry the "
                f"same keys; per-language values are not compared"
            )
        plan = {
            str(q.get("id")): tuple(sorted(q)) for q in cfg.get("question_plan") or []
        }
        if set(plan) != set(base_plan):
            failures.append(
                f"[config-shape] {pkg}: question_plan ids {sorted(plan)} != "
                f"{sorted(base_plan)} -- a question was added or dropped in one language"
            )
            continue
        for qid in sorted(base_plan):
            here, there = set(plan[qid]), set(base_plan[qid])
            if here != there:
                failures.append(
                    f"[config-shape] {pkg} question_plan[{qid}]: attributes differ "
                    f"from {base} (only in {pkg}: {sorted(here - there) or '-'}; "
                    f"only in {base}: {sorted(there - here) or '-'})"
                )
    return failures


def main() -> int:
    forks = _forks()
    if not forks:
        print(
            f"no skill packages found under the repo root: {PACKAGES}", file=sys.stderr
        )
        return 1

    failures: list[str] = []
    warnings: list[str] = []
    info: list[str] = []

    f2, w2, i2 = check_doc_parity(forks)
    failures += f2
    warnings += w2
    info += i2
    try:
        sources = {k: v for k, v in data_sources().items() if k in forks}
    except (SyncError, OSError) as exc:  # 主源布局不成立：必须红，而不是静默缩小比较集
        print(f"FAIL [config-shape] 主源布局不可用：{exc}", file=sys.stderr)
        return 1
    failures += check_config_shape(sources)

    for line in warnings:
        print(f"WARN {line}")
    for line in info:
        print(f"INFO {line}")
    for line in failures:
        print(f"FAIL {line}", file=sys.stderr)

    print(
        f"\nparity: {len(failures)} failure(s), {len(warnings)} recorded "
        f"divergence(s), {len(info)} note(s) across {len(forks)} forks"
    )
    if failures:
        print(
            "RESULT: drift detected — reconcile or record the divergence.",
            file=sys.stderr,
        )
        return 1
    print("RESULT: parity holds (baseline locked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
