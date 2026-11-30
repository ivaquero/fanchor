"""引擎回归：全部语言、完整 intake、简报与题库闸门。

用标准库 unittest，不引入 pytest：发布环境只需要 fastapi/uvicorn，测试在任何
Python 3.11+ 上都能跑。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from engine.corner_bank import validate_bank
from engine.corner_config import ConfigError, load_config
from engine.corner_skill import SkillSession
from engine.profile import load_profile, use
from tools.packages import LANGS

ROOT = Path(__file__).resolve().parent.parent


def profile(lang: str):
    return load_profile(ROOT / "data" / lang / "profile.json")


class IntakeTest(unittest.TestCase):
    def test_profiles_load(self) -> None:
        for lang in LANGS:
            with use(profile(lang)):
                cfg = load_config()
                # 目录名 == SKILL.md 的 name == identity.SKILL_NAME，三者不一致宿主就不加载。
                name = cfg.meta["skill_name"]
                skill_md = ROOT / name / "SKILL.md"
                self.assertTrue(skill_md.is_file(), f"技能包目录缺失：{name}")
                self.assertIn(f"name: {name}", skill_md.read_text(encoding="utf-8"))
                self.assertEqual(cfg.meta["skill_name"], profile(lang).skill_name)

    def test_full_intake_both_langs(self) -> None:
        for lang in LANGS:
            with self.subTest(lang=lang), use(profile(lang)):
                session = SkillSession(load_config(), persist_memory=False)
                for _ in range(12):
                    payload = session.ask_next()
                    if not payload:
                        break
                    seen: set[str] = set()
                    for item in payload:
                        if item["parent_key"] in seen:
                            continue
                        seen.add(item["parent_key"])
                        picks = [
                            o["value"] for o in item["options"] if o["recommended"]
                        ] or [item["options"][0]["value"]]
                        session.submit(item["id"], picks[: item["maxChoices"] or 1])
                self.assertEqual(session.ask_next(), [])
                brief = session.preview_brief()
                self.assertIn("## 已收集参数", brief)
                self.assertGreater(len(brief), 400)

    def test_memory_is_injected(self) -> None:
        """Web 端不读盘：记忆只能来自请求，且只改顺序、不代答。"""
        with use(profile("fr")):
            first = SkillSession(load_config(), persist_memory=False)
            first.submit("level", ["B2"])
            self.assertIsNotNone(first.memory)
            assert first.memory is not None
            self.assertEqual(first.memory.to_dict()["answers"][""]["level"], ["B2"])

            second = SkillSession(
                load_config(),
                answers={"scenario": ["table"]},
                memory=first.memory,
                persist_memory=False,
            )
            level = next(q for q in second.ask_next() if q["parent_key"] == "level")
            self.assertEqual(level["options"][0]["value"], "B2")
            self.assertIn("上次", level["options"][0]["description"])

    def test_choice_limit_survives_grouping(self) -> None:
        with use(profile("fr")):
            session = SkillSession(load_config(), persist_memory=False)
            session.submit("scenario", ["table"])
            payload = session.ask_next()
            grammar = [q for q in payload if q["parent_key"] == "grammar_primary"]
            self.assertGreaterEqual(len(grammar), 2, "一级语法点应被拆成多组")
            session.submit(
                grammar[0]["id"],
                [grammar[0]["options"][0]["value"], grammar[0]["options"][1]["value"]],
            )
            with self.assertRaises(ConfigError):
                session.submit(grammar[1]["id"], [grammar[1]["options"][0]["value"]])


class BankTest(unittest.TestCase):
    def test_seed_banks_pass(self) -> None:
        for lang in LANGS:
            with use(profile(lang)):
                cfg = load_config()
                banks = sorted(
                    (ROOT / "data" / lang / "assets" / "questions").glob("*.json")
                )
                self.assertTrue(banks, f"{lang} 没有初始题库")
                for path in banks:
                    with self.subTest(lang=lang, bank=path.name):
                        self.assertEqual(validate_bank(path, cfg), [])


if __name__ == "__main__":
    unittest.main()
