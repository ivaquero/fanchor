#!/usr/bin/env python3
"""构建语言包：把主源物化进 `<包>/scripts/` 与 `<包>/assets/`，让副本成为构建产物。

为什么要有它
    包内副本与主源逐字节相同（`sync_core.py` 只做按字节复制），同一份内容在仓库里
    存了四遍。现在只有主源进版本库，包里的那份由本工具生成——与 `sync_core.py` 共用
    同一套映射（`engine_pairs()` / `data_sources()`），**不重复定义规则**。

它和 `sync_core.py` 的分工
    `sync_core.py --check` 是**裁判**：只比不写，有漂移退出 1。
    本工具是**施工方**：默认只在「目标不存在」时写入；一旦目标存在且内容不同，
    它报错退出而**不覆盖** —— 那说明有人直接改了包里的生成物，静默覆盖会把他的
    工作吞掉。确认要以主源为准时显式加 `--force`。

用法（在仓库根执行）：

    python tools/build_packages.py            # 缺则补；有差异则报错，不覆盖
    python tools/build_packages.py --force    # 以主源为准覆盖生成物
    python tools/build_packages.py --clean    # 先删掉生成物目录内容再全量重建

退出码：`0` 已一致或已补齐；`1` 存在与主源不一致的生成物（需 `--force`）；
`2` 主源或包布局不可用。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from packages import PACKAGES
from sync_core import (
    ASSETS,
    IDENTITY,
    SCRIPTS,
    SyncError,
    _rel,
    data_sources,
    engine_pairs,
    forks,
)

ROOT = Path(__file__).resolve().parent.parent


def targets() -> list[tuple[Path, Path]]:
    """(主源文件, 包内目标) 全清单：引擎进 scripts/，语言数据与 schema 进 assets/。

    schema 单独再挂一条：它的主源是 `assets/`，正常情况下已经由 `sync_core` 灌进
    `data/<lang>/assets/`，但 fresh clone 里那一跳未必跑过，这里兜底保证包一定拿得到。
    """
    pairs = [
        (src, fork / SCRIPTS / src.name)
        for fork in forks()
        for src, _ in engine_pairs()
    ]
    schemas = sorted((ROOT / ASSETS).glob("*.schema.v1.json"))
    for pkg, assets in data_sources().items():
        fork = ROOT / pkg
        if assets.is_dir():
            pairs += [
                (f, fork / ASSETS / f.relative_to(assets))
                for f in sorted(assets.rglob("*"))
                if f.is_file()
            ]
        for src in schemas:
            pairs.append((src, fork / ASSETS / src.name))
    unique: dict[Path, Path] = {}
    for src, dst in pairs:  # 同一目标可能有两条来源（schema 既在 data/ 也在 assets/），
        unique.setdefault(dst, src)  # 内容同源，去重后计数才不虚高
    return [(src, dst) for dst, src in unique.items()]


def stale(pkg: str) -> list[Path]:
    """包里存在、但主源产不出来的生成物（删过引擎文件、或手工塞的文件）。"""
    want = {t for _, t in targets()}
    out = []
    for sub in (SCRIPTS, ASSETS):
        root = ROOT / pkg / sub
        if not root.is_dir():
            continue
        out += [
            p
            for p in sorted(root.rglob("*"))
            if p.is_file()
            and p not in want
            and "__pycache__" not in p.parts
            and p.name != IDENTITY
        ]
    return out


def build(force: bool, clean: bool) -> tuple[int, int, list[str], list[str]]:
    """返回 (写入数, 跳过数, 冲突说明, 陈旧文件说明)。"""
    written = skipped = 0
    conflicts: list[str] = []
    if clean:
        for pkg in PACKAGES:
            for p in stale(pkg):
                p.unlink()
    for src, dst in targets():
        data = src.read_bytes()
        if dst.is_file() and dst.read_bytes() == data:
            skipped += 1
            continue
        if dst.is_file() and not force:
            conflicts.append(
                f"{_rel(dst)}: 与主源 {_rel(src)} 不同（要覆盖请加 --force）"
            )
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        written += 1
    return (
        written,
        skipped,
        conflicts,
        [f"{_rel(p)}: 主源产不出这个文件" for pkg in PACKAGES for p in stale(pkg)],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="build_packages",
        description="fanchor 语言包构建：主源 -> 各包 scripts/ 与 assets/",
    )
    parser.add_argument("--force", action="store_true", help="以主源为准覆盖已有生成物")
    parser.add_argument(
        "--clean", action="store_true", help="先删掉主源产不出的文件再构建"
    )
    args = parser.parse_args(argv)
    try:
        written, skipped, conflicts, stale_note = build(args.force, args.clean)
    except SyncError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    for line in conflicts:
        print(f"✗ {line}")
    for line in stale_note:
        print(f"! {line}")
    if conflicts:
        print(f"\n{len(conflicts)} 处与主源不一致：先改主源，或确认后用 --force")
        return 1
    verb = f"写入 {written}" if written else "无需写入"
    print(f"✓ 构建完成：{verb} / 已一致 {skipped}（{len(PACKAGES)} 个包）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
