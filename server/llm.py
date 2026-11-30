"""模型通道：OpenAI 兼容的 `/chat/completions`，流式取回全文。

谁付钱
    默认用**请求里带来的 Key**（BYOK）：用户在页面上填自己的 Key，随这一次生成请求
    传到服务端，转手发给模型服务后不保留、不记录、不落盘。这样额度算在使用者头上，
    谁用谁掏。服务端不存 Key 是硬约束：`LlmSettings.api_key` 在 `repr` 里被隐藏，
    也没有任何写文件的路径。

    环境变量 `ANCHOR_LLM_*` 仍然可用，作为站方通道（部署者买单）；它与 BYOK 并存，
    前端会明确显示当前用的是哪一种，不会把「站方的额度」说成「你的」。

为什么自己解析 SSE
    只用一个 POST，不需要额外 SDK 依赖；云端沙箱装得越少越稳。请求体固定带
    `stream: true`，再按 `data:` 帧累计 `delta.content`，`[DONE]` 收尾。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ENV_KEY",
    "ENV_MODEL",
    "LlmError",
    "LlmSettings",
    "chat",
    "extract_json",
    "settings",
]

ENV_BASE = "ANCHOR_LLM_BASE_URL"
ENV_KEY = "ANCHOR_LLM_API_KEY"
ENV_MODEL = "ANCHOR_LLM_MODEL"
ENV_TIMEOUT = "ANCHOR_LLM_TIMEOUT"
DEFAULT_TIMEOUT = 180.0

FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*|\s*```\s*$")


class LlmError(Exception):
    """模型通道不可用，或返回了不合格内容。

    `code` 是给前端的稳定分支键：`llm_unavailable` 表示根本没配通道（可以退回样例），
    `llm_bad_json` / `llm_truncated` 表示这次输出了坏内容（可以重试）。
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "llm_error",
        status: int = 502,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.detail = detail or {}


@dataclass(frozen=True)
class LlmSettings:
    base_url: str
    # repr 必须藏起来：一次 `print(settings)` 或异常回溯就会把 Key 写进日志。
    api_key: str = field(repr=False)
    model: str
    timeout: float = DEFAULT_TIMEOUT

    @property
    def endpoint(self) -> str:
        """补全到 `/chat/completions`；容忍写成带或不带 `/v1` 的 base。"""
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"


def settings() -> LlmSettings | None:
    """三项环境变量齐了才算有通道；缺一项就当作没配，而不是拿半套去请求。"""
    base = os.environ.get(ENV_BASE, "").strip()
    key = os.environ.get(ENV_KEY, "").strip()
    model = os.environ.get(ENV_MODEL, "").strip()
    if not (base and key and model):
        return None
    try:
        timeout = float(os.environ.get(ENV_TIMEOUT, DEFAULT_TIMEOUT))
    except ValueError:
        timeout = DEFAULT_TIMEOUT
    return LlmSettings(base_url=base, api_key=key, model=model, timeout=timeout)


def chat(
    system: str,
    user: str,
    *,
    temperature: float = 0.8,
    history: list[dict[str, str]] | None = None,
    settings_override: LlmSettings | None = None,
) -> str:
    """一轮对话，返回全文。`history` 是 system 之后、本条 user 之前的补充轮次。

    `settings_override` 就是使用者随请求带来的 BYOK 配置；不给才回落到环境变量。
    """
    cfg = settings_override or settings()
    if cfg is None:
        raise LlmError(
            "未配置模型通道：在页面里填自己的 Key，或由部署者设置 "
            "ANCHOR_LLM_BASE_URL / API_KEY / MODEL",
            code="llm_unavailable",
            status=503,
        )
    messages = [{"role": "system", "content": system}]
    messages += list(history or [])
    messages.append({"role": "user", "content": user})
    payload = {
        "model": cfg.model,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
    }
    request = urllib.request.Request(
        cfg.endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Authorization": f"Bearer {cfg.api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=cfg.timeout) as resp:
            return _collect(resp)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")[:400]
        finally:
            exc.close()  # 不关就留一个未关闭的响应对象（ResourceWarning）
        # 401/403 在使用者自带 Key 的场景里是高频错误（贴错、没余额、没权限），
        # 单独给一个 code，前端才能说「检查你的 Key」而不是「模型服务坏了」。
        auth = exc.code in (401, 403)
        raise LlmError(
            f"模型服务返回 {exc.code}：{_error_line(body)}",
            code="llm_auth" if auth else "llm_http_error",
            status=502,
            detail={"upstream_status": exc.code},
        ) from exc
    except urllib.error.URLError as exc:
        raise LlmError(
            f"连不上模型服务：{exc.reason}", code="llm_unreachable", status=502
        ) from exc
    except TimeoutError as exc:
        raise LlmError("模型响应超时", code="llm_timeout", status=504) from exc


def _collect(resp) -> str:
    """逐帧累计 `delta.content`；`reasoning_content` 不进正文。"""
    parts: list[str] = []
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in chunk.get("choices") or []:
            text = (choice.get("delta") or {}).get("content")
            if text:
                parts.append(str(text))
    out = "".join(parts).strip()
    if not out:
        raise LlmError("模型没有返回内容", code="llm_empty", status=502)
    return out


def _error_line(body: str) -> str:
    """上游错误体通常是 JSON；取 message，取不到就给一段原文。"""
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body.strip() or "（无错误信息）"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    return body.strip()


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出里取出第一个完整的 JSON 对象。

    容忍三种常见脏输出：包了 ```json 围栏、前后有解释性文字、末尾被截断。
    用括号配对而不是 `find('{')` + `rfind('}')`：后者在截断时会把半截 JSON 交给
    `json.loads`，报出来的位置和真正的问题对不上。
    """
    cleaned = FENCE_RE.sub("", text.strip())
    start = cleaned.find("{")
    if start < 0:
        raise LlmError("模型输出里没有 JSON 对象", code="llm_bad_json")
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(cleaned[start : i + 1])
                except json.JSONDecodeError as exc:
                    raise LlmError(
                        f"模型输出不是合法 JSON：{exc.msg}", code="llm_bad_json"
                    ) from exc
                if not isinstance(parsed, dict):
                    raise LlmError("模型输出的顶层不是对象", code="llm_bad_json")
                return parsed
    raise LlmError("模型输出被截断（JSON 没有闭合）", code="llm_truncated")
