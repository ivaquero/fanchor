#!/usr/bin/env python3
"""把仓库里的技能包挂进本机 WorkBuddy 的技能目录，让它能直接调用。

为什么是链接而不是复制
----------------------
宿主只认 `<skills>/<name>/SKILL.md`，`name` 必须等于目录名。复制一份进去，
以后改引擎就得记得再复制一次 —— 而 `engine/` 与各包 `scripts/` 之间是靠
`sync_core.py` 保持逐字节相同的，多一份手抄副本等于多一个会漂移的真源。
所以这里用 **目录链接**：宿主编看到的仍是 `<name>/SKILL.md`，
内容始终是本仓库这一份。

- Windows：`mklink /J`（junction），**不需要管理员权限**，也不需要开发者模式。
- 其它平台：普通符号链接。

用法
----
    python tools/link_skills.py            # 建立（或补齐）链接
    python tools/link_skills.py --check    # 只检查，全部就位才返回 0
    python tools/link_skills.py --unlink    # 只摘掉指向本仓库的链接
    python tools/link_skills.py --dir DIR  # 换一个技能目录（默认 ~/.workbuddy/skills）

挂完必须**重启 WorkBuddy 客户端**：技能清单在进程内常驻，只在启动时全量扫一次，
新加进来的顶层技能目录不会热加载，删缓存文件也没用。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SKILLS_DIR = Path.home() / ".workbuddy" / "skills"


def packages() -> list[Path]:
    """仓库根下所有「技能包」：有 SKILL.md，且有 scripts/identity.py。

    故意不用写死的语言列表：加一门语言只该动数据，不该再来改这个脚本。
    """
    return sorted(
        d
        for d in ROOT.iterdir()
        if d.is_dir()
        and (d / "SKILL.md").is_file()
        and (d / "scripts" / "identity.py").is_file()
    )


def declared_name(pkg: Path) -> str | None:
    """读 SKILL.md 头部 frontmatter 里的 `name:`。"""
    try:
        text = (pkg / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return None
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        if key.strip() == "name":
            return value.strip().strip("'\"") or None
    return None


def inspect(link: Path, target: Path) -> str:
    """missing / ok / conflict / broken。"""
    if link.is_symlink():
        try:
            return "ok" if link.resolve() == target.resolve() else "conflict"
        except OSError:
            return "broken"
    if not link.exists():
        return "missing"
    # 存在但不是链接：Windows 的 junction 会走到这里（is_symlink 对它返回 False）
    try:
        return "ok" if link.resolve() == target.resolve() else "conflict"
    except OSError:
        return "broken"


def make_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        # mklink 是 cmd 内建命令，只能经 cmd /c 调用；junction 不需要管理员权限。
        # 取 COMSPEC 的完整路径而不是写 "cmd"：既不假设它在 PATH 里，也避开 S607。
        shell = os.environ.get("COMSPEC") or str(
            Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "cmd.exe"
        )
        proc = subprocess.run(
            [shell, "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stdout + proc.stderr).decode("utf-8", "replace").strip()
            raise OSError(detail or f"mklink 退出码 {proc.returncode}")
    else:
        link.symlink_to(target, target_is_directory=True)


def drop_link(link: Path) -> None:
    if sys.platform == "win32":
        # junction 用 rmdir 只摘链接本身；万一它是真实目录，非空时会失败，不会误删。
        os.rmdir(link)
    else:
        os.unlink(link)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="link_skills.py", allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="只检查，不改动")
    parser.add_argument("--unlink", action="store_true", help="摘掉指向本仓库的链接")
    parser.add_argument(
        "--dir",
        default=str(DEFAULT_SKILLS_DIR),
        help="技能目录（默认 ~/.workbuddy/skills）",
    )
    ns = parser.parse_args(argv)

    skills_dir = Path(ns.dir).expanduser()
    found = packages()
    if not found:
        print(f"✗ {ROOT} 下没有找到技能包（需要 SKILL.md + scripts/identity.py）")
        return 1

    if not ns.check and not ns.unlink:
        try:
            skills_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"✗ 建不了技能目录 {skills_dir}：{exc}")
            return 1

    bad = 0
    for pkg in found:
        name = declared_name(pkg)
        if name != pkg.name:
            print(f"✗ {pkg.name}：SKILL.md 的 name={name!r} 与目录名不一致，跳过")
            bad += 1
            continue

        link = skills_dir / pkg.name
        state = inspect(link, pkg)

        if ns.check:
            label = {
                "ok": f"✓ 已挂载 → {pkg}",
                "missing": f"✗ 未挂载（应指向 {pkg}）",
                "conflict": f"✗ 同名条目已存在且指向别处：{link}",
                "broken": f"✗ 链接已损坏：{link}",
            }[state]
            print(f"{pkg.name}: {label}")
            bad += state != "ok"
            continue

        if ns.unlink:
            if state == "ok":
                try:
                    drop_link(link)
                    print(f"✓ 已摘掉 {link}")
                except OSError as exc:
                    print(f"✗ 摘不掉 {link}：{exc}")
                    bad += 1
            elif state == "missing":
                print(f"— {pkg.name}：本来就没挂")
            else:
                print(f"— {pkg.name}：{link} 不是本仓库的链接，没动它")
            continue

        if state == "ok":
            print(f"✓ {pkg.name}：已就位 → {pkg}")
            continue
        if state == "missing":
            try:
                make_link(link, pkg)
                print(f"✓ {pkg.name}：{link} → {pkg}")
            except OSError as exc:
                print(f"✗ {pkg.name}：建链接失败 —— {exc}")
                bad += 1
            continue
        print(f"✗ {pkg.name}：{link} 已被占用（{state}），没有覆盖，请手工处理")
        bad += 1

    if bad:
        return 1
    if ns.check:
        print(
            "\n全部就位。若客户端还看不到，重启 WorkBuddy —— 技能清单只在启动时扫描。"
        )
    elif not ns.unlink:
        print(
            "\n下一步：**重启 WorkBuddy 客户端**，然后在对话里用触发词调用，例如\n"
            "  「用 english 技能起一个英语角」/「用 french 技能准备这周的法语角」\n"
            "产物默认写在技能包自己的 docs/<lang>-<topic>.md，"
            "「上次选择」记在 ~/.workbuddy/anchor-state/。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
