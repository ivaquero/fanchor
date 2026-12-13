#!/usr/bin/env python3
"""把引擎、schema 与语言数据从单一真源同步进每个语言包，并检查副本有没有被绕过。

为什么要有这个工具
    `fanchor-french/`、`fanchor-spanish/` 是「整包复制即自包含」的分发形态：每个包必须自带全部脚本
    与 schema，才能在别人机器上被整体拷进技能目录就直接跑。代价是同一份文件在两个
    包里各存一份，改一个包忘了另一个，两边就悄悄分叉了 —— 而各自的审计都还是绿的，
    因为审计只看自己那个包。

    所以可共享的文件改在 `engine/`（引擎）、`assets/`（schema 主源）与
    `data/<lang>/assets/`（语言数据）下，那些是唯一可编辑的副本：

        python tools/sync_core.py            # 主源 -> 每个语言包
        python tools/sync_core.py --check    # 只比不写，有漂移退出 1

    同步两组文件：

    - `engine/corner_*.py` 与 `profile.py` → `<包>/scripts/`
      （引擎，逐字节相同）；
    - 语言数据 `data/<lang>/assets/**` → `<包>/assets/**`（配置与题库，逐字节相同），
      而 schema 先由 `assets/*.schema.v1.json` 灌进 `data/<lang>/assets/`。

    语言差异只允许落在各包自己的 `scripts/identity.py`（包名 / 语言键 / 配置名 /
    PDF 页眉表），引擎文件本身逐字节相同。`tools/parity_check.py` 另有一道同源比对，
    但只覆盖 `SKILL.md` 与少数文件；这里是全量引擎 + schema + 语言数据的唯一同步入口。

    为什么语言数据也算「同步产物」
        Web 端从 `data/<lang>/assets` 读配置与题库，技能包从 `<包>/assets` 读（
        `default_profile()` 把 root 指到包根）。两份内容不同步，就等于同一份配置有两个
        版本，而各自的审计只看自己那一份 —— 全绿，却在说两套话。以前这里没有任何闸门，
        只有人记得。

设计取舍
    全程按字节读写，不经过文本模式 —— 引擎里 `corner_pdf.py` 是 LF、其余是 CRLF，
    schema 是 CRLF，任何一次 `read_text`/`write_text` 都会把行尾折成一种，制造出
    「内容没变但 ruff format --check 整文件 diff」的假故障。

退出码：`0` 一致（或已同步）；`1` `--check` 查出漂移；`2` 主源或包布局不可用，
工具自身跑不下去（此时「没报漂移」不代表一致）。"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from packages import PACKAGES

ROOT = Path(__file__).resolve().parent.parent
MASTER = ROOT / "engine"
MASTER_ASSETS = ROOT / "assets"
DATA = ROOT / "data"
SCRIPTS = "scripts"
ASSETS = "assets"
IDENTITY = "identity.py"
# 与引擎一起分发、不含语言身份的新文件。
ENGINE_EXTRA = ("profile.py",)

# 引擎从 identity.py 读的名字。少一个就是运行时 ImportError，所以在同步这一步
# 就拦下，而不是等某个包跑审计时才炸。
# `identity.py` 必须提供的名字。少一个就是引擎在运行期抛 `AttributeError` /
# `KeyError`，而 `--check` 却全绿 —— 这两项曾漏掉：`default_profile()` 要读
# `EXAM_TAGS` 与 `INDEX_HEADING`（Web 端未配 profile.json 时的默认档案走这条路）。
IDENTITY_NAMES = (
    "SKILL_NAME",
    "LANG",
    "DEFAULT_CONFIG_NAME",
    "PDF_KICKER",
    "PDF_DEFAULT_LANG",
    "PDF_KICKER_FALLBACK",
    "EXAM_TAGS",
    "INDEX_HEADING",
)


class SyncError(Exception):
    """主源或包布局不成立，工具无法给出有意义的结论。"""


def engine_files() -> list[Path]:
    files = sorted(p for p in MASTER.glob("corner_*.py") if p.is_file())
    files += [MASTER / name for name in ENGINE_EXTRA]
    missing = [p.name for p in files if not p.is_file()]
    if missing or not files:
        raise SyncError(f"主源为空或缺少文件：{MASTER}（缺 {missing}）")
    return files


def asset_files() -> list[Path]:
    """主源 schema 清单（发现式）：`assets/` 下全部 `*.schema.v1.json`。

    发现式而非硬编码枚举：新增一份 schema 会自动纳入同步，不会因为忘了改清单而漏同步。
    """
    files = sorted(p for p in MASTER_ASSETS.glob("*.schema.v1.json") if p.is_file())
    if not files:
        raise SyncError(f"主源没有 schema：{MASTER_ASSETS}")
    return files


def engine_pairs() -> list[tuple[Path, str]]:
    """(主源文件, 包内子目录)：引擎进 scripts/。schema 走 data/ 那一跳，见 `schema_targets`。"""
    return [(p, SCRIPTS) for p in engine_files()]


def data_sources() -> dict[str, Path]:
    """包名 -> `data/<lang>/assets`：语言数据的唯一可编辑副本。

    映射来自 `profile.json` 的 `skill_name`（`data/en` → `fanchor-english`），不靠目录名
    猜 —— 目录名是 `en` / `fr` / `es`，包名是 `fanchor-<语言>`，两边本来就不一样。"""
    out: dict[str, Path] = {}
    for path in sorted(DATA.glob("*/profile.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SyncError(f"{_rel(path)}: 不是合法 JSON（{exc}）") from exc
        name = str(raw.get("skill_name") or "")
        if not name:
            raise SyncError(f"{_rel(path)}: 缺 skill_name，无法判断它属于哪个包")
        out[name] = path.parent / ASSETS
    return out


def schema_targets() -> list[tuple[Path, Path]]:
    """(主源 schema, 目标 data assets 目录)：schema 也必须先进语言数据。"""
    return [
        (src, assets) for assets in data_sources().values() for src in asset_files()
    ]


def _tree(root: Path) -> dict[str, bytes]:
    """相对路径 -> 字节内容。不存在的目录当空树，缺失由调用方逐条报。"""
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def data_problems(fork: Path, source: Path) -> list[str]:
    """`data/<lang>/assets` ↔ `<包>/assets` 逐字节比对（缺失 / 多余 / 内容不同分别报）。"""
    src, dst = _tree(source), _tree(fork / ASSETS)
    problems = [
        f"{_rel(fork / ASSETS / rel)}: 缺失（主源 {_rel(source)} 里有）"
        for rel in sorted(set(src) - set(dst))
    ]
    problems += [
        f"{_rel(fork / ASSETS / rel)}: 主源 {_rel(source)} 里没有这个文件（手工加的？）"
        for rel in sorted(set(dst) - set(src))
    ]
    problems += [
        f"{_rel(fork / ASSETS / rel)}: 与主源 {_rel(source / rel)} 不一致"
        for rel in sorted(set(src) & set(dst))
        if src[rel] != dst[rel]
    ]
    return problems


def schema_problems() -> list[str]:
    """`assets/*.schema.v1.json` → `data/<lang>/assets/` 这一跳。"""
    problems: list[str] = []
    for src, assets in schema_targets():
        dst = assets / src.name
        if not dst.is_file():
            problems.append(f"{_rel(dst)}: 缺失（主源 {_rel(src)} 有）")
        elif dst.read_bytes() != src.read_bytes():
            problems.append(f"{_rel(dst)}: 与主源 {_rel(src)} 不一致")
    return problems


def forks() -> list[Path]:
    """同步目标：只有分发的技能包；缺一个就报。"""
    missing = [name for name in PACKAGES if not (ROOT / name / SCRIPTS).is_dir()]
    if missing:
        raise SyncError(
            f"技能包目录缺失：{missing}（应有 {'、'.join(PACKAGES)}/scripts/）"
        )
    return [ROOT / name for name in PACKAGES if (ROOT / name / SCRIPTS).is_dir()]


def _rel(path: Path) -> str:
    """仓库内路径按相对路径显示；仓库外的（负样本探针会造）原样返回。

    不写成裸 `relative_to`：路径跑出 ROOT 时它抛 ValueError，一条报错会连累整次
    检查中断 —— 检查器自身崩掉和「查出漂移」必须能区分开。"""
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _identity_value(text: str, name: str) -> str:
    """从 identity.py 里取某个常量的字符串值（取不到返回空）。"""
    match = re.search(rf"^{name}\s*=\s*(['\"])(.*?)\1", text, re.MULTILINE)
    return match.group(2) if match else ""


def identity_problems(fork: Path, sources: dict[str, Path] | None = None) -> list[str]:
    """identity.py 缺失、缺名字，或取值与包布局不一致 —— 引擎在运行期才暴露，这里提前报。"""
    path = fork / SCRIPTS / IDENTITY
    if not path.is_file():
        return [f"{_rel(path)}: 缺失（引擎依赖它提供身份常量）"]
    text = path.read_text(encoding="utf-8")
    problems = [
        f"{_rel(path)}: 未定义 {name}"
        for name in IDENTITY_NAMES
        if not re.search(rf"^{name}\s*=", text, re.MULTILINE)
    ]
    # 取值一致性：SKILL_NAME 必须等于包目录名，LANG 必须等于对应 data/<lang> 目录名。
    skill = _identity_value(text, "SKILL_NAME")
    if skill and skill != fork.name:
        problems.append(
            f"{_rel(path)}: SKILL_NAME={skill!r} 与包目录名 {fork.name!r} 不一致"
        )
    lang = _identity_value(text, "LANG")
    if lang and sources is not None:
        data_dir = sources.get(fork.name)
        if data_dir is not None and lang != data_dir.parent.name:
            problems.append(
                f"{_rel(path)}: LANG={lang!r} 与数据目录 {data_dir.parent.name!r} 不一致"
            )
    return problems


def check() -> list[str]:
    """返回漂移清单（空 == 一致）。只读，不写盘。"""
    problems: list[str] = []
    pairs_ = engine_pairs()
    names = {p.name for p in engine_files()}
    sources = data_sources()
    missing_data = [name for name in PACKAGES if name not in sources]
    problems += [
        f"{name}/: 没有对应的 data/<lang>/profile.json（skill_name 指不过来）"
        for name in missing_data
    ]
    problems += schema_problems()
    for fork in forks():
        problems += identity_problems(fork, sources)
        for src, sub in pairs_:
            dst = fork / sub / src.name
            if not dst.is_file():
                problems.append(f"{_rel(dst)}: 缺失")
            elif dst.read_bytes() != src.read_bytes():
                problems.append(f"{_rel(dst)}: 与主源 {_rel(src)} 不一致")
        # 包内 scripts/ 的多余文件：全部 .py（除 identity.py）都必须来自主源，
        # 否则手工塞进包的 helper.py 会悄悄绕过同步检查。
        extra = sorted(
            p.name
            for p in (fork / SCRIPTS).glob("*.py")
            if p.name not in names and p.name != IDENTITY
        )
        problems += [
            f"{_rel(fork / SCRIPTS / name)}: 主源没有这个引擎文件（只该改主源）"
            for name in extra
        ]
        source = sources.get(fork.name)
        if source is not None:
            problems += data_problems(fork, source)
    return problems


def _copy(src: Path, dst: Path, changed: list[str]) -> None:
    """按字节复制；内容相同就不碰（保留 mtime，diff 里不会冒出假改动）。"""
    data = src.read_bytes()
    if dst.is_file() and dst.read_bytes() == data:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    changed.append(_rel(dst))


def sync() -> list[str]:
    """把主源覆盖进每个包；返回实际改动的文件（空 == 本来一致）。

    顺序有讲究：`assets/` → `data/<lang>/assets` → `<包>/assets`。反过来的话，
    过期的 schema 会顺着 data/ 那一跳覆盖掉包里刚同步好的版本。
    只新增与覆盖，**不删除**：包内多出来的文件由 `check()` 报出来让人确认。"""
    changed: list[str] = []
    for src, assets in schema_targets():
        _copy(src, assets / src.name, changed)
    sources = data_sources()
    for fork in forks():
        for src, sub in engine_pairs():
            _copy(src, fork / sub / src.name, changed)
        source = sources.get(fork.name)
        if source is None:
            continue
        for rel in _tree(source):
            _copy(source / rel, fork / ASSETS / rel, changed)
    return changed


def _summary() -> str:
    counts = sorted({len(_tree(path)) for path in data_sources().values()})
    data_note = f"{counts[0]} 份语言数据" if len(counts) == 1 else "语言数据"
    return (
        f"{len(engine_files())} 份引擎 + {len(asset_files())} 份 schema "
        f"+ {data_note} × {len(forks())} 个包"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sync_core",
        description="fanchor 引擎 + schema + 语言数据：主源 -> 各语言包（默认写盘）",
    )
    parser.add_argument(
        "--check", action="store_true", help="只比对不写盘；有漂移退出 1"
    )
    args = parser.parse_args(argv)

    try:
        if args.check:
            problems = check()
            if problems:
                for line in problems:
                    print(f"✗ {line}")
                print(
                    f"\n{len(problems)} 处漂移：改 engine/、assets/ 或 "
                    f"data/<lang>/assets/ 后跑 python tools/sync_core.py 同步。"
                )
                return 1
            print(f"✓ 一致：{_summary()}")
            return 0

        changed = sync()
        problems = check()
    except SyncError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2

    for line in changed:
        print(f"→ 已同步 {line}")
    if problems:  # 同步之后仍不一致 = 身份文件本身有问题
        for line in problems:
            print(f"✗ {line}")
        return 1
    if not changed:
        print(f"✓ 本来就一致：{_summary()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
