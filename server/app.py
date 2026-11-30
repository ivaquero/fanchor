"""anchor Web 服务：intake 题单 + 简报 + 生成 + 渲染 + 历史。

服务端**无状态**：不存会话、不写记忆；记忆由前端带来，重启也不丢数据。唯一落盘的是
历史记录（`server/store.py`）与登录用的签名密钥（`server/auth.py`）。

访问控制是团队邀请码：一个码换一枚签名 cookie，`/api/**` 默认都要带。没有第三方登录、
没有用户表 —— 十来个人的内部工具，这层够用，也不引入云端依赖。

模型调用是可选的：配置了 `ANCHOR_LLM_*` 环境变量就走 `/api/generate` 真生成，
没配置就返回 503，前端明确提示并允许退回 `/api/mock` 的样例稿。Key 不落盘、
不进前端，只从进程环境读。

发布约束（WorkBuddy Sites）：单端口、监听 `$PORT`、静态文件同进程托管。
"""

from __future__ import annotations

import re
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request  # ty: ignore[import-not-found]
from fastapi.responses import (  # ty: ignore[import-not-found]
    FileResponse,
    JSONResponse,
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
    auth,
    generate as generate_mod,
    llm,
    store,
)

ROOT = Path(__file__).resolve().parent.parent
# 前端源码在 web/src（Vite 入口是 web/index.html），这里只托管构建产物。
# 产物入库，所以部署沙箱不需要 Node；改前端必须 `pnpm build`，闸门会拦「没重新构建」。
DIST = ROOT / "web" / "dist"
DATA = ROOT / "data"

# 不需要登录就能访问的路径：探活、会话查询、登录本身。
PUBLIC_PATHS = frozenset({"/healthz", "/api/session", "/api/login", "/api/logout"})

# 邀请码尝试限流：同一来源 10 分钟内错 10 次就先关一会儿门。
FAIL_LIMIT = 10
FAIL_WINDOW = 600.0
_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()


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


class GenerateIn(BaseModel):
    """真生成：服务端拿简报跑三段提示词，模型只出草稿，渲染仍在服务端。"""

    lang: str
    answers: dict[str, list[str]] = Field(default_factory=dict)
    temperature: float = Field(default=0.8, ge=0.0, le=1.5)


class PdfIn(BaseModel):
    lang: str
    md: str
    filename: str | None = None


class LoginIn(BaseModel):
    code: str
    name: str = ""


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


def _client_ip(request: Request) -> str:
    """反代后真实来源在 `X-Forwarded-For` 的第一段。"""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or "?"
    return request.client.host if request.client else "?"


def _too_many(ip: str) -> bool:
    now = time.monotonic()
    with _fail_lock:
        hits = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = hits
        return len(hits) >= FAIL_LIMIT


def _note_fail(ip: str) -> None:
    with _fail_lock:
        _fails.setdefault(ip, []).append(time.monotonic())


def _clear_fails(ip: str) -> None:
    with _fail_lock:
        _fails.pop(ip, None)


def _clean_name(raw: str) -> str:
    """昵称只做展示与署名：去掉控制字符，压成一行，最长 24 字。"""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:24] or "团队成员"


def _is_https(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "")
    if proto:
        return proto.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def _member(request: Request) -> str:
    return str(getattr(request.state, "member", "") or "")


app = FastAPI(title="anchor", version=__version__, docs_url="/api/docs")


@app.middleware("http")
async def require_session(request: Request, call_next):
    """`/api/**` 默认要登录；没配邀请码时直接 503，绝不默认放行。"""
    path = request.url.path
    if path.startswith("/api/") and path not in PUBLIC_PATHS:
        team = auth.load_team()
        if team is None:
            return JSONResponse(
                {
                    "detail": "服务端还没有配置团队邀请码："
                    "设置 ANCHOR_TEAM_CODES，或放一份 data/team-codes.json"
                },
                status_code=503,
            )
        name = team.verify(request.cookies.get(auth.COOKIE, ""))
        if not name:
            return JSONResponse(
                {"detail": "未登录，或会话已过期", "code": "unauthenticated"},
                status_code=401,
            )
        request.state.member = name
    return await call_next(request)


@app.get("/api/session")
def session(request: Request) -> dict[str, Any]:
    team = auth.load_team()
    name = team.verify(request.cookies.get(auth.COOKIE, "")) if team else None
    return {
        "team": team is not None,
        "authenticated": bool(name),
        "member": name or "",
        "ttl": auth.SESSION_TTL,
    }


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
    team = auth.load_team()
    if team is None:
        raise HTTPException(
            503,
            "服务端还没有配置团队邀请码（ANCHOR_TEAM_CODES 或 data/team-codes.json）",
        )
    ip = _client_ip(request)
    if _too_many(ip):
        raise HTTPException(429, "尝试次数过多，请过几分钟再试")
    if not team.matches(body.code):
        _note_fail(ip)
        raise HTTPException(401, "邀请码不对")
    _clear_fails(ip)
    name = _clean_name(body.name)
    response.set_cookie(
        auth.COOKIE,
        team.issue(name),
        max_age=auth.SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )
    return {"member": name, "ttl": auth.SESSION_TTL}


@app.post("/api/logout")
def logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


@app.get("/api/history")
def history_list(limit: int = 60) -> dict[str, Any]:
    """团队共享的生成记录，按时间倒序；正文不含在列表里。"""
    runs = store.list_runs(limit=limit)
    return {"runs": runs, "total": len(runs)}


@app.post("/api/history")
def history_save(body: HistoryIn, request: Request) -> dict[str, Any]:
    _profile(body.lang)
    if not body.md.strip():
        raise HTTPException(400, "空脚本不入库")
    if len(body.md) > 200_000:
        raise HTTPException(413, "脚本过长，超出记录上限")
    head = next(
        (line[2:].strip() for line in body.md.splitlines() if line.startswith("# ")), ""
    )
    return store.save(
        member=_member(request),
        lang=body.lang,
        md=body.md,
        stats=body.stats,
        answers=body.answers,
        title=body.title or head or "主持脚本",
        slug=body.slug,
        mock=body.mock,
    )


@app.get("/api/history/{run_id}")
def history_get(run_id: str) -> dict[str, Any]:
    found = store.get(run_id)
    if found is None:
        raise HTTPException(404, "记录不存在")
    return found


@app.delete("/api/history/{run_id}")
def history_delete(run_id: str, request: Request) -> dict[str, Any]:
    found = store.get(run_id)
    if found is None:
        raise HTTPException(404, "记录不存在")
    if found["member"] != _member(request):
        raise HTTPException(403, "只能删除自己保存的记录")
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
    """前端据此决定按钮文案：没配模型通道时不假装能生成。"""
    cfg = llm.settings()
    return {
        "llm": cfg is not None,
        "model": cfg.model if cfg else "",
        "mock": True,
    }


@app.post("/api/generate")
def generate_script(body: GenerateIn) -> dict[str, Any]:
    """简报 → 模型草稿 → 题库 + Markdown。模型只出内容，排版全部由渲染器推导。"""
    profile = _profile(body.lang)
    try:
        with use(profile):
            cfg = load_config()
            if not body.answers:
                raise HTTPException(409, "intake 尚未完成：没有可用的答题参数")
            draft, info = generate_mod.generate_draft(
                cfg, body.answers, profile=profile, temperature=body.temperature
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
    page = DIST / "index.html"
    if not page.is_file():
        raise HTTPException(
            503,
            {
                "code": "frontend_missing",
                "message": "前端还没构建：在仓库根目录跑 `pnpm install && pnpm build`",
            },
        )
    return FileResponse(page)


# Vite 产物固定落在 /assets/ 下（文件名带内容哈希，可以长缓存）。
if (DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")
