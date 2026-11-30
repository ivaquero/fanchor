"""BYOK 链路：Key 转发、SSE 累积、错误映射、Key 不出现在任何回显里。

这条链路以前只靠临时脚本验过（假模型 + 真 HTTP），改一次代码就得重写一遍。
现在固化成测试：不需要真 Key、不消耗额度、不联网。`tests/fake_llm.py` 是夹具。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from server import llm
from tests.fake_llm import FakeLlm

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

    def test_bad_key_is_mapped_to_auth(self) -> None:
        with FakeLlm(mode="auth") as fake, self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题", settings_override=_cfg(fake))
        self.assertEqual(ctx.exception.code, "llm_auth")
        self.assertEqual(ctx.exception.status, 502)
        self.assertNotIn(KEY, str(ctx.exception))

    def test_timeout_is_mapped(self) -> None:
        with FakeLlm(mode="hang") as fake, self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题", settings_override=_cfg(fake, timeout=0.4))
        self.assertEqual(ctx.exception.code, "llm_timeout")

    def test_no_channel_at_all(self) -> None:
        with self.assertRaises(llm.LlmError) as ctx:
            llm.chat("说明", "问题")
        self.assertEqual(ctx.exception.code, "llm_unavailable")
        self.assertEqual(ctx.exception.status, 503)

    def test_settings_repr_hides_key(self) -> None:
        """一次 print 或异常回溯就会把 Key 写进日志，repr 必须藏。"""
        shown = repr(llm.LlmSettings(base_url="http://x/v1", api_key=KEY, model="m"))
        self.assertNotIn(KEY, shown)


def _answers(client, lang: str = "fr") -> dict[str, list[str]]:
    """走完 intake，拿到 `/api/generate` 需要的答题参数。"""
    answers: dict[str, list[str]] = {}
    memory: dict = {}
    for _ in range(12):
        res = client.post(
            "/api/answer", json={"lang": lang, "answers": answers, "memory": memory}
        )
        data = res.json()
        answers, memory = data["answers"], data["memory"]
        if data["done"]:
            return answers
        seen: set[str] = set()
        submits = []
        for item in data["payload"]:
            if item["parent_key"] in seen:
                continue
            seen.add(item["parent_key"])
            picks = [o["value"] for o in item["options"] if o["recommended"]] or [
                item["options"][0]["value"]
            ]
            submits.append(
                {"key": item["id"], "choices": picks[: item["maxChoices"] or 1]}
            )
        res = client.post(
            "/api/answer",
            json={
                "lang": lang,
                "answers": answers,
                "memory": memory,
                "submits": submits,
            },
        )
        data = res.json()
        answers, memory = data["answers"], data["memory"]
        if data["done"]:
            return answers
    raise AssertionError("12 轮内没有走完 intake")


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class GenerateByokTest(unittest.TestCase):
    """`/api/generate` 这一层：请求体里的 `llm` 块真的被用上，错误码传到前端。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="anchor-byok-")
        cls.env = mock.patch.dict(
            os.environ, {"ANCHOR_DATA_DIR": cls.tmp.name}, clear=False
        )
        cls.env.start()
        for name in (llm.ENV_BASE, llm.ENV_KEY, llm.ENV_MODEL):
            os.environ.pop(name, None)
        cls.addClassCleanup(cls.env.stop)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.client = TestClient(  # ty: ignore[not-callable]
            app,  # ty: ignore[invalid-argument-type]
            headers={"x-anchor-uid": "0123456789abcdef0123456789abcdef"},
        )
        cls.answers = _answers(cls.client)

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
