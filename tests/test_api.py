"""HTTP 层冒烟测试：无登录 → 两种语言各走一遍 intake，直到简报与历史。

依赖 fastapi + httpx；没装时整组跳过，不让纯引擎环境（CI 的最小依赖）失败。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient  # ty: ignore[import-not-found]

    from server.app import app
except (ImportError, RuntimeError):  # pragma: no cover - 纯引擎环境 / 缺 httpx
    # RuntimeError：新版 starlette 在没有 httpx 时不是 ImportError 而是直接抛这个，
    # 不接住的话最小依赖环境会「错误」而不是「跳过」。
    TestClient = None  # type: ignore[assignment]
    app = None  # type: ignore[assignment]

# 现在没有登录：身份是浏览器生成的 uid，走请求头。两个值用来验隔离。
UID = "0123456789abcdef0123456789abcdef"
OTHER = "fedcba9876543210fedcba9876543210"


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="anchor-test-")
        cls.env = mock.patch.dict(os.environ, {"ANCHOR_DATA_DIR": cls.tmp.name})
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.client = TestClient(  # ty: ignore[not-callable]
            app,  # ty: ignore[invalid-argument-type]
            headers={"x-anchor-uid": UID},
        )

    def test_anonymous_can_use_but_not_save(self) -> None:
        """不带 uid 也能答题、渲染；只是历史是空的、也存不进去。"""
        anon = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        for path in ("/api/profiles", "/api/capabilities"):
            with self.subTest(path=path):
                self.assertEqual(anon.get(path).status_code, 200)
        self.assertEqual(anon.get("/api/history").json()["runs"], [])
        res = anon.post("/api/history", json={"lang": "fr", "md": "# x\n\n正文"})
        self.assertEqual(res.status_code, 400)
        self.assertIn("X-Anchor-Uid", res.json()["detail"])

    def test_session_reports_local_uid(self) -> None:
        body = self.client.get("/api/session").json()
        self.assertEqual(body["uid"], UID)
        self.assertEqual(body["member"], f"访客 {UID[:6]}")
        self.assertTrue(body["byok"])

    def test_security_headers_on_html_and_api(self) -> None:
        """Key 在 localStorage 里，站点被注入就等于 Key 被读走 —— 头必须每处都在。"""
        for path in ("/", "/api/profiles", "/api/session"):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(res.headers.get("referrer-policy"), "no-referrer")
                csp = res.headers.get("content-security-policy", "")
                self.assertIn("script-src 'self'", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertIn("object-src 'none'", csp)
                self.assertNotIn("unsafe-inline", csp)

    def test_html_has_no_inline_handler(self) -> None:
        """CSP 禁内联脚本；页面里留一个 `onclick=` 就会静默失效。"""
        html = self.client.get("/").text
        self.assertNotIn("onclick=", html)
        self.assertNotIn("<script>", html)

    def test_bad_uid_is_ignored(self) -> None:
        """畸形头不当身份用，更不该被当成别人的 uid。"""
        weird = TestClient(  # ty: ignore[not-callable]
            app,  # ty: ignore[invalid-argument-type]
            headers={"x-anchor-uid": "../../etc/passwd"},
        )
        self.assertEqual(weird.get("/api/session").json()["uid"], "")
        self.assertEqual(weird.get("/api/history").json()["runs"], [])

    def test_frontend_is_served(self) -> None:
        """前端源码直接托管：首页、脚本、样式都能取到，且不依赖任何构建产物。"""
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200, page.text[:200])
        self.assertIn("text/html", page.headers.get("content-type", ""))
        self.assertIn("/src/app.js", page.text)
        self.assertIn("/src/style.css", page.text)
        for path, kind in (("/src/app.js", "javascript"), ("/src/style.css", "css")):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 200)
                self.assertIn(kind, res.headers.get("content-type", ""))

    def test_healthz(self) -> None:
        res = self.client.get("/healthz")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["langs"], ["es", "fr"])

    def test_intake_to_brief(self) -> None:
        for lang in ("fr", "es"):
            with self.subTest(lang=lang):
                answers: dict[str, list[str]] = {}
                memory: dict = {}
                done = False
                for _ in range(12):
                    res = self.client.post(
                        "/api/answer",
                        json={"lang": lang, "answers": answers, "memory": memory},
                    )
                    self.assertEqual(res.status_code, 200, res.text)
                    data = res.json()
                    answers, memory = data["answers"], data["memory"]
                    if data["done"]:
                        done = True
                        break
                    seen: set[str] = set()
                    submits = []
                    for item in data["payload"]:
                        if item["parent_key"] in seen:
                            continue
                        seen.add(item["parent_key"])
                        picks = [
                            o["value"] for o in item["options"] if o["recommended"]
                        ] or [item["options"][0]["value"]]
                        submits.append(
                            {
                                "key": item["id"],
                                "choices": picks[: item["maxChoices"] or 1],
                            }
                        )
                    res = self.client.post(
                        "/api/answer",
                        json={
                            "lang": lang,
                            "answers": answers,
                            "memory": memory,
                            "submits": submits,
                        },
                    )
                    self.assertEqual(res.status_code, 200, res.text)
                    data = res.json()
                    answers, memory = data["answers"], data["memory"]
                    done = data["done"]
                self.assertTrue(done, "12 轮内没有走完 intake")

                res = self.client.post(
                    "/api/brief",
                    json={"lang": lang, "answers": answers, "memory": memory},
                )
                self.assertEqual(res.status_code, 200, res.text)
                self.assertIn("## 已收集参数", res.json()["brief"])

    def _intake(self, lang: str) -> dict[str, list[str]]:
        """走完 intake，返回最终 answers。"""
        answers: dict[str, list[str]] = {}
        memory: dict = {}
        for _ in range(12):
            res = self.client.post(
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
            res = self.client.post(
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
        self.fail("12 轮内没有走完 intake")

    def test_draft_schema_is_served(self) -> None:
        res = self.client.get("/api/draft/schema")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["required"], ["meta", "host", "parts"])

    def test_prompt_endpoint(self) -> None:
        answers = self._intake("fr")
        res = self.client.post(
            "/api/prompt", json={"lang": "fr", "answers": answers, "stage": "outline"}
        )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["stage"], "outline")
        self.assertIn("JSON", data["user"])
        self.assertFalse(res.text.count("${"), "提示词里还有没替换的占位符")

    def test_mock_render_and_pdf(self) -> None:
        answers = self._intake("fr")
        mock = self.client.post("/api/mock", json={"lang": "fr", "answers": answers})
        self.assertEqual(mock.status_code, 200, mock.text)
        body = mock.json()
        self.assertTrue(body["mock"])

        res = self.client.post(
            "/api/render",
            json={"lang": "fr", "answers": answers, "draft": body["draft"]},
        )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertGreaterEqual(data["stats"]["questions"], 12)
        self.assertTrue(data["md"].startswith("# "))
        self.assertEqual(data["bank"]["meta"]["slug"], body["source"])

        pdf = self.client.post(
            "/api/pdf",
            json={"lang": "fr", "md": data["md"], "filename": "script.md"},
        )
        if pdf.status_code == 503:
            self.assertEqual(pdf.json()["detail"]["code"], "pdf_unavailable")
        else:
            self.assertEqual(pdf.status_code, 200, pdf.text)
            self.assertTrue(pdf.content.startswith(b"%PDF"))

    def test_render_rejects_bad_draft(self) -> None:
        answers = self._intake("fr")
        draft = self.client.post(
            "/api/mock", json={"lang": "fr", "answers": answers}
        ).json()["draft"]
        draft["parts"][0]["questions"][0]["text"] = "这道题是中文的"
        res = self.client.post(
            "/api/render", json={"lang": "fr", "answers": answers, "draft": draft}
        )
        self.assertEqual(res.status_code, 422)
        self.assertEqual(res.json()["detail"]["code"], "draft_invalid")

    def test_bad_choice_is_rejected(self) -> None:
        res = self.client.post(
            "/api/answer",
            json={
                "lang": "fr",
                "answers": {},
                "submits": [{"key": "scenario", "choices": ["mars"]}],
            },
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("scenario", res.json()["detail"])

    def test_unknown_lang(self) -> None:
        res = self.client.post("/api/answer", json={"lang": "de", "answers": {}})
        self.assertEqual(res.status_code, 404)

    def test_capabilities_reports_llm(self) -> None:
        res = self.client.get("/api/capabilities")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsInstance(body["llm"], bool)
        self.assertTrue(body["mock"])

    def test_generate_rejects_incomplete_llm(self) -> None:
        """BYOK 三项缺一项时当场 400，不要拿着半套去请求模型服务。"""
        answers = self._intake("fr")
        res = self.client.post(
            "/api/generate",
            json={
                "lang": "fr",
                "answers": answers,
                "llm": {
                    "base_url": "https://example.com/v1",
                    "api_key": "",
                    "model": "m",
                },
            },
        )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("三项都要填", res.json()["detail"])

        bad = self.client.post(
            "/api/generate",
            json={
                "lang": "fr",
                "answers": answers,
                "llm": {"base_url": "ftp://x", "api_key": "k", "model": "m"},
            },
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("http", bad.json()["detail"])

    def test_generate_without_channel(self) -> None:
        """没配 ANCHOR_LLM_* 时必须明说不可用，而不是悄悄返回样例。"""
        answers = self._intake("fr")
        env = {
            "ANCHOR_LLM_BASE_URL": "",
            "ANCHOR_LLM_API_KEY": "",
            "ANCHOR_LLM_MODEL": "",
        }
        with mock.patch.dict(os.environ, env):
            res = self.client.post(
                "/api/generate", json={"lang": "fr", "answers": answers}
            )
        self.assertEqual(res.status_code, 503, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_unavailable")

    def test_history_roundtrip(self) -> None:
        """存 → 列 → 取 → 别人删不掉 → 自己删掉。"""
        answers = self._intake("fr")
        mock_body = self.client.post(
            "/api/mock", json={"lang": "fr", "answers": answers}
        ).json()
        md = self.client.post(
            "/api/render",
            json={"lang": "fr", "answers": answers, "draft": mock_body["draft"]},
        ).json()["md"]

        saved = self.client.post(
            "/api/history",
            json={
                "lang": "fr",
                "md": md,
                "stats": {"questions": 30, "minutes": 90},
                "slug": mock_body["source"],
            },
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        run_id = saved.json()["id"]

        listing = self.client.get("/api/history").json()
        self.assertTrue(any(r["id"] == run_id for r in listing["runs"]))
        got = self.client.get(f"/api/history/{run_id}").json()
        self.assertEqual(got["md"], md)
        self.assertEqual(got["questions"], 30)

        self.assertEqual(got["member"], UID)

        # 换一个 uid：列表里看不到，按 id 也取不到（一律当不存在，不透露有这条）
        other = TestClient(  # ty: ignore[not-callable]
            app,  # ty: ignore[invalid-argument-type]
            headers={"x-anchor-uid": OTHER},
        )
        self.assertEqual(other.get("/api/history").json()["runs"], [])
        self.assertEqual(other.get(f"/api/history/{run_id}").status_code, 404)
        self.assertEqual(other.delete(f"/api/history/{run_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/history/{run_id}").status_code, 200)

        self.assertEqual(self.client.delete(f"/api/history/{run_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/history/{run_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
