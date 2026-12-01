"""三段式生成：简报 → 骨架 → 逐部分题目 → 生词表，最后拼成一份草稿。

为什么分三段而不是一次生成
    30 题加提示词一次写完，输出容易在中途被截断；一处不合格还得整篇重来。分段之后
    重试只发生在坏掉的那一段，等待与成本都小得多。`engine/prompt.py` 里的三段模板
    就是为这个分工写的，这里只负责按顺序调用、收拢结果、补上模型没给的元信息。

模型只出内容，不出排版
    这里产出的仍是 `data/draft.schema.v2.json` 形状的草稿；题号、计数、等级前缀、
    时间表与 Markdown 全部交给 `engine/render.py` 推导。所以「模型写歪了」只会变成
    字段级错误，不会变成一份打不开的稿子。
"""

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
from engine.draft import slugify

from . import llm

__all__ = ["generate_draft", "part_sizes"]

# 每段最多问两次：第一次失败时把坏输出和错误原因回传，第二次仍失败就放弃。
# 「一次」指一次 `_ask`；上游不认 response_format 时它还会再发一次请求，所以最坏
# 每段会打 4 次上游（总时限会兜住）。再多就是拿额度换运气，用户等的是能用的稿子。
ATTEMPTS = 2

# 只有「模型把内容写歪了」值得重问一次。通道类错误（Key 无效、连不上、超时、
# 上游 5xx）换一次请求也是同一个结果，重试只是让用户多等一倍（超时最长 180 s，
# 翻倍就是 6 分钟）并多烧一次额度 —— 所以直接抛。
RETRYABLE = frozenset({"llm_bad_json", "llm_truncated", "llm_empty", "llm_bad_outline"})

# 整次生成的总时限。一次生成是 5–6 次连续上游调用，单次 180 s 乘起来能到半小时，
# 而浏览器里那个人等不了那么久（也分不清「慢」和「卡死」）。超预算就抛
# `llm_timeout`，前端能明确说「这次太慢了」，而不是一直转圈。
ENV_DEADLINE = "FANCHOR_LLM_DEADLINE"
DEFAULT_DEADLINE = 240.0


def _deadline_budget() -> float:
    try:
        value = float(os.environ.get(ENV_DEADLINE, DEFAULT_DEADLINE))
    except ValueError:
        return DEFAULT_DEADLINE
    return value if value > 0 else DEFAULT_DEADLINE


def part_sizes(total: int, parts: int) -> list[int]:
    """把总题数摊到各部分：留 1 道破冰，余数从前往后各加一。"""
    parts = max(1, parts)
    body = max(total - 1, parts)
    base, rem = divmod(body, parts)
    return [base + (1 if i < rem else 0) for i in range(parts)]


def _clamp_timeout(
    settings: llm.LlmSettings | None, deadline: float | None
) -> llm.LlmSettings | None:
    """把单次超时钳到剩余预算内。

    不钳的话「每次都刚好没超时、合起来跑了半小时」这件事一点都不会被挡住：
    单次超时只管一次请求，管不到整条链路。
    """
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
    deadline: float | None = None,
    check: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """发一段提示词并解析 JSON；坏输出回传一次，仍坏就抛。

    `check` 是内容校验（目前用在骨架上）：不合格的同样进重试，把坏输出与原因一起
    回传。拦在骨架阶段比让 30 道题跑完再 422 便宜得多 —— 那是四五次白烧的调用。

    `deadline` 是 `time.monotonic()` 的绝对时刻，每次调用前按剩余预算钳制单次超时。
    """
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


def _outline_parts(data: dict[str, Any], parts_n: int) -> list[dict[str, Any]]:
    """校验骨架的 `parts`，返回可用的部分列表（纯函数，不合格就抛）。

    「字符串数组」是模型最常见的走样：`"parts": ["Intro", "Body", "Close"]`。
    以前这里直接 `(declared[i] or {}).get(...)`，`str.get` 一炸就是 500，前端只看到
    「请求失败」而拿不到任何可重试的信号。段数也要在这里对：契约要求正好
    `corner_parts` 段，少了等 30 题全生成完才在 `/api/render` 拦下来。
    """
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
            f"骨架应有 {parts_n} 个部分，收到 {len(raw)} 个",
            code="llm_bad_outline",
            status=502,
        )
    return [item for item in raw if isinstance(item, dict)]


def _meta(cfg, outline_data: dict, answers: dict) -> dict[str, Any]:
    """补齐模型没写的元信息：slug / kind / 话题名 / 语法术语。

    `kind` 由**配置**决定：场景在 `field_visit.applies_to` 里就是实地稿，否则圆桌稿。
    以前这里是 `scenario in ("", "table")`，场地类型写死在服务端 —— 加一个新场地
    （比如「市集」独立成一类）还得回来改 Python。

    `grammar` 只收模型自己写的目标语言术语。配置里的语法点标签是中文，写进题库会
    被「题库应为纯目标语言」那条闸门拦下 —— 那条闸门是对的，中文标签属于简报层，
    不属于题库层。
    """
    meta = dict(outline_data.get("meta") or {})
    topics = [str(t) for t in (answers.get("topics") or []) if str(t).strip()]
    topic = str(meta.get("topic_label") or "").strip()
    if not topic:
        topic = topics[0] if topics else "corner"
    grammar = [str(g).strip() for g in (meta.get("grammar") or []) if str(g).strip()]
    scenario = str((answers.get("scenario") or [""])[0])
    is_field = bool(scenario) and cfg.is_field_scenario(scenario)
    return {
        "slug": str(meta.get("slug") or "").strip() or slugify(topic),
        "kind": str(meta.get("kind") or "").strip()
        or ("field_script" if is_field else "corner_script"),
        "topic_label": topic,
        "title": str(meta.get("title") or "").strip() or topic,
        "grammar": grammar,
    }


def _outline_prompt(cfg, answers: dict, structure: dict, profile) -> prompt_mod.Prompt:
    """在共享模板后面补一句 meta 要求。

    模板本身是两门语言共用的（也同步进技能包），不往里塞只有 Web 端才需要的字段；
    这里用 `replace` 追加，既不动真源，也不会让技能包的提示词跟着变。
    """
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
    `/api/prompt` 拼草稿会缺 meta 指令，与生成端形状对不上。
    """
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
    `deadline_seconds` 是整条链路的总预算，默认取 `FANCHOR_LLM_DEADLINE`（240 s）。
    """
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
    parts_n = int(structure.get("corner_parts") or 3)

    def check_outline(data: dict[str, Any]) -> None:
        """骨架不合格要走 `_ask` 的重试，所以校验必须作为回调传进去。"""
        _outline_parts(data, parts_n)

    outline_data = _ask(
        _outline_prompt(cfg, answers, structure, profile),
        temperature=temperature,
        settings=active,
        deadline=deadline,
        check=check_outline,
    )
    # 已经过校验（纯函数，不会再失败），这里只是取回清洗后的列表。
    declared = _outline_parts(outline_data, parts_n)
    sizes = part_sizes(total, len(declared))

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
        data = _ask(
            part_prompt, temperature=temperature, settings=active, deadline=deadline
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
        deadline=deadline,
    )
    draft = prompt_mod.assemble(
        outline_data, parts, list(vocab_data.get("vocab") or [])
    )
    draft["meta"] = _meta(cfg, outline_data, answers)
    return draft, {
        "model": active.model,
        "parts": [len(p["questions"]) for p in parts],
        "vocab": len(draft.get("vocab") or []),
    }
