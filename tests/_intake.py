"""HTTP 层 intake 驱动器（测试共享）。

`test_api.py` 与 `test_byok.py` 都需要「把关卡走完，拿到 answers 再打别的端点」。
以前两处各写一份循环，改一处漏一处 —— 加一条选项约束就要同时改两个文件。
"""

from __future__ import annotations

from typing import Any


def complete_intake(
    client: Any, lang: str = "fr", *, rounds: int = 12
) -> dict[str, list[str]]:
    """按每屏首选项走完 intake，返回最终 answers；走不完抛 AssertionError。"""
    answers: dict[str, list[str]] = {}
    memory: dict[str, Any] = {}
    for _ in range(rounds):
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
    raise AssertionError(f"{rounds} 轮内没有走完 intake（lang={lang}）")
