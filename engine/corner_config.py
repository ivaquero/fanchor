"""本包解析层：JSON → `SkillConfig` + 查询 API（仅标准库）。

这一层只做「读 JSON → 校验 → 归一化为 dataclass」，不硬编码任何面向人的文案，
也不调用 LLM。语言身份与路径由 `profile.current()` 提供：技能包模式下沿用
`identity.py`，Web 端由调用方显式设置。

退出码（`python scripts/corner_config.py [配置路径]`，演示入口）：
`0` 加载并打印成功；`2` 包布局不对或配置读不了。作为库被 `corner_audit.py` /
`corner_skill.py` 导入时本模块不自行决定退出码 —— 错误一律以 `ConfigError` 抛出，
由调用方翻译成上面同一套约定。"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

try:  # 作为包导入（Web 端）
    from .corner_brief import render_brief as _render_brief  # ty: ignore[import-not-found]
    from .corner_memory import (  # ty: ignore[import-not-found]
        STATE_DIR_ENV,
        Place,
        SkillMemory,
        legacy_memory_path,
        load_memory,
        memory_path,
        remember_answers,
        remember_location,
        save_memory,
        state_dir,
        tag_note as _tag_note,  # ty: ignore[import-not-found]
    )
    from .profile import current  # ty: ignore[import-not-found]
except ImportError:  # 作为技能包脚本直接执行
    from profile import current  # type: ignore[no-redef]  # ty: ignore[missing-module-member]

    from corner_brief import render_brief as _render_brief  # ty: ignore[import-not-found]
    from corner_memory import (  # ty: ignore[import-not-found]
        STATE_DIR_ENV,
        Place,
        SkillMemory,
        legacy_memory_path,
        load_memory,
        memory_path,
        remember_answers,
        remember_location,
        save_memory,
        state_dir,
        tag_note as _tag_note,  # ty: ignore[import-not-found]
    )

# AskUserQuestion 规范要求 header ≤ 12 字符（与宿主 UI 渲染一致）；
# 提为常量便于将来调整一处即可。
HEADER_MAX_LEN = 12

# 身份（包名 / 语言键 / 配置名）不再驻留模块级常量：Web 端同一进程服务多门语言，
# 取值从 `profile.current()` 现取；技能包里的 CLI 行为由 `profile.default_profile()`
# 按 `scripts/` 布局还原，与改造前一致。

__all__ = [
    "HEADER_MAX_LEN",
    "RANDOM_SENTINEL",
    "STATE_DIR_ENV",
    "ConfigError",
    "Constraint",
    "GrammarPoint",
    "Option",
    "Place",
    "QuestionSpec",
    "Scale",
    "SkillConfig",
    "SkillMemory",
    "TimeSlot",
    "assets_dir",
    "legacy_memory_path",
    "load_config",
    "load_memory",
    "memory_path",
    "read_text_or_error",
    "remember_answers",
    "remember_location",
    "save_memory",
    "skill_root",
    "state_dir",
]


class ConfigError(Exception):
    """JSON 结构或取值非法时抛出，由调用方（skill 主体）捕获处理。"""


# 话题「随机选一个」哨兵：作为选项 value 出现时，由解析层从题库随机抽取替换。
RANDOM_SENTINEL = "__random__"

# ─────────────────── 技能包标准布局与路径解析 ───────────────────
# 标准布局（skill-creator 约定）：
#   <skill>/SKILL.md         工作流正文
#   <skill>/scripts/         本包脚本（本模块等）
#   <skill>/references/      按需加载的规范文档（corner-architecture.md）
#   <skill>/assets/          非上下文资产
# 布局校验在 `profile.default_profile()`；Web 端的数据目录不带 SKILL.md。

SKILL_MD_NAME = "SKILL.md"


def skill_root() -> Path:
    """返回当前语言的根目录（技能包根，或 Web 端的 `data/<lang>/`）。

    布局校验已上移到 `profile.default_profile()`：Web 端的数据目录没有 SKILL.md，
    不该按技能包规则拒绝；技能包路径仍在那里做同样的检查，报错行为不变。"""
    return current().root


def assets_dir() -> Path:
    """返回资产目录 `<root>/assets/`（唯一配置 `config_name` 所在处）。"""
    return current().assets


# ───────────────── 运行期记忆的位置（包外状态） ─────────────────
# 记忆文件在 `corner_memory.py`；这里只做再导出，调用方（skill / Web）不必改 import。


def read_text_or_error(path: Path, what: str) -> str:
    """以 UTF-8 读文本；读不了时统一抛 `ConfigError`。

    包内所有读文件都走这里，把失败面收成一种异常：裸 `read_text` 会抛 `OSError`
    （目录 / 权限 / 文件已删）或 `UnicodeDecodeError`（非 UTF-8 字节），调用方按
    「任何失败都是 ConfigError」的契约只捕捉后者就会漏接。

    两个 `except` 分开写：既为给出可区分的报错，也避开一个格式化器陷阱 ——
    `target-version = "py314"` 下，**不带** `as` 的 `except (A, B):` 会被改写成
    PEP 758 的裸形式 `except A, B:`，那种语法只在 3.14+ 能解析。"""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{what}读取失败: {path}（{exc}）") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{what}不是 UTF-8 文本: {path}（{exc}）") from exc


# ───────────────────────────── 值对象 ─────────────────────────────


_SLUG_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def _slugify(text: str) -> str:
    """把任意标签压成文件名片段：小写、去重音、非字母数字换成 `-`，保留中日韩字符。

    先做 NFKD 再丢组合符：`Musée Imaginaire` 该是 `musee-imaginaire`，而不是
    `mus-e-imaginaire` —— 后者既猜不回原名，同一家馆的两种写法还会落成两份题库。
    `ß` / `œ` 这类不分解的字母仍按分隔符处理：宁可少认几种写法，也不在引擎里
    开语言特例。"""
    decomposed = unicodedata.normalize("NFKD", str(text))
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _SLUG_RE.sub("-", plain.strip().lower()).strip("-")


def _require_id_label(d: dict, kind: str) -> None:
    """值对象通用校验：dict 必须含 id 与 label。"""
    if "id" not in d or "label" not in d:
        raise ConfigError(f"{kind} 缺少 id/label: {d!r}")


def _opt_int(
    d: dict, key: str, *, label: str, default: int = 0, minimum: int = 1
) -> int:
    """可选整数：没给用 `default`；给了就必须是 `≥ minimum` 的整数（显式 `null` 算给了）。"""
    if key not in d:
        return default
    return _pos_int(d[key], key, label=label, minimum=minimum)


def _num(value: object, key: str, *, label: str) -> float:
    """必填数值（环节占比）：`float("0.3")` 会静默成立，同样拒绝。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(
            f"{label}.{key} 应为数字，实际 {type(value).__name__}: {value!r}"
        )
    return float(value)


def _flag(d: dict, key: str, *, label: str, default: bool = False) -> bool:
    """布尔字段：只认真正的 `true`/`false`。

    `bool("false")` 是 `True` —— 写成字符串时静默取反，比直接报错难查得多。"""
    value = d.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{label}.{key} 应为布尔值，实际 {type(value).__name__}: {value!r}"
        )
    return value


def _text(d: dict, key: str, kind: str) -> str | None:
    """可选文本字段：缺省归一为 `None`，非字符串直接拒绝。

    schema 把 `note`/`desc` 写成 `type: string`，但运行时没有 jsonschema 兜底
    —— 解析层自己就是唯一的校验器，放行等于让数字/列表进 `payload_for()` 的
    `description` 与 `brief` 正文，前端拼接时静默变成 `"123"`。"""
    value = d.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(
            f"{kind}.{key} 应为字符串，实际 {type(value).__name__}: {value!r}"
        )
    return value


def _pos_int(value: object, key: str, *, label: str, minimum: int = 1) -> int:
    """必填非负整数：`bool` / 数字串 / 小数一律拒绝，错误点名是哪个键。

    不写 `int(value)` 了事：`int("3")` 会静默接受字符串，`int(3.7)` 会静默截断，
    两种都让「配置写错」变成「运行结果莫名差一点」。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"{label}.{key} 应为整数，实际 {type(value).__name__}: {value!r}"
        )
    if value < minimum:
        raise ConfigError(f"{label}.{key} 应 ≥ {minimum}，实际 {value}")
    return value


def _int_pair(value: object, key: str, *, label: str) -> tuple[int, int]:
    """`[下限, 上限]`：长度、元素类型、区间方向一起查。

    方向也要查 —— `[5, 2]` 这种倒挂不会抛异常，只会让「每站题数」静默取到上限 2。"""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{label}.{key} 应为 [下限, 上限] 两个整数，实际 {value!r}")
    lo = _pos_int(value[0], f"{key}[0]", label=label)
    hi = _pos_int(value[1], f"{key}[1]", label=label)
    if lo > hi:
        raise ConfigError(f"{label}.{key} 下限 {lo} 大于上限 {hi}")
    return lo, hi


def _pick(items, iid: str):
    """按 id 在一串值对象里取第一个命中的；没有返回 None。

    全部「id → 对象 / 标签」的反查都走这里。原先每个查询各写一遍同样的线性扫描，
    改一个（比如给 id 加 `str()`）就要记得改十几处。"""
    return next((o for o in items if o.id == iid), None)


def _label_of(items, iid: str) -> str:
    """按 id 取标签；未收录的 id 原样返回（自填值本来就没有标签可查）。"""
    hit = _pick(items, iid)
    return iid if hit is None else hit.label


def _place_of(items, iid: str) -> Place:
    """id → 记忆项；配置里没有（用户自填）时 `known=False`，标签就是原值。"""
    hit = _pick(items, iid)
    return Place(iid, iid, False) if hit is None else Place(hit.id, hit.label, True)


@dataclass(frozen=True)
class Option:
    """通用可选项（值/标签/备注/描述）。"""

    id: str
    label: str
    note: str | None = None
    desc: str | None = None
    # 只是排序提示（「★ 推荐」），不是预选：payload 里单独一列，state 里没有。
    recommended: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> Option:
        _require_id_label(d, "Option")
        return cls(
            id=str(d["id"]),
            label=str(d["label"]),
            note=_text(d, "note", "Option"),
            desc=_text(d, "desc", "Option"),
        )


@dataclass(frozen=True)
class GrammarPoint:
    """一级语法点 + 其下二级条目。"""

    id: str
    label: str
    children: tuple[Option, ...] = ()

    @classmethod
    def from_dict(cls, d: dict) -> GrammarPoint:
        _require_id_label(d, "GrammarPoint")
        kids = tuple(Option.from_dict(c) for c in d.get("children", []))
        return cls(id=str(d["id"]), label=str(d["label"]), children=kids)


@dataclass(frozen=True)
class GrammarHint:
    """场地推荐语法点：指向 grammar_points 里的 id + 一句短标签（进选项描述）。"""

    id: str
    short: str

    @classmethod
    def from_dict(cls, d: dict) -> GrammarHint:
        if "id" not in d:
            raise ConfigError(f"GrammarHint 缺少 id: {d!r}")
        return cls(id=str(d["id"]), short=str(d.get("short") or ""))


@dataclass(frozen=True)
class Scenario:
    """场地：值 / 标签 / 描述 + 推荐语法点（语法点题据此置顶）+ 默认话题。

    推荐只是排序与标注，不改变选项集合 —— 用户仍可勾选任何语法点。
    `topics` 则是派生默认值：非圆桌场地据此跳过话题题，用户在简报里可覆盖。"""

    id: str
    label: str
    desc: str | None = None
    recommended: tuple[GrammarHint, ...] = ()
    topics: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, d: dict) -> Scenario:
        _require_id_label(d, "Scenario")
        return cls(
            id=str(d["id"]),
            label=str(d["label"]),
            desc=_text(d, "desc", "Scenario"),
            recommended=tuple(
                GrammarHint.from_dict(h) for h in d.get("recommended_grammar", [])
            ),
            topics=tuple(str(x) for x in (d.get("topics") or ())),
        )


@dataclass(frozen=True)
class City:
    """城市：场馆两级定位的第一级（`city` 题）。

    城市本身不挂题库 —— 题库落在「城市 + 场馆」上，见 `Venue`。城市选项允许
    自定义输入：未收录的城市照样能把流程走完，只是它的场馆得靠自填。"""

    id: str
    label: str
    note: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> City:
        _require_id_label(d, "City")
        return cls(
            id=str(d["id"]), label=str(d["label"]), note=_text(d, "note", "City")
        )


@dataclass(frozen=True)
class Venue:
    """具体场馆：绑定「场地类型 + 城市」，是题库文件名的三段输入（`venue` 题）。

    `id` 全包唯一：场馆标签反查、题库 slug 拼装都只靠它。真正的文件名由
    `venue_bank_slug()` 拼，本 dataclass 只负责把三段存干净。"""

    id: str
    scenario: str
    city: str
    label: str
    note: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> Venue:
        for key in ("id", "scenario", "city", "label"):
            if not str(d.get(key) or "").strip():
                raise ConfigError(f"Venue 缺 {key}: {d!r}")
        return cls(
            id=str(d["id"]),
            scenario=str(d["scenario"]),
            city=str(d["city"]),
            label=str(d["label"]),
            note=_text(d, "note", "Venue"),
        )


@dataclass(frozen=True)
class Scale:
    """规模选项，含人数区间与总时长（供校验/呈现）。"""

    id: str
    label: str
    note: str | None = None
    people_min: int = 0
    people_max: int = 0
    minutes: int = 0

    @classmethod
    def from_dict(cls, d: dict) -> Scale:
        _require_id_label(d, "Scale")
        return cls(
            id=str(d["id"]),
            label=str(d["label"]),
            note=_text(d, "note", "Scale"),
            people_min=_opt_int(d, "people_min", label="Scale"),
            people_max=_opt_int(d, "people_max", label="Scale"),
            minutes=_opt_int(d, "minutes", label="Scale"),
        )


@dataclass(frozen=True)
class Constraint:
    max_participants: int
    duration_minutes: int
    max_grammar_primary: int
    max_topics: int
    level_range: tuple[str, ...]
    level_mixed_label: str
    ask_options_per_question: int
    questions_max_per_call: int
    hint_words_range: tuple[int, ...]

    @classmethod
    def from_dict(cls, d: dict) -> Constraint:
        required = {
            "max_participants",
            "duration_minutes",
            "max_grammar_primary",
            "max_topics",
            "level_range",
            "level_mixed_label",
            "ask_options_per_question",
            "questions_max_per_call",
            "hint_words_range",
        }
        missing = required - set(d)
        if missing:
            raise ConfigError(f"constraints 缺失字段: {sorted(missing)}")
        hint = _int_pair(d["hint_words_range"], "hint_words_range", label="constraints")
        return cls(
            max_participants=_pos_int(
                d["max_participants"], "max_participants", label="constraints"
            ),
            duration_minutes=_pos_int(
                d["duration_minutes"], "duration_minutes", label="constraints"
            ),
            max_grammar_primary=_pos_int(
                d["max_grammar_primary"], "max_grammar_primary", label="constraints"
            ),
            max_topics=_pos_int(d["max_topics"], "max_topics", label="constraints"),
            level_range=tuple(str(x) for x in d["level_range"]),
            level_mixed_label=str(d["level_mixed_label"]),
            ask_options_per_question=_pos_int(
                d["ask_options_per_question"],
                "ask_options_per_question",
                label="constraints",
            ),
            questions_max_per_call=_pos_int(
                d["questions_max_per_call"],
                "questions_max_per_call",
                label="constraints",
            ),
            hint_words_range=hint,
        )


@dataclass(frozen=True)
class TimeSlot:
    phase: str
    label: str
    pct: float
    minutes: int


def _slot(t: dict, *, label: str) -> TimeSlot:
    """一张环节表里的单个环节 → `TimeSlot`。

    三处构造（顶层 `time_allocation`、`field_visit.time_allocation` 的读取与校验）
    以前各写一遍 `float(t["pct"])` / `int(t["minutes"])`，而运行时没有 JSON Schema
    校验器兜底：写成 `"pct": "0.3"` 照样通过，写成 `"pct": null` 要等到 `_check_slots`
    求和时才炸。归一化与类型契约收成一处，加字段只改这里。"""
    return TimeSlot(
        phase=str(t["phase"]),
        label=str(t["label"]),
        pct=_num(t["pct"], "pct", label=label),
        minutes=_pos_int(t["minutes"], "minutes", label=label, minimum=1),
    )


@dataclass(frozen=True)
class QuestionSpec:
    id: str
    key: str
    order: int
    ask: bool
    type: str  # "multi" | "single"
    title: str
    header: str
    source: str
    max_choices: int | None
    depends_on: str | None
    allow_custom: bool
    ask_if: tuple[str, tuple[str, ...]] | None = None  # (前置 key, 允许值)
    allow_random: bool = False  # 选项末尾追加「随机选一个」哨兵项
    mode: str = "select"  # "select" | "auto_recommend"


# 运行期记忆与简报渲染各自独立成模块：这里只保留「配置解析 / 校验 / intake」。
# 两者都以本模块的 `SkillConfig` 为输入，不反向依赖它；`Place` / `SkillMemory` /
# `load_memory` 这批名字在上面**再导出**，既有调用方（skill 脚本 / Web / 测试）
# 继续从本模块 import，不必改一行。


def _promote(options: list[Option], spot: Place | None, tag: str) -> list[Option]:
    """把记忆里的那一项挪到最前并标注；自填值则造一个合成选项放在最前。

    合成选项只出现在城市 / 场馆这两题（都 `allow_custom`），id 就是标签本身：
    自填值没有配置 id 可用，`venue_bank_slug()` 本来也会对非配置值做 slug 化。
    记忆指向一个已经从配置里删掉的 id 时静默丢掉 —— 拿它置顶只会给出一个
    提交即报错的幽灵选项。"""
    if spot is None:
        return options
    hit = next((o for o in options if o.id == spot.id), None)
    if hit is not None:
        promoted = Option(hit.id, hit.label, _tag_note(hit.note, tag))
        return [promoted] + [o for o in options if o.id != spot.id]
    if spot.known:
        return options
    return [Option(spot.id, spot.label or spot.id, tag), *options]


def _promote_ids(options: list[Option], ids: tuple[str, ...], tag: str) -> list[Option]:
    """把记忆里选过的几项按原顺序挪到最前并标注；已删掉的 id 静默丢掉。

    与 `_promote` 的分工：地点只有一个值、允许造合成选项；这里是选项题，
    只认配置里现存的 id，绝不凭空造一个提交就会被拒的选项。"""
    if not ids:
        return options
    rank = {oid: i for i, oid in enumerate(ids)}
    picked = sorted((o for o in options if o.id in rank), key=lambda o: rank[o.id])
    if not picked:
        return options
    head = [Option(o.id, o.label, _tag_note(o.note, tag)) for o in picked]
    return [*head, *(o for o in options if o.id not in rank)]


# ─────────────────────────── SkillConfig ───────────────────────────


@dataclass(frozen=True)
class SkillConfig:
    meta: dict
    constraints: Constraint
    grammar_points: tuple[GrammarPoint, ...]
    participant_levels: tuple[Option, ...]
    scales: tuple[Scale, ...]
    topic_dimensions: tuple[Option, ...]
    topic_pool: tuple[Option, ...]  # 话题题库（可选题库 / 随机 / 自定义）
    scenarios: tuple[Scenario, ...]  # 场地（圆桌 / 户外 / 三类博物馆）
    cities: tuple[City, ...]  # 城市（只有博物馆类场地才问）
    venues: tuple[Venue, ...]  # 场馆 → 题库文件名的三段输入
    time_allocation: tuple[TimeSlot, ...]
    vocab_targets: dict
    exam: dict  # 本包的评分/等级体系（levels / rules / rubric），值由 assets 提供
    field_visit: dict  # 实地场景参数（站点数 / 单站时长 / 环节分配）；空 dict 即未启用
    question_plan: tuple[QuestionSpec, ...]
    style: dict
    # Web 端注入的记忆；为 None 时各查询方法退回读盘（技能包的老行为）。
    memory: SkillMemory | None = None

    @cached_property
    def _grammar_index(self) -> dict:
        """一级语法点 id -> GrammarPoint 索引（首次访问构建，后续 O(1) 复用）。

        改用 cached_property 的动机：secondary_grammar_options() 在循环内
        反复 _grammar_index.get(pid)，原本作为 @property 每次调用都重建整个
        dict。语法点条目很少，但语义上「重建 vs 缓存」的区别更清晰：派生数据
        不属于 SkillConfig 的不可变状态，独立缓存更符合 frozen dataclass 语义。"""
        return {g.id: g for g in self.grammar_points}

    @cached_property
    def _child_labels(self) -> dict[str, str]:
        """二级条目 id -> 标签（同一份扁平索引供标签反查与归属反查复用）。"""
        return {c.id: c.label for g in self.grammar_points for c in g.children}

    @cached_property
    def _child_parent(self) -> dict[str, str]:
        """二级条目 id -> 所属一级点 id。"""
        return {c.id: g.id for g in self.grammar_points for c in g.children}

    @cached_property
    def _question_by_key(self) -> dict[str, QuestionSpec]:
        """语义键 -> 题目。键唯一性由加载期 `_validate_question_plan` 保证。"""
        return {q.key: q for q in self.question_plan}

    @cached_property
    def _key_by_source(self) -> dict[str, str]:
        """`source` -> 语义键；同一个 source 配两题时取靠前那道（同样由校验兜住）。"""
        return {q.source: q.key for q in reversed(self.question_plan)}

    @cached_property
    def _field_ids(self) -> frozenset[str]:
        return frozenset(self.field_scenario_ids())

    @cached_property
    def field_stations(self) -> int:
        """实地稿站数；未启用实地场景时为 0。

        校验与消费共用这一个入口：以前 `stations` 只在正文比对时出现，解析层从不
        看它的类型 —— 写成 `0` 会让实地稿只剩一站（`max(1, 0)`），写成 `"5"` 又在
        生成管线里 `int()` 通过，两种都没有一句报错。契约见 schema：整数且 ≥ 2。"""
        if not self.field_visit:
            return 0
        return _pos_int(
            self.field_visit.get("stations"), "stations", label="field_visit", minimum=2
        )

    @cached_property
    def field_station_range(self) -> tuple[int, int]:
        """每站题数区间 `[下限, 上限]`；未启用实地场景时为 `(0, 0)`。"""
        if not self.field_visit:
            return (0, 0)
        return _int_pair(
            self.field_visit.get("questions_per_station"),
            "questions_per_station",
            label="field_visit",
        )

    # ─────────────── 选项查询 API ───────────────

    def primary_grammar_options(self) -> list[Option]:
        """一级语法点选项（`grammar_primary`，最多 max_grammar_primary 个）。"""
        return [Option(g.id, g.label) for g in self.grammar_points]

    def secondary_grammar_options(self, primary_ids: list[str]) -> list[Option]:
        """依据 `grammar_primary` 所选一级点，汇集其下二级条目（去重）。

        全部命中失败时回退到**全部**二级条目，避免「一级点全为自定义输入」导致
        这一题无选项，进而让 ask_next() 返回空与 is_intake_done() 互相矛盾的
        死锁（详见 build_ask_payload 与 skill 主体约束）。"""
        valid = [pid for pid in (primary_ids or []) if pid in self._grammar_index]
        if not valid:
            return [c for gp in self.grammar_points for c in gp.children]
        out: list[Option] = []
        seen = set()
        for pid in valid:
            for child in self._grammar_index[pid].children:
                if child.id not in seen:
                    seen.add(child.id)
                    out.append(child)
        return out

    def level_options(self) -> list[Option]:
        return list(self.participant_levels)

    def scale_options(self) -> list[Option]:
        """规模选项。把人数区间与总时长并入 note，便于用户直观选择。"""
        out: list[Option] = []
        for s in self.scales:
            cap = f"{s.people_min}–{s.people_max} 人 / {s.minutes} 分钟"
            note = f"{cap}｜{s.note}" if s.note else cap
            out.append(Option(s.id, s.label, note))
        return out

    def topic_options(self) -> list[Option]:
        """话题**维度**选项（区别于 `topic_pool` 的具体话题题库）。

        - 作为公共 API：配置作者可直接取 `topic_dimensions` 数据（如「旅行 / 工作 /
          文化」等维度，而非具体话题），用于自定义展示或校验；
        - 作为选项来源：question_plan 中某题设 `source: "topic_dimensions"` 时，
          `_resolve_options` 会分派到本方法（已在 `_VALID_SOURCES` 登记）。

        与 `topic_pool_options()` 互补：后者是 `topics` 用的具体话题题库，前者是维度层。
        本包 assets 保留了 `topic_dimensions` 数据，故本方法恒可用。"""
        return list(self.topic_dimensions)

    def topic_pool_options(self) -> list[Option]:
        """话题题库选项（topic_pool）。随机哨兵项由 _resolve_options 按需追加。"""
        return list(self.topic_pool)

    def scenario_options(self) -> list[Option]:
        """场地选项；desc 末尾附该场地的推荐语法点摘要。首项为默认场地。"""
        out: list[Option] = []
        for s in self.scenarios:
            short = " · ".join(h.short for h in s.recommended if h.short)
            desc = s.desc
            if short:
                desc = f"{desc}　推荐：{short}" if desc else f"推荐：{short}"
            out.append(Option(id=s.id, label=s.label, desc=desc))
        return out

    def recommended_grammar(self, sid: str) -> tuple[GrammarHint, ...]:
        """取某场地的推荐语法点；场地未声明则返回空元组（不报错）。"""
        scenario = _pick(self.scenarios, sid)
        return scenario.recommended if scenario else ()

    def scenario_topics(self, sid: str) -> list[str]:
        """场地声明的默认话题 id；未声明（如圆桌）返回空列表。"""
        scenario = _pick(self.scenarios, sid)
        return list(scenario.topics) if scenario else []

    def label_of_grammar_any(self, gid: str) -> str:
        """按 id 取一级或二级语法点的标签；未知 id 原样返回。"""
        gp = self._grammar_index.get(gid)
        return gp.label if gp else self._child_labels.get(gid, gid)

    def label_of_scenario(self, sid: str) -> str:
        return _label_of(self.scenarios, sid)

    def label_of_city(self, cid: str) -> str:
        return _label_of(self.cities, cid)

    def label_of_venue(self, vid: str) -> str:
        return _label_of(self.venues, vid)

    def venue_by_id(self, vid: str) -> Venue | None:
        return _pick(self.venues, vid)

    def place_of_city(self, cid: str) -> Place:
        return _place_of(self.cities, cid)

    def place_of_venue(self, vid: str) -> Place:
        return _place_of(self.venues, vid)

    def key_of_source(self, source: str) -> str | None:
        """按 `source` 找这道题声明的语义键；配置里没有这道题时返回 None。

        用途是容错而非改名：`cities` / `venues` 这类题在纯圆桌包里可以整题不放，
        调用方（`_resolve_options` / `options_ready`）据此决定用哪个键，而不是先
        假定它一定存在。键名本身不可改 —— 见 `SOURCE_KEYS`。"""
        return self._key_by_source.get(source)

    def options_ready(self, q: QuestionSpec, state: dict) -> bool:
        """该题的选项此刻是否已经定型 —— 能不能和别的题拼进同一轮。

        - `depends_on` 指向的键还没落 state：二级语法点属此类；
        - 语法点题（`grammar_points(keys)`）还要等场地：选项顺序按场地推荐重排，
          场地没答就问，等于让用户对着旧顺序挑；
        - 场馆题（`venues`）还要等城市：选项按城市收窄，城市没答就问，用户会
          对着跨城的一份清单挑（卢浮宫与国博同屏），选中即与最终城市矛盾。

        只是「能不能同屏」的判据，不影响单独提问 —— `next_question()` 不看它。"""
        if q.depends_on and q.depends_on not in state:
            return False
        if q.source == "grammar_points(keys)" and not self.scenario_of(state):
            return False
        if q.source == "venues":
            ckey = self.key_of_source("cities")
            return not ckey or bool(state.get(ckey))
        return True

    def scenario_of(self, state: dict) -> str:
        """当前 state 里已选的场地 id；未答返回空串。

        `cities` / `venues` 的选项要按场地过滤，而场地题在只有圆桌的包里可能整题
        不存在 —— 所以按 `source` 反查，取不到就返回空串，不硬取 `state["scenario"]`。
        """
        key = self.key_of_source("scenarios")
        return str((state.get(key) or [""])[0]) if key else ""

    def remember_tag(self) -> str:
        """「上次」标注的文案，走 `style.i18n.remember_tag`；未配时用中性兜底。"""
        i18n = self.style.get("i18n", {}) or {}
        tag = i18n.get("remember_tag")
        return str(tag) if tag else "上次"

    def _with_last_pick(
        self, q: QuestionSpec, options: list[Option], state: dict
    ) -> list[Option]:
        """静态选项题：把上次选的那几项置顶并标「上次」。

        只在 `level` / `scale` 上生效：它们每周重复、与场地无关，记住最省事。
        语法点已有「★ 推荐」占着置顶位，话题在 state 里存的是标签而不是 id ——
        两处都不掺和，免得两条置顶规则互相插队。

        不要求先答场地：`remember_answers()` 把这两项写进「与场地无关」那一桶，
        `answers_for()` 也是先场景桶再空桶。以前这里在场地未答时直接返回，
        而 level / scale 恰恰是和场地同屏问的 —— 于是「上次」标注永远不出现。"""
        memory = self.memory or load_memory()
        return _promote_ids(
            options,
            memory.answers_for(self.scenario_of(state), q.key),
            self.remember_tag(),
        )

    def city_options(
        self, scenario: str | None = None, memory: SkillMemory | None = None
    ) -> list[Option]:
        """城市选项。上次选过的城市置顶并标注「上次」，其余原序不动。

        `memory=None` 时现场读记忆文件：让 `build_ask_payload()` / `preview_brief()`
        这些既有调用点不必各自穿一层参数，也让「重新开始一轮」自动拿到最新记忆。
        置顶只改顺序与备注，不改选项集合 —— 与「★ 推荐」同一条纪律。"""
        mem = memory or self.memory or load_memory()
        out = [Option(c.id, c.label, c.note) for c in self.cities]
        return _promote(out, mem.city_for(scenario), self.remember_tag())

    def venues_of(self, scenario: str, city: str | None = None) -> list[Venue]:
        """某场地类型下的场馆；给了城市就优先只看该城。

        城市没收录场馆时**回落到该类型的全部场馆**而不是空列表：空列表会让
        `build_ask_payload` 抛「无可选项」，用户自填的城市反倒把流程卡死。"""
        out = [v for v in self.venues if v.scenario == scenario]
        if city:
            hit = [v for v in out if v.city == city]
            if hit:
                return hit
        return out

    def venue_options(
        self,
        scenario: str,
        city: str | None = None,
        memory: SkillMemory | None = None,
    ) -> list[Option]:
        """场馆选项；note 给城市，跨城回落时仍看得出归属。

        上次在同一城市选过的场馆置顶并标注「上次」；换了城市就不置顶
        （巴黎的卢浮宫不该出现在北京那一屏，见 `SkillMemory.venue_for`）。"""
        mem = memory or self.memory or load_memory()
        out = [
            Option(v.id, v.label, self.label_of_city(v.city))
            for v in self.venues_of(scenario, city)
        ]
        return _promote(out, mem.venue_for(scenario, city), self.remember_tag())

    def venue_bank_slug(self, scenario: str, city: str, venue: str) -> str:
        """题库文件名（不含扩展名）= 场地类型-城市-场馆。

        已知场馆一律走配置 id，同一场馆在任何机器上都指向同一个文件；自填的
        城市 / 场馆只能 slug 化标签（保留中日韩字符，免得被清成空串）。"""
        known = self.venue_by_id(venue)
        if known:
            return f"{_slugify(scenario)}-{known.city}-{known.id}"
        city_part = city if any(c.id == city for c in self.cities) else _slugify(city)
        venue_part = _slugify(venue)
        if not venue_part:
            raise ConfigError(f"场馆 {venue!r} 无法生成题库文件名")
        return f"{_slugify(scenario)}-{city_part}-{venue_part}"

    def question_applies(self, q: QuestionSpec, state: dict) -> bool:
        """`ask_if` 判据：前置键已答且命中允许值之一；未声明即恒适用。

        与 `depends_on` 分工不同：`depends_on` 说的是「这题的选项依赖谁」，
        `ask_if` 说的是「这题问不问」—— 城市与场馆只在三类博物馆场地下才问，
        圆桌与户外不该被追问。"""
        if not q.ask_if:
            return True
        key, allowed = q.ask_if
        chosen = {str(c) for c in (state.get(key) or [])}
        return bool(chosen & set(allowed))

    def ask_if_contradicted(self, q: QuestionSpec, state: dict) -> bool:
        """前置题**已答**、答案又不在 `ask_if.in` 里 —— 这题此刻明确不该问。

        与 `question_applies()` 的差别在「前置未答」这一态：那里返回 False（问不了
        选项），这里返回 False（还谈不上矛盾）。`submit()` 只拦「明确不该问」的
        情况，才敢在用户先答城市后答场地时放行。"""
        if not q.ask_if:
            return False
        key, allowed = q.ask_if
        chosen = {str(c) for c in (state.get(key) or [])}
        return bool(chosen) and not (chosen & set(allowed))

    def key_applies(self, key: str, state: dict) -> bool:
        """按语义键问「这题此刻适用吗」；配置里没这题时恒 True。

        `resolve_answers` 用它给城市 / 场馆的取值把关：场地改成圆桌后，state 里
        残留的巴黎与卢浮宫不该再被算进简报（否则会写出
        `table-paris-louvre.json` 这种不存在的题库名）。"""
        q = self._question_by_key.get(key)
        return True if q is None else self.question_applies(q, state)

    def derive_scenario_answers(self, answers: dict) -> list[str]:
        """按当前场地校准派生话题，返回被改动的语义键（无改动即空列表）。

        三种情况：

        - 场地声明了默认话题，而 state 里空着 / 正好是上一次的派生值：写成本次默认值；
        - 场地声明了默认话题，但话题是用户自己选的（不等于任何默认值）：不动；
        - 场地没声明（圆桌）：若 state 里那组话题正好是别的场地的派生值，撤掉它，
          让话题题重新问 —— 否则「先选历史博物馆、再改圆桌」会带着 Lecture 出稿。

        换场地必须重新校准：只按「state 非空就不写」判断，话题会停在上一场的
        默认值，而简报里 `topics_derived` 判否 —— 看起来像用户自己挑的。
        与 `submit()` 的「不替用户拍板」不冲突：这里只填空位、只替换自己上次
        派生的值，用户显式选过的永远不动。"""
        chosen = answers.get("scenario") or []
        if not chosen:
            return []
        defaults = self.scenario_topics(str(chosen[0]))
        current = list(answers.get("topics") or [])
        if current == defaults:
            return []
        if current and not self._is_derived_topics(current):
            return []
        if defaults:
            answers["topics"] = defaults
            return ["topics"]
        answers.pop("topics", None)
        return ["topics"]

    def _is_derived_topics(self, topics: list[str]) -> bool:
        """这组话题是否正好等于某个场地声明的默认值（= 上一轮派生出来的）。

        用户自己输入的话题是标签，配置里的默认值是 id —— 两者恰好相同只可能
        是用户照着默认值填了一遍，此时按派生处理，结果一致。"""
        return any(s.topics and list(s.topics) == list(topics) for s in self.scenarios)

    def field_scenario_ids(self) -> tuple[str, ...]:
        """实地场景 id（取自 `field_visit.applies_to`）；空元组表示未启用实地场景。"""
        return tuple(str(x) for x in (self.field_visit.get("applies_to") or ()))

    def is_field_scenario(self, sid: str) -> bool:
        return sid in self._field_ids

    def scenario_time_slots(self, sid: str) -> list[TimeSlot]:
        """按场景取环节时间分配。

        圆桌场景走顶层 `time_allocation`；实地场景走 `field_visit.time_allocation`。
        两个表各自的分钟合计都须等于 `constraints.duration_minutes`，由加载期校验。"""
        if not self.is_field_scenario(sid):
            return list(self.time_allocation)
        return [
            _slot(t, label="field_visit.time_allocation")
            for t in self.field_visit.get("time_allocation", [])
        ]

    def random_topics(
        self, count: int = 1, exclude: list[str] | None = None
    ) -> list[str]:
        """从题库随机取 count 个话题标签（不重复，尽量避开 exclude 中的标签）。"""
        if not self.topic_pool:
            return []
        banned = set(exclude or ())
        candidates = [o for o in self.topic_pool if o.label not in banned]
        if not candidates:
            candidates = list(self.topic_pool)
        k = max(1, min(count, len(candidates)))
        return [o.label for o in random.sample(candidates, k)]

    def expand_choices(self, choices: list[str]) -> list[str]:
        """把含随机哨兵的选择解析为最终话题文本列表（去重保序）。

        - RANDOM_SENTINEL  -> 从题库随机抽取（避开同批已明确选中的话题）
        - 题库中的 id      -> 转成对应 label
        - 其它文本         -> 视为用户自定义话题，原样保留"""
        picked: list[str] = []
        n_random = 0
        for c in choices:
            if c == RANDOM_SENTINEL:
                n_random += 1
            else:
                picked.append(self._label_of_topic(c))
        if n_random:
            picked.extend(self.random_topics(n_random, exclude=picked))
        return list(dict.fromkeys(picked))

    def vocab_range(self, level: str) -> tuple[int, int]:
        if level not in self.vocab_targets:
            raise ConfigError(f"未知水平 '{level}'，可选: {list(self.vocab_targets)}")
        lo, hi = self.vocab_targets[level]
        return int(lo), int(hi)

    def time_slots(self) -> list[TimeSlot]:
        return list(self.time_allocation)

    # ─────────────── 流程 / 依赖 API ───────────────

    def next_question(
        self, state: dict, skip: set[str] | None = None
    ) -> QuestionSpec | None:
        """依据已答 state（{语义key: [choice_ids]}），返回下一个待问问题；
        全部完成（含 auto_recommend）则返回 None。

        注意：state 以 question_plan 的 `key`（语义键）为索引，而非 `id`，
        与 submit() 写入的键保持一致。depends_on 也引用语义键。

        `skip` 是「这一轮已经拼进负载、还没回填」的语义键：`ask_next()` 一轮
        多题时靠它推进到下一道，而不是反复拿到同一题。"""
        for q in sorted(self.question_plan, key=lambda x: x.order):
            if skip and q.key in skip:
                continue
            if not self.question_applies(q, state):
                continue
            if q.ask is False:
                # auto_recommend 仅在依赖已答且自身未生成时视为「待产出」
                if q.depends_on and q.depends_on not in state:
                    continue
                if q.key in state:
                    continue
                return q
            if q.key not in state:
                return q
        return None

    def build_ask_payload(self, state: dict) -> list[dict]:
        """构造当前「下一题」的 AskUserQuestion 兼容负载（含 ≤5 选项分组）。

        返回结构（每元素对应一个子问题，最多 questions_max_per_call 个）：
            {
              "id": str,                 # 主体据此回填 state
              "question": str,
              "header": str,
              "multiSelect": bool,
              "options": [{"label": str, "description": str}, ...]
            }
        注意：当选项数 > ask_options_per_question 时，按 ask_options_per_question
        个一组拆成多个子问题，子问题共享同一父 key（父 id 形如 "<id>#1"、"<id>#2"），
        由主体合并回父问题的 state 条目。"""
        q = self.next_question(state)
        if q is None:
            return []
        return self.payload_for(q, state)

    def payload_for(self, q: QuestionSpec, state: dict) -> list[dict]:
        """构造**指定问题**的 AskUserQuestion 负载（含 ≤5 选项分组）。

        与 `build_ask_payload()` 的分工：那个取「下一题」，这个只把一道已知的题
        渲染出来 —— `ask_next()` 一轮拼多题时要用它。"""
        options = self._resolve_options(q, state)
        # 兜底：next_question 返回了非空问题，但解析器算不出选项。这通常意味着
        # 运行时输入全为非法自定义、或 source/depends_on 配置错误。返回 [] 会被
        # 宿主读作「intake 完成」，与 is_intake_done() 互相矛盾 → 死锁；显式抛错
        # 让宿主立刻知道卡在哪一题、如何恢复。
        if not options:
            raise ConfigError(
                f"[{q.key} {q.id}] {q.title}：无可选项；"
                "通常是场地 / 前置题选到了全自定义输入，或 question_plan.source 配置错误。"
            )

        chunks = self._chunk(options, self.constraints.ask_options_per_question)
        # 分组数超出单次提问上限会导致尾部分组被丢弃、其选项永远不可达且无任何提示。
        # 与其静默截断，不如让配置作者立刻看见问题。
        if len(chunks) > self.constraints.questions_max_per_call:
            raise ConfigError(
                f"[{q.key} {q.id}] 共 {len(options)} 个选项需拆成 {len(chunks)} 组，"
                "超过 questions_max_per_call="
                f"{self.constraints.questions_max_per_call}；"
                "尾部选项将无法触达。请提高 questions_max_per_call 或减少选项数。"
            )
        payload = []
        for i, chunk in enumerate(chunks):
            sub_id = q.id if len(chunks) == 1 else f"{q.id}#{i + 1}"
            group_hint = "" if len(chunks) == 1 else f"（{i + 1}/{len(chunks)}）"
            payload.append(
                {
                    "id": sub_id,
                    "parent_key": q.key,
                    "question": f"{q.title}{group_hint}",
                    "header": q.header[:HEADER_MAX_LEN],
                    "multiSelect": (q.type == "multi"),
                    "maxChoices": q.max_choices,
                    "allowCustom": q.allow_custom,
                    "options": [
                        {
                            "value": o.id,
                            "label": o.label,
                            "description": o.desc or o.note or "",
                            "recommended": o.recommended,
                        }
                        for o in chunk
                    ],
                }
            )
        return payload

    def auto_recommend_choices(self, q: QuestionSpec, state: dict) -> list[str]:
        """为 auto_recommend 节点（ask=false）生成自动推荐值，作为「无需询问」的填充。

        与 `ask_next()` 共用：节点被 `next_question()` 以 `ask is False` 触发后，
        skill 主体调用本方法填值并继续。返回值形态与用户正常选择完全一致：

        - topic_pool / allow_random 来源：走随机话题推荐（`random_topics`），
          返回可读话题标签（与正常流程里 submit→expand_choices 落库的标签形态一致）；
        - 其它来源：取 `_resolve_options` 解析出的前 N 个候选（返回选项 id）。

        N 的选择：单选题固定 1 个；多选题取该题自身 `max_choices`，回退全局
        `max_topics`。单选/多选依据 `q.type` 判定，而非依赖 `max_choices` 是否设置，
        避免单选项漏设 max_choices 时误取多个。"""
        is_single = q.type == "single"
        if q.source == "topic_pool" or q.allow_random:
            n = 1 if is_single else (q.max_choices or self.constraints.max_topics)
            return self.random_topics(count=n)
        n = 1 if is_single else (q.max_choices or self.constraints.max_topics)
        return [o.id for o in self._resolve_options(q, state)[:n]]

    def _label_of_topic(self, tid: str) -> str:
        """话题 id -> 题库 label；不在题库中则视为自定义话题，原样返回。"""
        return _label_of(self.topic_pool, tid)

    def _label_of_option_id(self, oid: str) -> str:
        """按 id 取二级条目标签（供简报渲染）；未知 id 原样返回。"""
        return self._child_labels.get(oid, oid)

    def _require_complete(self, answers: dict) -> None:
        """简报前置：必答题都答过、答案非空、且选项在配置里。

        `next_question` 只看 key 在不在，`submit(key, [])` 也会留下 key；
        真正的「答过」要在这一层补验。依赖题（如 `grammar_secondary`）允许留空。"""
        pending = self.next_question(answers)
        if pending is not None:
            raise ConfigError(
                f"intake 未完成：[{pending.key} {pending.id}] {pending.title}：尚未作答，"
                "不能生成简报。"
            )
        for q in self.question_plan:
            if q.ask is False or q.depends_on:
                continue
            if not self.question_applies(q, answers):
                continue
            chosen = answers.get(q.key) or []
            if not chosen:
                raise ConfigError(
                    f"[{q.key} {q.id}] {q.title}：答案为空，不能生成简报；先让用户选择。"
                )
            # 自填题此前整段跳过校验：`submit("topics", ["__random__"])` 在没开
            # allow_random 的包里、或把 B1 抄进语法点，都会原样进简报。
            self.check_choices(q, chosen, answers)
        # 城市与场馆分两题问，各自都「合法」，组合起来却可能矛盾：巴黎的卢浮宫
        # 配北京。两题都 allow_custom，只能在这里做交叉校验。
        venue_id = self._scalar_answer("venue", answers)
        known = self.venue_by_id(venue_id) if venue_id else None
        city_id = self._scalar_answer("city", answers)
        if known and city_id and city_id != known.city:
            raise ConfigError(
                f"场馆 {known.label!r} 在 {self.label_of_city(known.city)!r}，"
                f"与所选城市 {self.label_of_city(city_id)!r} 不符；请重选其一。"
            )

    def _scalar_answer(self, key: str, answers: dict) -> str:
        """取某道**当前适用**的题的单项答案；不适用就当没答过。

        「先选艺术博物馆、答了巴黎与卢浮宫，再改成圆桌」是正常操作：残留答案
        留在 state 里不该被清（换回博物馆还得重答），但也绝不能进简报 ——
        否则圆桌稿会带上 `table-paris-louvre.json` 这个并不存在的题库名。"""
        if not self.key_applies(key, answers):
            return ""
        values = answers.get(key) or []
        return str(values[0]) if values else ""

    def resolve_answers(self, answers: dict) -> dict:
        """把原始 answers（{语义key: [choice_id]}）解析为可读标签字典。

        先过 `_require_complete`：简报的每一行都必须来自用户的选择。缺场地就
        取 `scenarios[0]`、`level` 非法就退成 `mixed`，都会让「没问」和「选了
        默认项」在简报里长得一模一样 —— 这正是「场地没问就出圆桌稿」的成因。"""
        self._require_complete(answers)
        level = answers["level"][0]
        scenario_id = answers["scenario"][0]
        scale_id = answers["scale"][0]
        city_id = self._scalar_answer("city", answers)
        venue_id = self._scalar_answer("venue", answers)
        grammar_primary = answers["grammar_primary"]
        grammar_secondary = answers.get("grammar_secondary", [])
        topics = [self._label_of_topic(t) for t in answers["topics"]]
        # 派生默认值 = 话题集合与场地声明完全一致。用户换成别的话题就不再标
        # （换成「恰好相同」的那一个时仍标，但那与「按默认值出稿」结果一致）。
        defaults = self.scenario_topics(scenario_id)
        topics_derived = bool(defaults) and list(answers["topics"]) == defaults
        is_field = self.is_field_scenario(scenario_id)
        vocab = self.vocab_range(level)
        field = self.field_visit
        lo, hi = self.field_station_range
        field_summary = (
            f"{self.field_stations} 站 / 每站 "
            f"{field.get('minutes_per_station', 0)} 分钟 / {lo}–{hi} 题"
        )
        return {
            "scenario_id": scenario_id,
            "scenario_label": self.label_of_scenario(scenario_id),
            "city_label": self.label_of_city(city_id) if city_id else "",
            "venue_label": self.label_of_venue(venue_id) if venue_id else "",
            "venue_bank": (
                self.venue_bank_slug(scenario_id, city_id, venue_id) if venue_id else ""
            ),
            "recommend_labels": [
                self.label_of_grammar_any(h.id)
                for h in self.recommended_grammar(scenario_id)
            ],
            "is_field": is_field,
            "field_summary": field_summary,
            "level_label": self.label_of_level(level),
            "grammar_primary_labels": [
                self.label_of_grammar_any(g) for g in grammar_primary
            ],
            "grammar_secondary_labels": [
                self._label_of_option_id(g) for g in grammar_secondary
            ],
            "topics": topics,
            "topics_derived": topics_derived,
            "scale_label": self.label_of_scale(scale_id),
            "vocab": vocab,
            "phases": [
                self.style.get("phase_labels", {}).get(s.phase, s.phase)
                for s in self.scenario_time_slots(scenario_id)
            ],
            "pos_groups": self.style.get("pos_groups", []),
            "exam_levels": self.exam.get("levels", []),
            "exam_rules": self.exam.get("rules", ""),
            "exam_rubric": self.exam.get("rubric", []),
        }

    def build_markdown_brief(self, answers: dict) -> str:
        """简报 Markdown；排版在 `corner_brief.render_brief()`，这里只做转接。

        `resolve_answers()` 仍留在本层：把一个选题解析成「场景 / 城市 / 场馆 /
        水平」的可读标签属于配置语义，`corner_skill` 的自检也直接用它。"""
        return _render_brief(self, answers)

    # ─────────────── 内部工具 ───────────────

    def grammar_options_with_hint(self, state: dict) -> list[Option]:
        """语法点选项：场地已答时，把该场地推荐语法点的**所属一级点**置顶并标注。

        配置里的推荐点多半是二级条目（«多重形容词排序»、«被动全时态» 才是真正
        要练的东西），而这一题只列一级点。故按父级聚合：一个一级点下有几条被推荐，
        描述里就并列几条短标签（«★ 推荐：形容词叠用 · 作品对比»）。

        只调顺序与描述，不删选项 —— 用户仍可选任何语法点；场地未答、未声明
        推荐、或推荐 id 拼错时原样返回（拼错由加载期 `_validate_scenarios` 拦）。"""
        opts = self.primary_grammar_options()
        # 与 `_resolve_options` / `options_ready` 同一个取法：场地的语义键按
        # `source` 反查，不假定它叫 `scenario`（只有圆桌的包里这一题可以整题缺席）。
        hints = self.recommended_grammar(self.scenario_of(state))
        if not hints:
            return opts
        grouped: dict[str, list[str]] = {}
        ordered: list[str] = []
        for h in hints:
            # 一级点自身被推荐时归属自己
            pid = self._child_parent.get(h.id, h.id)
            if pid not in grouped:
                ordered.append(pid)
            grouped.setdefault(pid, []).append(
                h.short or self.label_of_grammar_any(h.id)
            )
        i18n = self.style.get("i18n", {}) or {}
        tag = i18n.get("recommend_tag", "★ 推荐：{v}")
        rank = {pid: i for i, pid in enumerate(ordered)}
        tagged = [
            Option(
                id=o.id,
                label=o.label,
                note=o.note,
                desc=tag.format(v=" · ".join(grouped[o.id]))
                if o.id in grouped
                else o.desc,
                recommended=o.id in grouped,
            )
            for o in opts
        ]
        return sorted(tagged, key=lambda o: rank.get(o.id, len(rank)))

    def options_for(self, q: QuestionSpec, state: dict) -> list[Option]:
        """某题在当前 state 下的可选项（公共入口）。

        `submit()` 要用它校验回传的 id 是否合法；公开而不是让调用方去碰
        `_resolve_options`，免得私有名一改就断。"""
        return self._resolve_options(q, state)

    def foreign_id_sources(self, q: QuestionSpec) -> dict[str, str]:
        """全配置的选项 id -> 它属于哪一类，**去掉本题这一源**。

        自填题（`allow_custom: true`）合法值既可以是本题选项 id，也可以是任意
        文字；唯一的坏值是「别的题的 id」—— 把 `B1` 填进语法点、把随机哨兵填进
        没开随机的话题题，都属于抄错了字段。这类值在简报里会被当成自定义话题 /
        自定义场馆原样渲染，看不出是错的，所以要在这里点名。"""
        pools: dict[str, list[str]] = {
            "scenarios": [o.id for o in self.scenarios],
            "cities": [o.id for o in self.cities],
            "venues": [o.id for o in self.venues],
            "grammar_points(keys)": [gp.id for gp in self.grammar_points],
            "grammar_points[chosen].children": [
                c.id for gp in self.grammar_points for c in gp.children
            ],
            "participant_levels": [o.id for o in self.participant_levels],
            "scales": [o.id for o in self.scales],
            "topic_dimensions": [o.id for o in self.topic_dimensions],
            "topic_pool": [o.id for o in self.topic_pool],
        }
        out: dict[str, str] = {}
        for source, ids in pools.items():
            if source == q.source:
                continue
            for oid in ids:
                out.setdefault(oid, source)
        # 哨兵不是任何一题的配置选项：没开 allow_random 却收到它，就是抄错了字段。
        out.setdefault(RANDOM_SENTINEL, "随机哨兵")
        return out

    def check_choices(self, q: QuestionSpec, choices: list[str], state: dict) -> None:
        """拒绝不属于本题的值；自填题只拒「别的题的 id」，不拦自由文本。

        两个入口共用：`submit()` 在回填时拦（错得早、有上下文），
        `_require_complete()` 在出简报前再拦一次（挡住绕过 submit 的直接改 state）。
        自填题此前整段跳过校验，于是 `submit("grammar_primary", ["b1"])` 一路到
        简报，语法点一行写着 `b1`。"""
        legal = {o.id for o in self._resolve_options(q, state)}
        illegal = [c for c in choices if c not in legal]
        if not illegal:
            return
        head = f"[{q.key} {q.id}] {q.title}："
        if not q.allow_custom:
            raise ConfigError(f"{head}收到非法选项 {illegal}；可选 {sorted(legal)}")
        foreign = self.foreign_id_sources(q)
        stray = [(c, foreign[c]) for c in illegal if c in foreign]
        if stray:
            detail = "、".join(f"{c!r}（属 {src}）" for c, src in stray)
            raise ConfigError(
                f"{head}{detail} 是别题的选项 id，不能当本题的自填值；"
                "自填请直接写文字，别抄选项 id。"
            )

    def _resolve_options(self, q: QuestionSpec, state: dict) -> list[Option]:
        if q.source == "grammar_points(keys)":
            return self.grammar_options_with_hint(state)
        if q.source == "grammar_points[chosen].children":
            dep = q.depends_on
            chosen = state.get(dep, []) if dep else []
            return self.secondary_grammar_options(chosen)
        if q.source == "participant_levels":
            return self._with_last_pick(q, self.level_options(), state)
        if q.source == "scales":
            return self._with_last_pick(q, self.scale_options(), state)
        if q.source == "topic_dimensions":
            return self.topic_options()
        if q.source == "scenarios":
            return self.scenario_options()
        if q.source == "cities":
            return self.city_options(self.scenario_of(state) or None)
        if q.source == "venues":
            ckey = self.key_of_source("cities")
            cid = str((state.get(ckey) or [""])[0]) if ckey else ""
            return self.venue_options(self.scenario_of(state), cid or None)
        if q.source == "topic_pool":
            opts = self.topic_pool_options()
            if q.allow_random:
                i18n = self.style.get("i18n", {}) or {}
                # 随机项置顶：题库超出单屏上限会拆成分组展示，置顶可保证首组即可见
                opts.insert(
                    0,
                    Option(
                        RANDOM_SENTINEL,
                        i18n.get("topic_random_label", "随机选一个"),
                        i18n.get("topic_random_desc", ""),
                    ),
                )
            return opts
        # 未知 source 不再静默返回空列表：那会被 build_ask_payload 当作「无选项」
        # 进而被 ask_next() 判定为 intake 完成，最终导出缺字段的简报。
        raise ConfigError(
            f"question_plan[{q.id}].source = {q.source!r} 无法解析选项；"
            f"可选: {sorted(_VALID_SOURCES)}"
        )

    @staticmethod
    def _chunk(items: list, size: int) -> list[list]:
        size = max(1, size)
        return [items[i : i + size] for i in range(0, len(items), size)]

    def label_of_level(self, lid: str) -> str:
        return _label_of(self.participant_levels, lid)

    def label_of_scale(self, sid: str) -> str:
        return _label_of(self.scales, sid)


# ─────────────────────────── 加载器 ───────────────────────────


def _check_slots(
    slots: Sequence[TimeSlot], where: str, want_minutes: int | None
) -> None:
    """环节表的共同约束：占比合计 ≈ 1.0；给了 `want_minutes` 还要分钟对得上。

    顶层 `time_allocation` 与 `field_visit.time_allocation` 是同一张表，检查也
    必须是同一套 —— 之前两份拷贝，容差 `0.005` 写了两遍，改一边就漏一边。"""
    pct = sum(s.pct for s in slots)
    if abs(pct - 1.0) > PCT_TOLERANCE:
        raise ConfigError(f"{where} 的 pct 合计 {pct:.4f}，应 ≈ 1.0")
    if want_minutes is not None:
        total = sum(s.minutes for s in slots)
        if total != want_minutes:
            raise ConfigError(f"{where} 分钟合计 {total} != 应有总时长 {want_minutes}")


PCT_TOLERANCE = 0.005


def _validate_consistency(config: SkillConfig) -> None:
    """跨字段一致性校验（结构解析之外的语义约束）。

    JSON 是唯一数据源，但字段之间仍可能互相矛盾——例如 time_allocation 的
    minutes 合计与 scales 声明的总时长不一致、pct 合计不为 1。这类错误不会
    触发结构解析失败，若不拦截会一路静默传导到最终脚本。"""
    slots = config.time_allocation
    if not slots:
        return

    declared = {s.minutes for s in config.scales if s.minutes}
    # 各规模时长不一致时，「取唯一声明值」这条路径无从判断该等于几分钟：
    # 与其静默跳过分钟校验，不如显式报错（本格式假设固定总时长）。
    if len(declared) > 1:
        raise ConfigError(
            f"scales 各规模时长不一致（{sorted(declared)}）；本格式假设固定总时长，"
            "请让所有 scale.minutes 相同，否则 time_allocation 分钟校验失效"
        )
    _check_slots(slots, "time_allocation", next(iter(declared), None))


def _validate_required_data(config: SkillConfig) -> None:
    """必填集合非空校验：intake 依赖的数组若为空，收集流程会静默产出空选项
    （如话题在 topic_pool 为空时无题可选却仍视为「完成」）。"""
    required = {
        "grammar_points": config.grammar_points,
        "participant_levels": config.participant_levels,
        "scales": config.scales,
        "topic_pool": config.topic_pool,
        "scenarios": config.scenarios,
    }
    for name, val in required.items():
        if not val:
            raise ConfigError(f"{name} 为空，intake 无法生成选项；请至少配置一项")


def _validate_venues(config: SkillConfig) -> None:
    """城市 / 场馆校验：两级定位错一个字母，题库文件名就跟着错、却谁都不报。

    要求：城市 id 唯一；场馆 id 全包唯一、`scenario` 与 `city` 都指向已声明项；
    若 question_plan 里有一题 `source: "venues"`，它 `ask_if` 里的每个场景都必须
    至少有一个场馆 —— 否则那条分支的 `venue` 题会以「无可选项」在运行期炸掉。"""
    seen: set[str] = set()
    for c in config.cities:
        if c.id in seen:
            raise ConfigError(f"cities 里 id 重复: {c.id!r}")
        seen.add(c.id)
    scen = {s.id for s in config.scenarios}
    cities = {c.id for c in config.cities}
    seen_venue: set[str] = set()
    for v in config.venues:
        if v.id in seen_venue:
            raise ConfigError(f"venues 里 id 重复: {v.id!r}（场馆 id 全包唯一）")
        seen_venue.add(v.id)
        if v.scenario not in scen:
            raise ConfigError(
                f"venues[{v.id}].scenario={v.scenario!r} 未在 scenarios 声明"
            )
        if v.city not in cities:
            raise ConfigError(f"venues[{v.id}].city={v.city!r} 未在 cities 声明")
    askers = [q for q in config.question_plan if q.source == "venues"]
    if not askers:
        return
    if not config.venues:
        raise ConfigError("question_plan 声明了 source='venues' 的题，但 venues 为空")
    for q in askers:
        for sid in q.ask_if[1] if q.ask_if else ():
            if not any(v.scenario == sid for v in config.venues):
                raise ConfigError(
                    f"[{q.key} {q.id}] 会在场景 {sid!r} 下提问，但 venues 里没有该场景的场馆；"
                    "该分支会以「无可选项」在运行期失败"
                )


def _validate_field_visit(config: SkillConfig) -> None:
    """实地场景参数校验（缺省即未启用，直接跳过）。

    三处互锁必须成立，否则「90 分钟」只是正文里的一句话：
    `applies_to` 指向已声明的场景、每站三段合计等于单站时长、
    环节分钟合计等于 `constraints.duration_minutes` 且占比合计 ≈ 1.0。

    数字字段的类型契约由 `field_stations` / `field_station_range` 两个索引兑现：
    `assets/corner-config.schema.v1.json` 声明了 `stations ≥ 2`、
    `questions_per_station` 为两个 `≥ 1` 的整数，但运行时没有任何 JSON Schema
    校验器会跑（见 `corner_bank` 模块开头），解析层就是唯一的守门人。"""
    fv = config.field_visit
    if not fv:
        return
    known = {o.id for o in config.scenarios}
    unknown = [s for s in fv.get("applies_to", []) if s not in known]
    if unknown:
        raise ConfigError(
            f"field_visit.applies_to 含未在 scenarios 声明的场景: {unknown}"
        )
    # 访问即校验：类型/区间不合法在这里就抛 ConfigError，不留到生成期 500。
    _ = (config.field_stations, config.field_station_range)
    per_station = _opt_int(
        fv, "minutes_per_station", label="field_visit", default=0, minimum=1
    )
    rhythm = fv.get("station_rhythm") or []
    if rhythm and per_station:
        total = sum(
            _pos_int(
                r["minutes"],
                "minutes",
                label="field_visit.station_rhythm",
                minimum=1,
            )
            for r in rhythm
        )
        if total != per_station:
            raise ConfigError(
                f"field_visit.station_rhythm 合计 {total} 分钟，"
                f"与 minutes_per_station {per_station} 不符"
            )
    slots = [
        _slot(t, label="field_visit.time_allocation")
        for t in fv.get("time_allocation", [])
    ]
    if not slots:
        raise ConfigError("field_visit.time_allocation 为空，实地场景无环节分配")
    _check_slots(
        slots, "field_visit.time_allocation", config.constraints.duration_minutes
    )


def _validate_scenarios(config: SkillConfig) -> None:
    """场地推荐语法点校验：推荐只是排序提示，但必须指向真实存在的语法点。

    id 拼错不会让任何闸门变红 —— 它只会让「★ 推荐」静默消失。故在此
    逐条反查 grammar_points（一级与二级皆可），并要求每个场地至少 2 条、同场地
    内不重复、short 非空（选项描述要用它）。"""
    known = {g.id for g in config.grammar_points}
    known |= {c.id for g in config.grammar_points for c in g.children}
    for s in config.scenarios:
        if len(s.recommended) < 2:
            raise ConfigError(
                f"scenarios[{s.id}].recommended_grammar 少于 2 条，"
                "语法点题无法体现该场地的语法侧重"
            )
        seen: list[str] = []
        for h in s.recommended:
            if h.id not in known:
                raise ConfigError(
                    f"scenarios[{s.id}].recommended_grammar 引用了未知语法点 {h.id!r}"
                )
            if h.id in seen:
                raise ConfigError(
                    f"scenarios[{s.id}].recommended_grammar 重复引用 {h.id!r}"
                )
            if not h.short:
                raise ConfigError(
                    f"scenarios[{s.id}].recommended_grammar[{h.id}] 缺 short"
                )
            seen.append(h.id)

    # 默认话题：拼错只会让话题题被跳过却填进一个不存在的话题，简报上看不出来。
    pool = {o.id for o in config.topic_pool}
    field_ids = config.field_scenario_ids()
    for s in config.scenarios:
        ids = list(s.topics)
        if not ids:
            continue
        if s.id not in field_ids:
            raise ConfigError(
                f"scenarios[{s.id}].topics 只允许出现在实地场景上；"
                "圆桌声明它会让话题题被静默跳过，用户失去选话题的机会"
            )
        if len(ids) > config.constraints.max_topics:
            raise ConfigError(
                f"scenarios[{s.id}].topics 有 {len(ids)} 条，"
                f"超过 constraints.max_topics={config.constraints.max_topics}"
            )
        for tid in ids:
            if tid not in pool:
                raise ConfigError(
                    f"scenarios[{s.id}].topics 引用了 topic_pool 中不存在的话题 {tid!r}"
                )
        if len(set(ids)) != len(ids):
            raise ConfigError(f"scenarios[{s.id}].topics 有重复项: {ids}")


# i18n 模板渲染用占位符超集；验证时全部提供即可，多余键会被 str.format 忽略
_I18N_DUMMY: dict = {
    "v": "X",
    "lo": 0,
    "hi": 1,
    "level": "X",
    "abilities": "X",
    "feature": "X",
    "site": "X",
}


def _validate_i18n(config: SkillConfig) -> None:
    """i18n 模板占位符校验：含花括号的文案必须经 str.format 可解析，否则运行期
    生成简报时会抛异常。配置里若出现未转义的字面 { 或未知占位符，在此提前报错。"""
    i18n = config.style.get("i18n", {}) or {}
    for key, val in i18n.items():
        # 非字符串模板直接 TypeError，加载期冒栈；坏配置应转成 ConfigError 或跳过。
        if not isinstance(val, str):
            raise ConfigError(
                f"style.i18n['{key}'] 应为字符串，实际 {type(val).__name__}"
            )
        if "{" not in val:
            continue
        try:
            val.format(**_I18N_DUMMY)
        except (KeyError, IndexError, ValueError) as e:
            raise ConfigError(
                f"style.i18n['{key}'] 占位符无法解析（字面花括号须写成 {{ 与 }}）：{e}"
            ) from e


# question_plan.source 合法取值白名单（_resolve_options 据此分派选项来源）
_VALID_SOURCES = frozenset(
    {
        "grammar_points(keys)",
        "grammar_points[chosen].children",
        "participant_levels",
        "scales",
        "topic_dimensions",
        "topic_pool",
        "scenarios",
        "cities",
        "venues",
    }
)


# 简报渲染写死取这几题的值（见 `resolve_answers`）：缺一个就是运行期裸 KeyError。
# 加题随便加，但这几个语义键是契约 —— 改名必须同时改引擎。
REQUIRED_KEYS = ("scenario", "level", "scale", "grammar_primary", "topics")


# `source` → 它必须用的语义键。键名是**契约**：`resolve_answers()` 直接按名取
# `answers["level"]`，`derive_scenario_answers()` 直接读写 `answers["topics"]`。
# 允许配置改名，就等于把「哪道题对应哪个键」分散到两处实现里 —— 一旦不同步，
# 表现为「简报里某一栏空的」，而不是报错。所以改名这条路直接封死：
# 想换措辞改 `title` / `desc`，键名不动。
SOURCE_KEYS = {
    "scenarios": "scenario",
    "cities": "city",
    "venues": "venue",
    "participant_levels": "level",
    "scales": "scale",
    "topic_pool": "topics",
    "grammar_points(keys)": "grammar_primary",
    "grammar_points[chosen].children": "grammar_secondary",
}


def _parse_ask_if(raw: object) -> tuple[str, tuple[str, ...]] | None:
    """`ask_if` 归一化：`{"key": ..., "in": [...]}` → (key, values)；缺省 None。"""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ConfigError(f"question_plan.ask_if 应为对象，实际 {raw!r}")
    key = str(raw.get("key") or "").strip()
    vals = raw.get("in")
    if not key or not isinstance(vals, list) or not vals:
        raise ConfigError(f"question_plan.ask_if 需要非空 key 与 in 数组，实际 {raw!r}")
    return key, tuple(str(v) for v in vals)


def _duplicates(values) -> list[str]:
    """出现两次以上的取值，按首次出现的顺序返回。"""
    seen, dupes = set(), []
    for v in values:
        if v in seen and v not in dupes:
            dupes.append(v)
        seen.add(v)
    return dupes


def _static_ids(config: SkillConfig, source: str) -> set[str]:
    """某 source 的静态 id 全集；动态 source（依赖用户选择）返回空集，跳过校验。"""
    table = {
        "scenarios": {o.id for o in config.scenarios},
        "participant_levels": {o.id for o in config.participant_levels},
        "scales": {o.id for o in config.scales},
        "topic_dimensions": {o.id for o in config.topic_dimensions},
        "topic_pool": {o.id for o in config.topic_pool},
        "cities": {o.id for o in config.cities},
    }
    return table.get(source, set())


def _validate_question_plan(config: SkillConfig) -> None:
    """question_plan 校验：必需语义键齐备、source 在分派白名单内、ask 与 mode 一致。

    前两条都是「静默失败」的来源：缺 `level` / `scale` 这类键时，`resolve_answers`
    会抛裸 `KeyError`（宿主按 `ConfigError` 捕获就漏接）；未知 source 会让
    `_resolve_options` 返回空选项，进而被误判为「intake 完成」，导出缺字段的简报。
    ask / mode 不一致则走错分支，同样产出坏简报。载入期校验让错误提前暴露。"""
    keys = {q.key for q in config.question_plan}
    missing = [k for k in REQUIRED_KEYS if k not in keys]
    if missing:
        raise ConfigError(
            f"question_plan 缺必需语义键 {missing}；简报按这些键取值，"
            f"缺了会抛裸 KeyError。可以加题，键名不能改（对应关系见 SOURCE_KEYS）。"
        )
    # 键与 id 都必须唯一：两题共用一个 key 时 `answers[key]` 会互相覆盖，
    # 而 `next_question()` 只认第一个 —— 后一道题永远问不出来，且无任何报错。
    dup_key = _duplicates(q.key for q in config.question_plan)
    if dup_key:
        raise ConfigError(f"question_plan 的 key 重复: {dup_key}")
    dup_id = _duplicates(q.id for q in config.question_plan)
    if dup_id:
        raise ConfigError(f"question_plan 的 id 重复: {dup_id}")
    for q in config.question_plan:
        if q.source not in _VALID_SOURCES:
            raise ConfigError(
                f"question_plan[{q.id}].source = {q.source!r} 不受支持；"
                f"可选: {sorted(_VALID_SOURCES)}"
            )
        want = SOURCE_KEYS.get(q.source)
        if want and q.key != want:
            raise ConfigError(
                f"question_plan[{q.id}] 的 source={q.source!r} 必须配 key={want!r}，"
                f"实际 {q.key!r}。语义键是引擎与题单之间的契约（简报按名取值），"
                "改措辞请改 title / desc，键名不动。"
            )
        is_auto = q.mode == "auto_recommend"
        if q.ask is is_auto:
            raise ConfigError(
                f"question_plan[{q.id}] ask={q.ask} 与 mode={q.mode!r} 不一致；"
                "应为 ask=True ↔ mode='select'，或 ask=False ↔ mode='auto_recommend'。"
            )
        if not q.ask_if:
            continue
        key, allowed = q.ask_if
        ref = next((x for x in config.question_plan if x.key == key), None)
        if ref is None or ref.order >= q.order:
            raise ConfigError(
                f"question_plan[{q.id}].ask_if.key={key!r} 必须是更靠前的问题的 key；"
                "指错会让这题永不生效或读到尚未产生的答案"
            )
        legal = _static_ids(config, ref.source)
        stray = [a for a in allowed if legal and a not in legal]
        if stray:
            raise ConfigError(
                f"question_plan[{q.id}].ask_if.in 含 {ref.id}.source="
                f"{ref.source!r} 不存在的取值: {stray}"
            )


def load_config(path: str | Path | None = None) -> SkillConfig:
    """输入：JSON 文件路径；输出：校验后的 SkillConfig。

    解析步骤：读文件 → json.loads → 结构校验 → 归一化为 dataclass。
    任何读取 / JSON / 结构 / 取值错误统一包装为 ConfigError。

    `path=None` 时读当前语言档案里的那份配置（`<root>/assets/<config_name>`），
    不做任何跨语言探测 —— 误读到别的语言配置本身就是错误。"""
    path = current().config_path if path is None else Path(path)

    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")

    try:
        raw: dict = json.loads(read_text_or_error(path, "配置文件"))
    except (json.JSONDecodeError, RecursionError) as e:
        # 深层嵌套的坏文件抛 RecursionError 而非 JSONDecodeError，同样包成 ConfigError。
        raise ConfigError(f"JSON 解析失败: {e}") from e

    try:
        grammar = tuple(
            GrammarPoint.from_dict(g) for g in raw.get("grammar_points", {}).values()
        )
        constraints = Constraint.from_dict(raw.get("constraints", {}))
        time_alloc = tuple(
            _slot(t, label="time_allocation") for t in raw.get("time_allocation", [])
        )
        plan = tuple(
            QuestionSpec(
                id=q["id"],
                key=q["key"],
                order=_pos_int(q["order"], "order", label="questionSpec"),
                ask=_flag(q, "ask", label="questionSpec", default=True),
                type=q["type"],
                title=q["title"],
                header=q["header"],
                source=q["source"],
                # 空值合法（单选题/由 `max_topics` 兜底），但 0 与负数不行：前端会把
                # 它们当成「未设置」，多选题于是静默失去上限。
                max_choices=None
                if q.get("max_choices") is None
                else _pos_int(
                    q["max_choices"], "max_choices", label="questionSpec", minimum=1
                ),
                depends_on=q.get("depends_on"),
                ask_if=_parse_ask_if(q.get("ask_if")),
                allow_custom=_flag(q, "allow_custom", label="questionSpec"),
                allow_random=_flag(q, "allow_random", label="questionSpec"),
                mode=q.get("mode", "select"),
            )
            for q in raw.get("question_plan", [])
        )
        config = SkillConfig(
            meta=raw.get("meta", {}),
            constraints=constraints,
            grammar_points=grammar,
            participant_levels=tuple(
                Option.from_dict(o) for o in raw.get("participant_levels", [])
            ),
            scales=tuple(Scale.from_dict(o) for o in raw.get("scales", [])),
            topic_dimensions=tuple(
                Option.from_dict(o) for o in raw.get("topic_dimensions", [])
            ),
            topic_pool=tuple(Option.from_dict(o) for o in raw.get("topic_pool", [])),
            scenarios=tuple(Scenario.from_dict(o) for o in raw.get("scenarios", [])),
            cities=tuple(City.from_dict(o) for o in raw.get("cities", [])),
            venues=tuple(Venue.from_dict(o) for o in raw.get("venues", [])),
            time_allocation=time_alloc,
            vocab_targets=raw.get("vocab_targets", {}),
            exam=raw.get("exam", {}),
            field_visit=raw.get("field_visit", {}),
            question_plan=plan,
            style=raw.get("style", {}),
        )
    except (KeyError, TypeError, ValueError) as e:
        raise ConfigError(f"字段结构非法: {e}") from e

    # 跨字段一致性校验 + 必填集合 + i18n 模板占位符
    _validate_consistency(config)
    _validate_required_data(config)
    _validate_i18n(config)
    _validate_question_plan(config)
    _validate_scenarios(config)
    _validate_venues(config)
    _validate_field_visit(config)
    return config


def _demo() -> None:
    # 自检：加载并打印关键派生结果（默认在资产目录内探测配置）
    import sys

    print("技能包根目录:", skill_root())
    print("资产目录:", assets_dir())
    cfg_path = sys.argv[1] if len(sys.argv) > 1 else None
    cfg = load_config(cfg_path)
    print("✓ 加载成功:", cfg.meta.get("skill_name"), cfg.meta.get("version"))
    print("一级语法点:", [o.label for o in cfg.primary_grammar_options()])
    print(
        "二级(首章):",
        [o.label for o in cfg.secondary_grammar_options([cfg.grammar_points[0].id])],
    )
    print("水平选项:", [o.label for o in cfg.level_options()])
    print("词汇量 B2:", cfg.vocab_range("B2"))
    print("时间分配:", [(t.label, t.minutes) for t in cfg.time_slots()])
    print("每题提示词条数:", cfg.constraints.hint_words_range)
    print("首题负载(≤分组):", [p["id"] for p in cfg.build_ask_payload({})])
    print("题库话题:", [o.label for o in cfg.topic_pool_options()])
    print("场景选项:", [o.label for o in cfg.scenario_options()])
    print("话题维度(topic_options):", [o.label for o in cfg.topic_options()])
    print("随机话题:", cfg.random_topics())
    print("随机展开:", cfg.expand_choices([RANDOM_SENTINEL]))
    print(
        "混合展开:",
        cfg.expand_choices([cfg.topic_pool[0].id, RANDOM_SENTINEL, "自定义话题X"]),
    )
    sample = {
        "grammar_primary": [g.id for g in cfg.grammar_points[:2]],
        "grammar_secondary": [
            c.id for g in cfg.grammar_points[:2] for c in g.children[:1]
        ],
        "level": ["B1"],
        "topics": [d.id for d in cfg.topic_pool[:2]],
        "scale": [cfg.scales[0].id],
        "scenario": [cfg.scenarios[0].id],
    }
    print("=== Markdown 简报预览 ===")
    print(cfg.build_markdown_brief(sample))


if __name__ == "__main__":
    # 演示入口；加载失败以一条 ✗ + 退出码 2 收尾（与另两个脚本同一约定），不抛栈。
    try:
        _demo()
    except ConfigError as exc:
        print(f"{current().skill_name} ({current().lang}): 加载失败")
        print("  ✗", exc)
        raise SystemExit(2) from None
