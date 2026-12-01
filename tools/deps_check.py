"""`pyproject.toml` 的依赖必须覆盖代码里出现的每一个第三方 import。

为什么要这一层
    依赖只写在 `pyproject.toml`（`uv.lock` 是它的解析结果），不再有 `requirements.txt`
    这种第二份说法。好处是少一个漂移点，代价是**漂移点换了位置**：哪天代码里
    `import 新库`，pyproject 没跟上，本地照样全绿 —— dev 环境里恰好装着它（可能是
    某个依赖的传递依赖），到了干净机器 / 发布沙箱才 `ModuleNotFoundError`。
    所以这里反过来查：从代码里的 import 出发，要求每条都能在声明表里找到对应项。

怎么判断
    - 标准库（`sys.stdlib_module_names`）与仓库内的模块（同名 .py、同名目录）不算。
    - 剩下的必须出现在 `MODULE_DIST` 映射里，且对应的发行包已声明：
      `engine/` `fanchor-*/` `server/` `run.py` 视为运行时，
      只能靠 `[project].dependencies`；`tests/` `tools/` 视为开发期，
      `[dependency-groups].dev` 里也算数。
    - 没登记的模块名直接报错，而不是猜。新增依赖时顺手补一行映射，比事后查
      「这个 import 到底是谁装的」便宜。

用法（在仓库根执行）：

    python tools/deps_check.py      # 有未声明的 import 退出 1（verify_all 用这个）
"""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

from packages import PACKAGES

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".ruff_cache", "web"}
RUNTIME = ("engine", *PACKAGES, "server")
DEV = ("tests", "tools")

# 模块名 -> 发行包名。只列真的被 import 的；同名的不必写两遍，这里写全是为了
# 让「没登记」的报错有意义。
MODULE_DIST = {
    "fastapi": "fastapi",
    "httpx": "httpx",
    "pydantic": "pydantic",
    "typst": "typst",
    "uvicorn": "uvicorn",
}


def _dist_name(spec: str) -> str:
    """`uvicorn[standard]>=0.30` -> `uvicorn`。"""
    name = spec.strip().lower()
    for i, ch in enumerate(name):
        if ch in "[<>=!~; ":
            return name[:i]
    return name


def _declared() -> tuple[set[str], set[str]]:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        data = tomllib.load(fh)
    runtime = {_dist_name(s) for s in data["project"]["dependencies"]}
    dev = set(runtime)
    for specs in (data.get("dependency-groups") or {}).values():
        dev |= {_dist_name(s) for s in specs if isinstance(s, str)}
    return runtime, dev


def _local_names() -> set[str]:
    """仓库内模块名白名单：目录名 + 仓库内 `.py` 的 stem。

    必须套用 `SKIP_DIRS`：`.venv/Lib/site-packages` 里传递依赖的同名 `.py`
    （如 `fastapi/requests.py`、`httpcore/_backends/anyio.py`）会把 `requests`、
    `anyio` 这类**未声明**的模块名混进白名单，让「代码 import 了但没声明」的检查
    被静默跳过 —— 恰好击穿这个工具要防的「本机绿、干净沙箱 ModuleNotFoundError」。
    """
    names: set[str] = set()
    for path in ROOT.rglob("*.py"):
        if SKIP_DIRS & set(path.parts):
            continue
        names.add(path.stem)
    names |= {
        p.name for p in ROOT.iterdir() if p.is_dir() and p.name not in SKIP_DIRS
    }
    return names


def _files() -> list[tuple[str, Path]]:
    """(阶段, 文件)：阶段是 `runtime` 或 `dev`。"""
    out = [(("runtime"), ROOT / "run.py")] if (ROOT / "run.py").is_file() else []
    for group, stage in ((RUNTIME, "runtime"), (DEV, "dev")):
        for name in group:
            base = ROOT / name
            if base.is_dir():
                out.extend((stage, p) for p in sorted(base.rglob("*.py")))
    return [x for x in out if not any(part in SKIP_DIRS for part in x[1].parts)]


def _imports(paths: list[tuple[str, Path]]) -> list[tuple[str, str, Path]]:
    found: list[tuple[str, str, Path]] = []
    for stage, path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # 语法错误由 ruff / 测试去管，不在这里重复报
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.extend(
                    (alias.name.split(".")[0], stage, path) for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.append((node.module.split(".")[0], stage, path))
    return found


def main() -> int:
    runtime, dev = _declared()
    local = _local_names()
    stdlib = set(sys.stdlib_module_names)
    missing: dict[str, set[str]] = {}
    unknown: dict[str, set[str]] = {}
    dev_only: dict[str, set[str]] = {}

    for module, stage, path in _imports(_files()):
        if module in stdlib or module in local:
            continue
        rel = path.relative_to(ROOT).as_posix()
        dist = MODULE_DIST.get(module)
        if dist is None:
            unknown.setdefault(module, set()).add(rel)
            continue
        # 运行时只能靠 [project].dependencies；tests/ tools/ 用 dev 组也算数。
        allowed = runtime if stage == "runtime" else dev
        if dist not in allowed:
            bucket = missing if stage == "runtime" else dev_only
            bucket.setdefault(f"{module} ({dist})", set()).add(rel)
    if not (missing or unknown or dev_only):
        print(f"依赖声明完整：{len(runtime)} 个运行时依赖覆盖全部 import")
        return 0

    for title, bucket in (
        ("运行时 import 了但没有声明：", missing),
        ("开发期 import 了但没有声明：", dev_only),
        (
            "模块未登记（先在 tools/deps_check.py 的 MODULE_DIST 里补发行包名）：",
            unknown,
        ),
    ):
        if not bucket:
            continue
        print(title)
        for name, files in sorted(bucket.items()):
            print(f"  {name} <- {', '.join(sorted(files)[:3])}")
    print("\n改 pyproject.toml，然后 `uv sync` 更新 uv.lock。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
