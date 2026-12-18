"""语言档案：一个进程里同时服务多门语言时，身份不再由模块常量决定。

原来的设计是「一个技能包只服务一种语言」，身份写在包内 `identity.py`，引擎通过
`from identity import SKILL_NAME, LANG, ...` 读取。Web 版要在同一个进程里同时服务
法语与西语，模块级常量不再成立，因此把身份收进 `Profile`，由调用方显式设置：

    with use(profile):
        cfg = load_config()

未显式设置时（技能包里的 CLI 用法），`default_profile()` 仍按 `scripts/` 布局与
`identity.py` 构造，行为与改造前一致 —— 两个技能包不需要改一行代码。"""

from __future__ import annotations

import importlib
import json
import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "Profile",
    "current",
    "default_profile",
    "load_profile",
    "use",
]


@dataclass(frozen=True, slots=True)
class Profile:
    """一门语言的全部身份与路径。`root` 下约定有 `assets/` 与 `assets/questions/`。"""

    lang: str
    skill_name: str
    config_name: str
    root: Path
    exam_tags: str = "CEFR"
    index_heading: str = r"(?!)"
    pdf_kicker: Mapping[str, str] = field(default_factory=dict)
    pdf_default_lang: str = ""
    pdf_kicker_fallback: str = ""
    # Web 端不写盘：记忆由浏览器带来，服务端只读注入。
    memory_enabled: bool = True
    # 生成物的结构约束（部分数 / 总题数）与版式标签（等级、时长、词汇表…）。
    # 放在档案里而不是引擎常量：不同语言的题量并不相同，且这两个键只服务 Web 端
    # 的生成管线——技能包里的引擎不需要知道「一份脚本该有多少题」。
    structure: Mapping[str, object] = field(default_factory=dict)
    labels: Mapping[str, str] = field(default_factory=dict)

    @property
    def assets(self) -> Path:
        return self.root / "assets"

    @property
    def questions(self) -> Path:
        return self.assets / "questions"

    @property
    def config_path(self) -> Path:
        return self.assets / self.config_name


def load_profile(path: str | Path) -> Profile:
    """从 `data/<lang>/profile.json` 构造档案；读不了就抛 `ValueError` 并点名文件。

    档案在服务进程启动时就全量加载（`server.app.PROFILES`）。这里若放任裸
    `JSONDecodeError` / `KeyError` / `re.error` 冒出去，表现是「服务起不来 + 一栈
    traceback」，看不出是哪个文件的哪个字段坏了。"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"语言档案不存在: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"语言档案读取失败: {p}（{exc}）") from exc
    if not isinstance(raw, dict):
        # 与「文件不存在 / 读不了」归为同类：档案内容坏了，调用方（进程启动）只需接
        # 一种异常，不必分 ValueError / TypeError 两种写法。
        raise ValueError(  # noqa: TRY004
            f"语言档案应为 JSON 对象，实际 {type(raw).__name__}: {p}"
        )
    try:
        profile = Profile(
            lang=raw["lang"],
            skill_name=raw["skill_name"],
            config_name=raw["config_name"],
            root=p.parent,
            exam_tags=raw.get("exam_tags", "CEFR"),
            index_heading=raw.get("index_heading", r"(?!)"),
            pdf_kicker=raw.get("pdf_kicker", {}),
            pdf_default_lang=raw.get("pdf_default_lang", raw["lang"]),
            pdf_kicker_fallback=raw.get("pdf_kicker_fallback", ""),
            memory_enabled=raw.get("memory_enabled", False),
            structure=raw.get("structure", {}),
            labels=raw.get("labels", {}),
        )
    except KeyError as exc:
        raise ValueError(f"语言档案缺必填字段 {exc.args[0]!r}: {p}") from exc
    try:
        re.compile(profile.index_heading)
    except re.error as exc:
        raise ValueError(f"语言档案 index_heading 不是合法正则: {p}（{exc}）") from exc
    _check_structure(profile, p)
    return profile


def _check_structure(profile: Profile, path: Path) -> None:
    """把 `structure` 里参与生成形状计算的数字在装载时就把住。

    `server/generate.py` 拿这些数字算「分几段、每段几题、每站几题」，那边对
    `int("abc")` 只有裸 `ValueError`：表现是生成接口 500，看不出是哪份档案的哪个
    键写错。服务启动时全量加载档案（`server.app.PROFILES`），所以这里报错等于
    开机自曝，代价只是一次字典遍历。区间方向也查：`[5, 2]` 不会抛异常，只会
    让「每站题数」静默取到 2。"""
    raw = profile.structure
    if not isinstance(raw, Mapping):
        raise ValueError(  # noqa: TRY004
            f"语言档案 structure 应为对象，实际 {type(raw).__name__}: {path}"
        )

    def check(key: str, minimum: int) -> None:
        value = raw.get(key)
        if value is None:
            return  # 缺项由 `render.DEFAULT_STRUCTURE` 补，不是错误
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(  # noqa: TRY004
                f"语言档案 structure.{key} 应为整数，"
                f"实际 {type(value).__name__}: {value!r}（{path}）"
            )
        if value < minimum:
            raise ValueError(
                f"语言档案 structure.{key} 应 ≥ {minimum}，实际 {value}: {path}"
            )

    for key, minimum in (
        ("corner_parts", 1),
        ("corner_total", 1),
        ("stations", 1),
        ("stations_total", 0),
        ("corner_tolerance", 0),
    ):
        check(key, minimum)
    for key in ("per_part", "per_station"):
        value = raw.get(key)
        if value is None:
            continue
        if (
            not isinstance(value, (list, tuple))
            or len(value) != 2
            or any(isinstance(x, bool) or not isinstance(x, int) for x in value)
        ):
            raise ValueError(
                f"语言档案 structure.{key} 应为 [下限, 上限] 两个整数，"
                f"实际 {value!r}: {path}"
            )
        if value[0] < 1 or value[0] > value[1]:
            raise ValueError(
                f"语言档案 structure.{key} 需 ≥1 且下限不大于上限，实际 {value!r}: {path}"
            )


def default_profile() -> Profile:
    """技能包布局下的档案：`<skill>/scripts/` + 同级 `identity.py` + `SKILL.md`。"""
    here = Path(__file__).resolve().parent
    if here.name != "scripts":
        raise RuntimeError(
            f"未设置语言档案，且当前目录 {here} 不是技能包的 scripts/；"
            "Web 端请显式传入 Profile。"
        )
    try:  # 包内执行（技能包）：identity.py 与引擎同级
        ident = importlib.import_module("identity")
    except ImportError as exc:  # pragma: no cover - 仅在布局异常时触发
        raise RuntimeError(f"{here} 下缺少 identity.py") from exc
    root = here.parent
    if not (root / "SKILL.md").is_file():
        raise RuntimeError(f"非标准技能包布局：{root} 下缺少 SKILL.md")
    return Profile(
        lang=ident.LANG,
        skill_name=ident.SKILL_NAME,
        config_name=ident.DEFAULT_CONFIG_NAME,
        root=root,
        exam_tags=ident.EXAM_TAGS,
        index_heading=ident.INDEX_HEADING,
        pdf_kicker=ident.PDF_KICKER,
        pdf_default_lang=ident.PDF_DEFAULT_LANG,
        pdf_kicker_fallback=ident.PDF_KICKER_FALLBACK,
        memory_enabled=True,
    )


_CURRENT: ContextVar[Profile | None] = ContextVar("fanchor_profile", default=None)


def current() -> Profile:
    """当前请求 / 当前进程的语言档案。"""
    profile = _CURRENT.get()
    return profile if profile is not None else default_profile()


@contextmanager
def use(profile: Profile) -> Generator[Profile]:
    """在 with 块内切换语言；退出后恢复，协程与线程各自持有自己的上下文。"""
    token = _CURRENT.set(profile)
    try:
        yield profile
    finally:
        _CURRENT.reset(token)
