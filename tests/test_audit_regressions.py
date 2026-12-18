"""本轮审计修掉的问题各自的回归测试。

每条都对应一个「改之前会静默出错」的真实路径：能渲染但少题、校验放行但形状不合法、
坏配置起服务时才炸。测试命名按「症状」而不是按「修法」，将来谁再改坏，报错一眼能读懂。
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from engine import corner_config as cfg_mod
from engine.corner_bank import load_bank
from engine.corner_config import ConfigError, load_config
from engine.corner_pdf import PdfUnavailable, parse, render_pdf_text
from engine.draft import from_bank, normalize, validate
from engine.profile import load_profile, use
from engine.render import render_draft, structure_of
from engine.sample import _pick
from server import (
    generate as gen,
    llm as gen_llm,
)
from tests.test_render import answers_for

ROOT = Path(__file__).resolve().parent.parent
BANK = ROOT / "data/fr/assets/questions/apprendre-anglais.json"


def profile():
    return load_profile(ROOT / "data/fr/profile.json")


def drill_draft(n: int = 5) -> dict:
    """一份合法的 drill 草稿：不分段，题目全在顶层。"""
    return {
        "meta": {
            "slug": "drill-regression",
            "kind": "drill",
            "topic_label": "Subjonctif",
            "title": "Drill",
            "grammar": ["subjonctif"],
        },
        "host": {},
        "parts": [],
        "questions": [
            {"text": f"Il faut que tu viennes number {i}.", "cefr": "B2"}
            for i in range(n)
        ],
        "vocab": [],
    }


class DrillRenderTest(unittest.TestCase):
    """drill 稿以前只能渲染出第一题，其余全丢。"""

    def test_all_questions_survive_render(self) -> None:
        with use(profile()):
            cfg = load_config()
            out = render_draft(drill_draft(), cfg, profile=profile())
        texts = [q["text"] for q in out.bank["questions"]]
        self.assertEqual(len(texts), 5)
        for i, text in enumerate(texts, 1):
            self.assertIn(text, out.markdown, f"第 {i} 题没出现在 md 里")
        # 编号连续；且不得把首题单拎成「破冰」小节（时间表里有同名环节，只查标题）
        self.assertIn("1. Il faut que tu viennes number 0.", out.markdown)
        self.assertIn("5. Il faut que tu viennes number 4.", out.markdown)
        self.assertNotIn("## Brise-glace", out.markdown)

    def test_from_bank_does_not_steal_first_question(self) -> None:
        """drill 题库整份都不分段：首题不该被当成破冰题复制一遍。"""
        source = load_bank(BANK)
        source["meta"]["kind"] = "drill"
        source["parts"] = []
        for q in source["questions"]:
            q["part"] = None
        draft = from_bank(source)
        self.assertEqual(draft["parts"], [])
        self.assertEqual(len(draft["questions"]), len(source["questions"]))
        self.assertNotIn("brise_glace", draft["host"])
        with use(profile()):
            cfg = load_config()
            self.assertEqual(validate(draft, cfg, {"corner_parts": 3}), [])


class DraftValidationTest(unittest.TestCase):
    """drill 的顶层题目以前只查结构：重复题与提示词条数一路放行。"""

    def test_duplicate_text_in_drill_questions(self) -> None:
        draft = drill_draft(2)
        draft["questions"][1]["text"] = draft["questions"][0]["text"]
        with use(profile()):
            cfg = load_config()
            errors = validate(draft, cfg)
        self.assertTrue(any("重复" in e for e in errors), errors)

    def test_hint_count_in_drill_questions(self) -> None:
        draft = drill_draft(2)
        draft["questions"][0]["hints"] = ["un"]
        with use(profile()):
            cfg = load_config()
            errors = validate(draft, cfg)
        self.assertTrue(any("提示词" in e for e in errors), errors)

    def test_missing_cefr_in_drill_is_not_an_error(self) -> None:
        """drill 没有 parts，等级兜底要能从顶层题目取，别报「未知水平」。"""
        draft = drill_draft(2)
        draft["questions"][1]["cefr"] = "B2"
        del draft["questions"][0]["cefr"]
        with use(profile()):
            cfg = load_config()
            self.assertEqual(validate(draft, cfg), [])


class ConfigCase(unittest.TestCase):
    """「把出厂配置改一处再装载」的公共夹具。"""

    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.dir = Path(root.name)

    def _config(self, mutate, name: str) -> Path:
        raw = json.loads(profile().config_path.read_text(encoding="utf-8"))
        mutate(raw)
        path = self.dir / name
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return path

    def _raises(self, mutate, name: str) -> str:
        """装载应当失败，返回错误文本供断言。"""
        with self.assertRaises(ConfigError) as ctx:
            cfg_mod.load_config(self._config(mutate, name))
        return str(ctx.exception)


class ConfigValidationTest(ConfigCase):
    """question_plan 的键 / id 重复、max_choices 类型：以前全部静默通过。"""

    def test_duplicate_key_rejected(self) -> None:
        def mutate(raw: dict) -> None:
            extra = dict(raw["question_plan"][0])
            extra["id"] = "dup-id"
            extra["order"] = 99
            raw["question_plan"].append(extra)

        with self.assertRaises(ConfigError) as ctx:
            cfg_mod.load_config(self._config(mutate, "dup-key.json"))
        self.assertIn("key 重复", str(ctx.exception))

    def test_duplicate_id_rejected(self) -> None:
        def mutate(raw: dict) -> None:
            raw["question_plan"][1]["id"] = raw["question_plan"][0]["id"]

        with self.assertRaises(ConfigError) as ctx:
            cfg_mod.load_config(self._config(mutate, "dup-id.json"))
        self.assertIn("id 重复", str(ctx.exception))

    def test_max_choices_as_string_rejected(self) -> None:
        """写成字符串时 `len(chosen) > "3"` 会抛 TypeError，submit 直接 500。

        修法取「装载期拒绝」而不是「悄悄 `int()` 掉」：schema 声明的是 integer，
        静默强转会掩盖配置写错类型这件事，而同一个文件里 `stations` / `minutes`
        等字段也都按同一标准拒绝字符串 —— 一套解析层不能有两种口径。"""

        def mutate(raw: dict) -> None:
            for q in raw["question_plan"]:
                if q.get("max_choices") is not None:
                    q["max_choices"] = str(q["max_choices"])
                    return

        message = self._raises(mutate, "c.json")
        self.assertIn("questionSpec.max_choices", message)
        self.assertIn("应为整数", message)

    def test_max_choices_int_survives(self) -> None:
        loaded = cfg_mod.load_config(self._config(lambda raw: None, "ok.json"))
        spec = next(q for q in loaded.question_plan if q.max_choices is not None)
        self.assertIsInstance(spec.max_choices, int)

    def test_max_choices_below_one_rejected(self) -> None:
        def mutate(raw: dict) -> None:
            for q in raw["question_plan"]:
                if q.get("max_choices") is not None:
                    q["max_choices"] = 0
                    return

        with self.assertRaises(ConfigError) as ctx:
            cfg_mod.load_config(self._config(mutate, "c.json"))
        self.assertIn("max_choices", str(ctx.exception))

    def test_slot_tolerance_shared(self) -> None:
        """两张环节表必须用同一个容差，否则改一边漏一边。"""
        good = [
            cfg_mod.TimeSlot("a", "A", 0.5, 45),
            cfg_mod.TimeSlot("b", "B", 0.5, 45),
        ]
        cfg_mod._check_slots(good, "t", 90)
        with self.assertRaises(ConfigError):
            cfg_mod._check_slots(good, "t", 80)
        with self.assertRaises(ConfigError):
            cfg_mod._check_slots([cfg_mod.TimeSlot("a", "A", 0.9, 90)], "t", 90)

    def test_question_spec_lookup_is_unique(self) -> None:
        """`_key_by_source` 取的应当是配置里靠前那道题的键（与旧线性查找一致）。"""
        with use(profile()):
            cfg = load_config()
        self.assertEqual(cfg.key_of_source("scenarios"), "scenario")
        self.assertEqual(cfg.key_of_source("venues"), "venue")
        self.assertIsNone(cfg.key_of_source("没有这个来源"))


class LabelLookupTest(unittest.TestCase):
    """十几处「按 id 找标签」合成一处以后，未收录 id 仍须原样返回。"""

    def test_unknown_ids_pass_through(self) -> None:
        with use(profile()):
            cfg = load_config()
        for value in ("not-an-id", "", "北京故宫"):
            self.assertEqual(cfg.label_of_scenario(value), value)
            self.assertEqual(cfg.label_of_city(value), value)
            self.assertEqual(cfg.label_of_venue(value), value)
            self.assertEqual(cfg.label_of_level(value), value)
            self.assertEqual(cfg.label_of_scale(value), value)
            self.assertEqual(cfg.label_of_grammar_any(value), value)

    def test_known_ids_still_resolve(self) -> None:
        with use(profile()):
            cfg = load_config()
        scenario = cfg.scenarios[0]
        self.assertEqual(cfg.label_of_scenario(scenario.id), scenario.label)
        venue = cfg.venues[0]
        self.assertEqual(cfg.label_of_venue(venue.id), venue.label)
        self.assertEqual(cfg.place_of_venue(venue.id).known, True)
        self.assertEqual(cfg.place_of_city("自填城市").known, False)

    def test_secondary_label_lookup(self) -> None:
        with use(profile()):
            cfg = load_config()
        child = cfg.grammar_points[0].children[0]
        self.assertEqual(cfg.label_of_grammar_any(child.id), child.label)
        self.assertEqual(cfg._label_of_option_id(child.id), child.label)
        # 一级点不属于任何父级：归属自己
        self.assertEqual(cfg._child_parent.get(child.id), cfg.grammar_points[0].id)


class LastPickWithoutScenarioTest(unittest.TestCase):
    """水平 / 规模写进「与场地无关」那一桶，置顶就不该要求先答场地。"""

    def test_promotion_without_scenario(self) -> None:
        with use(profile()):
            cfg = load_config()
            first = cfg.participant_levels[1]
            spec = next(q for q in cfg.question_plan if q.key == "level")
            memory = cfg_mod.SkillMemory.from_dict(
                {"version": 2, "answers": {"": {"level": [first.id]}}}
            )
            cfg = dataclasses.replace(cfg, memory=memory)
            opts = cfg._with_last_pick(spec, cfg.level_options(), {})
        self.assertEqual(opts[0].id, first.id)
        self.assertIn("上次", f"{opts[0].note}{opts[0].desc}")


class SampleVenueMatchTest(unittest.TestCase):
    """样例选题库的文件名必须与 `venue_bank_slug` 同一套拼法。"""

    def test_capitalised_custom_name_still_matches(self) -> None:
        with use(profile()):
            cfg = load_config()
            scenario = next(
                s for s in cfg.scenarios if any(v.scenario == s.id for v in cfg.venues)
            )
            venue = next(v for v in cfg.venues if v.scenario == scenario.id)
            answers = {
                "scenario": [scenario.id],
                "city": [venue.city],
                # 自填时大小写不一致：slug 化以后仍要命中同一份题库
                "venue": [venue.label],
                "topics": [],
            }
            hit = _pick(cfg, answers, profile())
        assert hit is not None  # 给类型检查看的窄化，真为 None 下面第一行就红
        self.assertIsNotNone(hit)
        self.assertEqual(
            hit[0].stem, cfg.venue_bank_slug(scenario.id, venue.city, venue.id)
        )


class ProfileLoadTest(unittest.TestCase):
    """档案坏在服务启动时，必须报出文件名，而不是留一栈裸异常。"""

    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.dir = Path(root.name)

    def _write(self, payload: str, name: str) -> Path:
        path = self.dir / name
        path.write_text(payload, encoding="utf-8")
        return path

    def test_bad_json_names_the_file(self) -> None:
        path = self._write("{oops", "bad.json")
        with self.assertRaises(ValueError) as ctx:
            load_profile(path)
        self.assertIn(str(path), str(ctx.exception))

    def test_missing_field_names_the_field(self) -> None:
        path = self._write(json.dumps({"lang": "fr"}), "partial.json")
        with self.assertRaises(ValueError) as ctx:
            load_profile(path)
        self.assertIn("skill_name", str(ctx.exception))

    def test_bad_regex_reported_at_load(self) -> None:
        path = self._write(
            json.dumps(
                {
                    "lang": "fr",
                    "skill_name": "x",
                    "config_name": "y.json",
                    "index_heading": "([",
                },
                ensure_ascii=False,
            ),
            "bad-regex.json",
        )
        with self.assertRaises(ValueError) as ctx:
            load_profile(path)
        self.assertIn("index_heading", str(ctx.exception))


class SpecDefaultsTest(unittest.TestCase):
    """`_pair` 收到畸形区间时退回默认值，别让校验里 rng[1] 抛 IndexError。"""

    def test_ragged_pair_falls_back(self) -> None:
        from engine.draft import _pair

        self.assertEqual(_pair([8], (8, 12)), (8, 12))
        self.assertEqual(_pair(None, (0, 0)), (0, 0))
        self.assertEqual(_pair("34", (0, 0)), (0, 0))  # 字符串不是区间
        self.assertEqual(_pair([2.0, 5.0], (0, 0)), (2, 5))
        self.assertEqual(
            _pair({"a": 1, "b": 2}, (1, 2)), (1, 2)
        )  # dict 有 len 但不是区间


class InitSkillApiTest(unittest.TestCase):
    """`init_skill` 只保留文档里承诺的那一个参数。"""

    def test_signature(self) -> None:
        from engine.corner_skill import init_skill

        params = list(__import__("inspect").signature(init_skill).parameters)
        self.assertEqual(params, ["config_path"])


class PdfEscapeTest(unittest.TestCase):
    """标题 / 语言 / 字体 / kicker 的转义各归各位，ragged 表格要能补齐。"""

    def test_ragged_table_pads(self) -> None:

        lines = [
            "# T",
            "",
            "| a | b | c |",
            "| - | - | - |",
            "| 1 |",
        ]
        _, blocks = parse(lines)
        tables = [rows for kind, rows in blocks if kind == "table"]
        self.assertTrue(tables)
        self.assertTrue(all({len(r) for r in rows} == {3} for rows in tables), tables)

    def test_quotes_in_font_and_kicker_do_not_break_compile(self) -> None:
        """字体名里的引号、kicker 里的 `#` 都要先转义，否则整篇编译失败。"""
        with tempfile.TemporaryDirectory() as workdir, use(profile()):
            out = Path(workdir) / "x.pdf"
            try:
                render_pdf_text(
                    "# Titre\n\n1. Question ? (DELF B2)\\\n",
                    out,
                    lang="fr",
                    font='Foo"Bar, Segoe UI',
                    kicker="Cercl#e [test]",
                    stem="x",
                )
            except PdfUnavailable:
                self.skipTest("本机没有可用的 typst 编译器")
            self.assertTrue(out.is_file())


class LlmResponseShapeTest(unittest.TestCase):
    """模型 / 上游给「非预期形状」时，报错要说清是形状问题，别把人引向查 Key。"""

    def test_top_level_array_is_rejected_not_unwrapped(self) -> None:
        """`[{...}, {...}]` 以前会被剥成第一个对象：30 道题只留 1 道，还次次「成功」。"""
        with self.assertRaises(gen_llm.LlmError) as ctx:
            gen_llm.extract_json('[{"questions": [1]}, {"questions": [2]}]')
        self.assertEqual(ctx.exception.code, "llm_bad_json")
        self.assertIn("数组", str(ctx.exception))

    def test_braces_inside_strings_do_not_confuse_the_scanner(self) -> None:
        good = gen_llm.extract_json('前言 {"text": "a } b { c", "n": 1} 后记')
        self.assertEqual(good, {"text": "a } b { c", "n": 1})

    def test_mismatched_brackets_report_truncation(self) -> None:
        with self.assertRaises(gen_llm.LlmError) as ctx:
            gen_llm.extract_json('{"a": [1, 2')
        self.assertEqual(ctx.exception.code, "llm_truncated")

    def test_non_stream_body_is_still_read(self) -> None:
        """上游吞掉 `stream` 时回的是整包 JSON，不能报「模型没有返回内容」。"""
        body = json.dumps(
            {"choices": [{"message": {"role": "assistant", "content": '{"a": 1}'}}]}
        )
        frames = [line.encode() for line in body.splitlines()]
        self.assertEqual(gen_llm._collect(iter(frames)), '{"a": 1}')

    def test_truly_empty_still_llm_empty(self) -> None:
        with self.assertRaises(gen_llm.LlmError) as ctx:
            gen_llm._collect(iter([b"not json at all"]))
        self.assertEqual(ctx.exception.code, "llm_empty")

    def test_oversized_reply_is_rejected(self) -> None:
        """上游一直吐数据时总时限只管时间不管字节：累计超过上限立刻拒。"""
        frame = b'data: {"choices":[{"delta":{"content":"' + b"x" * 40 + b'"}}]}'
        with (
            mock.patch.object(gen_llm, "MAX_REPLY_CHARS", 50),
            self.assertRaises(gen_llm.LlmError) as ctx,
        ):
            gen_llm._collect(iter([frame] * 3))
        self.assertEqual(ctx.exception.code, "llm_too_large")
        self.assertEqual(ctx.exception.status, 502)

    def test_blank_lines_cannot_bypass_the_reply_cap(self) -> None:
        """纯 `\\n` 行曾计 0 字节：2 M 行/秒、`plain` 无限增长，240 s 时限前先 OOM。"""
        with (
            mock.patch.object(gen_llm, "MAX_REPLY_CHARS", 50),
            self.assertRaises(gen_llm.LlmError) as ctx,
        ):
            gen_llm._collect(iter([b"\n"] * 5000))
        self.assertEqual(ctx.exception.code, "llm_too_large")

    def test_deeply_nested_json_is_a_retryable_error(self) -> None:
        """1500 层嵌套（3 KB）让 `json.loads` 抛 RecursionError：必须落进 `LlmError`。

        修之前 `extract_json` / `_collect` / `_non_stream` 只接 `JSONDecodeError`，
        `/api/generate` 直接 500「服务器内部错误」，上游只调一次、不重试。"""
        deep = "[" * 1500 + "]" * 1500
        with self.assertRaises(gen_llm.LlmError) as ctx:
            gen_llm.extract_json(deep)
        self.assertEqual(ctx.exception.code, "llm_bad_json")
        # 整包兜底：当没内容，不冒异常
        self.assertEqual(gen_llm._non_stream(deep), "")
        # 逐帧解析：坏帧跳过，最终按「没有内容」报
        with self.assertRaises(gen_llm.LlmError) as ctx2:
            gen_llm._collect(iter([("data: " + deep).encode()]))
        self.assertEqual(ctx2.exception.code, "llm_empty")

    def test_candidate_scan_budget_bounds_worst_case_cpu(self) -> None:
        """满篇闭合但不合法的括号：16 个候选各扫近全文 → 4 MB 输出烧 4.3 s CPU。"""
        with (
            mock.patch.object(gen_llm, "_SCAN_BUDGET", 6),
            self.assertRaises(gen_llm.LlmError) as ctx,
        ):
            gen_llm.extract_json("{x}" * 20)
        self.assertEqual(ctx.exception.code, "llm_bad_json")
        self.assertIn("候选", str(ctx.exception))

    def test_error_body_read_is_capped(self) -> None:
        """上游错误体同样不可信：最多读 400 字节，不能整包进内存再切片。"""
        import io
        import urllib.error
        from email.message import Message

        exc = urllib.error.HTTPError(
            "http://example.com", 500, "err", Message(), io.BytesIO(b"x" * 5000)
        )
        self.assertEqual(len(gen_llm._error_body(exc)), 400)


class BodyLimitTest(unittest.TestCase):
    """请求体要有上限：`/api/pdf` 会把整篇 md 交给排版器。"""

    def test_oversized_body_is_413(self) -> None:
        from fastapi.testclient import TestClient

        from server.app import MAX_BODY_BYTES, app

        with TestClient(app) as client:
            big = "x" * (MAX_BODY_BYTES + 1024)
            for url, payload in (
                ("/api/pdf", {"lang": "fr", "md": big}),
                ("/api/brief", {"lang": "fr", "answers": {"k": [big]}}),
            ):
                resp = client.post(url, json=payload)
                self.assertEqual(resp.status_code, 413, url)

    def test_normal_body_still_ok(self) -> None:
        from fastapi.testclient import TestClient

        from server.app import app

        with TestClient(app) as client:
            resp = client.get("/healthz")
            self.assertEqual(resp.status_code, 200)

    def test_oversized_markdown_is_rejected_before_pdf(self) -> None:
        """2 MB 的 md 会放大成约 50 MB 的 PDF：PDF 端点自己有更小的上限。"""
        from fastapi.testclient import TestClient

        from server.app import PDF_MD_MAX_CHARS, app

        with TestClient(app) as client:
            resp = client.post(
                "/api/pdf",
                json={"lang": "fr", "md": "x" * (PDF_MD_MAX_CHARS + 1)},
            )
        self.assertEqual(resp.status_code, 413, resp.text)
        detail = resp.json()["detail"]
        self.assertEqual(detail["code"], "pdf_too_long")
        self.assertIn("太长", detail["message"])
        self.assertTrue(detail["hint"])

    def test_validation_error_does_not_echo_input_or_key(self) -> None:
        """FastAPI 默认 422 会把出错输入放进 `input`：`llm` 缺 `model` 时回显整个
        llm 对象（含 api_key）；类型错误则把整段请求体回显成响应体。"""
        from fastapi.testclient import TestClient

        from server.app import app

        key = "sk-live-secret-key-0123456789abcdef"
        with TestClient(app) as client:
            leaked = client.post(
                "/api/generate",
                json={
                    "lang": "fr",
                    "answers": {},
                    "llm": {
                        "base_url": "https://api.example.com/v1",
                        "api_key": key,
                    },
                },
            )
            huge = client.post(
                "/api/brief",
                json={"lang": "fr", "answers": {"topics": "x" * 100_000}},
            )
        self.assertEqual(leaked.status_code, 422, leaked.text)
        self.assertNotIn(key, leaked.text)
        body = leaked.json()["detail"]
        self.assertEqual(body["code"], "bad_request")
        self.assertIn("llm.model", " ".join(body["errors"]))
        self.assertEqual(huge.status_code, 422)
        self.assertLess(len(huge.content), 2000, "校验错误把整段输入回显了")

    def test_invalid_json_body_reports_the_parse_error(self) -> None:
        """请求体根本不是 JSON 时，`loc` 里的 `1` 是字符偏移不是字段：别印成「1: JSON decode error」。"""
        from fastapi.testclient import TestClient

        from server.app import app

        with TestClient(app) as client:
            resp = client.post(
                "/api/brief",
                content="{bad",
                headers={"content-type": "application/json"},
            )
        self.assertEqual(resp.status_code, 422, resp.text)
        detail = resp.json()["detail"]
        self.assertEqual(detail["code"], "bad_request")
        self.assertIn("请求体不是合法 JSON", detail["message"])
        self.assertIn("Expecting property name", detail["message"])
        self.assertNotIn("JSON decode error", detail["message"])


class RandomSentinelTest(unittest.TestCase):
    """随机哨兵 `__random__` 只能经 `/api/answer` 的 `submits` 展开。

    其余端点把 `answers` 原样交给引擎：`check_choices` 视哨兵为合法值、
    `resolve_answers` 查不到标签就原样回退，简报 / md / 提示词里会印出字面量
    `__random__`。"""

    def test_sentinel_in_answers_is_rejected_everywhere(self) -> None:
        from fastapi.testclient import TestClient

        from server.app import app

        bad = {"topics": ["__random__"]}
        with TestClient(app) as client:
            for url, payload in (
                ("/api/brief", {"lang": "fr", "answers": bad}),
                ("/api/mock", {"lang": "fr", "answers": bad}),
                ("/api/prompt", {"lang": "fr", "answers": bad}),
                ("/api/render", {"lang": "fr", "answers": bad, "draft": {}}),
                ("/api/generate", {"lang": "fr", "answers": bad}),
            ):
                with self.subTest(url=url):
                    resp = client.post(url, json=payload)
                    self.assertEqual(resp.status_code, 422, resp.text)
                    detail = resp.json()["detail"]
                    self.assertEqual(detail["code"], "bad_request")
                    self.assertIn("随机哨兵", detail["message"])

    def test_submit_still_expands_the_sentinel(self) -> None:
        from fastapi.testclient import TestClient

        from server.app import app

        with TestClient(app) as client:
            resp = client.post(
                "/api/answer",
                json={
                    "lang": "fr",
                    "answers": {},
                    "submits": [{"key": "topics", "choices": ["__random__"]}],
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        topics = resp.json()["answers"]["topics"]
        self.assertTrue(topics, "随机话题没有被展开")
        self.assertNotIn("__random__", topics)


class DeepJsonFileTest(unittest.TestCase):
    """本地 JSON 读取器对深层嵌套（RecursionError）的处理要各自符合契约。"""

    def test_deep_json_files_are_reported_not_crashed(self) -> None:
        from engine.corner_bank import BankError
        from engine.corner_config import load_config
        from engine.corner_memory import _read_memory

        deep = "[" * 1500 + "]" * 1500
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "deep.json"
            path.write_text(deep, encoding="utf-8")
            self.assertIsNone(_read_memory(path))
            with self.assertRaises(BankError):
                load_bank(path)
            with self.assertRaises(ValueError):
                load_profile(path)
            with self.assertRaises(ConfigError):
                load_config(path)


class BodyLimitStreamTest(unittest.IsolatedAsyncioTestCase):
    """chunked（无 Content-Length）请求体必须边读边拒，不能先整包缓冲进内存。

    修复前中间件用 `await request.body()`：Starlette 会把所有 chunk 攒成列表再
    join，上限只在读完之后才比 —— 一个不带 Content-Length 的大请求就能把进程
    内存吃满。这里直接驱动 ASGI，数 `receive()` 被拉了几次。"""

    async def test_chunked_body_is_rejected_before_the_whole_stream_is_read(
        self,
    ) -> None:
        from server.app import MAX_BODY_BYTES, app

        chunk = b"x" * 65536
        total = MAX_BODY_BYTES // len(chunk) + 8
        pulled = 0

        async def receive() -> dict:
            nonlocal pulled
            if pulled >= total:
                return {"type": "http.request", "body": b"", "more_body": False}
            pulled += 1
            return {"type": "http.request", "body": chunk, "more_body": True}

        sent: list[dict] = []

        async def send(message: Any) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/brief",
            "raw_path": b"/api/brief",
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"test"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        }
        await app(scope, receive, send)

        self.assertEqual(sent[0]["status"], 413)
        self.assertLess(pulled, total, "超限后还在继续读流：整包缓冲回内存了")


class GenerateDrillTest(unittest.TestCase):
    """模型声明 drill 时，生成管线要交出 drill 形状的草稿，而不是必然作废。

    圆桌稿每题都带 `part`，drill 必须整份扁平；改之前这条链路会烧完 4 次调用，
    最后卡在 `RenderError: 文稿与题库不一致`。"""

    def test_parts_flatten_into_questions(self) -> None:
        seen: list[str] = []

        def fake_request(cfg, messages, **kwargs):
            seen.append(messages[-1]["content"])
            step = len(seen)
            if step == 1:  # 骨架
                return json.dumps(
                    {
                        "meta": {"kind": "drill"},
                        "host": {"brise_glace": {"text": "Bonjour ?", "cefr": "B1"}},
                        "parts": [
                            {"label": f"Partie {i}", "intro": ""} for i in (1, 2, 3)
                        ],
                    },
                    ensure_ascii=False,
                )
            if step <= 4:  # 三段题目
                return json.dumps(
                    {
                        "questions": [
                            {"text": f"Question numéro {step}-{i} ici ?", "cefr": "B2"}
                            for i in range(10)
                        ]
                    },
                    ensure_ascii=False,
                )
            return json.dumps({"vocab": [{"fr": "il faut que", "target": "必须"}]})

        settings = gen_llm.LlmSettings(
            base_url="https://api.example.com/v1",
            api_key="sk-not-a-real-key",
            model="fake-1",
        )
        with (
            use(profile()),
            mock.patch("server.llm._request", side_effect=fake_request),
        ):
            cfg = load_config()
            draft, info = gen.generate_draft(
                cfg,
                answers_for("fr"),
                profile=profile(),
                settings=settings,
            )

        self.assertEqual(draft["meta"]["kind"], "drill")
        self.assertEqual(draft["parts"], [])
        self.assertEqual(len(draft["questions"]), 30)
        self.assertEqual(info["parts"], [10, 10, 10])
        self.assertEqual(len(seen), 5)  # 骨架 + 三段 + 词表
        with use(profile()):
            cfg = load_config()
            self.assertEqual(validate(normalize(draft), cfg), [])
            out = render_draft(draft, cfg, profile=profile())
        self.assertEqual(out.stats["questions"], 30)
        self.assertEqual(len({q["text"] for q in out.bank["questions"]}), 30)
        # 模型塞进来的破冰句不该变成一节
        self.assertNotIn("Bonjour ?", out.markdown)
        self.assertNotIn("## Brise-glace", out.markdown)


class FieldVisitShapeTest(ConfigCase):
    """schema 写明的数字契约，解析层得自己兑现 —— 运行时没有任何 JSON Schema 校验器。

    改之前：`stations` 写 0 会静默变成「1 站」，写 `"5"` 照样通过，
    `questions_per_station` 写 `null` 要等生成简报时 `lo, hi = None` 抛
    TypeError 变 500，写 `[5, 2]` 则静默取上限 2。"""

    def _poison(self, key, value):
        def mutate(raw: dict) -> None:
            raw["field_visit"][key] = value

        return mutate

    def test_stations_below_two_rejected(self) -> None:
        self.assertIn(
            "field_visit.stations", self._raises(self._poison("stations", 0), "s0.json")
        )

    def test_stations_as_string_rejected(self) -> None:
        self.assertIn(
            "应为整数", self._raises(self._poison("stations", "5"), "s5.json")
        )

    def test_minutes_as_string_rejected(self) -> None:
        self.assertIn(
            "minutes_per_station",
            self._raises(self._poison("minutes_per_station", "14"), "m.json"),
        )

    def test_question_range_shape_rejected(self) -> None:
        for value, want, name in (
            (None, "两个整数", "qr-null.json"),
            ([2, 3, 4], "两个整数", "qr-three.json"),
            (["2", "3"], "应为整数", "qr-str.json"),
            ([5, 2], "大于上限", "qr-inv.json"),
            ([0, 3], "应 ≥ 1", "qr-zero.json"),
        ):
            with self.subTest(value=value):
                self.assertIn(
                    want,
                    self._raises(self._poison("questions_per_station", value), name),
                )

    def test_shipped_values_survive(self) -> None:
        """契约收紧不能动出厂值：5 站、每站 2–3 题、14 分钟。"""
        cfg = cfg_mod.load_config(self._config(lambda raw: None, "same.json"))
        self.assertEqual((cfg.field_stations, cfg.field_station_range), (5, (2, 3)))


class OptionTextTypeTest(ConfigCase):
    """`note`/`desc` 声明为字符串；放行等于把 `123` 交给前端拼接。"""

    def _poison(self, section: str, key: str, value: object):
        def mutate(raw: dict) -> None:
            raw[section][0][key] = value

        return mutate

    def test_non_string_text_rejected(self) -> None:
        for section, key, want in (
            ("participant_levels", "note", "Option.note"),
            ("scales", "note", "Scale.note"),
            ("cities", "note", "City.note"),
            ("venues", "note", "Venue.note"),
            ("scenarios", "desc", "Scenario.desc"),
        ):
            with self.subTest(section=section, key=key):
                message = self._raises(
                    self._poison(section, key, 123), f"{section}-{key}.json"
                )
                self.assertIn(want, message)

    def test_list_text_rejected(self) -> None:
        self.assertIn(
            "实际 list",
            self._raises(self._poison("scenarios", "desc", ["a"]), "lst.json"),
        )

    def test_unknown_key_is_still_ignored(self) -> None:
        """`Venue` 没有 `desc` 字段（schema 的「场地描述」属于 `Scenario`）：
        未知键继续忽略，别把「类型校验」误读成「多余键也报错」。"""
        cfg = cfg_mod.load_config(
            self._config(self._poison("venues", "desc", 123), "x.json")
        )
        self.assertTrue(cfg.venues)


class ProfileStructureTest(unittest.TestCase):
    """`structure` 决定分几段、每段几题；非法值过去只在生成接口里炸成 500。"""

    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.dir = Path(root.name)

    def _profile(self, mutate, name: str = "p.json") -> Path:
        raw = json.loads((ROOT / "data/fr/profile.json").read_text(encoding="utf-8"))
        mutate(raw)
        path = self.dir / name
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return path

    def _raises(self, mutate, name: str) -> str:
        with self.assertRaises(ValueError) as ctx:
            load_profile(self._profile(mutate, name))
        return str(ctx.exception)

    def test_shipped_profile_loads(self) -> None:
        loaded = load_profile(self._profile(lambda raw: None))
        self.assertEqual(loaded.structure["corner_total"], 30)

    def test_non_numeric_rejected(self) -> None:
        message = self._raises(
            lambda raw: raw["structure"].__setitem__("corner_parts", "abc"), "a.json"
        )
        self.assertIn("structure.corner_parts", message)
        # 数字串也不放过：静默 `int("30")` 会让「写错类型」看起来像生效了。
        self.assertIn(
            "应为整数",
            self._raises(
                lambda raw: raw["structure"].__setitem__("corner_total", "30"), "b.json"
            ),
        )

    def test_non_positive_rejected(self) -> None:
        self.assertIn(
            "应 ≥ 1",
            self._raises(
                lambda raw: raw["structure"].__setitem__("stations", 0), "c.json"
            ),
        )
        self.assertIn(
            "应 ≥ 0",
            self._raises(
                lambda raw: raw["structure"].__setitem__("corner_tolerance", -1),
                "d.json",
            ),
        )

    def test_bad_interval_rejected(self) -> None:
        for key, value, want in (
            ("per_part", [8, 12, 20], "两个整数"),
            ("per_station", [5, 2], "下限不大于上限"),
            ("per_station", [0, 3], "下限不大于上限"),
        ):
            with self.subTest(key=key, value=value):
                self.assertIn(
                    want,
                    self._raises(
                        lambda raw, k=key, v=value: raw["structure"].__setitem__(k, v),
                        f"{key}.json",
                    ),
                )

    def test_missing_key_still_defaults(self) -> None:
        """缺项交给 `DEFAULT_STRUCTURE` 补，不是错误 —— 别把「未配置」当「配置坏了」。"""
        loaded = load_profile(
            self._profile(
                lambda raw: raw["structure"].__setitem__("per_station", None), "e.json"
            )
        )
        self.assertIsNone(loaded.structure["per_station"])
        # `structure_of` 丢掉 None，`station_sizes` 随之退回每站上限。
        self.assertNotIn("per_station", structure_of(loaded))

    def test_structure_must_be_an_object(self) -> None:
        self.assertIn(
            "应为对象",
            self._raises(lambda raw: raw.__setitem__("structure", 123), "f.json"),
        )


class ShapeFloorTest(unittest.TestCase):
    """`part_sizes` / `station_sizes` 的下限是设计：空段会让逐段校验无限重试。

    非法输入进不到这两个函数（`ProfileStructureTest` / `FieldVisitShapeTest` 已拦），
    这里把它们「拿到边界值时的行为」钉成契约，免得将来被当成 bug 改掉。"""

    def test_every_part_gets_at_least_one_question(self) -> None:
        self.assertEqual(gen.part_sizes(2, 3), [1, 1, 1])
        self.assertTrue(all(n >= 1 for n in gen.part_sizes(0, 3)))
        self.assertEqual(gen.part_sizes(30, 3), [10, 10, 9])

    def test_stations_never_collapse_to_zero(self) -> None:
        self.assertEqual(gen.station_sizes(0, None), [3])
        self.assertTrue(all(n >= 1 for n in gen.station_sizes(5, [2, 3])))


class NumberContractTest(ConfigCase):
    """schema 声明的整数 / 布尔 / 数值字段，解析层逐条兑现（运行时无 JSON Schema 校验器）。

    两类症状各不同：`int("90")` / `float("0.3")` 会被旧代码静默接受，配置写错类型也
    照样出稿；`bool("false")` 更糟 —— 它是 `True`，「问题改成不问了」这种反转不会
    留下任何痕迹。"""

    def _poison(self, path, value):
        def mutate(raw: dict) -> None:
            node = raw
            for step in path[:-1]:
                node = node[step]
            node[path[-1]] = value

        return mutate

    def test_integer_fields_reject_strings(self) -> None:
        for path, want in (
            (("constraints", "duration_minutes"), "constraints.duration_minutes"),
            (("constraints", "max_participants"), "constraints.max_participants"),
            (("constraints", "ask_options_per_question"), "ask_options_per_question"),
            (("constraints", "questions_max_per_call"), "questions_max_per_call"),
            (("constraints", "max_topics"), "constraints.max_topics"),
            (("constraints", "max_grammar_primary"), "max_grammar_primary"),
            (("scales", 0, "minutes"), "Scale.minutes"),
            (("scales", 0, "people_min"), "Scale.people_min"),
            (("time_allocation", 0, "minutes"), "time_allocation.minutes"),
            (("question_plan", 0, "order"), "questionSpec.order"),
            (("field_visit", "stations"), "field_visit.stations"),
        ):
            with self.subTest(path=path):
                self.assertIn(
                    want,
                    self._raises(self._poison(path, "90"), f"{path[-1]}.json"),
                )

    def test_integer_fields_reject_floats(self) -> None:
        """`int(2.6)` 会静默截断成 2：题数、站数不接受小数。"""
        for path in (
            ("constraints", "max_participants"),
            ("scales", 0, "people_max"),
            ("time_allocation", 0, "minutes"),
        ):
            with self.subTest(path=path):
                self.assertIn(
                    "应为整数",
                    self._raises(self._poison(path, 2.6), f"{path[-1]}-f.json"),
                )

    def test_negative_rejected(self) -> None:
        self.assertIn(
            "应 ≥ 1",
            self._raises(
                self._poison(("constraints", "duration_minutes"), -90), "neg.json"
            ),
        )

    def test_boolean_fields_are_not_coerced(self) -> None:
        """`bool("false")` 是 True —— 过去写错成字符串等于反转，且毫无痕迹。"""
        for key in ("ask", "allow_custom", "allow_random"):
            with self.subTest(key=key):
                message = self._raises(
                    self._poison(("question_plan", 0, key), "false"), f"{key}.json"
                )
                self.assertIn(f"questionSpec.{key}", message)
                self.assertIn("应为布尔值", message)

    def test_boolean_false_still_accepted(self) -> None:
        cfg = cfg_mod.load_config(
            self._config(
                self._poison(("question_plan", 0, "allow_custom"), False), "bf.json"
            )
        )
        self.assertFalse(cfg.question_plan[0].allow_custom)

    def test_pct_must_be_a_number(self) -> None:
        self.assertIn(
            "time_allocation.pct",
            self._raises(
                self._poison(("time_allocation", 0, "pct"), "0.3"), "pct.json"
            ),
        )

    def test_field_visit_time_allocation_uses_the_same_slot_rule(self) -> None:
        """两处环节表必须走同一个构造：过去只收紧顶层那张，实地那张照样放行。"""
        self.assertIn(
            "field_visit.time_allocation.minutes",
            self._raises(
                self._poison(("field_visit", "time_allocation", 0, "minutes"), "14"),
                "fvm.json",
            ),
        )

    def test_shipped_config_still_loads(self) -> None:
        cfg = cfg_mod.load_config(self._config(lambda raw: None, "same.json"))
        self.assertEqual(cfg.constraints.duration_minutes, 90)
        self.assertEqual(cfg.question_plan[0].order, 1)


if __name__ == "__main__":
    unittest.main()
