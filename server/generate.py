"""三段式生成：简报 → 骨架 → 逐部分题目 → 生词表，最后拼成一份草稿。

为什么分三段而不是一次生成
    30 题加提示词一次写完，输出容易在中途被截断；一处不合格还得整篇重来。分段之后
    重试只发生在坏掉的那一段，等待与成本都小得多。`engine/prompt.py` 里的三段模板
    就是为这个分工写的，这里只负责按顺序调用、收拢结果、补上模型没给的元信息。

模型只出内容，不出排版
    这里产出的仍是 `data/draft.schema.v2.json` 形状的草稿；题号、计数、等级前缀、
    时间表与 Markdown 全部交给 `engine/render.py` 推导。所以「模型写歪了」只会变成
    字段级错误，不会变成一份打不开的稿子。"""

from __future__ import annotations

import dataclasses
import os
import time
from collections.abc import Callable
from typing import Any

from engine import (
    prompt as prompt_mod,
    render as render_mod,
)
from engine.draft import normalize, slugify

from . import llm

__all__ = ["draft_shape", "generate_draft", "part_sizes", "station_sizes"]

# 每段最多问两次：第一次失败时把坏输出和错误原因回传，第二次仍失败就放弃。
# 「一次」指一次 `_ask`；上游不认 response_format 时它还会再发一次请求，所以最坏
# 每段会打 4 次上游（总时限会兜住）。再多就是拿额度换运气，用户等的是能用的稿子。
ATTEMPTS = 2

# 只有「模型把内容写歪了」值得重问一次。通道类错误（Key 无效、连不上、超时、
# 上游 5xx）换一次请求也是同一个结果，重试只是让用户多等一倍（超时最长 180 s，
# 翻倍就是 6 分钟）并多烧一次额度 —— 所以直接抛。
RETRYABLE = frozenset({"llm_bad_json", "llm_truncated", "llm_empty", "llm_bad_outline"})

# 整次生成的总时限。一次生成是 5–7 次连续上游调用（圆桌 5 次左右、实地 5–7 站更
# 多），单次 180 s 乘起来能到半小时，而浏览器里那个人等不了那么久（也分不清
# 「慢」和「卡死」）。超预算就抛 `llm_timeout`，前端能明确说「这次太慢了」，
# 而不是一直转圈。
ENV_DEADLINE = "FANCHOR_LLM_DEADLINE"
DEFAULT_DEADLINE = 240.0


def _deadline_budget() -> float:
    try:
        value = float(os.environ.get(ENV_DEADLINE, DEFAULT_DEADLINE))
    except ValueError:
        return DEFAULT_DEADLINE
    return value if value > 0 else DEFAULT_DEADLINE


def part_sizes(total: int, parts: int) -> list[int]:
    """把总题数摊到各部分：留 1 道破冰，余数从前往后各加一。

    不变式：每段至少 1 题。`total` 不够摊时（例如 `part_sizes(2, 3)`）宁可各段先
    发 1 题、合计超出 `total`，也不能让某段拿到 0 —— 空段会撞上逐段校验
    （`check_questions`）变成无限重试。题数与档案一致这件事由
    `profile._check_structure` 在装载时保证，这里只守住形状。"""
    parts = max(1, parts)
    body = max(total - 1, parts)
    base, rem = divmod(body, parts)
    return [base + (1 if i < rem else 0) for i in range(parts)]


def station_sizes(
    stations: int, per_station: tuple[int, int] | list[int] | None
) -> list[int]:
    """实地稿的每站题数：取 `questions_per_station` 的上限，站站相同。

    圆桌按「30 题摊三段」算，实地稿不是这个形状：每站 2–3 题、站数由
    `field_visit.stations` 决定，站点之间不摊题。以前这里直接套 `part_sizes`，
    于是实地稿必然拿到每站 10 题，撞上「每站 2–3 题」的契约 —— 五类场地全都
    生成不出稿子。

    站数与区间下限都兜到 1：返回 `[]` 等于交出一份零站的实地稿，逐段校验会把它
    当成模型没答完而无限重试。非法配置进不到这里 —— `profile._check_structure`
    与 `corner_config._validate_field_visit` 已按 schema 契约在装载期拦下。"""
    stations = max(1, int(stations))
    upper = 3
    if isinstance(per_station, (list, tuple)) and len(per_station) == 2:
        upper = max(1, int(per_station[1]))
    return [upper] * stations


def draft_shape(cfg, answers: dict, structure: dict) -> tuple[int, list[int] | None]:
    """按稿件类型给出（段数, 每段题数）。

    圆桌：段数取 `corner_parts`，每段题数返回 `None` —— 要等骨架回来才摊。
    实地：站数与每站题数都来自 `field_visit`，当场算得出。"""
    if prompt_mod.scene_kind(cfg, answers) == "field_script":
        stations = int(structure.get("stations") or 5)
        return stations, station_sizes(stations, structure.get("per_station"))
    return int(structure.get("corner_parts") or 3), None


def _clamp_timeout(
    settings: llm.LlmSettings | None, deadline: float | None
) -> llm.LlmSettings | None:
    """把单次超时钳到剩余预算内。

    不钳的话「每次都刚好没超时、合起来跑了半小时」这件事一点都不会被挡住：
    单次超时只管一次请求，管不到整条链路。"""
    if deadline is None or settings is None:
        return settings
    budget = deadline - time.monotonic()
    if budget <= 1.0:
        raise llm.LlmError(
            "这次生成超出总时限：骨架与各部分的调用累计太久。可以重试，"
            "或把话题与语法点收窄一些。",
            code="llm_timeout",
            status=504,
        )
    return dataclasses.replace(settings, timeout=min(settings.timeout, budget))


def _ask(
    prompt: prompt_mod.Prompt,
    *,
    temperature: float = 0.8,
    settings: llm.LlmSettings | None = None,
    byok: bool | None = None,
    deadline: float | None = None,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """发一段提示词并解析 JSON；坏输出回传一次，仍坏就抛。

    `check` 是内容校验（骨架的 parts 形状、每部分的题目非空都走它）：不合格的同样
    进重试，把坏输出与原因一起回传。拦在骨架阶段比让 30 道题跑完再 422 便宜得多
    —— 那是四五次白烧的调用。

    `byok` 说明 `settings` 是不是使用者随请求带来的 Key：站方通道传 False ——
    地址由部署者配置，指向本机 Ollama 是正常用法，不该过「只许公网」那道门。
    缺省 `None` 时沿用 `llm.chat` 的推断（给了 override 就当 BYOK），
    免得漏传时把使用者的地址放过去。
    `deadline` 是 `time.monotonic()` 的绝对时刻，每次调用前按剩余预算钳制单次超时。"""
    history: list[dict[str, str]] = []
    last: llm.LlmError | None = None
    for _ in range(ATTEMPTS):
        text = ""
        try:
            text = llm.chat(
                prompt.system,
                prompt.user,
                temperature=temperature,
                history=history or None,
                settings_override=_clamp_timeout(settings, deadline),
                byok=byok,
                deadline=deadline,
            )
            data = llm.extract_json(text)
            if check is not None:
                check(data)
            return data
        except llm.LlmError as exc:
            if exc.code not in RETRYABLE:
                raise
            last = exc
            history = [
                {"role": "assistant", "content": text[:4000]},
                {
                    "role": "user",
                    "content": (
                        f"上一条输出不合格：{exc}。"
                        "请只输出一个 JSON 对象，不要 Markdown、不要解释，字段严格按上面给的形状。"
                    ),
                },
            ]
    raise last or llm.LlmError("模型没有给出可用输出", code="llm_empty")


def _outline_parts(
    data: dict[str, Any], parts_n: int, *, unit: str = "个部分"
) -> list[dict[str, Any]]:
    """校验骨架的 `parts`，返回可用的部分列表（纯函数，不合格就抛）。

    「字符串数组」是模型最常见的走样：`"parts": ["Intro", "Body", "Close"]`。
    以前这里直接 `(declared[i] or {}).get(...)`，`str.get` 一炸就是 500，前端只看到
    「请求失败」而拿不到任何可重试的信号。段数也要在这里对：契约要求正好
    `parts_n` 段（圆桌是部分、实地是站点），少了等全部题生成完才在 `/api/render`
    拦下来。"""
    raw = data.get("parts")
    if not isinstance(raw, list) or not raw:
        raise llm.LlmError("骨架里没有 parts", code="llm_bad_outline", status=502)
    if any(not isinstance(item, dict) for item in raw):
        raise llm.LlmError(
            f"parts 应是对象数组（每项含 label / intro），收到了 "
            f"{len(raw)} 项、其中 {sum(not isinstance(i, dict) for i in raw)} 项不是对象",
            code="llm_bad_outline",
            status=502,
        )
    if len(raw) != parts_n:
        raise llm.LlmError(
            f"骨架应有 {parts_n} {unit}，收到 {len(raw)} 个",
            code="llm_bad_outline",
            status=502,
        )
    # 三项检查都过了，`raw` 里必定全是 dict，原样返回即可。
    return raw


def _outline_shape(data: dict[str, Any]) -> None:
    """骨架里后续会被当对象取字段的键（host / meta）必须是对象。

    模型把它们写成字符串或数组时，`generate_draft` 的 `.get` 与 `dict()` 会冒成
    500 —— 和 parts 走样一样，必须变成 `llm_bad_outline` 进重试。`null` 与缺省等价
    （下游按空对象处理），不算错。"""
    for key in ("host", "meta"):
        value = data.get(key)
        if value is not None and not isinstance(value, dict):
            raise llm.LlmError(
                f"骨架里的 {key} 应为对象，收到了 {type(value).__name__}",
                code="llm_bad_outline",
                status=502,
            )


def _check_questions(data: dict[str, Any], index: int) -> None:
    """某一部分的 `questions` 必须是对象数组，且至少有一道题。

    模型把 `questions` 写成数字 / 布尔（不是数组）时，列表推导里的
    `for q in 1` 会抛 TypeError → 500；写成空数组或全是字符串时则要等全部
    生成完才报。两种都要在这里变成可重试的 `llm_*` 错误。"""
    raw = data.get("questions")
    if not isinstance(raw, list):
        raise llm.LlmError(
            f"第 {index} 部分的 questions 应为数组，收到了 {type(raw).__name__}",
            code="llm_bad_json",
            status=502,
        )
    if not any(isinstance(q, dict) for q in raw):
        raise llm.LlmError(
            f"第 {index} 部分没有返回任何题目", code="llm_empty", status=502
        )


def _check_vocab(data: dict[str, Any]) -> None:
    """`vocab` 可以缺省（`None`），但给了就必须是数组；否则 `list(1)` 炸成 500。"""
    raw = data.get("vocab")
    if raw is not None and not isinstance(raw, list):
        raise llm.LlmError(
            f"vocab 应为数组，收到了 {type(raw).__name__}",
            code="llm_bad_json",
            status=502,
        )


def _meta(cfg, outline_data: dict, answers: dict) -> dict[str, Any]:
    """补齐模型没写的元信息：slug / kind / 话题名 / 语法术语。

    `kind` 由**配置**决定：场景在 `field_visit.applies_to` 里就是实地稿，否则圆桌稿。
    以前这里是 `scenario in ("", "table")`，场地类型写死在服务端 —— 加一个新场地
    （比如「市集」独立成一类）还得回来改 Python。

    `grammar` 只收模型自己写的目标语言术语。配置里的语法点标签是中文，写进题库会
    被「题库应为纯目标语言」那条闸门拦下 —— 那条闸门是对的，中文标签属于简报层，
    不属于题库层。"""
    raw_meta = outline_data.get("meta")
    meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    topics = [str(t) for t in (answers.get("topics") or []) if str(t).strip()]
    topic = str(meta.get("topic_label") or "").strip()
    if not topic:
        topic = topics[0] if topics else "corner"
    raw_grammar = meta.get("grammar")
    if isinstance(raw_grammar, str):
        # 模型偶尔把数组写成单个字符串：包成单元素，别让 list("subjonctif") 拆成字母。
        raw_grammar = [raw_grammar]
    grammar = (
        [str(g).strip() for g in raw_grammar if str(g).strip()]
        if isinstance(raw_grammar, list)
        else []
    )
    # 模型只有声明 drill（题目不分段）时才作数；场地形状由配置决定。
    model_kind = str(meta.get("kind") or "").strip()
    kind = "drill" if model_kind == "drill" else prompt_mod.scene_kind(cfg, answers)
    return {
        "slug": str(meta.get("slug") or "").strip() or slugify(topic),
        "kind": kind,
        "topic_label": topic,
        "title": str(meta.get("title") or "").strip() or topic,
        "grammar": grammar,
    }


def _outline_prompt(cfg, answers: dict, structure: dict, profile) -> prompt_mod.Prompt:
    """在共享模板后面补一句 meta 要求。

    模板本身是两门语言共用的（也同步进技能包），不往里塞只有 Web 端才需要的字段；
    这里用 `replace` 追加，既不动真源，也不会让技能包的提示词跟着变。"""
    base = prompt_mod.outline(cfg, answers, structure=structure)
    language = str(
        (getattr(profile, "labels", None) or {}).get("language") or "目标语言"
    )
    extra = (
        "\n\n另外在同一个 JSON 顶层加一个 meta："
        f'{{"topic_label": "本场话题（{language}）", '
        f'"title": "脚本标题（{language}）", '
        f'"grammar": ["本场主要语法点，用{language}的术语写"]}}。'
    )
    return dataclasses.replace(base, user=base.user + extra)


def outline_prompt(
    cfg,
    answers: dict,
    *,
    structure: dict | None = None,
    profile=None,
) -> prompt_mod.Prompt:
    """生成实际用于生成的 outline 提示词（基础模板 + Web 端追加的 meta 要求）。

    `/api/prompt` 的 outline 段与 `/api/generate` 必须用同一份：否则外部客户端按
    `/api/prompt` 拼草稿会缺 meta 指令，与生成端形状对不上。"""
    profile = profile or render_mod.current()
    structure = structure or render_mod.structure_of(profile)
    return _outline_prompt(cfg, answers, structure, profile)


def generate_draft(
    cfg,
    answers: dict,
    *,
    profile=None,
    temperature: float = 0.8,
    settings: llm.LlmSettings | None = None,
    deadline_seconds: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成一份草稿。返回 `(draft, info)`；`info` 带模型名与各段题数。

    `settings` 是使用者随请求带来的 BYOK 配置；不给就用部署环境里那份。
    `deadline_seconds` 是整条链路的总预算，默认取 `FANCHOR_LLM_DEADLINE`（240 s）。"""
    active = settings or llm.settings()
    if active is None:
        raise llm.LlmError(
            "未配置模型通道：在页面里填自己的 Key，或由部署者设置 "
            "FANCHOR_LLM_BASE_URL / API_KEY / MODEL",
            code="llm_unavailable",
            status=503,
        )
    budget = _deadline_budget() if deadline_seconds is None else deadline_seconds
    deadline = time.monotonic() + budget

    structure = render_mod.structure_of(profile)
    total = int(structure.get("corner_total") or 30)
    parts_n, fixed_sizes = draft_shape(cfg, answers, structure)
    field = fixed_sizes is not None
    unit = "个站点" if field else "个部分"

    def check_outline(data: dict[str, Any]) -> None:
        """骨架不合格要走 `_ask` 的重试，所以校验必须作为回调传进去。"""
        _outline_parts(data, parts_n, unit=unit)
        _outline_shape(data)

    outline_data = _ask(
        _outline_prompt(cfg, answers, structure, profile),
        temperature=temperature,
        settings=active,
        byok=settings is not None,
        deadline=deadline,
        check=check_outline,
    )
    # 已经过校验（纯函数，不会再失败），这里只是取回清洗后的列表。
    declared = _outline_parts(outline_data, parts_n, unit=unit)
    sizes = fixed_sizes or part_sizes(total, len(declared))

    parts: list[dict[str, Any]] = []
    previous: list[str] = []
    ice = (outline_data.get("host") or {}).get("brise_glace") or outline_data.get(
        "brise_glace"
    )
    if isinstance(ice, dict) and ice.get("text"):
        previous.append(str(ice["text"]))

    for index, count in enumerate(sizes, start=1):
        part_prompt = prompt_mod.part(
            cfg, answers, outline_data, index, count, previous=previous
        )

        def check_questions(data: dict[str, Any], *, index: int = index) -> None:
            """某一部分一道题都没有（或 questions 不是数组）：现在就重试，
            别等五段全生成完再整份作废。"""
            _check_questions(data, index)

        data = _ask(
            part_prompt,
            temperature=temperature,
            settings=active,
            byok=settings is not None,
            deadline=deadline,
            check=check_questions,
        )
        questions = [q for q in (data.get("questions") or []) if isinstance(q, dict)]
        entry = declared[index - 1]
        parts.append(
            {
                "label": str(entry.get("label") or f"Part {index}"),
                "intro": str(entry.get("intro") or ""),
                "questions": questions,
            }
        )
        previous.extend(str(q.get("text") or "") for q in questions)

    vocab_data = _ask(
        prompt_mod.vocab(cfg, answers, outline_data),
        temperature=0.7,
        settings=active,
        byok=settings is not None,
        deadline=deadline,
        check=_check_vocab,
    )
    draft = prompt_mod.assemble(
        outline_data, parts, list(vocab_data.get("vocab") or [])
    )
    draft["meta"] = _meta(cfg, outline_data, answers)
    if draft["meta"]["kind"] == "drill":
        # drill 不分段（见 draft 契约）：把逐部分生成的题合并到顶层，parts 清空。
        # 不合并的话 `validate` 会判「drill 的顶层 questions 为空」，整次生成白跑。
        draft["questions"] = [q for part in draft["parts"] for q in part["questions"]]
        draft["parts"] = []
    # 交出去的草稿与 md / bank 用同一份收敛后的文本（空白折叠、`·` 替换）：
    # 否则 `/api/generate` 返回的 draft 仍带换行，与同一响应里的 md 对不上。
    draft = normalize(draft)
    return draft, {
        "model": active.model,
        "parts": [len(p["questions"]) for p in parts],
        "vocab": len(draft.get("vocab") or []),
    }
