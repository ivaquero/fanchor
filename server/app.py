"""fanchor Web 服务：intake 题单 + 简报 + 生成 + 渲染 + PDF。

服务端**纯计算、零存储**：不存会话、不写记忆、不留历史。答题状态由前端每次带来，
生成好的脚本存在浏览器的 IndexedDB 里（`web/history.js`），所以重新发布、
换沙箱都不会丢数据，也不会多出任何需要备份的东西。服务端不认识人，没有 uid，
也没有会话表。

模型调用是 **BYOK**：使用者把自己的 Key 随生成请求带上来，转手发给模型服务，
不存、不记、不落盘（`server/llm.py`）。部署者也可以用 `FANCHOR_LLM_*` 提供一条
站方通道，两者并存，前端会标明当前用的是哪一种。

发布约束（WorkBuddy Sites）：单端口、监听 `$PORT`、静态文件同进程托管。"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request  # ty: ignore[import-not-found]
from fastapi.exceptions import RequestValidationError  # ty: ignore[import-not-found]
from fastapi.responses import (  # ty: ignore[import-not-found]
    FileResponse,
    JSONResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles  # ty: ignore[import-not-found]
from pydantic import BaseModel, Field, field_validator  # ty: ignore[import-not-found]

from engine import (
    __version__,
    prompt as prompt_mod,
    render as render_mod,
    sample as sample_mod,
)
from engine.corner_config import (
    RANDOM_SENTINEL,
    ConfigError,
    SkillMemory,
    load_config,
)
from engine.corner_pdf import PdfError, PdfUnavailable, render_pdf_text
from engine.corner_skill import SkillSession
from engine.draft import DraftError
from engine.profile import Profile, load_profile, use

from . import (
    generate as generate_mod,
    llm,
)

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger("fanchor.server")
# 前端源码直接托管：web/index.html 引用 /app.js 与 /style.css。
# **不走构建**：发布工具上传时会排除构建产物（dist/ 之类），产物在沙箱里根本到不了，
# 之前用 Vite 出 dist 就是因此线上打不开。改了前端保存即生效，不需要构建步骤。
WEB = ROOT / "web"
DATA = ROOT / "data"


def _profiles() -> dict[str, Profile]:
    out: dict[str, Profile] = {}
    for path in sorted(DATA.glob("*/profile.json")):
        profile = load_profile(path)
        out[profile.lang] = profile
    if not out:
        raise RuntimeError(f"data/ 下没有语言档案：{DATA}")
    return out


PROFILES = _profiles()


def _profile(lang: str) -> Profile:
    try:
        return PROFILES[lang]
    except KeyError:
        raise HTTPException(
            404, f"未知语言 {lang!r}；可用 {sorted(PROFILES)}"
        ) from None


class LangIn(BaseModel):
    """所有端点共用的最小请求体：只要一个语言码。"""

    lang: str


class IntakeIn(LangIn):
    """带「已收集答案」的请求体基类。

    这些端点的字段几乎一样，以前各写一遍 `lang` + `answers`：加一条约束（比如答案
    条数上限）要改六处，漏一处就是一个没加限制的入口。"""

    answers: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("answers")
    @classmethod
    def reject_random_sentinel(
        cls, value: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        """`answers` 里不许带未展开的随机哨兵 `__random__`。

        哨兵的含义是「交给我从题库抽一个」，只有带题库上下文的
        `SkillSession.submit()`（`/api/answer` 的 `submits`）能兑现它。其余端点
        把 `answers` 原样交给引擎：`check_choices` 视哨兵为合法值，
        `resolve_answers` 查不到标签就原样回退 —— 简报 / md / 提示词里会直接印出
        字面量 `__random__`（实测）。"""
        for key, picks in value.items():
            if RANDOM_SENTINEL in picks:
                raise ValueError(
                    f"{key} 含未展开的随机哨兵 {RANDOM_SENTINEL!r}；"
                    "随机话题要先经 /api/answer 的 submits 提交展开"
                )
        return value


class StateIn(IntakeIn):
    """intake 类请求：答案之外再带一份注入记忆（Web 端不落盘，见 `Profile`）。"""

    memory: dict[str, Any] | None = None


class SubmitIn(BaseModel):
    key: str
    choices: list[str] = Field(default_factory=list)
    replace: bool = False


class AnswerIn(StateIn):
    """一次提交：同屏的多道题按顺序落 state，`submits` 为空时只取下一轮题。"""

    submits: list[SubmitIn] = Field(default_factory=list)


class PromptIn(IntakeIn):
    """取一段生成提示词。`stage` 决定要哪一段，其余字段按 stage 取用。"""

    stage: Literal["outline", "part", "vocab"] = "outline"
    outline: dict[str, Any] | None = None
    index: int = 1
    count: int = 10
    previous: list[str] = Field(default_factory=list)


class DraftIn(IntakeIn):
    """渲染：草稿进，题库与 Markdown 出。"""

    draft: dict[str, Any]


class MockIn(IntakeIn):
    pass


class LlmIn(BaseModel):
    """使用者自带的模型通道（BYOK）。只活在这一个请求里，不写盘、不进日志。"""

    base_url: str
    api_key: str = Field(repr=False)
    model: str


class GenerateIn(IntakeIn):
    """真生成：服务端跑三段提示词，模型只出草稿，渲染仍在服务端。

    `llm` 缺省时回落到部署环境里的站方通道；两者都没有就 503。"""

    temperature: float = Field(default=0.8, ge=0.0, le=1.5)
    llm: LlmIn | None = None


# 真实稿件 20–60 KB；2 MB 的 md 会放大成约 50 MB 的 PDF、编译 12 秒（实测）。
# 单独设上限，别让 PDF 端点变成「2 MB 换 50 MB 内存 + 12 秒 CPU」的放大器。
# 长度在 `pdf()` 里显式检查（不是 Pydantic `Field(max_length=…)`）：那样回的是校验
# 错误列表，前端 `savePdf` 只认 `detail.message` / `detail.hint`，只会显示
# 「PDF 生成失败（422）」；显式检查才能给中文原因与 `code`。
PDF_MD_MAX_CHARS = 600_000


class PdfIn(LangIn):
    md: str
    filename: str | None = None


class SessionOut(BaseModel):
    answers: dict[str, list[str]]
    memory: dict[str, Any]
    payload: list[dict[str, Any]]
    done: bool
    progress: dict[str, Any]


def _session(profile: Profile, answers: dict, memory: dict | None) -> SkillSession:
    """按语言档案构造会话。

    这里自己 `use(profile)`，不依赖调用方已经在上下文里：`load_config()` 读的是
    「当前档案」的那份配置，漏一层上下文就是拿 A 语言的答案去配 B 语言的选项 ——
    参数写着 profile、实际却不看它，比没有参数更容易骗人。"""
    with use(profile):
        cfg = load_config()
    return SkillSession(
        config=cfg,
        answers={k: list(v) for k, v in answers.items()},
        memory=SkillMemory.from_dict(memory) if memory else SkillMemory(),
        persist_memory=False,
    )


def _progress(cfg, answers: dict) -> dict[str, Any]:
    """给前端进度条用的轻量摘要，不参与判定。"""
    pairs = (
        ("scenario", cfg.label_of_scenario),
        ("level", cfg.label_of_level),
        ("scale", cfg.label_of_scale),
    )
    out: dict[str, Any] = {}
    for key, label_of in pairs:
        values = answers.get(key) or []
        if values:
            try:
                out[key] = label_of(values[0])
            except ConfigError:
                out[key] = values[0]
    out["grammar"] = [
        cfg.label_of_grammar_any(g) for g in answers.get("grammar_primary", [])
    ]
    out["topics"] = answers.get("topics", [])
    return out


def _payload(session: SkillSession) -> list[dict[str, Any]]:
    return session.ask_next()


# 不挂 Swagger UI（`/api/docs`）：它默认从 cdn.jsdelivr.net 加载脚本与样式，而本站
# 的 CSP 是 `script-src 'self'` / `style-src 'self'`，页面只会是一片空白；为它放宽
# CSP 又等于让外链脚本能读到同源 localStorage 里的 Key。契约文档走 `/openapi.json`。
app = FastAPI(title="fanchor", version=__version__, docs_url=None)


@app.exception_handler(ConfigError)
def config_error(request: Request, exc: ConfigError) -> JSONResponse:
    """配置读不了或不合规 → 400，一处统一。

    以前每个端点各写一遍 `except ConfigError: raise HTTPException(400, str(exc))`，
    五份完全相同的代码；漏一个就是 500。配置错误是**数据问题**（题库缺字段、话题池
    与场景对不上），不是「服务器坏了」，所以固定 400 并原样带出提示 —— 那句话是写给
    维护者看的，比任何包装都好用。"""
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """请求体校验失败 → 422，但**不回显输入**。

    FastAPI 默认把出错的那个值放进 `input`：`llm` 缺 `model` 时 `input` 是**整个
    `llm` 对象**——使用者的 `api_key` 会原样回到响应体里（实测）；一条 1.5 MB 的
    类型错误也会把 1.5 MB 原样回显。这里只留位置与原因，形状与其余错误统一成
    `{"detail": {code, message, errors}}`，前端才能给出可读文案。"""
    errors: list[str] = []
    for err in exc.errors():
        # 请求体根本不是 JSON：`loc` 是 `("body", 字符偏移)`，不是字段路径。照字段
        # 错误拼出来是「1: JSON decode error」—— 那个 1 是第 1 个字符，不是题号也
        # 不是字段。这里直接给出解析器的话，offset 不往文案里带。
        if err.get("type") == "json_invalid":
            reason = str((err.get("ctx") or {}).get("error") or err.get("msg") or "")
            message = (
                f"请求体不是合法 JSON（{reason}）" if reason else "请求体不是合法 JSON"
            )
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "bad_request",
                        "message": message,
                        "errors": [message],
                    }
                },
            )
        loc = ".".join(str(part) for part in err.get("loc", ()) if part != "body")
        msg = str(err.get("msg") or "不合法")
        # Pydantic 给 `ValueError` 抛出的自定义校验器统一加这个前缀；位置已经在
        # `loc` 里，留着重读成「Value error」没有信息量。
        msg = msg.removeprefix("Value error, ")
        errors.append(f"{loc}: {msg}" if loc else msg)
    first = errors[0] if errors else "请求参数不合法"
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": "bad_request",
                "message": f"请求参数不合法（{first}）",
                "errors": errors,
            }
        },
    )


# 生成是 5–6 次连续上游调用，最坏要跑几分钟；而同步端点跑在 anyio 的线程池里
# （默认 40 个槽）。放任生成占满它，「答题 / 简报 / PDF」会跟着一起排队 ——
# 实测 45 个并发生成把一次 `/api/profiles` 从 25 ms 拖到 10 s。所以给生成单独开
# 一道闸：拿不到槽立刻 429（带 Retry-After），而不是让请求先在队列里烂掉。
def _env_int(name: str, default: int, *, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return min(max(value, low), high)


GEN_CONCURRENCY = _env_int("FANCHOR_LLM_CONCURRENCY", 3, low=1, high=16)
_GEN_SLOTS = threading.BoundedSemaphore(GEN_CONCURRENCY)
# 生成通常要几分钟；20 秒是「这轮差不多该跑完」的经验值。写成常量免得文案与响应头
# 各改各的（测试也按这个值断言）。
GEN_RETRY_AFTER_SECONDS = 20
# PDF 排版同理：typst 编译是 CPU 密集的同步调用，同样跑在 anyio 线程池里。不设闸
# 时几十个并发 `/api/pdf` 就能占满 40 个线程槽，把答题 / 简报一起拖住。
PDF_CONCURRENCY = _env_int("FANCHOR_PDF_CONCURRENCY", 2, low=1, high=8)
_PDF_SLOTS = threading.BoundedSemaphore(PDF_CONCURRENCY)


# 用户自带 Key 存在浏览器的 localStorage 里，站点里任何一处注入都等于 Key 被读走。
# 所以脚本只允许同源、禁内联：`script-src 'self'` 会连带禁掉 `onclick=` 这类内联处理
# （index.html 因此不再用内联 handler）。`blob:` 只给前端用 Blob 下载 md/pdf；
# CSP 不拦 CSSOM，app.js 里 `el.style.x = …` 照常可用。
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self' blob:; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data: blob:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """每个响应都带安全头（后加的外层，先于路由执行，最后写头）。

    非 `/api` 的资源另加 `Cache-Control: no-cache`：`StaticFiles` 默认不发缓存指令，
    浏览器会按启发式把旧 `style.css` / `app.js` 留在已打开的标签页里，重新发布后
    普通刷新看到的仍是上一版。`no-cache` 不是不缓存，而是每次都带 ETag 回源校验：
    没变就 304，变了立刻换新的。API 响应由前端显式调用，不需要这条。"""
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if not request.url.path.startswith("/api"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.exception_handler(Exception)
def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    """未捕获异常也带安全头，并且**留下栈**。

    Starlette 的 `ServerErrorMiddleware` 在安全头中间件**之外**生成 500，直接返回
    会丢掉 CSP / nosniff 等头。注册 `Exception` 处理器后，异常由内层
    `ExceptionMiddleware` 接住，响应会回穿安全头中间件，头才齐全。

    回给用户的只有「服务器内部错误」——细节可能含路径与配置，不能外带；但服务端
    必须留下完整栈，否则线上只有一屏 500、没有任何线索可查。"""
    logger.exception("未处理异常 %s %s", request.method, request.url.path, exc_info=exc)
    response = JSONResponse(status_code=500, content={"detail": "服务器内部错误"})
    response.headers.update(SECURITY_HEADERS)
    return response


# 请求体上限。Starlette 不设默认上限，`/api/pdf` 又是「整篇 Markdown 进内存 →
# 交给 typst 编译」：一份几十 MB 的 md 能把单个请求的内存与 CPU 全吃掉。
# 真实稿件在 20–60 KB 量级，2 MB 足够宽松，又能把误操作与恶意请求一起挡在解析之前。
# 端点另有更细的闸：`/api/generate` 走 `_GEN_SLOTS`，`/api/pdf` 走 `_PDF_SLOTS`
# 与 `PdfIn.md` 的 `PDF_MD_MAX_CHARS`。
MAX_BODY_BYTES = _env_int(
    "MAX_BODY_BYTES", 2 * 1024 * 1024, low=1024, high=16 * 1024 * 1024
)


def _too_large() -> JSONResponse:
    return JSONResponse(
        status_code=413,
        content={"detail": f"请求体超过 {MAX_BODY_BYTES // 1024} KB 上限"},
        headers=dict(SECURITY_HEADERS),
    )


@app.middleware("http")
async def body_limit(request: Request, call_next):
    """超限请求体立刻 413，不进任何端点。

    `Content-Length` 只是客户端自报的数（chunked 请求甚至没有这个头），所以边读流
    边计数：一超上限立刻返回，绝不先把整包攒进内存再比长度 —— 否则一个不带
    Content-Length 的大请求体就能把进程内存吃满。"""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return _too_large()
    if request.method in ("POST", "PUT", "PATCH"):
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in request.stream():
                total += len(chunk)
                if total > MAX_BODY_BYTES:
                    return _too_large()
                chunks.append(chunk)
        except Exception:  # noqa: BLE001 —— 读流失败按客户端错误处理
            return JSONResponse(
                status_code=400,
                content={"detail": "无法读取请求体"},
                headers=dict(SECURITY_HEADERS),
            )
        # 回填缓存，让端点里的 `await request.body()` 不必把流再读一遍。
        request._body = b"".join(chunks)
    return await call_next(request)


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {"ok": True, "version": __version__, "langs": sorted(PROFILES)}


@app.get("/api/profiles")
def profiles() -> list[dict[str, Any]]:
    out = []
    for lang, profile in PROFILES.items():
        with use(profile):
            cfg = load_config()
            out.append(
                {
                    "lang": lang,
                    "skill": profile.skill_name,
                    "name": cfg.meta.get("display_name", profile.skill_name),
                    "name_en": cfg.meta.get("display_name_en", ""),
                    "native": profile.labels.get("language", lang),
                    "exam": " / ".join(cfg.exam.get("levels", [])[:1]) or "",
                    "scenarios": [s.label for s in cfg.scenarios],
                }
            )
    return out


@app.post("/api/answer", response_model=SessionOut)
def answer(body: AnswerIn) -> SessionOut:
    profile = _profile(body.lang)
    with use(profile):
        session = _session(profile, body.answers, body.memory)
        for item in body.submits:
            session.submit(item.key, item.choices, replace=item.replace)
        payload = _payload(session)
        return SessionOut(
            answers=session.answers,
            memory=session.memory.to_dict() if session.memory else {},
            payload=payload,
            done=not payload,
            progress=_progress(session.config, session.answers),
        )


@app.post("/api/brief")
def brief(body: StateIn) -> dict[str, Any]:
    profile = _profile(body.lang)
    with use(profile):
        session = _session(profile, body.answers, body.memory)
        if not session.is_intake_done():
            raise HTTPException(409, "intake 尚未完成：还有题目没有回答")
        return {
            "brief": session.preview_brief(),
            "answers": session.answers,
            "progress": _progress(session.config, session.answers),
        }


@app.get("/api/draft/schema")
def draft_schema() -> dict[str, Any]:
    """草稿契约（**给外部客户端**：自建前端、curl、脚本工具）。

    本站前端从不调用它 —— 生成走 `/api/generate`，草稿由服务端自己组装。留着是因为
    这个契约本身就是公开 API 的一部分：想用自己的模型、自己的界面拼一份草稿，需要的
    就是这份 schema。改草稿形状时它会跟着 `engine/prompt.py` 一起变，不会单独漂移。"""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **prompt_mod.draft_schema(),
    }


@app.post("/api/prompt")
def make_prompt(body: PromptIn) -> dict[str, Any]:
    """取一段生成提示词（**给外部客户端**，本站前端不调用）。

    三段提示词是生成管线的真源，`/api/generate` 内部用的就是它们。这个端点把同一份
    内容暴露出去，外部客户端才能「用我的界面 + 我的模型」复用同一套契约。"""
    profile = _profile(body.lang)
    with use(profile):
        cfg = load_config()
        if body.stage == "part":
            prompt = prompt_mod.part(
                cfg,
                body.answers,
                body.outline or {},
                body.index,
                body.count,
                previous=body.previous,
            )
        elif body.stage == "vocab":
            prompt = prompt_mod.vocab(cfg, body.answers, body.outline or {})
        else:
            # 与 /api/generate 用同一份 outline 提示词（含 Web 端追加的 meta 要求），
            # 避免外部客户端按本端点拼草稿时缺 meta 指令。
            prompt = generate_mod.outline_prompt(cfg, body.answers, profile=profile)
        return asdict(prompt)


@app.post("/api/render")
def render(body: DraftIn) -> dict[str, Any]:
    profile = _profile(body.lang)
    with use(profile):
        cfg = load_config()
        try:
            out = render_mod.render_draft(
                body.draft, cfg, answers=body.answers, profile=profile
            )
        except DraftError as exc:
            raise HTTPException(
                422, {"code": "draft_invalid", "errors": exc.errors}
            ) from None
        except render_mod.RenderError as exc:
            raise HTTPException(
                422,
                {
                    "code": "render_failed",
                    "errors": exc.errors,
                    "warnings": exc.warnings,
                },
            ) from None
        return {
            "md": out.markdown,
            "bank": out.bank,
            "stats": out.stats,
            "warnings": out.warnings,
        }


@app.post("/api/mock")
def mock(body: MockIn) -> dict[str, Any]:
    """联调用：从已有题库反推草稿。响应里 `mock=true`，前端必须标出来。"""
    profile = _profile(body.lang)
    with use(profile):
        cfg = load_config()
        draft = sample_mod.mock_draft(cfg, body.answers, profile)
    if draft is None:
        # 样例只负责演示：所选场地没有对应题库时说清楚，不要拿别的场地的题顶上。
        raise HTTPException(
            404,
            {
                "code": "mock_unavailable",
                "message": "这个场地还没有样例题库；换一个场地，或填 Key 真正生成一次",
            },
        )
    source = (draft.get("_mock") or {}).get("source")
    draft.pop("_mock", None)
    return {"mock": True, "source": source, "draft": draft}


@app.get("/api/capabilities")
def capabilities() -> dict[str, Any]:
    """前端据此决定按钮文案：有没有站方通道、能不能自带 Key。"""
    cfg = llm.settings()
    return {
        "llm": cfg is not None,
        "model": cfg.model if cfg else "",
        "byok": True,
        "mock": True,
    }


def _llm_settings(body: GenerateIn) -> llm.LlmSettings | None:
    """请求里带了 Key 就用它（BYOK），否则返回 None 让 `generate` 回落到站方通道。"""
    given = body.llm
    if given is None:
        return None
    base = given.base_url.strip()
    key = given.api_key.strip()
    model = given.model.strip()
    if not (base and key and model):
        raise HTTPException(
            400,
            {
                "code": "llm_bad_request",
                "message": "自带 Key 模式下 base_url / api_key / model 三项都要填",
            },
        )
    # scheme 大小写不敏感：urlsplit 会把 HTTPS:// 规范化成 https，下游 check_base_url
    # 也按规范化后的 scheme 算端口。这里若按原样匹配，合法的 `HTTPS://…` 会被误拒。
    if not base.lower().startswith(("https://", "http://")):
        raise HTTPException(
            400,
            {
                "code": "llm_bad_base_url",
                "message": "base_url 要以 http:// 或 https:// 开头",
            },
        )
    # 这条地址由使用者给、由服务端去请求，等于一条出站通道：先挡住内网与环回。
    # 不合格会抛 LlmError(400)，由 `generate_script` 的统一分支转成 JSON。
    llm.check_base_url(base)
    return llm.LlmSettings(base_url=base, api_key=key, model=model)


def _run_generate(profile: Profile, body: GenerateIn) -> dict[str, Any]:
    """简报 → 模型草稿 → 题库 + Markdown。除 `ConfigError`（全局 400）外的失败在这里映射。"""
    try:
        # 放在 try 里：`_llm_settings` 会校验 base_url，它抛的 LlmError 也要走统一映射，
        # 而不是漏成 500。
        settings = _llm_settings(body)
        with use(profile):
            cfg = load_config()
            # 与 `/api/brief` 同一条门：答题没答完就生成，模型收到的简报会退化成
            # 「简报生成失败，请按已答参数自行判断」，几轮上游调用换回一份无场景、
            # 无语法点、无规模的稿子 —— 花的还是使用者自己的额度。
            target = _session(profile, body.answers, None)
            if not target.is_intake_done():
                raise HTTPException(409, "intake 尚未完成：还有题目没有回答")
            draft, info = generate_mod.generate_draft(
                cfg,
                body.answers,
                profile=profile,
                temperature=body.temperature,
                settings=settings,
            )
            out = render_mod.render_draft(
                draft, cfg, answers=body.answers, profile=profile
            )
            return {
                "draft": draft,
                "info": info,
                "md": out.markdown,
                "bank": out.bank,
                "stats": out.stats,
                "warnings": out.warnings,
            }
    except llm.LlmError as exc:
        raise HTTPException(
            exc.status, {"code": exc.code, "message": str(exc), **exc.detail}
        ) from None
    except DraftError as exc:
        raise HTTPException(
            422, {"code": "draft_invalid", "errors": exc.errors}
        ) from None
    except render_mod.RenderError as exc:
        raise HTTPException(
            422,
            {"code": "render_failed", "errors": exc.errors, "warnings": exc.warnings},
        ) from None


@app.post("/api/generate")
def generate_script(body: GenerateIn) -> dict[str, Any]:
    """简报 → 模型草稿 → 题库 + Markdown。模型只出内容，排版全部由渲染器推导。

    模型调用用请求里带来的 Key；没带才用部署环境那份。Key 只在这次请求的内存里。
    并发满了直接 429：排队比拒绝更糟 —— 用户看到的是「转圈」，线程池却已经被占住。"""
    profile = _profile(body.lang)
    if not _GEN_SLOTS.acquire(blocking=False):
        raise HTTPException(
            429,
            {
                "code": "llm_busy",
                "message": (
                    f"同时进行的生成已达上限（{GEN_CONCURRENCY} 个），"
                    "等手上这几份跑完再试"
                ),
            },
            headers={"Retry-After": str(GEN_RETRY_AFTER_SECONDS)},
        )
    try:
        return _run_generate(profile, body)
    finally:
        _GEN_SLOTS.release()


@app.post("/api/pdf")
def pdf(body: PdfIn) -> Response:
    profile = _profile(body.lang)
    if len(body.md) > PDF_MD_MAX_CHARS:
        raise HTTPException(
            413,
            {
                "code": "pdf_too_long",
                "message": (
                    f"稿件太长（{len(body.md)} 字符，上限 {PDF_MD_MAX_CHARS}）："
                    "30 题的正常脚本在 2–6 万字符"
                ),
                "hint": "确认没有把整段对话或多余的 Markdown 一起贴进来",
            },
        )
    if not _PDF_SLOTS.acquire(blocking=False):
        raise HTTPException(
            429,
            {
                "code": "pdf_busy",
                "message": (
                    f"同时进行的 PDF 排版已达上限（{PDF_CONCURRENCY} 个），"
                    "等手上这几份排完再试"
                ),
            },
            headers={"Retry-After": str(GEN_RETRY_AFTER_SECONDS)},
        )
    try:
        # 文件名只用来拼临时文件与 Content-Disposition：白名单字符之外压成连字符，
        # 再限长 80 并去掉首尾的点与横线 —— 超长名（>255 字节）在 Linux / Windows 都
        # 会让写文件抛 OSError，Windows 的 CON 等保留名同理。
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", body.filename or "script")
        name = name[:80].strip(".-") or "script"
        if not name.lower().endswith(".pdf"):
            name += ".pdf"
        with use(profile), tempfile.TemporaryDirectory(prefix="fanchor-pdf-") as tmp:
            try:
                out = render_pdf_text(
                    body.md,
                    Path(tmp) / name,
                    lang=profile.lang,
                    cwd=tmp,
                    stem=Path(name).stem,
                )
            except PdfUnavailable as exc:
                raise HTTPException(
                    503,
                    {
                        "code": "pdf_unavailable",
                        "message": str(exc),
                        "fallback": "print",
                        "hint": "可以先用浏览器打印为 PDF；Markdown 不受影响",
                    },
                ) from None
            except PdfError as exc:
                # 编译不过说明这份 md 有问题，不是「PDF 能力缺失」。报 503 会把人指去
                # 查环境（装 typst），而真正要改的是稿子。
                raise HTTPException(
                    422,
                    {
                        "code": "pdf_invalid",
                        "message": str(exc)[:240],
                        "hint": "检查这份 Markdown 的一级标题与表格结构",
                    },
                ) from None
            except OSError as exc:
                # 写中间文件失败（保留名 / 临时目录不可写）也按输入问题回 422，
                # 不让 OSError 冒成 500。
                raise HTTPException(
                    422,
                    {
                        "code": "pdf_invalid",
                        "message": f"PDF 排版失败：{exc.strerror or exc}"[:240],
                        "hint": "换一个简短的文件名再试",
                    },
                ) from None
            payload = out.read_bytes()
    finally:
        _PDF_SLOTS.release()
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{name}"'},
    )


@app.get("/")
def index() -> FileResponse:
    page = WEB / "index.html"
    if not page.is_file():
        raise HTTPException(
            503,
            {
                "code": "frontend_missing",
                "message": f"找不到前端入口：{page}",
            },
        )
    return FileResponse(page)


# 源码挂到根路径：index.html 与三个静态文件同在 web/ 下，路由在前面注册、优先命中。
app.mount("/", StaticFiles(directory=WEB), name="web")
