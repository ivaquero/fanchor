"""一键闸门：先物化语言包的构建产物，再把三个 fanchor 的检查按固定顺序跑一遍。

为什么要有它：闸门有十来组，分散在 SKILL.md、架构文档与工作记录里。漏跑一组
不会报错，只会让「改完是绿的」变成「我记得跑过」——上一轮就漏跑过三组。
顺序固化成代码之后，一条命令给出「哪一组红了、红在哪几行」。

用法（在仓库根执行）：

    python tools/verify_all.py              # 全跑，末尾汇总
    python tools/verify_all.py --list       # 只列步骤，不执行
    python tools/verify_all.py -k ruff      # 只跑名字含 ruff 的步骤
    python tools/verify_all.py --fail-fast  # 第一处失败就停
    python tools/verify_all.py --strict     # 有步骤被跳过也算失败（CI 用）

退出码：`0` 全通过；`1` 有失败（`--strict` 时跳过也算）；`2` 用法错。

行尾与表格两步曾挂在 `.workbuddy/tools/`（工作区私有、被 gitignore），于是 CI 里
它们根本不「存在」——`--strict` 只拦「跳过」，拦不到「没被加入」。两个脚本现在移进
`tools/` 纳入版本库，29 步在本地与 CI 完全一致；`--strict` 仍用来拦「工具没装成」
（例如 CI 里 ruff 没装上），否则闸门会悄悄变短却仍报绿。"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from packages import PACKAGES

ROOT = Path(__file__).resolve().parent.parent
MD_SUFFIXES = (
    "SKILL.md",
    "references/corner-architecture.md",
    "references/field-visit.md",
)
# ruff / ty 只跑与本仓库有关的目录。
LINT_TARGETS = ("engine", *PACKAGES, "tools", "server", "tests")


@dataclass(frozen=True)
class Step:
    """一个检查步骤；`cwd` 相对仓库根，`optional` 表示依赖本机工具。"""

    name: str
    cmd: tuple[str, ...]
    cwd: str = "."


def _package_steps() -> list[Step]:
    out: list[Step] = []
    for pkg in PACKAGES:
        out += [
            Step(f"{pkg} 配置", (sys.executable, "scripts/corner_config.py"), pkg),
            Step(
                f"{pkg} 题库", (sys.executable, "scripts/corner_bank.py", "check"), pkg
            ),
            Step(f"{pkg} 审计", (sys.executable, "scripts/corner_audit.py"), pkg),
            Step(
                f"{pkg} 自检",
                (sys.executable, "scripts/corner_skill.py", "selftest"),
                pkg,
            ),
        ]
    return out


def _table_files() -> tuple[str, ...]:
    """要查表格对齐的包内 md。fanchor* 的文件集合固定。"""
    return tuple(f"{pkg}/{name}" for pkg in PACKAGES for name in MD_SUFFIXES)


def build_steps() -> list[Step]:
    out = [
        # 包内 scripts/ 与 assets/ 是构建产物（不进版本库），必须最先物化：
        # 后面「各包审计/配置/题库/自检」「ruff / ty」全都读这些路径；
        # 「语言包一致性」只比对手写 SKILL.md 与主源配置，不依赖产物，未构建也照跑。
        Step("构建包", (sys.executable, "tools/build_packages.py")),
        Step("引擎同步", (sys.executable, "tools/sync_core.py", "--check")),
        Step("语言包一致性", (sys.executable, "tools/parity_check.py")),
        *_package_steps(),
        # 执行位单列一步，不把这件事交给 ruff 的 EXE001：那条规则只在 Linux 报，
        # Windows 上本地闸门永远绿（`git add -A` 抹位已经发生两次）。这里直接查
        # 索引模式，两个平台结论一致，报错时也直接指到根因。
        Step("执行位", (sys.executable, "tools/execbit.py")),
        # `ruff check` 必须带 --no-fix-only：根 pyproject 同时设了 fix 与 fix-only，
        # 只写 --no-fix 仍会静默改文件（见 memory 里的踩坑记录）。
        Step(
            "ruff check",
            ("ruff", "check", "--no-cache", "--no-fix", "--no-fix-only", *LINT_TARGETS),
        ),
        Step("ruff format", ("ruff", "format", "--check", *LINT_TARGETS)),
        Step("ty check", ("ty", "check", *LINT_TARGETS)),
        # 依赖只有 pyproject 一个来源，靠「代码 import 反查声明」兜住；
        # 前端源码直接托管、没有构建产物，用系统的 oxlint / oxfmt 兜住静态问题与风格。
        # oxlint 的 findings 默认是警告（退出码仍 0），--deny-warnings 才让它能拦人。
        Step("依赖声明", (sys.executable, "tools/deps_check.py")),
        Step("前端静态检查", ("oxlint", "--deny-warnings", "web")),
        Step("前端格式", ("oxfmt", "--check", "web")),
        # 本机历史（IndexedDB）是纯前端逻辑，用 node 直接跑：不需要浏览器、不带 npm 依赖。
        Step("本机历史", ("node", "--test", "tests/js/history.test.mjs")),
        Step(
            "Web 自检",
            (sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"),
        ),
        Step("rumdl check", ("rumdl", "check")),
        Step("rumdl fmt", ("rumdl", "fmt", "--check")),
    ]
    # 这两个脚本原在 .workbuddy/tools/（被 gitignore），CI 里跑不到 —— 而「行尾」
    # 恰好是最容易只在 Linux 暴露的一类问题（见 memory 里的 schema blob 踩坑）。
    # 移进 tools/ 后步骤表与本机完全一致，不必再按文件是否存在裁剪。
    out.append(Step("行尾", (sys.executable, "tools/eolcheck.py")))
    # 无参只扫 docs/（给目录会当文件读，直接 PermissionError）；包内 md 要显式点名，
    # 故拆成两步。
    out.append(Step("表格 docs/", (sys.executable, "tools/tablecheck.py")))
    out.append(
        Step(
            "表格 包内",
            (sys.executable, "tools/tablecheck.py", *_table_files()),
        )
    )
    return out


# 关键步骤自锚定：这些步骤一旦被从表里删掉，闸门会静默变短却仍报绿 ——
# `--strict` 拦得住「跳过」，拦不住「没被加入」。这里钉住关键步骤必须在场。
CRITICAL_STEPS = frozenset(
    {
        "构建包",
        "引擎同步",
        "语言包一致性",
        "执行位",
        "依赖声明",
        "行尾",
        "表格 docs/",
        "表格 包内",
        "本机历史",
        "Web 自检",
    }
)


def _self_anchor(steps: list[Step]) -> list[str]:
    """检查关键步骤是否都在步骤表里；返回缺失清单（空 == 齐全）。"""
    present = {s.name for s in steps}
    return sorted(CRITICAL_STEPS - present)


def run(step: Step) -> tuple[str, str]:
    """跑一步，返回 (状态, 摘要)。状态取 ok / fail / skip。"""
    exe = step.cmd[0]
    if exe != sys.executable and shutil.which(exe) is None:
        return ("skip", f"未安装 {exe}")
    proc = subprocess.run(
        step.cmd,
        cwd=ROOT / step.cwd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines = [ln for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
    if proc.returncode == 0:
        return ("ok", lines[-1].strip() if lines else "")
    return ("fail", "\n".join(ln.rstrip() for ln in lines[-8:]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify_all.py", allow_abbrev=False)
    parser.add_argument("--list", action="store_true", help="只列步骤")
    parser.add_argument("-k", dest="pattern", help="只跑名字含该子串的步骤")
    parser.add_argument("--fail-fast", action="store_true", help="第一处失败就停")
    parser.add_argument(
        "--strict", action="store_true", help="有步骤被跳过也算失败（CI 用）"
    )
    ns = parser.parse_args(argv)

    steps = build_steps()
    missing = _self_anchor(steps)
    if missing:
        print(f"✗ 关键步骤缺失：{'、'.join(missing)}（步骤表被改动，闸门可能静默变短）")
        return 2
    if ns.pattern:
        steps = [s for s in steps if ns.pattern in s.name]
        if not steps:
            print(f"没有名字含 {ns.pattern!r} 的步骤；用 --list 看全部")
            return 2
    if ns.list:
        for i, s in enumerate(steps, 1):
            where = "" if s.cwd == "." else f"  (cwd={s.cwd})"
            print(f"{i:2d}. {s.name}{where}")
        return 0

    results: list[tuple[Step, str, str]] = []
    for i, step in enumerate(steps, 1):
        status, detail = run(step)
        mark = {"ok": "✓", "fail": "✗", "skip": "—"}[status]
        suffix = f"  {detail}" if status == "skip" else ""
        print(f"[{i:2d}/{len(steps)}] {step.name} … {mark}{suffix}")
        results.append((step, status, detail))
        if status == "fail":
            for ln in detail.splitlines():
                print(f"        {ln}")
            if ns.fail_fast:
                break

    failed = [r for r in results if r[1] == "fail"]
    skipped = [r for r in results if r[1] == "skip"]
    passed = [r for r in results if r[1] == "ok"]
    print(
        f"\n通过 {len(passed)} · 失败 {len(failed)} · 跳过 {len(skipped)}"
        f"（共 {len(results)} 步）"
    )
    if failed:
        print("失败：" + "、".join(s.name for s, _, _ in failed))
        return 1
    if ns.strict and skipped:
        print(
            "严格模式：这些步骤没跑成（多半是缺工具）："
            + "、".join(f"{s.name}（{d}）" for s, _, d in skipped)
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
