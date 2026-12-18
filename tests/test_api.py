"""HTTP 层冒烟测试：无登录、无身份 → 三种语言各走一遍 intake，直到简报。

依赖 fastapi + httpx；没装时整组跳过，不让纯引擎环境（CI 的最小依赖）失败。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from tests._intake import complete_intake

try:
    from fastapi.testclient import TestClient  # ty: ignore[import-not-found]

    from server.app import app
except (ImportError, RuntimeError):  # pragma: no cover - 纯引擎环境 / 缺 httpx
    # RuntimeError：新版 starlette 在没有 httpx 时不是 ImportError 而是直接抛这个，
    # 不接住的话最小依赖环境会「错误」而不是「跳过」。
    TestClient = None  # type: ignore[assignment]
    app = None  # type: ignore[assignment]


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]

    def test_no_storage_endpoints(self) -> None:
        """服务端零存储：历史与会话端点都已删除，别处再冒出「存一下」就是回归。"""
        for path in ("/api/history", "/api/history/x", "/api/session"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_security_headers_on_html_and_api(self) -> None:
        """Key 在 localStorage 里，站点被注入就等于 Key 被读走 —— 头必须每处都在。"""
        for path in ("/", "/api/profiles", "/healthz"):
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

    def test_frontend_is_served(self) -> None:
        """前端源码直接托管：首页、脚本、样式都能取到，且不依赖任何构建产物。"""
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200, page.text[:200])
        self.assertIn("text/html", page.headers.get("content-type", ""))
        self.assertIn("/app.js", page.text)
        self.assertIn("/style.css", page.text)
        # app.js 里 `import * as db from "./history.js"`：少托管一个文件，整页白屏。
        for path, kind in (
            ("/app.js", "javascript"),
            ("/history.js", "javascript"),
            ("/style.css", "css"),
        ):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 200)
                self.assertIn(kind, res.headers.get("content-type", ""))

    def test_static_assets_revalidate(self) -> None:
        """重新发布后普通刷新即见新版样式：静态资源必须回源校验，不能被浏览器扣成旧版。"""
        for path in ("/", "/app.js", "/style.css"):
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.headers.get("cache-control"), "no-cache")

    def test_healthz(self) -> None:
        res = self.client.get("/healthz")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["langs"], ["en", "es", "fr"])

    def test_profiles_report_native_language(self) -> None:
        """前端按钮写目标语言的自称，来源必须是档案而不是前端写死的二元判断。"""
        body = self.client.get("/api/profiles").json()
        native = {item["lang"]: item["native"] for item in body}
        self.assertEqual(native["en"], "English")
        self.assertEqual(native["fr"], "Français")
        self.assertEqual(native["es"], "Español")

    def test_intake_to_brief(self) -> None:
        for lang in ("en", "fr", "es"):
            with self.subTest(lang=lang):
                answers = complete_intake(self.client, lang)
                res = self.client.post(
                    "/api/brief",
                    json={"lang": lang, "answers": answers, "memory": {}},
                )
                self.assertEqual(res.status_code, 200, res.text)
                self.assertIn("## 已收集参数", res.json()["brief"])

    def test_draft_schema_is_served(self) -> None:
        res = self.client.get("/api/draft/schema")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["required"], ["meta", "host", "parts"])

    def test_prompt_endpoint(self) -> None:
        answers = complete_intake(self.client, "fr")
        res = self.client.post(
            "/api/prompt", json={"lang": "fr", "answers": answers, "stage": "outline"}
        )
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["stage"], "outline")
        self.assertIn("JSON", data["user"])
        self.assertFalse(res.text.count("${"), "提示词里还有没替换的占位符")

    def test_prompt_with_malformed_outline_is_not_a_500(self) -> None:
        """外部客户端传的 outline 形状不对（parts 是字符串数组 / 非数组）不能冒成 500。"""
        answers = complete_intake(self.client, "fr")
        for outline in ({"parts": ["Intro", "Body", "Close"]}, {"parts": 5}):
            for stage in ("part", "vocab"):
                with self.subTest(stage=stage, outline=outline):
                    res = self.client.post(
                        "/api/prompt",
                        json={
                            "lang": "fr",
                            "answers": answers,
                            "stage": stage,
                            "outline": outline,
                        },
                    )
                    self.assertEqual(res.status_code, 200, res.text)
                    self.assertFalse(res.text.count("${"))

    def test_docs_are_disabled_but_openapi_stays(self) -> None:
        """Swagger UI 走 CDN，会被自家 CSP 拦成空白页；契约改由 openapi.json 提供。"""
        self.assertEqual(self.client.get("/api/docs").status_code, 404)
        res = self.client.get("/openapi.json")
        self.assertEqual(res.status_code, 200, res.text[:200])
        self.assertIn("/api/generate", res.json()["paths"])

    def test_pdf_long_filename_is_not_a_500(self) -> None:
        """超长文件名以前让写中间文件抛 OSError → 500；现在截到 80 字符内。"""
        res = self.client.post(
            "/api/pdf",
            json={
                "lang": "fr",
                "md": "# Titre\n",
                "filename": "a" * 300,
            },
        )
        self.assertIn(res.status_code, (200, 503), res.text[:200])
        if res.status_code == 200:
            self.assertLess(len(res.headers.get("content-disposition", "")), 160)

    def test_pdf_write_failure_is_a_client_error(self) -> None:
        """写中间文件失败（如 Windows 保留名）回 422，不冒成 500。"""
        with mock.patch(
            "server.app.render_pdf_text", side_effect=OSError(22, "Invalid argument")
        ):
            res = self.client.post(
                "/api/pdf", json={"lang": "fr", "md": "# T\n", "filename": "CON"}
            )
        self.assertEqual(res.status_code, 422, res.text)
        self.assertEqual(res.json()["detail"]["code"], "pdf_invalid")

    def test_pdf_busy_is_429(self) -> None:
        """PDF 排版占满并发槽时直接 429，不排在线程池里拖住别的端点。"""
        from server import app as app_mod

        acquired = 0
        while app_mod._PDF_SLOTS.acquire(blocking=False):
            acquired += 1
        try:
            res = self.client.post(
                "/api/pdf", json={"lang": "fr", "md": "# T\n", "filename": "x.md"}
            )
        finally:
            for _ in range(acquired):
                app_mod._PDF_SLOTS.release()
        self.assertEqual(acquired, app_mod.PDF_CONCURRENCY)
        self.assertEqual(res.status_code, 429, res.text)
        self.assertEqual(res.json()["detail"]["code"], "pdf_busy")
        self.assertEqual(res.headers.get("retry-after"), "20")

    def test_mock_render_and_pdf(self) -> None:
        answers = complete_intake(self.client, "fr")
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

    def test_pdf_bad_markdown_is_a_client_error(self) -> None:
        """稿件本身编不出来 → 422（改稿子）；只有 typst 缺席才是 503（改环境）。"""
        res = self.client.post(
            "/api/pdf", json={"lang": "fr", "md": "no title here", "filename": "x"}
        )
        self.assertEqual(res.status_code, 422, res.text)
        self.assertEqual(res.json()["detail"]["code"], "pdf_invalid")

    def test_render_rejects_bad_draft(self) -> None:
        answers = complete_intake(self.client, "fr")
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
        answers = complete_intake(self.client, "fr")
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
        detail = res.json()["detail"]
        self.assertEqual(detail["code"], "llm_bad_request")
        self.assertIn("三项都要填", detail["message"])

        bad = self.client.post(
            "/api/generate",
            json={
                "lang": "fr",
                "answers": answers,
                "llm": {"base_url": "ftp://x", "api_key": "k", "model": "m"},
            },
        )
        self.assertEqual(bad.status_code, 400)
        bad_detail = bad.json()["detail"]
        self.assertEqual(bad_detail["code"], "llm_bad_base_url")
        self.assertIn("http", bad_detail["message"])

    def test_generate_without_channel(self) -> None:
        """没配 FANCHOR_LLM_* 时必须明说不可用，而不是悄悄返回样例。"""
        answers = complete_intake(self.client, "fr")
        env = {
            "FANCHOR_LLM_BASE_URL": "",
            "FANCHOR_LLM_API_KEY": "",
            "FANCHOR_LLM_MODEL": "",
        }
        with mock.patch.dict(os.environ, env):
            res = self.client.post(
                "/api/generate", json={"lang": "fr", "answers": answers}
            )
        self.assertEqual(res.status_code, 503, res.text)
        self.assertEqual(res.json()["detail"]["code"], "llm_unavailable")

    def test_generate_rejects_unfinished_intake(self) -> None:
        """答题没答完就生成，会拿着「简报生成失败」的占位文案去烧额度。"""
        res = self.client.post(
            "/api/generate",
            json={
                "lang": "en",
                "answers": {"level": ["B2"]},
                "llm": {
                    "base_url": "https://example.com/v1",
                    "api_key": "k" * 12,
                    "model": "m",
                },
            },
        )
        self.assertEqual(res.status_code, 409, res.text)
        self.assertIn("intake", res.json()["detail"])

    def test_mock_says_so_when_the_scenario_has_no_bank(self) -> None:
        """样例没有这个场地的题库时明说，不要拿别的场地的题顶上。"""
        res = self.client.post(
            "/api/mock", json={"lang": "en", "answers": {"scenario": ["outdoor"]}}
        )
        self.assertEqual(res.status_code, 404, res.text)
        self.assertEqual(res.json()["detail"]["code"], "mock_unavailable")

    def test_mock_matches_the_chosen_scenario(self) -> None:
        res = self.client.post(
            "/api/mock",
            json={"lang": "en", "answers": {"scenario": ["supermarket"]}},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["draft"]["meta"]["kind"], "field_script")


if __name__ == "__main__":
    unittest.main()
