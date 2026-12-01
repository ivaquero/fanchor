#!/usr/bin/env python3
"""Fork-parity gate for the language-corner packages.

WHY THIS EXISTS
    fanchor-french/ and fanchor-spanish/ are distributed as copy-paste forks so each
    skill stays self-contained on another machine. That is intentional. The cost
    is drift: a fix that lands in one fork silently misses the other, and a flag
    deleted together with its documentation is invisible to either package's own
    audit (it only ever reads one package at a time). This script turns
    "engineer remembered" into "gate refused".

DESIGN
    It never imports the skill code and never touches the network — it is pure
    filesystem + hashing + regex, so it is deterministic and offline. Four tiers:

      1. byte-identical  : files declared identical must hash identical across
                           every fork (the five corner_*.py and both schemas).
      2. doc-parity      : the forks' SKILL.md skeletons. Section levels and the
                           indexed `references/*.md` set must match, so a section
                           cannot be added to one copy and forgotten in the other.
                           Heading wording is not compared (each fork names its
                           language in a heading); deliberate absences are
                           recorded in DOC_DIVERGENCES and reported, never silent.
      3. config-shape    : the forks' corner-config.json structure. Values are
                           per-language and must differ; the *shape* (which keys
                           and which per-question flags exist) must not. This is
                           what catches "allow_random was dropped from one fork".

    Run from the repo root:  python tools/parity_check.py
    Exit 0 clean, 1 on any hard failure. Exit 0 with warnings still means the
    tree matches the recorded baseline.

Exit-code contract (mirrors the skills themselves): 0 = parity holds, 1 = drift.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from packages import PACKAGES
from sync_core import ASSETS, SCRIPTS, asset_files, engine_files

ROOT = Path(__file__).resolve().parent.parent
# 包清单来自 data/*/profile.json（见 packages.py）；目录名 == SKILL.md 的 name
# == identity.SKILL_NAME == profile.json 的 skill_name。


def _read(rel: str) -> str:
    """Read a repo-relative file as text; return '' if missing (a missing file is
    itself a parity failure the caller will surface via the empty hash / no-match)."""
    path = ROOT / rel
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except IsADirectoryError:
        return ""


def _read_bytes(rel: str) -> bytes:
    """Read a repo-relative file as raw bytes; return b'' if missing.

    字节级比对必须读原始字节：文本模式会把 CRLF 归一化为 LF，行尾漂移对这一层
    完全不可见，「byte-identical」的承诺就名存实亡。
    """
    path = ROOT / rel
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""
    except IsADirectoryError:
        return b""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _forks() -> list[str]:
    return [name for name in PACKAGES if (ROOT / name / "scripts").is_dir()]


# --------------------------------------------------------------------------- #
# Tier 1 — byte-identical groups
# --------------------------------------------------------------------------- #
# 字节级一致分组：从 sync_core 的分发清单构建，单一真源，不重复维护。
BYTE_IDENTICAL_GROUPS = [
    {
        "name": "corner engine",
        "files": [f"{SCRIPTS}/{p.name}" for p in engine_files()],
        "note": (
            "byte-identical by construction: tools/sync_core.py copies this engine "
            "out of engine/ into every fork, so the only per-fork "
            "file is scripts/identity.py (package name, language key, config "
            "filename, PDF header table)."
        ),
    },
    {
        "name": "editor schemas",
        "files": [f"{ASSETS}/{p.name}" for p in asset_files()],
        "note": (
            "byte-identical by construction: tools/sync_core.py copies them out of "
            "assets/. The question-bank schema's own description promises "
            "a repository-level guard for this; this tier is that guard."
        ),
    },
]


def check_byte_identical(forks: list[str]) -> list[str]:
    """Return a list of human-readable failure strings (empty == pass)."""
    failures: list[str] = []
    for group in BYTE_IDENTICAL_GROUPS:
        for rel in group["files"]:
            hashes = {}
            for fork in forks:
                if not (ROOT / fork / rel).is_file():
                    continue
                hashes[fork] = _sha(_read_bytes(f"{fork}/{rel}"))
            missing = [
                f"{fork}/{rel}"
                for fork in forks
                if any((ROOT / fork / other).is_file() for other in group["files"])
                and not (ROOT / fork / rel).is_file()
            ]
            if missing:
                failures.append(
                    f"[byte-identical] {group['name']}: {rel} missing in "
                    f"{', '.join(missing)} — every fork in the group must carry it."
                )
            distinct = set(hashes.values())
            if len(distinct) > 1:
                odd = ", ".join(sorted(hashes))
                failures.append(
                    f"[byte-identical] {group['name']}: {rel} differs across "
                    f"{odd} — this file is declared identical; reconcile it or "
                    f"move the language-specific bits into corner_config.py."
                )
    return failures


# --------------------------------------------------------------------------- #
# Tier 2 — document parity: the forks' skeletons must not drift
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
    SKILL.md indexes, which is what keeps a sunk section reachable in every copy.
    """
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
# Tier 3 — config-shape parity: same structure, per-language values
# --------------------------------------------------------------------------- #
CONFIG_GLOB = "assets/*-corner-config.json"

# Paths whose *keys* are language-specific identifiers
# (`grammar_points.indicatif` / `.indicativo`, phase labels, level bands): the key
# text is masked to `.*` so only "this layer exists and has a fixed inner shape"
# is compared. Add a path here only when the divergence is genuinely the language.
ID_KEYED_PATHS = frozenset({"grammar_points", "style.phase_labels", "vocab_targets"})

# `style.pure_french` / `style.pure_spanish`: one purity switch, named after the
# target language. Same field, so both normalise to `style.pure_*`.
PURE_FLAG_RE = re.compile(r"^pure_[a-z]+$")


def _config_path(fork: str) -> str | None:
    """Repo-relative config path for a fork; None unless exactly one exists."""
    hits = sorted((ROOT / fork).glob(CONFIG_GLOB))
    return hits[0].relative_to(ROOT).as_posix() if len(hits) == 1 else None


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


def _load_config(rel: str) -> dict | None:
    try:
        doc = json.loads(_read(rel))
    except json.JSONDecodeError:
        return None
    return doc if isinstance(doc, dict) else None


def check_config_shape(forks: list[str]) -> list[str]:
    """Compare the fanchor forks' config structure, ignoring per-language values.

    Two levels: the global key-path set, and per-question attribute sets keyed by
    the question id (Q1..Qn are stable across the forks). The per-question compare
    exists because a union over list items would hide a flag present on Q7 of one
    fork and absent on Q7 of the other.
    """
    failures: list[str] = []
    loaded = {fork: _load_config(_config_path(fork) or "") for fork in forks}
    loaded = {fork: cfg for fork, cfg in loaded.items() if cfg is not None}
    if len(loaded) < 2:
        return failures
    base = min(loaded)
    base_cfg = loaded[base]
    base_shape = _shape(base_cfg)
    base_plan = {
        str(q.get("id")): tuple(sorted(q)) for q in base_cfg.get("question_plan") or []
    }
    for fork in sorted(loaded):
        if fork == base:
            continue
        rel = _config_path(fork) or f"assets/*-corner-config.json ({fork})"
        shape = _shape(loaded[fork])
        extra = sorted(shape - base_shape)
        missing = sorted(base_shape - shape)
        if extra or missing:
            failures.append(
                f"[config-shape] {rel} differs from {_config_path(base)} "
                f"in key structure (only in {fork}: {extra or '-'}; "
                f"only in {base}: {missing or '-'}) -- the two forks must carry the "
                f"same keys; per-language values are not compared"
            )
        plan = {
            str(q.get("id")): tuple(sorted(q))
            for q in loaded[fork].get("question_plan") or []
        }
        if set(plan) != set(base_plan):
            failures.append(
                f"[config-shape] {fork}: question_plan ids {sorted(plan)} != "
                f"{sorted(base_plan)} -- a question was added or dropped in one fork"
            )
            continue
        for qid in sorted(base_plan):
            here, there = set(plan[qid]), set(base_plan[qid])
            if here != there:
                failures.append(
                    f"[config-shape] {fork} question_plan[{qid}]: attributes differ "
                    f"from {base} (only in {fork}: {sorted(here - there) or '-'}; "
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

    failures += check_byte_identical(forks)
    f2, w2, i2 = check_doc_parity(forks)
    failures += f2
    warnings += w2
    info += i2
    failures += check_config_shape(forks)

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
