"""anchor Web 服务：intake 题单 + 简报 + 产物渲染。

服务端只做**纯计算**：不存会话、不写记忆、不调用大模型。记忆由前端带来，
生成结果由前端保存；这样同一个进程可以同时服务多门语言，重启也不丢数据。

发布约束（WorkBuddy Sites）：单端口、监听 `$PORT`、静态文件同进程托管。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from anchor_engine import __version__  # noqa: E402
from anchor_engine.corner_config import ConfigError, SkillMemory, load_config  # noqa: E402
from anchor_engine.corner_skill import SkillSession  # noqa: E402
from anchor_engine.profile import Profile, load_profile, use  # noqa: E402

WEB = ROOT / "server" / "web"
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


app = FastAPI(title="anchor", version=__version__, docs_url="/api/docs")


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


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")
