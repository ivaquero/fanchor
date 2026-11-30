"""前端产物与源码是否同步：`pnpm build` 之后 `web/dist/` 不该有未提交的改动。

为什么产物入库
    发布沙箱只跑 `pip install` + `python run.py`，没有 Node 工具链。若改成部署时构建，
    前端一构建失败整个人站点就打不开。产物入库换来「部署零构建」，代价是可能忘了重建 ——
    这道检查就是那个代价的对价：源码改了却没重建，`git status` 会立刻红。

用法（在仓库根执行，通常由 verify_all 调起）：

    python tools/dist_check.py            # 有漂移退出 1，否则打印 ok
    python tools/dist_check.py --porcelain # 只打印 git 的原始输出
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = "web/dist"


def main(argv: list[str]) -> int:
    proc = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", DIST],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        print(f"git status 失败：{proc.stderr.strip()}")
        return 1
    dirty = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if "--porcelain" in argv:
        print("\n".join(dirty))
        return 0
    if not dirty:
        print(f"{DIST} 与源码一致")
        return 0
    print(f"{DIST} 有未提交的改动 —— 源码改了但没重新构建，或构建后忘了提交：")
    for line in dirty[:12]:
        print(f"  {line}")
    if len(dirty) > 12:
        print(f"  … 另有 {len(dirty) - 12} 项")
    print("修复：在仓库根跑 `pnpm build`，然后把 web/dist 一起提交。")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
