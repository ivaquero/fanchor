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
import shutil
import subprocess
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
    # 工作区私有的笔记 / 缓存（被 gitignore）。它们不进仓库、也不进 CI，
    # 扫进来只会让本机闸门红在一个与代码无关的文件上 —— 本机红、CI 绿，
    # 红得没有意义，久了就没人看闸门了。tablecheck 早就这么跳过。
    ".workbuddy",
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


def _blob_map(root: pathlib.Path, paths: list[pathlib.Path]) -> dict[str, bytes]:
    """一次 `git cat-file --batch` 取回所有文件的提交态内容（相对路径 → 字节）。

    工作树可能被本机工具预先归一化，而提交的 blob 才是 CI 干净检出看到的内容；
    只有查 blob 才能拦住「本地绿、CI 红」的行尾差异。

    这里刻意批量：以前每个文件起一次 `git cat-file blob`，149 个文件就是 149 个
    子进程。`--batch` 从 stdin 读 `<rev>:<path>`，按 `<sha> <type> <size>\\n<内容>\\n`
    逐条回；`missing` 表示该路径不在 HEAD（未跟踪 / 已删除），跳过即可。
    """
    git = shutil.which("git")
    if git is None or not paths:
        return {}
    rels: list[str] = []
    for path in paths:
        try:
            rels.append(path.relative_to(root).as_posix())
        except ValueError:
            continue
    if not rels:
        return {}
    proc = subprocess.run(
        [git, "cat-file", "--batch"],
        cwd=root,
        input="".join(f"HEAD:{rel}\n" for rel in rels).encode(),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return {}
    out = proc.stdout
    found: dict[str, bytes] = {}
    pos = 0
    for rel in rels:
        newline = out.find(b"\n", pos)
        if newline < 0:
            break
        header = out[pos:newline].split(b" ")
        pos = newline + 1
        if len(header) == 2 and header[1] == b"missing":
            continue
        if len(header) != 3:
            continue
        try:
            size = int(header[2])
        except ValueError:
            continue
        found[rel] = out[pos : pos + size]
        pos += size + 1  # 内容后面跟一个换行
    return found


def main(argv: list[str]) -> int:
    root = pathlib.Path(__file__).resolve().parents[1]
    targets = [pathlib.Path(a) for a in argv[1:]] or walk(root)
    blobs = _blob_map(root, targets)

    bad: list[str] = []
    counts: dict[str, int] = {}
    unreadable: list[str] = []
    for path in targets:
        try:
            result = classify(path)
        except OSError as exc:
            print(f"{path}: unreadable ({exc})")
            unreadable.append(str(path))
            continue
        if result is None:
            continue
        kind, crlf, bare_lf, bare_cr = result
        counts[kind] = counts.get(kind, 0) + 1
        rel = path.relative_to(root) if root in path.parents else path
        if kind == "MIXED" or bare_cr:
            bad.append(
                f"  {rel}  kind={kind} CRLF={crlf} bare-LF={bare_lf} bare-CR={bare_cr}"
            )
        # blob 级交叉校验：提交态行尾问题可被本地工作树掩盖，只有查 blob 才拦得住。
        blob = blobs.get(str(rel).replace("\\", "/"))
        if blob is not None:
            blob_result = classify_bytes(blob)
            if blob_result is not None:
                bkind, bcrlf, bbare_lf, bbare_cr = blob_result
                if bkind == "MIXED" or bbare_cr:
                    bad.append(
                        f"  {rel}  [blob] kind={bkind} CRLF={bcrlf} "
                        f"bare-LF={bbare_lf} bare-CR={bbare_cr}"
                    )

    summary = "  ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    print(f"checked {sum(counts.values())} text files  ({summary})")
    if bad:
        print("problems:")
        print("\n".join(bad))
        return 1
    if unreadable:
        print(
            f"有 {len(unreadable)} 个文件读不了，无法确认行尾（报不了的就是不能报绿）："
        )
        for u in unreadable:
            print(f"  {u}")
        return 1
    print("全部纯净：无非纯行尾、无裸 CR ✓")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
