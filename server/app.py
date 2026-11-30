"""anchor Web 服务：intake 题单 + 简报 + 生成 + 渲染 + 历史。

服务端**无状态**：不存会话、不写记忆；记忆由前端带来，重启也不丢数据。唯一落盘的是
历史记录（`server/store.py`）。没有登录：身份是浏览器本地生成的随机 uid
（`server/identity.py`），请求带 `X-Anchor-Uid` 头，服务端只做字符串比对。

模型调用是 **BYOK**：使用者把自己的 Key 随生成请求带上来，转手发给模型服务，
不存、不记、不落盘（`server/llm.py`）。部署者也可以用 `ANCHOR_LLM_*` 提供一条
站方通道，两者并存，前端会标明当前用的是哪一种。

发布约束（WorkBuddy Sites）：单端口、监听 `$PORT`、静态文件同进程托管。
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request  # ty: ignore[import-not-found]
from fastapi.responses import (  # ty: ignore[import-not-found]
    FileResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles  # ty: ignore[import-not-found]
from pydantic import BaseModel, Field  # ty: ignore[import-not-found]

from engine import (
    __version__,
    prompt as prompt_mod,
    render as render_mod,
    sample as sample_mod,
)
from engine.corner_config import ConfigError, SkillMemory, load_config
from engine.corner_pdf import PdfError, render_pdf_text
from engine.corner_skill import SkillSession
from engine.draft import DraftError
from engine.profile import Profile, load_profile, use

from . import (
    generate as generate_mod,
    identity,
    llm,
    store,
)

ROOT = Path(__file__).resolve().parent.parent
# 前端源码直接托管：web/index.html 引用 /src/app.js 与 /src/style.css。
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


class SubmitIn(BaseModel):
    key: str
    choices: list[str] = Field(default_factory=list)
    replace: bool = False


class AnswerIn(BaseModel):
    """一次提交：同屏的多道题按顺序落 state，`submits` 为空时只取下一轮题。"""

    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)
    memory: dict[str, Any] | None = None
    submits: list[SubmitIn] = Field(default_factory=list)


class BriefIn(BaseModel):
    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)
    memory: dict[str, Any] | None = None


class PromptIn(BaseModel):
    """取一段生成提示词。`stage` 决定要哪一段，其余字段按 stage 取用。"""

    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)
    stage: Literal["outline", "part", "vocab"] = "outline"
    outline: dict[str, Any] | None = None
    index: int = 1
    count: int = 10
    previous: list[str] = Field(default_factory=list)


class DraftIn(BaseModel):
    """渲染：草稿进，题库与 Markdown 出。"""

    lang: str
    draft: dict[str, Any]
    answers: dict[str, list[str]] = Field(default_factory=dict)


class MockIn(BaseModel):
    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)


class LlmIn(BaseModel):
    """使用者自带的模型通道（BYOK）。只活在这一个请求里，不写盘、不进日志。"""

    base_url: str
    api_key: str = Field(repr=False)
    model: str


class GenerateIn(BaseModel):
    """真生成：服务端跑三段提示词，模型只出草稿，渲染仍在服务端。

    `llm` 缺省时回落到部署环境里的站方通道；两者都没有就 503。
    """

    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)
    temperature: float = Field(default=0.8, ge=0.0, le=1.5)
    llm: LlmIn | None = None


class PdfIn(BaseModel):
    lang: str
    md: str
    filename: str | None = None


class HistoryIn(BaseModel):
    """一条生成记录。正文由服务端渲染好之后原样存，回放时不重新渲染。"""

    lang: str
    md: str
    stats: dict[str, Any] = Field(default_factory=dict)
    answers: dict[str, list[str]] = Field(default_factory=dict)
    title: str = ""
    slug: str = ""
    mock: bool = False


class SessionOut(BaseModel):
    answers: dict[str, list[str]]
    memory: dict[str, Any]
    payload: list[dict[str, Any]]
    done: bool
    progress: dict[str, Any]


def _session(profile: Profile, answers: dict, memory: dict | None) -> SkillSession:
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


def _uid(request: Request) -> str:
    return str(getattr(request.state, "uid", "") or "")


app = FastAPI(title="anchor", version=__version__, docs_url="/api/docs")


@app.middleware("http")
async def attach_uid(request: Request, call_next):
    """把 `X-Anchor-Uid` 解析进 state。

    不设门槛：答题与渲染本来就不需要身份，只有历史记录才用得到。没有 uid 的请求
    照常服务，只是存不了、也读不到记录 —— 这比 401 更符合「链接即入口」的定位。
    """
    request.state.uid = identity.uid_of(request)
    return await call_next(request)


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
    """每个响应都带安全头（后加的外层，先于路由执行，最后写头）。"""
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


@app.get("/api/session")
def session(request: Request) -> dict[str, Any]:
    """给前端自查用：当前身份是谁、走的是不是自带 Key。"""
    uid = _uid(request)
    return {"uid": uid, "member": identity.short(uid), "byok": True}


@app.get("/api/history")
def history_list(request: Request, limit: int = 60) -> dict[str, Any]:
    """只列**本机**生成的记录，按时间倒序；正文不含在列表里。"""
    uid = _uid(request)
    if not uid:
        return {"runs": [], "total": 0}
    runs = store.list_runs(member=uid, limit=limit)
    return {"runs": runs, "total": len(runs)}


@app.post("/api/history")
def history_save(body: HistoryIn, request: Request) -> dict[str, Any]:
    uid = _uid(request)
    if not uid:
        raise HTTPException(400, "缺少本机身份：前端要带 X-Anchor-Uid 头")
    _profile(body.lang)
    if not body.md.strip():
        raise HTTPException(400, "空脚本不入库")
    if len(body.md) > 200_000:
        raise HTTPException(413, "脚本过长，超出记录上限")
    head = next(
        (line[2:].strip() for line in body.md.splitlines() if line.startswith("# ")), ""
    )
    return store.save(
        member=uid,
        lang=body.lang,
        md=body.md,
        stats=body.stats,
        answers=body.answers,
        title=body.title or head or "主持脚本",
        slug=body.slug,
        mock=body.mock,
    )


@app.get("/api/history/{run_id}")
def history_get(run_id: str, request: Request) -> dict[str, Any]:
    found = store.get(run_id)
    # 别人的记录一律当作不存在，不透露「有这条但你不能看」
    if found is None or found["member"] != _uid(request):
        raise HTTPException(404, "记录不存在")
    return found


@app.delete("/api/history/{run_id}")
def history_delete(run_id: str, request: Request) -> dict[str, Any]:
    found = store.get(run_id)
    if found is None or found["member"] != _uid(request):
        raise HTTPException(404, "记录不存在")
    store.delete(run_id)
    return {"ok": True}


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
                    "exam": " / ".join(cfg.exam.get("levels", [])[:1]) or "",
                    "scenarios": [s.label for s in cfg.scenarios],
                }
            )
    return out


@app.post("/api/answer", response_model=SessionOut)
def answer(body: AnswerIn) -> SessionOut:
    profile = _profile(body.lang)
    try:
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
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/brief")
def brief(body: BriefIn) -> dict[str, Any]:
    profile = _profile(body.lang)
    try:
        with use(profile):
            session = _session(profile, body.answers, body.memory)
            if not session.is_intake_done():
                raise HTTPException(409, "intake 尚未完成：还有题目没有回答")
            return {
                "brief": session.preview_brief(),
                "answers": session.answers,
                "progress": _progress(session.config, session.answers),
            }
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/draft/schema")
def draft_schema() -> dict[str, Any]:
    """草稿契约：前端拿它做结构化输出，也用它校验模型返回。"""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **prompt_mod.draft_schema(),
    }


@app.post("/api/prompt")
def make_prompt(body: PromptIn) -> dict[str, Any]:
    profile = _profile(body.lang)
    try:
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
                prompt = prompt_mod.outline(cfg, body.answers)
            return asdict(prompt)
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/render")
def render(body: DraftIn) -> dict[str, Any]:
    profile = _profile(body.lang)
    try:
        with use(profile):
            cfg = load_config()
            out = render_mod.render_draft(
                body.draft, cfg, answers=body.answers, profile=profile
            )
            return {
                "md": out.markdown,
                "bank": out.bank,
                "stats": out.stats,
                "warnings": out.warnings,
            }
    except DraftError as exc:
        raise HTTPException(
            422, {"code": "draft_invalid", "errors": exc.errors}
        ) from None
    except render_mod.RenderError as exc:
        raise HTTPException(
            422,
            {"code": "render_failed", "errors": exc.errors, "warnings": exc.warnings},
        ) from None
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/mock")
def mock(body: MockIn) -> dict[str, Any]:
    """联调用：从已有题库反推草稿。响应里 `mock=true`，前端必须标出来。"""
    profile = _profile(body.lang)
    with use(profile):
        cfg = load_config()
        draft = sample_mod.mock_draft(cfg, body.answers, profile)
    if draft is None:
        raise HTTPException(404, "该语言下没有可用题库，无法生成示例草稿")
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
            400, "自带 Key 模式下 base_url / api_key / model 三项都要填"
        )
    if not base.startswith(("https://", "http://")):
        raise HTTPException(400, "base_url 要以 http:// 或 https:// 开头")
    return llm.LlmSettings(base_url=base, api_key=key, model=model)


@app.post("/api/generate")
def generate_script(body: GenerateIn) -> dict[str, Any]:
    """简报 → 模型草稿 → 题库 + Markdown。模型只出内容，排版全部由渲染器推导。

    模型调用用请求里带来的 Key；没带才用部署环境那份。Key 只在这次请求的内存里。
    """
    profile = _profile(body.lang)
    settings = _llm_settings(body)
    try:
        with use(profile):
            cfg = load_config()
            if not body.answers:
                raise HTTPException(409, "intake 尚未完成：没有可用的答题参数")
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
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/pdf")
def pdf(body: PdfIn) -> Response:
    profile = _profile(body.lang)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", body.filename or "script")
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    with use(profile), tempfile.TemporaryDirectory(prefix="anchor-pdf-") as tmp:
        try:
            out = render_pdf_text(
                body.md,
                Path(tmp) / name,
                lang=profile.lang,
                cwd=tmp,
                stem=Path(name).stem,
            )
        except PdfError as exc:
            raise HTTPException(
                503,
                {
                    "code": "pdf_unavailable",
                    "message": str(exc),
                    "fallback": "print",
                    "hint": "可以先用浏览器打印为 PDF；Markdown 不受影响",
                },
            ) from None
        payload = out.read_bytes()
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


# 源码直接挂出来。目录名带 src 前缀，避免和将来可能出现的静态资源混淆。
app.mount("/src", StaticFiles(directory=WEB / "src"), name="src")
