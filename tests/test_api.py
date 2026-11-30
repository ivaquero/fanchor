"""HTTP 层冒烟测试：登录 → 两种语言各走一遍 intake，直到简报与历史。

依赖 fastapi + httpx；没装时整组跳过，不让纯引擎环境（CI 的最小依赖）失败。
"""

from __future__ import annotations

import os
import re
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

CODE = "test-code"
MEMBER = "测试员"


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="anchor-test-")
        cls.env = mock.patch.dict(
            os.environ,
            {"ANCHOR_TEAM_CODES": CODE, "ANCHOR_DATA_DIR": cls.tmp.name},
        )
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.client = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        res = cls.client.post("/api/login", json={"code": CODE, "name": MEMBER})
        assert res.status_code == 200, res.text

    def test_requires_login(self) -> None:
        """没带 cookie 的客户端拿不到任何业务接口。"""
        anon = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        for path in ("/api/profiles", "/api/history", "/api/capabilities"):
            with self.subTest(path=path):
                self.assertEqual(anon.get(path).status_code, 401)
        self.assertEqual(anon.get("/healthz").status_code, 200)

    def test_login_flow(self) -> None:
        fresh = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        self.assertFalse(fresh.get("/api/session").json()["authenticated"])
        bad = fresh.post("/api/login", json={"code": "nope", "name": "x"})
        self.assertEqual(bad.status_code, 401)
        ok = fresh.post("/api/login", json={"code": CODE, "name": "  "})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["member"], "团队成员")
        self.assertTrue(fresh.get("/api/session").json()["authenticated"])

    def test_frontend_is_built(self) -> None:
        """前端产物入库：首页可直接打开，带哈希的 /assets 资源也取得到。"""
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200, page.text[:200])
        self.assertIn("text/html", page.headers.get("content-type", ""))
        found = re.search(r'<script[^>]+src="(/assets/[^"]+)"', page.text)
        self.assertIsNotNone(
            found, "首页没有引用 /assets 下的构建产物，先跑 pnpm build"
        )
        assert found is not None  # 上一行是给人看的断言，类型检查认这一行
        asset = self.client.get(found.group(1))
        self.assertEqual(asset.status_code, 200)
        self.assertIn("javascript", asset.headers.get("content-type", ""))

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
        self.assertEqual(got["member"], MEMBER)
        self.assertEqual(got["questions"], 30)

        other = TestClient(app)  # ty: ignore[not-callable, invalid-argument-type]
        other.post("/api/login", json={"code": CODE, "name": "另一个人"})
        self.assertEqual(other.delete(f"/api/history/{run_id}").status_code, 403)

        self.assertEqual(self.client.delete(f"/api/history/{run_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/history/{run_id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
