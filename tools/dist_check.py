"""前端产物是否与源码同步：把当前源码重新构建到临时目录，和入库的 `web/dist/` 逐字节比。

为什么要比字节而不是看 git
    `git status` 在「刚改完还没提交」时本来就有输出，闸门没法区分「正常的未提交」与
    「忘了重新构建」。改成「重新构建到临时目录再跟仓库里的产物比」，答案只跟内容有关：
    源码没动 → 两次构建一模一样；源码动了没重建 → 立刻看出哪个文件不同。

为什么产物要入库
    发布沙箱只跑 `pip install` + `python run.py`，没有 Node 工具链。若改成部署时构建，
    前端一构建失败整个站点就打不开。产物入库换来「部署零构建」，这道检查就是对价。

用法（在仓库根执行，通常由 verify_all 调起）：

    python tools/dist_check.py     # 一致输出 ok；有差异或构建失败退出 1
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "web" / "dist"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(base: Path) -> dict[str, str]:
    if not base.is_dir():
        return {}
    return {
        p.relative_to(base).as_posix(): _digest(p)
        for p in sorted(base.rglob("*"))
        if p.is_file()
    }


def _build(pnpm: str, out: Path) -> tuple[bool, str]:
    proc = subprocess.run(
        [
            pnpm,
            "exec",
            "vite",
            "build",
            "--outDir",
            str(out),
            "--emptyOutDir",
            "--logLevel",
            "warn",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-6:])
    return proc.returncode == 0, tail


def main(argv: list[str]) -> int:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        print("未找到 pnpm，跳过前端产物校验（web/dist 未验证）")
        return 0
    if not DIST.is_dir():
        print(f"{DIST.relative_to(ROOT)} 不存在：先跑 `pnpm build` 并把产物一起提交")
        return 1

    tmp = Path(tempfile.mkdtemp(prefix="anchor-dist-"))
    try:
        ok, tail = _build(pnpm, tmp)
        if not ok:
            print("前端构建失败：")
            for line in tail.splitlines():
                print(f"  {line}")
            return 1
        fresh, shipped = _tree(tmp), _tree(DIST)
        if fresh == shipped:
            print(f"web/dist 与源码一致（{len(fresh)} 个文件）")
            return 0
        missing = sorted(set(fresh) - set(shipped))
        extra = sorted(set(shipped) - set(fresh))
        changed = sorted(k for k in set(fresh) & set(shipped) if fresh[k] != shipped[k])
        print("web/dist 与源码不一致 —— 改了前端却没重新构建，或构建后忘了提交：")
        for label, names in (("缺少", missing), ("多余", extra), ("内容不同", changed)):
            for name in names[:6]:
                print(f"  {label} {name}")
            if len(names) > 6:
                print(f"  … 另有 {len(names) - 6} 个{label}")
        print("修复：在仓库根跑 `pnpm build`，然后把 web/dist 一起提交。")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
