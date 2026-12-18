"""模型通道：OpenAI 兼容的 `/chat/completions`，流式取回全文。

谁付钱
    默认用**请求里带来的 Key**（BYOK）：用户页面上填的 Key 随这一次生成请求传到服务端，
    转发后不保留、不记录、不落盘——额度算在使用者头上，服务端不存 Key 是硬约束
    （`LlmSettings.api_key` 在 `repr` 里隐藏，且没有任何写文件路径）。环境变量
    `FANCHOR_LLM_*` 是站方通道（部署者买单），与 BYOK 并存；前端明确显示当前用哪种，
    不把「站方的额度」说成「你的」。

为什么校验 base_url
    BYOK 的地址由**使用者**给、请求由**服务端**发，这就是一条出站通道。不限流则任何拿
    到分享链接的人都能让服务端去打 `127.0.0.1`、内网管理端口或云元数据
    `169.254.169.254`，再把返回内容从错误信息里读回去。故 `check_base_url` 只放公网，
    并且先解析 DNS 再判 IP（否则 `127.0.0.1.nip.io` 这类域名能绕过）；重定向是同一道门
    的旁路，所以 BYOK 请求的每一次跳转都要再过一遍守卫。站方通道不走这步——那是部署者
    自己的配置，指向本机 Ollama 属正常用法；BYOK 要这么用得显式开
    `FANCHOR_LLM_ALLOW_PRIVATE`。配套另一半：上游错误响应体不回显给前端，只写日志（脱敏 Key）。

为什么自己解析 SSE
    只用一个 POST，不引额外 SDK——云端沙箱装得越少越稳。请求体固定带 `stream: true`，
    按 `data:` 帧累计 `delta.content`，`[DONE]` 收尾；上游不认 `stream` 时按整包 JSON
    兜一次（`_collect`），免得把「有回复」报成「没内容」。"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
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

ENV_BASE = "FANCHOR_LLM_BASE_URL"
ENV_KEY = "FANCHOR_LLM_API_KEY"
ENV_MODEL = "FANCHOR_LLM_MODEL"
ENV_TIMEOUT = "FANCHOR_LLM_TIMEOUT"
# 放开「BYOK 只能打公网」这条限制，给本机开发的 Ollama / vLLM 用。默认关。
ENV_ALLOW_PRIVATE = "FANCHOR_LLM_ALLOW_PRIVATE"
DEFAULT_TIMEOUT = 180.0
# 上游响应体的硬上限（字符）。BYOK 的地址由访客提供，指向自建服务时可以一直吐
# SSE；总时限只管时间不管字节，没有这一条就是一个按请求放大的内存洞。
MAX_REPLY_CHARS = 4_000_000

FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*|\s*```\s*$")

_LOG = logging.getLogger("fanchor.llm")


class LlmError(Exception):
    """模型通道不可用，或返回了不合格内容。

    `code` 是给前端的稳定分支键：`llm_unavailable` 表示根本没配通道（可以退回样例），
    `llm_bad_json` / `llm_truncated` 表示这次输出了坏内容（可以重试）。"""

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


def _resolve_validate_ip(base: str) -> str:
    """解析并校验 base_url，返回应连接的 IP。

    判定看**解析后的 IP** 而不是域名：`127.0.0.1.nip.io` 这类域名长得像公网，
    解析出来还是环回。链路本地（`169.254.0.0/16`，云元数据）在任何模式下都拒绝
    —— 没有模型服务住在那儿，它只可能是打偏了的探测。

    返回的 IP 供固定 IP 连接使用：校验与连接用**同一次**解析，消除「校验时是公网、
    连接时被 DNS 重绑定到内网」的窗口。"""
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
    chosen: str | None = None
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
                "确实要连本机模型，请由部署者设置 FANCHOR_LLM_ALLOW_PRIVATE=1"
            )
        if chosen is None:
            chosen = addr
    if chosen is None:
        raise _bad_base_url("base_url 没有可用的解析地址")
    return chosen


def check_base_url(base: str) -> None:
    """只放行公网地址；不合格抛 `LlmError`（400）。（解析与校验，不连接。）"""
    _resolve_validate_ip(base)


class _PublicOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """重定向目标也要过公网门：302 到云元数据不能绕过 `check_base_url`。

    只对 BYOK 启用 —— 站方通道指向本机 Ollama 是正常用法，不该被这道门挡住。
    `check_base_url` 抛出的 `LlmError` 故意不转成 HTTP 错误：那不是上游的响应，
    而是本地守卫拒绝，由调用方统一映射成 400 `llm_bad_base_url`。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_base_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """连到校验过的 IP，但 Host 头仍用原主机名（防 DNS 重绑定）。"""

    def __init__(self, host, pinned_ip, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, **kwargs)

    def connect(self):
        self.sock = socket.create_connection(
            (self._pinned_ip, self.port),
            self.timeout,
            self.source_address,  # ty: ignore[missing-attribute]
        )
        if self._tunnel_host:  # ty: ignore[missing-attribute]
            self._tunnel()  # ty: ignore[missing-attribute]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """同上；HTTPS 的 TLS SNI 与证书校验仍按原主机名。"""

    def __init__(self, host, pinned_ip, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, **kwargs)

    def connect(self):
        self.sock = socket.create_connection(
            (self._pinned_ip, self.port),
            self.timeout,
            self.source_address,  # ty: ignore[missing-attribute]
        )
        if self._tunnel_host:  # ty: ignore[missing-attribute]
            self._tunnel()  # ty: ignore[missing-attribute]
        self.sock = self._context.wrap_socket(  # ty: ignore[missing-attribute]
            self.sock, server_hostname=self.host
        )


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    """HTTP：解析、校验、连接一次完成，连到校验过的 IP。"""

    def http_open(self, req):
        ip = _resolve_validate_ip(req.full_url)
        return self.do_open(
            _PinnedHTTPConnection,  # ty: ignore[invalid-argument-type]
            req,
            pinned_ip=ip,
        )


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS：同上，TLS 按原主机名做 SNI 与证书校验。"""

    def https_open(self, req):
        ip = _resolve_validate_ip(req.full_url)
        return self.do_open(
            _PinnedHTTPSConnection,  # ty: ignore[invalid-argument-type]
            req,
            context=self._context,  # ty: ignore[missing-attribute]
            pinned_ip=ip,
        )


def chat(
    system: str,
    user: str,
    *,
    temperature: float = 0.8,
    history: list[dict[str, str]] | None = None,
    settings_override: LlmSettings | None = None,
    byok: bool | None = None,
    deadline: float | None = None,
) -> str:
    """一轮对话，返回全文。`history` 是 system 之后、本条 user 之前的补充轮次。

    `settings_override` 是这次要用的一份通道配置（不给才回落到环境变量）。
    `byok` 说明它是不是**使用者随请求带来的** Key：`None` 时按「给了 override 就是
    BYOK」推断，给 `False` 表示这是站方通道。两者必须分开 —— 部署者把站方通道
    指向本机 Ollama 是正常用法，不该被「只许公网」那道门挡住；而生成链路会把
    站方通道配置也作为 override 传下来，只看 override 就会误判。
    `deadline` 是整次生成的总预算时刻（`time.monotonic()` 的绝对值）：既用来把单次
    超时钳到剩余量，也作为流式读取的硬截止 —— 否则上游以小于超时的间隔持续吐小块时，
    单次调用可以无限拉长，总预算形同虚设。"""
    cfg = settings_override or settings()
    if cfg is None:
        raise LlmError(
            "未配置模型通道：在页面里填自己的 Key，或由部署者设置 "
            "FANCHOR_LLM_BASE_URL / API_KEY / MODEL",
            code="llm_unavailable",
            status=503,
        )
    messages = [{"role": "system", "content": system}]
    messages += list(history or [])
    messages.append({"role": "user", "content": user})
    # BYOK 的地址来自使用者，整条链路（含重定向）都要守；站方通道是部署者配置，不守。
    guarded = settings_override is not None if byok is None else bool(byok)
    try:
        return _request(
            cfg,
            messages,
            temperature=temperature,
            json_mode=True,
            guard_redirects=guarded,
            deadline=deadline,
        )
    except urllib.error.HTTPError as exc:
        body = _error_body(exc)
        # 只有「上游不认识 response_format」才值得去掉它再试一次。Key 错、限流、5xx
        # 换个请求体也是同一个结果 —— 重试只是把等待翻倍、把额度再烧一遍。
        if not _format_unsupported(exc.code, body):
            raise _http_failure(cfg, exc.code, body) from exc
        _LOG.info("上游不支持 response_format（HTTP %s），改用普通模式", exc.code)
    try:
        return _request(
            cfg,
            messages,
            temperature=temperature,
            json_mode=False,
            guard_redirects=guarded,
            deadline=deadline,
        )
    except urllib.error.HTTPError as exc:
        raise _http_failure(cfg, exc.code, _error_body(exc)) from exc


def _request(
    cfg: LlmSettings,
    messages: list[dict[str, str]],
    *,
    temperature: float,
    json_mode: bool,
    guard_redirects: bool = False,
    deadline: float | None = None,
) -> str:
    """发一次 `/chat/completions`，SSE 累计成全文。

    `guard_redirects` 打开时，跟随 302 之前先校验目标地址（BYOK 专用）。BYOK 模式下
    还启用固定 IP 处理器：解析、校验与连接用**同一次**解析结果，消除「校验时是公网、
    连接时被 DNS 重绑定到内网」的窗口。
    `json_mode` 打开 `response_format: {"type": "json_object"}`：DeepSeek / OpenAI /
    Moonshot / Qwen / GLM 等主流端点都认，能显著减少「模型先说几句再给 JSON」这类坏输出 —— 一次
    `llm_bad_json` 重试等于一整份稿子的 token。`HTTPError` 故意不在这里映射：
    要不要「去掉这个字段再试一次」只有调用方知道。
    `deadline` 作为流式读取的硬截止传给 `_collect`。"""
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "stream": True,
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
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
    # BYOK 用固定 IP 处理器（解析+校验+连接一次完成）；站方通道是部署者配置，不守。
    handlers: tuple = ()
    if guard_redirects:
        # 显式清空环境代理：BYOK 必须直连「校验并固定的那个 IP」。系统里配了
        # HTTP(S)_PROXY 时，默认 ProxyHandler 会先把 req.host 换成代理地址，而
        # 固定 IP 处理器仍按 req.host 里的端口建连 —— 实际连到「目标 IP + 代理
        # 端口」，所有 BYOK 请求都会超时（实测）。站方通道是部署者配置，继续走
        # 系统代理。
        handlers = (
            _PinnedHTTPHandler(),
            _PinnedHTTPSHandler(),
            _PublicOnlyRedirect(),
            urllib.request.ProxyHandler({}),
        )
    # build_opener 遇到 HTTPHandler / HTTPSHandler / HTTPRedirectHandler 的子类会跳过
    # 默认那几个，所以 BYOK 模式下只有上面校验过的处理器会被跟随。
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=cfg.timeout) as resp:
            return _collect(resp, deadline=deadline)
    except urllib.error.HTTPError:
        # HTTPError 是 URLError 的子类，必须排在前面原样抛出去，否则会被下面当成
        # 「连不上」——那样 401 就永远到不了鉴权分支。
        raise
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise LlmError("模型响应超时", code="llm_timeout", status=504) from exc
        raise LlmError(
            f"连不上模型服务：{exc.reason}", code="llm_unreachable", status=502
        ) from exc
    except TimeoutError as exc:
        raise LlmError("模型响应超时", code="llm_timeout", status=504) from exc
    # `_collect` 在响应体中段读流：网关在流中途 reset、或 Content-Length 不满足时，
    # 抛的是 ConnectionResetError / IncompleteRead，不是 URLError —— 两者都不属于
    # urllib 的异常族。不接住就会穿过 chat()/generate 冒到全局 handler 变成 500，
    # 前端拿不到 llm_* code，没法告诉用户「重试」还是「换 Key」。
    # 这里与「连不上」给同一个 code：对用户都是通道问题，重试与否由 _ask 的
    # RETRYABLE 决定（通道类错误不重试），不能当成模型写歪的内容错误。
    except (http.client.HTTPException, ConnectionError) as exc:
        raise LlmError(
            f"模型服务在返回途中断开：{exc}", code="llm_unreachable", status=502
        ) from exc


def _error_body(exc: urllib.error.HTTPError) -> str:
    """读一次错误体就关掉；不关会留一个未关闭的响应对象（ResourceWarning）。

    最多读 400 字节：错误体同样来自上游，整包读进来再切片等于把内存交给对方。"""
    try:
        return exc.read(400).decode("utf-8", "replace")
    finally:
        exc.close()


def _http_failure(cfg: LlmSettings, code: int, body: str) -> LlmError:
    # 正文只进服务端日志：错误体常常带上游的内部主机名、堆栈甚至回显的请求头，
    # 而这个响应会原样送到浏览器。日志里也要先抹掉 Key。
    _LOG.warning("模型服务返回 %s：%s", code, _redact(_error_line(body), cfg.api_key))
    # 401/403 在使用者自带 Key 的场景里是高频错误（贴错、没余额、没权限），
    # 单独给一个 code，前端才能说「检查你的 Key」而不是「模型服务坏了」；
    # 429 是上游限流，与「Key 错 / 服务坏」都不同 —— 文案要说「稍后再试」。
    if code in (401, 403):
        err_code, hint = "llm_auth", "Key 无效、没余额或没有该模型权限"
    elif code == 429:
        err_code, hint = "llm_rate_limited", "请求太频繁或额度已用尽，稍等一会儿再试"
    else:
        err_code = "llm_http_error"
        hint = "上游拒绝了这次请求（检查 endpoint、模型名与账户额度）"
    return LlmError(
        f"模型服务返回 {code}：{hint}",
        code=err_code,
        status=502,
        detail={"upstream_status": code},
    )


def _format_unsupported(code: int, body: str) -> bool:
    """上游是「不认识 response_format」而不是「这次请求本身有问题」吗？

    只在正文点到那个字段名时才认 —— 各家回的都是这种话（`Unrecognized request
    argument supplied: response_format`、`json_object is not supported`）。宁可判得
    保守一点：误判只会让本来就没救的请求多跑一次，漏判则会让所有生成都失败。"""
    if code not in (400, 404, 415, 422):
        return False
    text = body.lower()
    return "response_format" in text or "json_object" in text


def _iter_lines(resp: Any, limit: int) -> Iterator[bytes]:
    """按行读响应体，单行最多 `limit` 字节。

    `for raw in resp` 在 `HTTPResponse` 上等价于无上限的 `readline()`：上游不给
    换行就能让一行把内存吃满，所以真实响应走 `readline(limit)`；测试里的普通
    迭代器没有 `readline`，退回直接迭代。"""
    readline = getattr(resp, "readline", None)
    if callable(readline):
        while True:
            raw = readline(limit)
            if not raw:
                return
            yield raw
    else:
        yield from resp


def _collect(resp, deadline: float | None = None) -> str:
    """逐帧累计 `delta.content`；`reasoning_content` 不进正文。

    `deadline` 是整次生成总预算的绝对时刻：每读一帧前检查，过了就抛 `llm_timeout`。
    否则上游以小于超时的间隔持续吐小块时，单次调用可以无限拉长，总预算形同虚设。
    单次调用的累计字节另有 `MAX_REPLY_CHARS` 上限（`llm_too_large`）：时限管时间，
    不管字节，一个持续吐数据的自建上游照样能把内存吃满。

    有些网关会吞掉 `stream`，回一份普通 JSON（没有 `data:` 行）。那份也要认：
    按非流式取 `choices[].message.content`。不认的话症状是「模型没有返回内容」，
    而模型其实返得好好的 —— 排查的人会先去查 Key，方向全错。"""
    parts: list[str] = []
    plain: list[str] = []
    total = 0
    for raw in _iter_lines(resp, MAX_REPLY_CHARS + 1):
        if deadline is not None and time.monotonic() > deadline:
            raise LlmError(
                "这次生成超出总时限：模型流式输出持续过久",
                code="llm_timeout",
                status=504,
            )
        # 按**原始字节**计数：若按 `.strip()` 之后的长度计，纯空白行每行都是 0，
        # 一条只吐 `\n` 的上游就能让 `plain` 无限增长却永远不触发上限
        # （实测 2 M 行/秒，240 s 的时限到之前先吃光内存）。
        total += len(raw)
        if total > MAX_REPLY_CHARS:
            raise LlmError(
                f"模型返回内容过大（超过 {MAX_REPLY_CHARS // 1_000_000} MB 上限）",
                code="llm_too_large",
                status=502,
            )
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            # 空行对 `"\n".join(plain)` 的非流式兜底解析没有语义贡献，直接跳过。
            continue
        if not line.startswith("data:"):
            plain.append(line)
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except (json.JSONDecodeError, RecursionError):
            # 深层嵌套（`[[[…]]]`）让 C 解码器抛 RecursionError，不接住就是 500。
            continue
        parts.extend(_contents(chunk, "delta"))
    out = "".join(parts).strip()
    if out:
        return out
    # 没有一帧 `data:` 才回头按整包 JSON 解释，仍然空才是真的没内容。
    if body := _non_stream("\n".join(plain)):
        return body
    raise LlmError("模型没有返回内容", code="llm_empty", status=502)


def _contents(chunk: object, key: str) -> list[str]:
    """取 `choices[].<key>.content`：`key` 是 `delta`（流式）或 `message`（整包）。"""
    if not isinstance(chunk, dict):
        return []
    found: list[str] = []
    for choice in chunk.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        payload = choice.get(key)
        if isinstance(payload, dict) and (text := payload.get("content")):
            found.append(str(text))
    return found


def _non_stream(body: str) -> str:
    """非流式响应体（上游吞掉了 `stream`）：解析不出内容就当没有。"""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, RecursionError):
        return ""
    return "".join(_contents(data, "message")).strip()


def _error_line(body: str) -> str:
    """上游错误体通常是 JSON；取 message 做日志摘要，取不到就用原文。

    只喂给日志，**不**进响应：正文里可能有上游的内部主机名或堆栈。"""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, RecursionError):
        return body.strip() or "（无错误信息）"
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])
    return body.strip()


def _redact(text: str, secret: str) -> str:
    """日志里也不许出现 Key：上游回显请求体时会把 Authorization 一起带回来。

    太短的「Key」不替换：`replace("k", "***")` 会把 `invalid api key` 改成
    `invalid api ***ey`，日志反而看不懂了。真 Key 都远长于这个阈值。"""
    return text.replace(secret, "***") if len(secret) >= 8 else text


_PAIRS = {"{": "}", "[": "]"}
_CLOSERS = frozenset(_PAIRS.values())
# 候选起点最多试这么多个：满篇花括号的畸形输出不该把扫描拖成 O(n²)。
_MAX_CANDIDATES = 16
# 候选扫描的总字符预算。16 个候选各扫近全文时，4 MB 输出要烧 4 秒多纯 CPU
# （`_close_at` 是纯 Python 循环，还持着 GIL）。正常输出第一个候选就解析成功，
# 预算只在「满篇闭合但不合法的括号」时消耗；留出余量，单个 4 MB 的合法对象仍能过。
_SCAN_BUDGET = 5_000_000


def _close_at(text: str, start: int) -> int:
    """返回 `text[start]` 这个括号配对的闭合下标；没闭合返回 -1。

    字符串里的括号与反斜杠转义都要跳过：模型爱在题文里写 `"C'est {à} toi ?"`。"""
    stack: list[str] = []
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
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
        elif ch in _PAIRS:
            stack.append(_PAIRS[ch])
        elif ch in _CLOSERS:
            if not stack or ch != stack.pop():
                return -1
            if not stack:
                return i
    return -1


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出里取出那个完整的 JSON 对象。

    容忍三种常见脏输出：包了 ```json 围栏、前后有解释性文字、末尾被截断。
    用括号配对而不是 `find('{')` + `rfind('}')`：后者在截断时会把半截 JSON 交给
    `json.loads`，报出来的位置和真正的问题对不上。

    候选起点按出现顺序逐个试，取第一个能闭合且解析成功的：最先出现的括号不一定
    是 JSON —— 模型可能先写一句 `注意 [见下]` 再给对象。规则分三档：候选没闭合
    直接报截断（`{"a": {"b": 1}` 里的内层对象不会被当成结果）；闭合但解析不了就
    试下一个候选；解析出来不是对象就按「顶层不是对象」拒绝，**不**去剥数组里的
    第一个对象（`[{...}, {...}]` 只留 1 道的旧病）。"""
    cleaned = FENCE_RE.sub("", text.strip())
    index = 0
    parse_error = ""
    budget = _SCAN_BUDGET
    for _ in range(_MAX_CANDIDATES):
        starts = [
            i for i in (cleaned.find("{", index), cleaned.find("[", index)) if i >= 0
        ]
        if not starts:
            break
        first = min(starts)
        end = _close_at(cleaned, first)
        if end < 0:
            raise LlmError("模型输出被截断（JSON 没有闭合）", code="llm_truncated")
        budget -= end + 1 - first
        if budget < 0:
            raise LlmError(
                "模型输出里的候选 JSON 太多，找不到一个能解析的对象",
                code="llm_bad_json",
                status=502,
            )
        try:
            parsed = json.loads(cleaned[first : end + 1])
        except (json.JSONDecodeError, RecursionError) as exc:
            # 深层嵌套（1500 层 `[[[…]]]` 只要 3 KB）抛的是 RecursionError 而非
            # JSONDecodeError：漏接就穿成 500，前端连「重试」的 code 都拿不到。
            parse_error = (
                exc.msg
                if isinstance(exc, json.JSONDecodeError)
                else "JSON 嵌套层数过深"
            )
            index = first + 1
            continue
        if isinstance(parsed, dict):
            return parsed
        shape = "数组" if isinstance(parsed, list) else type(parsed).__name__
        raise LlmError(
            f"模型输出的顶层是{shape}，不是对象：请只输出一个 JSON 对象",
            code="llm_bad_json",
        )
    if parse_error:
        raise LlmError(f"模型输出不是合法 JSON：{parse_error}", code="llm_bad_json")
    raise LlmError("模型输出里没有 JSON 对象", code="llm_bad_json")
