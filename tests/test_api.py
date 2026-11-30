"""HTTP 层冒烟测试：两种语言各走一遍 intake，直到简报。

依赖 fastapi + httpx；没装时整组跳过，不让纯引擎环境（CI 的最小依赖）失败。
"""

from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
