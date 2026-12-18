"""生成管线回归：题库 → 草稿 → 渲染 → md → PDF。

闸门顺序与线上一致：草稿契约 → 题库结构 → md 回查 → 排版。这里把仓库里现有
题库当成「黄金样例」逐份反推再渲染 —— 只要任何一份渲染不出可过闸门的产物，
说明渲染器比手写更容易出错，那就不能上线。"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from engine.corner_bank import (
    load_bank,
    validate_bank_dict,
    verify_md_text,
)
from engine.corner_config import load_config
from engine.corner_pdf import PdfError, render_pdf_text
from engine.corner_skill import SkillSession
from engine.draft import DraftError, from_bank, normalize, validate
from engine.profile import load_profile, use
from engine.prompt import draft_schema, outline, part, vocab
from engine.render import render_draft
from tools.packages import LANGS

ROOT = Path(__file__).resolve().parent.parent


def profile(lang: str):
    return load_profile(ROOT / "data" / lang / "profile.json")


def answers_for(lang: str) -> dict[str, list[str]]:
    """走一遍 intake（推荐项优先），拿到一份真实可用的答题结果。"""
    with use(profile(lang)):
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
                    o["value"] for o in item["options"] if o.get("recommended")
                ] or [item["options"][0]["value"]]
                session.submit(item["id"], picks[: item["maxChoices"] or 1])
        return session.answers


class RoundTripTest(unittest.TestCase):
    """每份现有题库都必须能渲染回一份过闸门的 md 与同结构的题库。"""

    def test_every_bank_round_trips(self) -> None:
        checked = 0
        expected = 0
        for lang in LANGS:
            with use(profile(lang)):
                cfg = load_config()
                banks = sorted(profile(lang).questions.glob("*.json"))
                self.assertTrue(banks, f"{lang} 没有题库，闸门覆盖不够")
                expected += len(banks)
                for path in banks:
                    with self.subTest(bank=path.stem):
                        source = load_bank(path)
                        draft = from_bank(source)
                        out = render_draft(draft, cfg, profile=profile(lang))

                        self.assertEqual(
                            [q["text"] for q in out.bank["questions"]],
                            [q["text"] for q in source["questions"]],
                            "题文顺序必须原样保留",
                        )
                        self.assertEqual(
                            [q["cefr"] for q in out.bank["questions"]],
                            [q["cefr"] for q in source["questions"]],
                        )
                        self.assertEqual(validate_bank_dict(out.bank, cfg), [])
                        self.assertEqual(verify_md_text(out.bank, out.markdown), [])
                        checked += 1
        self.assertEqual(checked, expected, "有题库没被渲染检查")

    def test_markdown_carries_every_question(self) -> None:
        with use(profile("fr")):
            cfg = load_config()
            bank = load_bank(ROOT / "data/fr/assets/questions/apprendre-anglais.json")
            out = render_draft(from_bank(bank), cfg, profile=profile("fr"))
            for q in bank["questions"]:
                self.assertIn(q["text"], out.markdown)
            self.assertIn("# ", out.markdown.splitlines()[0])
            # 题面行必须以反斜杠收尾，PDF 才能把它和「问题总览」区分开。
            q_line = next(x for x in out.markdown.splitlines() if x.startswith("1. "))
            self.assertTrue(q_line.endswith("\\"))


class DraftRuleTest(unittest.TestCase):
    """契约本身：错的地方要指到具体字段，而不是一句「不合法」。"""

    def setUp(self) -> None:
        self.lang = "fr"
        with use(profile(self.lang)):
            self.cfg = load_config()
            bank = load_bank(ROOT / "data/fr/assets/questions/apprendre-anglais.json")
            self.draft = normalize(from_bank(bank))

    def test_clean_draft_passes(self) -> None:
        with use(profile(self.lang)):
            self.assertEqual(validate(self.draft, self.cfg), [])

    def test_newlines_and_separator_in_model_text_do_not_break_render(self) -> None:
        """题文含换行、提示词含 `·` 时，normalize 折叠 / 替换后仍能渲染并过回查。

        修复前这两种都会让整次生成在最后一步 422 `render_failed`（md 的题面行被
        换行拆断、提示词被 `·` 拆成多条），错误还指向「文稿与题库不一致」。"""
        draft = normalize(self.draft)
        q = draft["parts"][0]["questions"][0]
        q["text"] = "Que pensez-vous du cinéma ?\nExpliquez pourquoi."
        q["hints"] = ["a·b", "c", "d"]
        with use(profile(self.lang)):
            out = render_draft(draft, self.cfg, profile=profile(self.lang))
            self.assertEqual(verify_md_text(out.bank, out.markdown), [])
        hit = next(
            q
            for q in out.bank["questions"]
            if q["text"].startswith("Que pensez-vous du cinéma")
        )
        self.assertEqual(hit["text"], "Que pensez-vous du cinéma ? Expliquez pourquoi.")
        self.assertEqual(hit["hints"], ["a-b", "c", "d"])

    def test_cjk_is_rejected(self) -> None:
        draft = normalize(self.draft)
        draft["parts"][0]["questions"][0]["text"] = "你喜欢学英语吗？"
        with use(profile(self.lang)):
            errors = validate(draft, self.cfg)
        self.assertTrue(any("非目标语言" in e for e in errors), errors)

    def test_duplicate_question_is_rejected(self) -> None:
        draft = normalize(self.draft)
        first = draft["parts"][0]["questions"][0]["text"]
        draft["parts"][0]["questions"][1]["text"] = first
        with use(profile(self.lang)):
            errors = validate(draft, self.cfg)
        self.assertTrue(any("重复" in e for e in errors), errors)

    def test_wrong_total_is_rejected(self) -> None:
        draft = normalize(self.draft)
        draft["parts"][0]["questions"] = draft["parts"][0]["questions"][:3]
        with use(profile(self.lang)):
            errors = validate(draft, self.cfg)
        self.assertTrue(any("总题数" in e for e in errors), errors)

    def test_hint_count_is_checked(self) -> None:
        draft = normalize(self.draft)
        draft["parts"][0]["questions"][0]["hints"] = ["un", "deux"]
        with use(profile(self.lang)):
            errors = validate(draft, self.cfg)
        self.assertTrue(any("提示词" in e for e in errors), errors)

    def test_bad_draft_raises_draft_error(self) -> None:
        """契约错误单独一类：前端要能把它原样回传给模型重试。"""
        draft = normalize(self.draft)
        draft["meta"]["kind"] = "workshop"
        with use(profile(self.lang)), self.assertRaises(DraftError):
            render_draft(draft, self.cfg, profile=profile(self.lang))


class PromptTest(unittest.TestCase):
    """三段提示词：占位符必须全部解析，且内容带上本次参数。"""

    def test_prompts_resolve_and_carry_brief(self) -> None:
        for lang in LANGS:
            with self.subTest(lang=lang), use(profile(lang)):
                cfg = load_config()
                answers = answers_for(lang)
                o = outline(cfg, answers)
                prompts = (
                    o,
                    part(cfg, answers, {"parts": [{"label": "A"}]}, 1, 10),
                    vocab(cfg, answers, {"parts": [{"label": "A"}]}),
                )
                for prompt in prompts:
                    self.assertNotIn("${", prompt.user)
                    self.assertNotIn("${", prompt.system)
                    self.assertIn("JSON", prompt.user)
                    self.assertTrue(prompt.user.strip())

    def test_outline_mentions_topic(self) -> None:
        answers = answers_for("fr")
        topic = (answers.get("topics") or [""])[0]
        self.assertTrue(topic, "intake 没给出话题，后面的断言没有意义")
        with use(profile("fr")):
            cfg = load_config()
            prompt = outline(cfg, answers)
            self.assertIn(topic, prompt.user)

    def test_schema_shape(self) -> None:
        schema = draft_schema()
        self.assertEqual(schema["required"], ["meta", "host", "parts"])
        self.assertIn("questions", schema["properties"]["parts"]["items"]["properties"])

    def test_schema_file_matches_code(self) -> None:
        """`data/draft.schema.v2.json` 是给编辑器和前端看的副本，不能与代码漂。"""
        doc = json.loads(
            (ROOT / "data/draft.schema.v2.json").read_text(encoding="utf-8")
        )
        for key in ("$schema", "title", "description"):
            doc.pop(key, None)
        self.assertEqual(doc, draft_schema())


class PdfTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("typst"), "未安装 typst")
    def test_pdf_compiles(self) -> None:
        with use(profile("fr")):
            cfg = load_config()
            bank = load_bank(ROOT / "data/fr/assets/questions/apprendre-anglais.json")
            out = render_draft(from_bank(bank), cfg, profile=profile("fr"))
            with tempfile.TemporaryDirectory(prefix="fanchor-test-") as tmp:
                pdf = render_pdf_text(
                    out.markdown,
                    Path(tmp) / "script.pdf",
                    lang="fr",
                    cwd=tmp,
                )
                self.assertTrue(pdf.is_file())
                self.assertGreater(pdf.stat().st_size, 20_000)

    def test_pdf_rejects_markdown_without_title(self) -> None:
        """缺一级标题在动编译器之前就该失败 —— 这条不依赖 typst。"""
        with (
            use(profile("fr")),
            self.assertRaises(PdfError),
            tempfile.TemporaryDirectory(prefix="fanchor-test-") as tmp,
        ):
            render_pdf_text("no title", Path(tmp) / "x.pdf", lang="fr", cwd=tmp)

    @unittest.skipUnless(shutil.which("typst"), "未安装 typst")
    def test_pdf_survives_backslash_in_title(self) -> None:
        """标题里的反斜杠曾把 `document(title: "…")` 的字符串撑破，整份编译失败。

        md 的题目行尾本来就带反斜杠，模型或人手写标题时很容易带进去一个。"""
        md = "# Foo\\\n\n- **Level:** B1\n\n## Part 1\n\n1. Q? (CEFR B1)\\\n"
        with (
            use(profile("fr")),
            tempfile.TemporaryDirectory(prefix="fanchor-test-") as tmp,
        ):
            pdf = render_pdf_text(md, Path(tmp) / "backslash.pdf", lang="fr", cwd=tmp)
            self.assertGreater(pdf.stat().st_size, 10_000)


if __name__ == "__main__":
    unittest.main()
