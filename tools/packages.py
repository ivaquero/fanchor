"""语言包清单的单一真源：从 data/<lang>/profile.json 的 skill_name 推导。

三个闸门工具（sync_core / parity_check / verify_all）原先各写一份 PACKAGES：
加一门语言要改三处，漏一处就出现「引擎同步了但检查没覆盖」的盲区 ——
和「步骤没进表所以 --strict 也拦不到」是同一类问题。

包名不能从 data/ 的目录名猜：`data/en` 的包叫 `fanchor-english`。
profile.json 坏了就在这里直接报，绝不让任何闸门悄悄变短。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def _discover() -> tuple[str, ...]:
    paths = sorted(DATA.glob("*/profile.json"))
    if not paths:
        raise RuntimeError(f"没有找到 data/*/profile.json：{DATA}（包清单无法确定）")
    names: list[str] = []
    for path in paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"{path}: 无法读取包名（{exc}）") from exc
        if not isinstance(raw, dict) or not str(raw.get("skill_name") or ""):
            raise RuntimeError(f"{path}: 缺 skill_name，无法推导包名")
        name = str(raw["skill_name"])
        if name not in names:
            names.append(name)
    return tuple(names)


PACKAGES = _discover()
