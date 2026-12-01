#!/usr/bin/env python3
"""Check that every text file keeps a single line-ending style and no bare CR.

Why this exists
---------------
Twice now a writer silently converted line endings: on Windows `write_text(s)`
without `newline=""` rewrites `\n` as `os.linesep`, so a pure-LF file comes back
pure-CRLF. Nothing in the content changes, so only the byte count and the diff
shape give it away. This script is the cheap check to run after any batch edit.

The fingerprint elsewhere
-------------------------
- `ruff format --diff` prints a whole-file replacement (`@@ -1,N +1,N @@`)
  instead of local hunks.
- `ruff format --check` flips from "N files already formatted" to
  "N files would be reformatted", and `git diff` shows every line as changed.

Usage
-----
    python tools/eolcheck.py                 # walk the repo
    python tools/eolcheck.py <path> [...]    # check only these

Exit status is 1 if any checked file is MIXED or has a bare CR, else 0.
Pure LF and pure CRLF are both fine -- this repo deliberately mixes them.
"""

from __future__ import annotations

import pathlib
import sys

SKIP_DIRS = {
    ".git",
    ".rumdl_cache",
    "__pycache__",
    ".ruff_cache",
    "node_modules",
    # 依赖目录与构建产物都不是「我们写的文本」：前者上万文件，后者由工具生成，
    # 混进来只会让行尾检查变慢并报假红。
    ".venv",
    "dist",
    # `pip install .` 在源码树里留下的 setuptools 副产物（内容是我们文件的副本）
    "build",
    "fanchor.egg-info",
}
CRLF = b"\r\n"


def classify_bytes(raw: bytes) -> tuple[str, int, int, int] | None:
    """Return (kind, crlf, bare_lf, bare_cr), or None if the file is binary."""
    if b"\0" in raw:
        return None
    crlf = raw.count(CRLF)
    bare_lf = raw.count(b"\n") - crlf
    bare_cr = raw.count(b"\r") - crlf
    if crlf and bare_lf:
        kind = "MIXED"
    elif crlf:
        kind = "CRLF"
    elif bare_lf:
        kind = "LF"
    else:
        kind = "NONE"
    return kind, crlf, bare_lf, bare_cr


def classify(path: pathlib.Path) -> tuple[str, int, int, int] | None:
    """Read the file and classify its line endings."""
    return classify_bytes(path.read_bytes())


def walk(repo: pathlib.Path) -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for path in sorted(repo.rglob("*")):
        if not path.is_file():
            continue
        if SKIP_DIRS & set(path.parts):
            continue
        out.append(path)
    return out


def main(argv: list[str]) -> int:
    root = pathlib.Path(__file__).resolve().parents[1]
    targets = [pathlib.Path(a) for a in argv[1:]] or walk(root)

    bad: list[str] = []
    counts: dict[str, int] = {}
    for path in targets:
        try:
            result = classify(path)
        except OSError as exc:
            print(f"{path}: unreadable ({exc})")
            continue
        if result is None:
            continue
        kind, crlf, bare_lf, bare_cr = result
        counts[kind] = counts.get(kind, 0) + 1
        if kind == "MIXED" or bare_cr:
            rel = path.relative_to(root) if root in path.parents else path
            bad.append(
                f"  {rel}  kind={kind} CRLF={crlf} bare-LF={bare_lf} bare-CR={bare_cr}"
            )

    summary = "  ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"checked {sum(counts.values())} text files  ({summary})")
    if bad:
        print("problems:")
        print("\n".join(bad))
        return 1
    print("全部纯净：无非纯行尾、无裸 CR ✓")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
