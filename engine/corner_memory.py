"""运行期记忆：上次选了哪个城市 / 场馆 / 水平，用来把那一项置顶并标注。

这一层只做**包外状态**读写，与配置解析无关：记忆不是配置，不参与审计；缺文件、
坏 JSON、更高版本一律读成空记忆 —— 记忆是加速器，不该拦住 intake。

为什么单独成模块
    以前它住在 `corner_config.py` 里：那里已经有值对象、解析、校验与 intake 状态机，
    再加上一套文件读写，改简报排版的人要先滚过几百行记忆代码。文件布局
    （`<state>/<skill>-memory.json`，旧名 `-location.json` 只读不写）与
    「只置顶、不代答」的语义都在这里，配置层只负责调用。"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

try:  # 作为包导入（Web 端）
    from .profile import current  # ty: ignore[import-not-found]
except ImportError:  # 作为技能包脚本直接执行
    from profile import current  # type: ignore[no-redef]  # ty: ignore[missing-module-member]

__all__ = [
    "STATE_DIR_ENV",
    "STATE_VERSION",
    "Place",
    "SkillMemory",
    "legacy_memory_path",
    "load_memory",
    "memory_path",
    "remember_answers",
    "remember_location",
    "save_memory",
    "state_dir",
]

# ───────────────── 运行期记忆的位置（包外状态） ─────────────────
# 包内只读是硬约定：技能包会被整体同步到宿主技能目录，运行产物写回包内等于污染
# 源仓库（`export_brief()` 落盘到 cwd 也是同一个理由）。城市 / 场馆的「上次选择」
# 同样属于运行产物，因此存在用户目录，`assets/` 里不出现任何状态文件。

STATE_DIRNAME = "fanchor-state"
STATE_DIR_ENV = "CORNER_STATE_DIR"
STATE_VERSION = 2


def state_dir() -> Path:
    """记忆目录：`$CORNER_STATE_DIR`（自检 / 测试重定向）否则 `~/.workbuddy/fanchor-state`。

    每次都重新读环境变量，不做缓存 —— 自检要能在已经 import 之后把目录改到临时区，
    否则一次自检就会把模拟选择写进真实记忆。"""
    override = os.environ.get(STATE_DIR_ENV)
    if override:
        return Path(override)
    return Path.home() / ".workbuddy" / STATE_DIRNAME


def memory_path() -> Path:
    """本语言的记忆文件；一个语言一份，同族语言互不覆盖。"""
    return state_dir() / f"{current().skill_name}-memory.json"


def legacy_memory_path() -> Path:
    """旧版记忆文件名：只记城市 / 场馆时叫 `-location.json`。

    只读不写 —— 改文件名不该把用户已经记下的地点丢掉，读到就迁到新名。"""
    return state_dir() / f"{current().skill_name}-location.json"


@dataclass(frozen=True)
class Place:
    """一次地点选择：id + 标签 + 是否在配置里。

    `known=False` 表示用户当时自填的值（城市或场馆）：它没有稳定的配置 id，
    下次只能按标签造一个合成选项，`venue_bank_slug()` 也走 slug 化那条路。"""

    id: str
    label: str = ""
    known: bool = True

    @classmethod
    def from_dict(cls, d: object) -> Place | None:
        if not isinstance(d, dict):
            return None
        pid = d.get("id")
        if not isinstance(pid, str) or not pid:
            return None
        label = d.get("label")
        return cls(
            id=pid,
            label=label if isinstance(label, str) and label else pid,
            known=bool(d.get("known", True)),
        )

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "known": self.known}


@dataclass(frozen=True)
class SkillMemory:
    """按场景记录的「上次选择」：地点两级 + 静态选项题的答案 id。

    - `by_scenario[sid]["city" | "venue"]`：城市与场馆（只有博物馆类场地有）；
    - `answers[sid][key]`：该场景下静态选项题上次选的 id（`level` / `scale`），
      下次把那一项置顶。它只影响排序，**不代答**：题照问，答照收。"""

    last_city: Place | None = None
    by_scenario: dict[str, dict[str, Place]] = field(default_factory=dict)
    answers: dict[str, dict[str, tuple[str, ...]]] = field(default_factory=dict)

    def city_for(self, scenario: str | None) -> Place | None:
        """该场景上次的城市；没有就回落到全局最近城市。

        回落到全局是刻意的：人通常还在同一个城市，只是换了个馆；先看场景记录
        是为了尊重「上次在巴黎看历史馆、在上海看科技馆」这种跨城使用。"""
        rec = self.by_scenario.get(scenario or "") or {}
        return rec.get("city") or self.last_city

    def venue_for(self, scenario: str | None, city: str | None = None) -> Place | None:
        """该场景上次的场馆；给了城市且与记录不符时返回 None。

        换了城市就不能再拿旧场馆置顶（巴黎的卢浮宫不该出现在北京那一屏）。"""
        rec = self.by_scenario.get(scenario or "") or {}
        spot = rec.get("venue")
        if spot is None:
            return None
        rec_city = rec.get("city")
        if city and rec_city is not None and rec_city.id != city:
            return None
        return spot

    def answers_for(self, scenario: str | None, key: str) -> tuple[str, ...]:
        """某题上次的答案 id：先看该场景，再看「与场地无关」那一桶。

        两层是有原因的：城市 / 场馆属于场地（换个馆就得重问），而水平与规模是
        人群属性 —— 这次 6 个 B2 在博物馆，下次同一批人来圆桌，还是 B2。旧记录
        一律按场景分桶，于是「博物馆选 B2 → 圆桌首项仍是 B1」；旧文件不迁移，
        先读场景桶即兼容（见 `remember_answers`）。"""
        for bucket in dict.fromkeys((scenario or "", "")):
            values = self.answers.get(bucket, {}).get(key)
            if values:
                return values
        return ()

    def to_dict(self) -> dict:
        out: dict = {"version": STATE_VERSION, "skill": current().skill_name}
        if self.last_city:
            out["last_city"] = self.last_city.to_dict()
        if self.by_scenario:
            out["by_scenario"] = {
                sid: {k: v.to_dict() for k, v in rec.items() if v is not None}
                for sid, rec in self.by_scenario.items()
            }
        kept = {sid: rec for sid, rec in self.answers.items() if any(rec.values())}
        if kept:
            out["answers"] = {
                sid: {k: list(v) for k, v in rec.items() if v}
                for sid, rec in kept.items()
            }
        return out

    @classmethod
    def from_dict(cls, d: object) -> SkillMemory:
        if not isinstance(d, dict):
            return cls()
        # 版本比本模块新：含义未知，宁可当没记过，也不按旧语义猜。
        ver = d.get("version")
        if isinstance(ver, int) and ver > STATE_VERSION:
            return cls()
        last = Place.from_dict(d.get("last_city"))
        raw = d.get("by_scenario")
        by_scenario: dict[str, dict[str, Place]] = {}
        if isinstance(raw, dict):
            for sid, rec in raw.items():
                if not isinstance(rec, dict) or not isinstance(sid, str):
                    continue
                parsed = {
                    key: Place.from_dict(rec.get(key)) for key in ("city", "venue")
                }
                clean = {k: v for k, v in parsed.items() if v is not None}
                if clean:
                    by_scenario[sid] = clean
        answers: dict[str, dict[str, tuple[str, ...]]] = {}
        raw_ans = d.get("answers")
        if isinstance(raw_ans, dict):
            for sid, rec in raw_ans.items():
                if not isinstance(rec, dict) or not isinstance(sid, str):
                    continue
                parsed_ans = {
                    str(key): tuple(str(x) for x in values)
                    for key, values in rec.items()
                    if isinstance(values, list)
                    and values
                    and all(isinstance(x, str) and x for x in values)
                }
                if parsed_ans:
                    answers[sid] = parsed_ans
        return cls(last_city=last, by_scenario=by_scenario, answers=answers)


def _read_memory(path: Path) -> SkillMemory | None:
    """读一份记忆文件；读不了返回 None（不抛 —— 记忆是加速器）。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    except UnicodeDecodeError:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        return None
    return SkillMemory.from_dict(data)


def load_memory(path: str | Path | None = None) -> SkillMemory:
    """读记忆；读不了就当没有。

    刻意不抛 `ConfigError`：记忆文件是运行产物，用户删了、截断了、被更高版本
    写坏都不该让 intake 起不来。真要看错误原因，`save_memory()` 的返回值更直接。

    `path=None` 时先看现名、再看旧名（`-location.json`）：换文件名不该把已经
    记下的城市与场馆丢掉，读到的旧文件下次写盘时自然迁到新名。

    Web 端（`profile.memory_enabled=False`）不读盘：记忆由调用方从请求 / 云库注入，
    这里返回空记忆，避免一个进程读到上一个用户的选择。"""
    if path is not None:
        return _read_memory(Path(path)) or SkillMemory()
    if not current().memory_enabled:
        return SkillMemory()
    for candidate in (memory_path(), legacy_memory_path()):
        memory = _read_memory(candidate)
        if memory is not None:
            return memory
    return SkillMemory()


def save_memory(memory: SkillMemory, path: str | Path | None = None) -> bool:
    """原子写入记忆文件，返回是否成功（失败不抛）。

    先写临时文件再 `os.replace`：避免掉电 / 并发写留下半截 JSON，那会被
    `load_memory()` 读成空记忆 —— 悄无声息地把用户的上次选择弄丢。

    临时名要带随机后缀：两个会话同时收尾时，共用一个 `.tmp` 会互相截断对方刚写的
    内容，`os.replace` 于是把半截文件换成正文，等于把要防的事故自己造出来。
    原子性靠「同目录 + 唯一名 + replace」三件事保证，与固定文件名无关。

    Web 端不落盘：返回 False，由调用方把记忆写进自己的存储（云库 / localStorage）。"""
    if path is None and not current().memory_enabled:
        return False
    target = Path(path) if path is not None else memory_path()
    payload = json.dumps(memory.to_dict(), ensure_ascii=False, indent=2) + "\n"
    tmp: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=target.parent, prefix=target.name, suffix=".tmp"
        )
        tmp = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp, target)
        tmp = None
    except OSError:
        return False
    finally:
        # 换名失败（权限、跨设备）时清掉半截临时文件，别在用户目录里越攒越多。
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
    if path is None:
        # 旧文件名（`-location.json`）里那份是同一批数据的上一代副本。留着两份，
        # 「删掉新文件重新开始」会把过期值复活 —— 新文件写成功了就送走旧的。
        # 删不掉（只读目录等）不算失败：迁移已经完成，旧文件顶多躺在原地。
        with contextlib.suppress(OSError):
            legacy_memory_path().unlink()
    return True


def tag_note(note: str | None, tag: str) -> str:
    """把「上次」标注并进已有备注，而不是覆盖掉配置里写的那句。"""
    return f"{tag} · {note}" if note else tag


def remember_location(
    memory: SkillMemory,
    *,
    scenario: str | None,
    city: Place | None = None,
    venue: Place | None = None,
) -> SkillMemory:
    """把这次的地点选择并进记忆，返回新实例（原实例不变）。

    与 `remember_answers()` 分家：这里只处理城市 / 场馆的**两级结构** —— 换城市
    要连带作废旧场馆；那边记的是单一键值（水平 / 规模），彼此不作废。

    - 只给城市（换了城市）：该场景的旧场馆作废 —— 它属于上一个城市；
    - 给场馆：城市一并记下（场馆自带城市，免得两处不一致）；
    - `scenario` 为空时不写：不知道属于哪类场地，记下来只会误导下一次。"""
    if scenario is None:
        return memory
    by_scenario = {sid: dict(rec) for sid, rec in memory.by_scenario.items()}
    rec = by_scenario.setdefault(scenario, {})
    last_city = memory.last_city
    if venue is not None:
        rec["venue"] = venue
        if city is not None:
            rec["city"] = city
            last_city = city
    elif city is not None:
        # 同一城市不必清场馆：用户重复确认城市是常态，清了等于每轮都把场馆记忆作废
        same_city = rec.get("city")
        rec["city"] = city
        last_city = city
        if same_city is None or same_city.id != city.id:
            # 换了城市：旧场馆属于上一个城市，留着会被下一次置顶误用
            rec.pop("venue", None)
    by_scenario[scenario] = rec
    return SkillMemory(
        last_city=last_city, by_scenario=by_scenario, answers=memory.answers
    )


def remember_answers(
    memory: SkillMemory,
    *,
    scenario: str | None,
    key: str,
    values: list[str],
) -> SkillMemory:
    """记下某场景里一道静态选项题本次的答案 id；空答案等于没选。

    只给 `level` / `scale` 这类「每周重复、与场地无关」的题调用：语法点与话题
    各有自己的置顶规则（★ 推荐 / 随机哨兵），再插一条只会互相插队。

    `scenario=None` 写进空串桶（`answers[""]`）：这两项是人群属性，换场地仍该
    置顶。传了场景则照旧写该场景的桶 —— 旧版记忆文件就是那种形态，读的时候
    `answers_for()` 两层都看，不需要迁移脚本。"""
    if not values:
        return memory
    bucket = scenario or ""
    answers = {sid: dict(rec) for sid, rec in memory.answers.items()}
    rec = answers.setdefault(bucket, {})
    rec[key] = tuple(values)
    return SkillMemory(
        last_city=memory.last_city,
        by_scenario=memory.by_scenario,
        answers=answers,
    )
