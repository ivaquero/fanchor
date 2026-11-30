"""模型通道：OpenAI 兼容的 `/chat/completions`，流式取回全文。

谁付钱
    默认用**请求里带来的 Key**（BYOK）：用户在页面上填自己的 Key，随这一次生成请求
    传到服务端，转手发给模型服务后不保留、不记录、不落盘。这样额度算在使用者头上，
    谁用谁掏。服务端不存 Key 是硬约束：`LlmSettings.api_key` 在 `repr` 里被隐藏，
    也没有任何写文件的路径。

    环境变量 `ANCHOR_LLM_*` 仍然可用，作为站方通道（部署者买单）；它与 BYOK 并存，
    前端会明确显示当前用的是哪一种，不会把「站方的额度」说成「你的」。

为什么校验 base_url
    BYOK 的地址是**使用者给的**，而请求是**服务端发的**：它是一条出站通道。若不加限
    制，任何拿到分享链接的人都能让服务端去打 `127.0.0.1`、内网管理端口或云元数据
    （`169.254.169.254`），再把返回内容从错误信息里读回去。所以 `check_base_url`
    只放公网地址，并且先解析 DNS 再判 IP（否则 `127.0.0.1.nip.io` 这类域名能绕过）。
    站方通道不走这一步 —— 那是部署者自己的配置，指向本机 Ollama 是正常用法；
    BYOK 要这么用得显式打开 `ANCHOR_LLM_ALLOW_PRIVATE`。

    与之配套的另一半：上游的错误响应体**不回显**给前端，只写服务端日志（且脱敏 Key）。

为什么自己解析 SSE
    只用一个 POST，不需要额外 SDK 依赖；云端沙箱装得越少越稳。请求体固定带
    `stream: true`，再按 `data:` 帧累计 `delta.content`，`[DONE]` 收尾。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ENV_ALLOW_PRIVATE",
    "ENV_KEY",
    "ENV_MODEL",
    "LlmError",
    "LlmSettings",
    "chat",
    "check_base_url",
    "extract_json",
    "settings",
]

ENV_BASE = "ANCHOR_LLM_BASE_URL"
ENV_KEY = "ANCHOR_LLM_API_KEY"
ENV_MODEL = "ANCHOR_LLM_MODEL"
ENV_TIMEOUT = "ANCHOR_LLM_TIMEOUT"
# 放开「BYOK 只能打公网」这条限制，给本机开发的 Ollama / vLLM 用。默认关。
ENV_ALLOW_PRIVATE = "ANCHOR_LLM_ALLOW_PRIVATE"
DEFAULT_TIMEOUT = 180.0

FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*|\s*```\s*$")

_LOG = logging.getLogger("anchor.llm")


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


def _allow_private() -> bool:
    return os.environ.get(ENV_ALLOW_PRIVATE, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _bad_base_url(message: str) -> LlmError:
    return LlmError(message, code="llm_bad_base_url", status=400)


def check_base_url(base: str) -> None:
    """只放行公网地址；不合格抛 `LlmError`（400）。

    判定看**解析后的 IP** 而不是域名：`127.0.0.1.nip.io` 这类域名长得像公网，
    解析出来还是环回。链路本地（`169.254.0.0/16`，云元数据）在任何模式下都拒绝
    —— 没有模型服务住在那儿，它只可能是打偏了的探测。
    """
    try:
        parsed = urllib.parse.urlsplit(base)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise _bad_base_url(f"base_url 不是合法 URL：{exc}") from None
    if not host:
        raise _bad_base_url("base_url 缺少主机名")

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise _bad_base_url(
            f"base_url 的域名解析不了：{host}（{exc.strerror}）"
        ) from exc

    allow_private = _allow_private()
    for info in infos:
        # IPv6 的 sockaddr 可能带 `%scope` 后缀（fe80::1%eth0），先摘掉再判。
        addr = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip.is_link_local:
            raise _bad_base_url(f"base_url 指向链路本地地址（{ip}），拒绝")
        if not allow_private and not ip.is_global:
            raise _bad_base_url(
                f"base_url 指向内网或环回地址（{ip}）：随身 Key 模式只允许公网地址。"
                "确实要连本机模型，请由部署者设置 ANCHOR_LLM_ALLOW_PRIVATE=1"
            )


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
        # 正文只进服务端日志：错误体常常带上游的内部主机名、堆栈甚至回显的请求头，
        # 而这个响应会原样送到浏览器。日志里也要先抹掉 Key。
        _LOG.warning(
            "模型服务返回 %s：%s", exc.code, _redact(_error_line(body), cfg.api_key)
        )
        # 401/403 在使用者自带 Key 的场景里是高频错误（贴错、没余额、没权限），
        # 单独给一个 code，前端才能说「检查你的 Key」而不是「模型服务坏了」。
        auth = exc.code in (401, 403)
        raise LlmError(
            f"模型服务返回 {exc.code}："
            + (
                "Key 无效、没余额或没有该模型权限"
                if auth
                else "上游拒绝了这次请求（检查 endpoint、模型名与账户额度）"
            ),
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
    """上游错误体通常是 JSON；取 message 做日志摘要，取不到就用原文。

    只喂给日志，**不**进响应：正文里可能有上游的内部主机名或堆栈。
    """
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body.strip() or "（无错误信息）"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    return body.strip()


def _redact(text: str, secret: str) -> str:
    """日志里也不许出现 Key：上游回显请求体时会把 Authorization 一起带回来。

    太短的「Key」不替换：`replace("k", "***")` 会把 `invalid api key` 改成
    `invalid api ***ey`，日志反而看不懂了。真 Key 都远长于这个阈值。
    """
    return text.replace(secret, "***") if len(secret) >= 8 else text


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
