"""报告表格对齐自检：同一表块内每行的显示宽度必须相等。

适用口径
    默认只检查 docs/*.md —— 那是仓库里唯一要求统一列宽的范围。包内的
    SKILL.md 与 references/*.md 不受此约束：scoop 三包尤其有自己的表格对齐
    算法与 byte-identical 往返自检，用 `.workbuddy/tools/tablefix.py` 批量重排会破坏它们。

    --all 可对全仓做一次诊断。已知的参差文件记在 RECORDED_MISALIGNED，
    只提示不阻断；未记录的新参差才算失败，这样既看清边界又能防回归。
    某个已记录的文件重排对齐后，工具会提示把它从清单里移除。

    与 `.workbuddy/tools/tablefix.py` 的分工：本工具只量列宽（快速回归，不改文件），后者做归一化
    （重排补白与分隔行，但保留每列原有的对齐标记）。因此「本工具报对齐、tablefix
    仍要重排」是正常的，两者不是同一判据，别拿一个的结果去否定另一个。
"""

from __future__ import annotations

import contextlib
import io
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
ALL_SKIP_PARTS = {
    ".git",
    ".workbuddy",
    "performance",
    "reviews",
    "__pycache__",
    ".ruff_cache",
    ".rumdl_cache",
}

# 包内表格不强制统一列宽，这里记录的是「已知且接受」的参差，不是待修清单。
# 改动这份清单前先想清楚：scoop 三包的 sm_selftest.py 要求 README 表格
# byte-identical 往返，重排会让它们的自检失败。
RECORDED_MISALIGNED = {
    "drawio2vsdx/references/contract.md",
    "media-merge/references/params.md",
    "media-merge/SKILL.md",
    "project-py/references/deadcode.md",
    "project-py/references/toolchain.md",
    "project-py/SKILL.md",
    "project-tex/SKILL.md",
    "project-typ/SKILL.md",
    "scoop-extras-cn/references/cli.md",
    "scoop-extras-cn/references/coverage.md",
    "scoop-extras-cn/references/lint-rules.md",
    "scoop-extras-cn/references/manifest-fields.md",
    "scoop-extras-cn/SKILL.md",
    "scoop-extras-plus/references/lint-rules.md",
    "scoop-extras-plus/SKILL.md",
    "scoop-main-plus/references/lint-rules.md",
    "scoop-main-plus/references/manifest-fields.md",
    "scoop-main-plus/SKILL.md",
    "svg2drawio/references/outline-pipeline.md",
    "svg2drawio/references/verification.md",
    "svg2drawio/SKILL.md",
    "typ2drawio/references/typ-parsing.md",
}


def dw(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def check(path: Path) -> int:
    lines = path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    bad = 0
    block: list[tuple[int, str]] = []

    def flush() -> None:
        nonlocal bad
        rows = list(block)
        block.clear()
        if len(rows) < 3:
            return
        widths = {dw(t.rstrip()) for _, t in rows}
        if len(widths) != 1:
            bad += 1
            print(
                f"{path.name} 表块起始 L{rows[0][0]}：{len(widths)} 种宽度 {sorted(widths)}"
            )
            for no, t in rows:
                print(f"    L{no}: {dw(t.rstrip()):4d}  {t.rstrip()}")

    for no, line in enumerate(lines, 1):
        if line.startswith("|"):
            block.append((no, line))
        else:
            flush()
    flush()
    return bad


def _all_markdown() -> list[Path]:
    return sorted(
        p
        for p in ROOT.rglob("*.md")
        if not any(part in ALL_SKIP_PARTS for part in p.relative_to(ROOT).parts)
    )


def main(argv: list[str]) -> int:
    args = list(argv)
    all_mode = "--all" in args
    explicit = [a for a in args if a != "--all"]
    if explicit:
        paths = [Path(a) for a in explicit]
    elif all_mode:
        paths = _all_markdown()
    else:
        paths = sorted(DOCS.glob("*.md"))

    total = 0
    for path in paths:
        if not path.exists():
            print(f"{path}: 不存在 ✗", file=sys.stderr)
            return 1
        try:
            rel = path.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = ""
        if all_mode and rel in RECORDED_MISALIGNED:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                n = check(path)
            if n == 0:
                print(f"{rel}: 已记录但现已对齐，可从 RECORDED_MISALIGNED 移除 ✓")
            else:
                print(f"{rel}: 已记录的 {n} 个参差表块（INFO，不阻断）")
            continue
        n = check(path)
        total += n
        label = rel or path.name
        print(f"{label}: {'全部对齐 ✓' if n == 0 else f'{n} 个表块参差 ✗'}")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
