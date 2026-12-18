"""BYOK 链路：Key 转发、SSE 累积、错误映射、Key 不出现在任何回显里。

这条链路以前只靠临时脚本验过（假模型 + 真 HTTP），改一次代码就得重写一遍。
现在固化成测试：不需要真 Key、不消耗额度、不联网。`tests/fake_llm.py` 是夹具。"""

from __future__ import annotations

import http.client
import os
import unittest
import urllib.request
from unittest import mock

from server import llm
from tests._intake import complete_intake
from tests.fake_llm import ERROR_MARKER, FakeLlm

try:
    from fastapi.testclient import TestClient  # ty: ignore[import-not-found]

    from server.app import app
except (ImportError, RuntimeError):  # pragma: no cover - 纯引擎环境 / 缺 httpx
    TestClient = None  # type: ignore[assignment]
    app = None  # type: ignore[assignment]

# 故意写成可搜索的形状：测试会断言它不在响应体、也不在错误信息里。
KEY = "sk-test-do-not-leak-0123456789"


def _cfg(fake: FakeLlm, *, timeout: float = 5.0) -> llm.LlmSettings:
    return llm.LlmSettings(
        base_url=fake.base_url, api_key=KEY, model="fake-1", timeout=timeout
    )


class ChatTest(unittest.TestCase):
    """`llm.chat` 这一层：请求长什么样，回来怎么解。"""

    def setUp(self) -> None:
        # 站方通道的环境变量要清掉，否则「没配通道」那条测不出来。
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in (llm.ENV_BASE, llm.ENV_KEY, llm.ENV_MODEL):
            os.environ.pop(name, None)
        # 假上游住在 127.0.0.1，而 BYOK 固定 IP 处理器默认只放公网。这里显式打开
        # 本机开关，让测试能连到 FakeLlm；守卫本身由 BaseUrlGuardTest 覆盖。
        os.environ[llm.ENV_ALLOW_PRIVATE] = "1"

    def test_forwards_key_and_accumulates_sse(self) -> None:
        with FakeLlm('{"a": 1}') as fake:
            text = llm.chat("说明", "问题", settings_override=_cfg(fake))
            seen = fake.seen[0]
        self.assertEqual(text, '{"a": 1}')
        self.assertEqual(seen.headers["authorization"], f"Bearer {KEY}")
        self.assertTrue(seen.payload["stream"])
        self.assertEqual(seen.payload["model"], "fake-1")
        self.assertEqual(
            [m["role"] for m in seen.payload["messages"]], ["system", "user"]
        )
        self.assertEqual(seen.payload["messages"][1]["content"], "问题")

    def test_byok_ignores_system_proxy(self) -> None:
        """系统配了 HTTP(S)_PROXY 时，BYOK 仍要直连校验过的 IP。

        修复前默认 ProxyHandler 会把 req.host 换成代理地址，而固定 IP 处理器按
        代理端口建连 —— 实际连到「目标 IP + 代理端口」，请求超时。这里把代理指向
        一个必然连不上的地址：若还被代理劫持，chat 会报 llm_unreachable。"""
        env = {
            "HTTP_PROXY": "http://127.0.0.1:9",
            "http_proxy": "http://127.0.0.1:9",
            "NO_PROXY": "",
            "no_proxy": "",
        }
        with (
            mock.patch.dict(os.environ, env),
            FakeLlm('{"a": 1}') as fake,
        ):
            text = llm.chat("说明", "问题", settings_override=_cfg(fake))
            seen = len(fake.seen)
        self.assertEqual(text, '{"a": 1}')
        self.assertEqual(seen, 1)

    def test_json_mode_is_requested(self) -> None:
        """带 `response_format` 能少一次 `llm_bad_json` 重试，也就少烧一份稿子的 token。"""
        with FakeLlm('{"a": 1}') as fake:
            llm.chat("说明", "问题", settings_override=_cfg(fake))
        self.assertEqual(
            fake.seen[0].payload["response_format"], {"type": "json_object"}
        )

    def test_format_rejection_falls_back(self) -> None:
        """老网关不认这个字段：退回普通模式再问一次，而不是让整次生成失败。"""
        with FakeLlm('{"a": 1}', mode="no_json_mode") as fake:
            text = llm.chat("说明", "问题", settings_override=_cfg(fake))
            seen = list(fake.seen)
        self.assertEqual(text, '{"a": 1}')
        self.assertEqual(len(seen), 2, "应当只重试一次")
        self.assertIn("response_format", seen[0].payload)
        self.assertNotIn("response_format", seen[1].payload)
        # 消息体不能因为重试而变形：同样的两轮，一字不差。
        self.assertEqual(seen[0].payload["messages"], seen[1].payload["messages"])

    def test_bad_key_is_mapped_to_auth(self) -> None:
        with FakeLlm(mode="auth") as fake, self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题", settings_override=_cfg(fake))
        self.assertEqual(ctx.exception.code, "llm_auth")
        self.assertEqual(ctx.exception.status, 502)
        self.assertNotIn(KEY, str(ctx.exception))
        # 401 不是「不认识 response_format」，不该退一次再问 —— 只是白等一倍。
        self.assertEqual(len(fake.seen), 1)

    def test_timeout_is_mapped(self) -> None:
        with FakeLlm(mode="hang") as fake, self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题", settings_override=_cfg(fake, timeout=0.4))
        self.assertEqual(ctx.exception.code, "llm_timeout")

    def test_mid_stream_disconnect_is_mapped_not_a_500(self) -> None:
        """流到一半断连（reset / 半帧）必须变成结构化 llm 错误，不能冒成 500。

        真实网关在 SSE 中途断开时抛的是 ConnectionResetError / IncompleteRead，
        两者都不属于 urllib 的异常族；漏接就会穿过 chat() 到全局 handler 变 500。
        """
        cfg = llm.LlmSettings(
            base_url="https://api.example.com/v1", api_key=KEY, model="m"
        )

        class OkOpener:
            def open(self, *_a, **_k):
                return mock.MagicMock(
                    __enter__=lambda s: None, __exit__=lambda s, *a: False
                )

        for exc in (http.client.IncompleteRead(b"half"), ConnectionResetError("reset")):
            with (
                self.subTest(exc=type(exc).__name__),
                mock.patch(
                    "server.llm.urllib.request.build_opener", return_value=OkOpener()
                ),
                mock.patch("server.llm._collect", side_effect=exc),
                self.assertRaises(llm.LlmError) as ctx,
            ):
                llm._request(cfg, [], temperature=0.8, json_mode=True)
            self.assertEqual(ctx.exception.code, "llm_unreachable")
            self.assertEqual(ctx.exception.status, 502)

    def test_upstream_error_body_is_not_echoed(self) -> None:
        """上游错误体只进日志：它可能带内部主机名，而这个响应会送到浏览器。"""
        with (
            FakeLlm(mode="server_error") as fake,
            self.assertLogs("fanchor.llm", level="WARNING") as logs,
            self.assertRaises(llm.LlmError) as ctx,
        ):
            llm.chat("说明", "问题", settings_override=_cfg(fake))
        self.assertEqual(ctx.exception.code, "llm_http_error")
        self.assertEqual(ctx.exception.detail["upstream_status"], 500)
        self.assertNotIn(ERROR_MARKER, str(ctx.exception))
        # 不回显 ≠ 丢掉：排障还得靠日志。
        self.assertIn(ERROR_MARKER, "\n".join(logs.output))

    def test_no_channel_at_all(self) -> None:
        with self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题")
        self.assertEqual(ctx.exception.code, "llm_unavailable")
        self.assertEqual(ctx.exception.status, 503)

    def test_settings_repr_hides_key(self) -> None:
        """一次 print 或异常回溯就会把 Key 写进日志，repr 必须藏。"""
        shown = repr(llm.LlmSettings(base_url="http://x/v1", api_key=KEY, model="m"))
        self.assertNotIn(KEY, shown)

    def test_redaction_leaves_short_strings_alone(self) -> None:
        """测试夹具的 Key 可能只有一个字符，全局替换会把日志改得看不懂。"""
        self.assertEqual(llm._redact("invalid api key", "k"), "invalid api key")
        self.assertEqual(
            llm._redact("token sk-abcdefgh123", "sk-abcdefgh123"), "token ***"
        )

    def test_byok_redirect_to_link_local_is_rejected(self) -> None:
        """公网地址 302 到云元数据是同一道门的旁路：跟随之前必须再校验一次。"""
        with (
            mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: "1"}),
            FakeLlm(mode="redirect") as fake,
            self.assertRaises(llm.LlmError) as ctx,
        ):
            llm.chat("说明", "问题", settings_override=_cfg(fake))
        self.assertEqual(ctx.exception.code, "llm_bad_base_url")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("链路本地", str(ctx.exception))

    def test_site_channel_does_not_guard_redirects(self) -> None:
        """站方通道指向本机是正常用法，不该被 BYOK 的重定向守卫挡住。"""
        env = {
            llm.ENV_BASE: "http://127.0.0.1:1/v1",
            llm.ENV_KEY: KEY,
            llm.ENV_MODEL: "m",
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("server.llm._request", return_value='{"a": 1}') as req,
        ):
            llm.chat("说明", "问题")
        self.assertFalse(req.call_args.kwargs["guard_redirects"])

    def test_explicit_byok_false_keeps_site_settings_unguarded(self) -> None:
        """生成链路会把站方通道配置也当 override 传下来，必须能显式说「这不是 BYOK」。"""
        site = llm.LlmSettings(
            base_url="http://127.0.0.1:11434/v1", api_key=KEY, model="m"
        )
        with mock.patch("server.llm._request", return_value='{"a": 1}') as req:
            llm.chat("说明", "问题", settings_override=site, byok=False)
        self.assertFalse(req.call_args.kwargs["guard_redirects"])

    def test_explicit_byok_true_guards_even_without_env(self) -> None:
        """反过来：说明了是使用者的 Key，就必须过公网门。"""
        byok = llm.LlmSettings(
            base_url="https://api.example.com/v1", api_key=KEY, model="m"
        )
        with mock.patch("server.llm._request", return_value='{"a": 1}') as req:
            llm.chat("说明", "问题", settings_override=byok, byok=True)
        self.assertTrue(req.call_args.kwargs["guard_redirects"])


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class GenerateByokTest(unittest.TestCase):
    """`/api/generate` 这一层：请求体里的 `llm` 块真的被用上，错误码传到前端。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.env = mock.patch.dict(os.environ, {}, clear=False)
        cls.env.start()
        for name in (llm.ENV_BASE, llm.ENV_KEY, llm.ENV_MODEL):
            os.environ.pop(name, None)
        cls.addClassCleanup(cls.env.stop)
        # 假上游就住在 127.0.0.1：BYOK 的「只许公网」这道门要显式打开。守卫本身由
        # `BaseUrlGuardTest` 覆盖（那里把它关掉）。
        os.environ[llm.ENV_ALLOW_PRIVATE] = "1"
        cls.client = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        cls.answers = complete_intake(cls.client)

    def _body(self, fake: FakeLlm) -> dict:
        return {
            "lang": "fr",
            "answers": self.answers,
            "llm": {"base_url": fake.base_url, "api_key": KEY, "model": "fake-1"},
        }

    def test_user_key_reaches_upstream(self) -> None:
        """假模型只回非 JSON → 502；但请求确实带着使用者的 Key 到了上游。"""
        with FakeLlm("这不是 JSON") as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
            seen = list(fake.seen)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_bad_json")
        self.assertTrue(seen, "上游一次都没被请求到")
        self.assertEqual(seen[0].headers["authorization"], f"Bearer {KEY}")

    def test_key_never_echoed_back(self) -> None:
        with FakeLlm("这不是 JSON") as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
        self.assertNotIn(KEY, res.text)

    def test_bad_key_gets_auth_code(self) -> None:
        with FakeLlm(mode="auth") as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_auth")
        self.assertNotIn(KEY, res.text)

    def test_rate_limit_is_reported_as_such_and_not_retried(self) -> None:
        """上游 429 是限流：单独给 code 与「稍等」文案，且不重试（同因同果）。"""
        with FakeLlm(mode="rate_limit") as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
            seen = len(fake.seen)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_rate_limited")
        self.assertIn("稍等", res.json()["detail"]["message"])
        self.assertEqual(seen, 1)

    def test_channel_errors_are_not_retried(self) -> None:
        """401 重试是同因同果：只多烧一次额度、多等一轮（超时翻倍就是 6 分钟）。"""
        with FakeLlm(mode="auth") as fake:
            self.client.post("/api/generate", json=self._body(fake))
            self.assertEqual(len(fake.seen), 1)

    def test_bad_output_is_retried_once(self) -> None:
        """内容类错误才回传重试 —— 这里一次请求打两次上游是预期行为。"""
        with FakeLlm("这不是 JSON") as fake:
            self.client.post("/api/generate", json=self._body(fake))
            self.assertEqual(len(fake.seen), 2)

    def test_deeply_nested_output_is_retried_not_a_500(self) -> None:
        """1500 层嵌套（3 KB）以前让 `json.loads` 抛 RecursionError → 500 且不重试。"""
        deep = "[" * 1500 + "]" * 1500
        with FakeLlm(deep) as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
            seen = len(fake.seen)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_bad_json")
        self.assertEqual(seen, 2)

    def test_string_parts_become_a_retryable_draft_error(self) -> None:
        """`"parts": ["Intro", …]` 以前是 `AttributeError` → 500，前端连重试的理由都拿不到。"""
        with FakeLlm('{"parts": ["Intro", "Body", "Close"]}') as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
            seen = len(fake.seen)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_bad_outline")
        # 骨架不合格属于内容类错误：回传重试一次，不消耗后面几段的调用。
        self.assertEqual(seen, 2)

    def test_string_host_becomes_a_retryable_draft_error(self) -> None:
        """`"host": "Bienvenue…"` 以前在取破冰题时 `.get` 炸成 500，同样要进重试。"""
        bad = (
            '{"host": "Bienvenue", '
            '"parts": [{"label": "A"}, {"label": "B"}, {"label": "C"}]}'
        )
        with FakeLlm(bad) as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
            seen = len(fake.seen)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_bad_outline")
        self.assertEqual(seen, 2)

    def test_incomplete_llm_block_is_rejected(self) -> None:
        """三项缺一就 400，别拿半套配置去请求上游。"""
        res = self.client.post(
            "/api/generate",
            json={
                "lang": "fr",
                "answers": self.answers,
                "llm": {
                    "base_url": "https://example.com/v1",
                    "api_key": "",
                    "model": "",
                },
            },
        )
        self.assertEqual(res.status_code, 400)


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class GenerateGateTest(unittest.TestCase):
    """并发闸：生成占满线程池会把答题 / PDF 一起拖住，所以满了直接拒。

    线上实测过一次：45 个并发生成把 `/api/profiles` 从 25 ms 拖到 10 s。"""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ[llm.ENV_ALLOW_PRIVATE] = "1"
        cls.client = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        cls.answers = complete_intake(cls.client)

    def _body(self, fake: FakeLlm) -> dict:
        return {
            "lang": "fr",
            "answers": self.answers,
            "llm": {"base_url": fake.base_url, "api_key": KEY, "model": "fake-1"},
        }

    def test_busy_is_429_and_never_reaches_upstream(self) -> None:
        from server import app as app_mod

        held = [
            app_mod._GEN_SLOTS.acquire(blocking=False)
            for _ in range(app_mod.GEN_CONCURRENCY)
        ]
        self.assertTrue(all(held), "槽位一开始就不是空的，说明别的用例漏了释放")
        try:
            with FakeLlm("这不是 JSON") as fake:
                res = self.client.post("/api/generate", json=self._body(fake))
                self.assertEqual(fake.seen, [], "被拒的请求不该打到上游")
        finally:
            for _ in held:
                app_mod._GEN_SLOTS.release()
        self.assertEqual(res.status_code, 429, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_busy")
        self.assertEqual(res.headers.get("retry-after"), "20")

    def test_slot_is_released_after_a_failed_run(self) -> None:
        """失败路径也必须释放，否则几次报错之后这个进程就永久 429 了。"""
        from server import app as app_mod

        with FakeLlm("这不是 JSON") as fake:
            res = self.client.post("/api/generate", json=self._body(fake))
        self.assertEqual(res.status_code, 502, res.text)
        got = [
            app_mod._GEN_SLOTS.acquire(blocking=False)
            for _ in range(app_mod.GEN_CONCURRENCY)
        ]
        try:
            self.assertTrue(all(got), "生成失败后槽位没有还回来")
        finally:
            for ok in got:
                if ok:
                    app_mod._GEN_SLOTS.release()


def _sockaddr(ip: str, port: int = 443):
    return [(2, 1, 6, "", (ip, port))]


class BaseUrlGuardTest(unittest.TestCase):
    """BYOK 的 `base_url` 是一条出站通道：不能拿来打内网。

    判定看解析后的 IP，所以「像是公网」的域名也挡得住。这里的 DNS 全部 mock 掉：
    测试不该依赖网络，也不该因为某天台积网络策略变了就红。"""

    def _assert_rejected(self, url: str, fragment: str) -> None:
        with self.assertRaises(llm.LlmError) as ctx:
            llm.check_base_url(url)
        self.assertEqual(ctx.exception.code, "llm_bad_base_url")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn(fragment, str(ctx.exception))

    def test_loopback_and_private_are_rejected(self) -> None:
        for url in (
            "http://127.0.0.1:8080/v1",
            "http://localhost:11434/v1",
            "http://10.0.0.5/v1",
            "http://192.168.1.20:8000/v1",
            "http://[::1]:8000/v1",
            "http://0.0.0.0:8000/v1",
        ):
            with self.subTest(url=url):
                self._assert_rejected(url, "只允许公网")

    def test_link_local_is_rejected_even_when_private_is_allowed(self) -> None:
        """云元数据端点没有正当用途，开关打开也不放。"""
        with mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: "1"}):
            self._assert_rejected(
                "http://169.254.169.254/latest/meta-data/", "链路本地"
            )

    def test_private_allowed_by_opt_in(self) -> None:
        """本机 Ollama 是正当用法：显式打开开关就放行。"""
        with mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: "1"}):
            llm.check_base_url("http://127.0.0.1:11434/v1")

    def test_public_host_passes(self) -> None:
        with (
            mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: ""}),
            mock.patch(
                "server.llm.socket.getaddrinfo",
                return_value=_sockaddr("93.184.216.34"),
            ),
        ):
            llm.check_base_url("https://api.example.com/v1")

    def test_domain_pointing_at_loopback_is_rejected(self) -> None:
        """`127.0.0.1.nip.io` 这类域名长得像公网，解析出来还是环回。"""
        with (
            mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: ""}),
            mock.patch(
                "server.llm.socket.getaddrinfo",
                return_value=_sockaddr("127.0.0.1"),
            ),
        ):
            self._assert_rejected("https://127.0.0.1.nip.io/v1", "只允许公网")

    def test_unknown_host_is_a_client_error(self) -> None:
        import socket as socket_mod

        with (
            mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: ""}),
            mock.patch(
                "server.llm.socket.getaddrinfo",
                side_effect=socket_mod.gaierror(-2, "Name or service not known"),
            ),
        ):
            self._assert_rejected("https://nope.invalid/v1", "解析不了")

    def test_missing_host_is_rejected(self) -> None:
        self._assert_rejected("http:///v1", "缺少主机名")

    def test_pinned_connection_dials_the_validated_ip(self) -> None:
        """校验出的 IP 必须真正用于拨号；只校验不固定等于没防 DNS 重绑定。"""
        conn = llm._PinnedHTTPConnection("api.example.com", "93.184.216.34")
        with mock.patch.object(llm.socket, "create_connection") as dial:
            conn.connect()
        self.assertEqual(dial.call_args.args[0][0], "93.184.216.34")

    def test_pinned_handler_uses_same_ip_for_check_and_connect(self) -> None:
        """https_open 解析出的 IP 要原样转给连接类，不能让 urllib 再解析一次主机名。"""
        handler = llm._PinnedHTTPSHandler()
        req = urllib.request.Request("https://api.example.com/v1/chat")
        with (
            mock.patch.object(
                llm, "_resolve_validate_ip", return_value="93.184.216.34"
            ) as resolve,
            mock.patch.object(handler, "do_open") as open_conn,
        ):
            handler.https_open(req)
        resolve.assert_called_once_with(req.full_url)
        self.assertEqual(open_conn.call_args.args[0], llm._PinnedHTTPSConnection)
        self.assertEqual(open_conn.call_args.kwargs["pinned_ip"], "93.184.216.34")


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class GenerateGuardTest(unittest.TestCase):
    """守卫接在 `/api/generate` 上，而不只是躺在函数里。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        cls.answers = complete_intake(cls.client)

    def test_private_base_url_never_reaches_the_network(self) -> None:
        body = {
            "lang": "fr",
            "answers": self.answers,
            "llm": {
                "base_url": "http://169.254.169.254/latest/meta-data/",
                "api_key": "k",
                "model": "m",
            },
        }
        with mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: ""}):
            res = self.client.post("/api/generate", json=body)
        self.assertEqual(res.status_code, 400, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_bad_base_url")

    def test_upstream_error_body_never_reaches_the_browser(self) -> None:
        with (
            FakeLlm(mode="server_error") as fake,
            mock.patch.dict(os.environ, {llm.ENV_ALLOW_PRIVATE: "1"}),
            self.assertLogs("fanchor.llm", level="WARNING"),
        ):
            body = {
                "lang": "fr",
                "answers": self.answers,
                "llm": {"base_url": fake.base_url, "api_key": KEY, "model": "m"},
            }
            res = self.client.post("/api/generate", json=body)
        self.assertEqual(res.status_code, 502, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_http_error")
        self.assertNotIn(ERROR_MARKER, res.text)
