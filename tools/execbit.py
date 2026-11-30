#!/usr/bin/env python3
"""Check that every tracked script has the executable bit set in the git index.

Why this exists
---------------
`corner_pdf.py` carries a shebang, so ruff raises EXE001 on Linux whenever the
index says `100644`. The failure has now happened twice, both times at a commit
that ran `git add -A`: a bulk rename rewrote the three packaged copies and the
executable bit silently fell off. The content was identical and the blob hash
did not change, so every check we had stayed green.

Why not just let ruff catch it
-----------------------------
It only catches it on Linux. On Windows `ruff check` reports the file as fine,
`git status` shows nothing (mode changes are invisible without `core.filemode`),
and the local gate goes green while CI goes red. Checking the *index mode*
directly works on both platforms, and it names the cause instead of leaving you
to decode EXE001.

Relationship to `git add -A`
-----------------------------
`git add -A` re-adds a file with the mode the filesystem reports. On Windows
that is always 100644, so any batch `add -A` is a chance to lose the bit on
files whose content did not change. Run this after such a commit.

Usage
-----
    python tools/execbit.py             # report only
    python tools/execbit.py --fix       # run `git update-index --chmod=+x`

`--fix` rewrites the index only; the blob and the working tree are untouched,
so a commit made afterwards carries nothing but the mode change.

Exit status is 1 if any tracked shebang file is not 100755, else 0.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXEC_MODE = "100755"
# 常规文件才谈得上执行位；符号链接（120000）与 submodule（160000）不是这一回事。
REGULAR_PREFIX = "100"


class GitError(RuntimeError):
    """`git` 调用失败；单独一类，避免和文件读取问题混在一起。"""


def git(*args: str) -> str:
    exe = shutil.which("git")
    if exe is None:
        raise GitError("PATH 里找不到 git")
    proc = subprocess.run(
        [exe, *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def index_entries() -> list[tuple[str, str]]:
    """返回 [(mode, path)]，路径相对仓库根。

    `-z` 用 NUL 分隔，文件名带空格时不会被切断。
    """
    out: list[tuple[str, str]] = []
    for record in git("ls-files", "-s", "-z").split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        out.append((meta.split()[0], path))
    return out


def has_shebang(path: Path) -> bool:
    """只读前两个字节，不整文件读；文件不在工作树里时视为没有。"""
    try:
        with path.open("rb") as fh:
            return fh.read(2) == b"#!"
    except OSError:
        return False


def scan() -> tuple[list[tuple[str, str]], int]:
    """返回 (不合规的 [(mode, path)], 带 shebang 的文件数)。"""
    entries = index_entries()
    scripts = [
        (mode, path)
        for mode, path in entries
        if mode.startswith(REGULAR_PREFIX) and has_shebang(ROOT / path)
    ]
    bad = [(mode, path) for mode, path in scripts if mode != EXEC_MODE]
    return bad, len(scripts)


def fix(paths: list[str]) -> None:
    if not paths:
        return
    git("update-index", "--chmod=+x", "--", *paths)


def main(argv: list[str]) -> int:
    want_fix = "--fix" in argv[1:]
    unknown = [a for a in argv[1:] if a != "--fix"]
    if unknown:
        print(f"未知参数：{' '.join(unknown)}（只认 --fix）")
        return 2

    try:
        bad, total = scan()
        if bad and want_fix:
            fix([path for _, path in bad])
            bad, total = scan()
    except GitError as exc:
        # 报不了的就是不能报绿：`--strict` 只拦「跳过」，这里直接失败更诚实。
        print(f"无法检查执行位：{exc}")
        return 1

    print(f"checked {total} shebang files in the index")
    if not bad:
        print(f"全部 {EXEC_MODE} ✓")
        return 0

    print("problems:")
    for mode, path in bad:
        print(f"  {path}  mode={mode}")
    print(
        "\n修法：python tools/execbit.py --fix"
        "（再 git add 不必，模式已在索引里，直接 commit）"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
