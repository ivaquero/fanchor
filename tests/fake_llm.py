"""假模型服务：一个只回固定内容的 OpenAI 兼容端点，给测试用。

为什么要有它
    BYOK 那条链路（浏览器带 Key → 服务端转发 → 上游回 SSE）以前只能靠临时脚本验，
    改一次代码就得重写一遍。这里把它固化成测试夹具：不需要真 Key、不消耗任何额度、
    不联网。`mode` 决定上游行为，用来覆盖错误映射：

    - `ok`    回一段 SSE 正文（默认 `{}`，可以换成任意 JSON 文本）；
    - `auth`  回 401，验「贴错 Key」被映射成 `llm_auth`；
    - `hang`  不回，等调用方超时，验超时映射；
    - `server_error` 回 500，正文带着 `ERROR_MARKER` —— 用来断言上游的错误体
      不会被回显给浏览器（那里可能藏着内网主机名）。
    - `no_json_mode` 只认「没有 `response_format`」的请求：带上就回 400 并点名该字段，
      模拟老网关 —— 用来验「结构化输出」失败后退回普通模式的兜底。
    - `rate_limit` 回 429，验上游限流被映射成 `llm_rate_limited` 且不重试。
    - `redirect` 回 302，Location 指向云元数据 —— 用来验 BYOK 的重定向守卫。

    `seen` 记下收到的每个请求（含 headers 与 payload），用来断言 Key 真的被转发过、
    以及请求体是不是 `stream: true`。"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

__all__ = ["ERROR_MARKER", "FakeLlm", "Seen"]

# 形状刻意做成「一眼看出是内网地址」：测试断言它不出现在响应体里。
ERROR_MARKER = "INTERNAL-ONLY-169.254.169.254-iam-credentials"


@dataclass(frozen=True)
class Seen:
    """上游看到的一次请求；headers 的小写键便于断言。"""

    path: str
    headers: dict[str, str]
    payload: dict[str, Any]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    fake: FakeLlm


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        server = self.server
        assert isinstance(server, _Server)
        fake = server.fake
        fake._begin()
        try:
            self._handle(fake)
        finally:
            fake._end()

    def _handle(self, fake: FakeLlm) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {}
        fake.seen.append(
            Seen(self.path, {k.lower(): v for k, v in self.headers.items()}, payload)
        )
        if fake.mode == "redirect":
            # 目标固定成一眼违规的地址：守卫若漏掉，测试就会真的去连 169.254。
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            return
        if fake.mode == "auth":
            self._json(401, {"error": {"message": "invalid api key"}})
            return
        if fake.mode == "server_error":
            self._json(500, {"error": {"message": ERROR_MARKER}})
            return
        if fake.mode == "rate_limit":
            self._json(429, {"error": {"message": "rate limit exceeded"}})
            return
        if fake.mode == "no_json_mode" and "response_format" in payload:
            # 真实网关的措辞就是这种「点名字段」，`_format_unsupported` 靠它判定。
            self._json(
                400,
                {
                    "error": {
                        "message": "Unrecognized request argument supplied: "
                        "response_format"
                    }
                },
            )
            return
        if fake.mode == "hang":
            # 等调用方超时；`closed` 一置位就立刻收手，否则夹具拆解时会漏一个 socket。
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not fake.closed:
                time.sleep(0.02)
            self.close_connection = True
            return
        self._sse(fake.content)

    def _sse(self, text: str) -> None:
        frame = {"choices": [{"delta": {"content": text}}]}
        body = f"data: {json.dumps(frame, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:
        """测试输出里不要 uvicorn 风格的访问日志。"""


class FakeLlm:
    """上下文管理器：`with FakeLlm("{}") as fake: fake.base_url`。"""

    def __init__(self, content: str = "{}", *, mode: str = "ok") -> None:
        self.content = content
        self.mode = mode
        self.seen: list[Seen] = []
        self.closed = False
        self._httpd = _Server(("127.0.0.1", 0), _Handler)
        self._httpd.fake = self
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._idle = threading.Condition()
        self._active = 0

    def _begin(self) -> None:
        with self._idle:
            self._active += 1

    def _end(self) -> None:
        with self._idle:
            self._active -= 1
            if self._active == 0:
                self._idle.notify_all()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_port}/v1"

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True
        # 等处理线程把手上的连接收干净再拆服务器：不等的话，卡在「不回」模式里的
        # socket 会在解释器收尾时变成一个 unclosed socket 警告。
        with self._idle:
            self._idle.wait_for(lambda: self._active == 0, timeout=3)
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2)
