"""HTTP 层冒烟测试：两种语言各走一遍 intake，直到简报。

依赖 fastapi + httpx；没装时整组跳过，不让纯引擎环境（CI 的最小依赖）失败。
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient  # ty: ignore[import-not-found]

    from server.app import app
except ImportError:  # pragma: no cover - 纯引擎环境
    TestClient = None  # type: ignore[assignment]
    app = None  # type: ignore[assignment]


@unittest.skipIf(TestClient is None, "未安装 fastapi / httpx")
class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)  # ty: ignore[not-callable]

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


if __name__ == "__main__":
    unittest.main()
