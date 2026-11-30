"""生成链路的纯函数测试：题量分配、模型输出的 JSON 提取、骨架校验与超时预算。

不碰网络、不碰 fastapi —— 这几处最容易在真实调用里出错，但都能脱离服务测。
"""

from __future__ import annotations

import time
import unittest

from server.generate import _clamp_timeout, _meta, _outline_parts, part_sizes
from server.llm import LlmError, LlmSettings, extract_json


class PartSizesTest(unittest.TestCase):
    def test_three_parts_evenly(self) -> None:
        # 30 题含 1 道破冰：剩 29 摊到 3 部分 → 10 / 10 / 9。
        self.assertEqual(part_sizes(30, 3), [10, 10, 9])
        self.assertEqual(sum(part_sizes(30, 3)), 29)

    def test_singleton_part(self) -> None:
        self.assertEqual(part_sizes(30, 1), [29])

    def test_more_parts_than_questions(self) -> None:
        sizes = part_sizes(4, 5)
        self.assertEqual(len(sizes), 5)
        self.assertTrue(all(n >= 1 for n in sizes))


class OutlinePartsTest(unittest.TestCase):
    """骨架校验：模型的两种常见走样都要变成 `llm_bad_outline`，而不是 500。"""

    def test_string_array_is_rejected(self) -> None:
        """`"parts": ["Intro", "Body"]` 以前会 `str.get` 炸成 AttributeError → 500。"""
        data = {"parts": ["Intro", "Body", "Close"]}
        with self.assertRaises(LlmError) as ctx:
            _outline_parts(data, 3)
        self.assertEqual(ctx.exception.code, "llm_bad_outline")
        self.assertEqual(ctx.exception.status, 502)

    def test_part_count_must_match_structure(self) -> None:
        """段数不对要在骨架阶段就拦：否则 30 题全生成完才 422，白烧四五次调用。"""
        data = {"parts": [{"label": "A"}, {"label": "B"}]}
        with self.assertRaises(LlmError) as ctx:
            _outline_parts(data, 3)
        self.assertEqual(ctx.exception.code, "llm_bad_outline")
        self.assertIn("3", str(ctx.exception))

    def test_missing_parts_is_rejected(self) -> None:
        for data in ({}, {"parts": []}, {"parts": None}):
            with self.subTest(data=data), self.assertRaises(LlmError) as ctx:
                _outline_parts(data, 3)
            self.assertEqual(ctx.exception.code, "llm_bad_outline")

    def test_good_outline_passes(self) -> None:
        data = {"parts": [{"label": "A"}, {"label": "B"}, {"label": "C"}]}
        self.assertEqual([p["label"] for p in _outline_parts(data, 3)], ["A", "B", "C"])


class DeadlineTest(unittest.TestCase):
    """总时限：单次 180 s 管不到整条链路，必须按剩余预算钳单次超时。"""

    def setUp(self) -> None:
        self.cfg = LlmSettings(
            base_url="https://example.com/v1", api_key="k" * 9, model="m"
        )

    def test_budget_is_clamped_into_single_call_timeout(self) -> None:
        clamped = _clamp_timeout(self.cfg, time.monotonic() + 5)
        self.assertIsNotNone(clamped)
        assert clamped is not None
        self.assertLessEqual(clamped.timeout, 5.0)

    def test_exhausted_budget_raises_timeout(self) -> None:
        with self.assertRaises(LlmError) as ctx:
            _clamp_timeout(self.cfg, time.monotonic() - 0.5)
        self.assertEqual(ctx.exception.code, "llm_timeout")
        self.assertEqual(ctx.exception.status, 504)

    def test_no_deadline_leaves_settings_alone(self) -> None:
        self.assertIs(_clamp_timeout(self.cfg, None), self.cfg)

    def test_per_call_timeout_is_never_raised(self) -> None:
        """预算比单次超时还长时不该反过来放大它 —— 那等于把上限调松。"""
        clamped = _clamp_timeout(self.cfg, time.monotonic() + 10_000)
        assert clamped is not None
        self.assertEqual(clamped.timeout, self.cfg.timeout)


class MetaKindTest(unittest.TestCase):
    """稿件类型由配置决定，不写死在服务端。

    以前是 `scenario in ("", "table")`：除了这两项，**任何**场景都算实地稿。加一个
    新的室内场地（咖啡馆、读书会）就会静默变成「5 站实地稿」，而场地类型本来写在
    `field_visit.applies_to` 里。
    """

    class _Cfg:
        def __init__(self, field: set[str]) -> None:
            self._field = field

        def is_field_scenario(self, sid: str) -> bool:
            return sid in self._field

    def _kind(self, cfg, scenario: str) -> str:
        return _meta(cfg, {}, {"scenario": [scenario]})["kind"]

    def test_field_scenarios_come_from_config(self) -> None:
        cfg = self._Cfg({"outdoor", "gallery"})
        self.assertEqual(self._kind(cfg, "outdoor"), "field_script")
        self.assertEqual(self._kind(cfg, "gallery"), "field_script")

    def test_everything_else_is_a_corner_script(self) -> None:
        cfg = self._Cfg({"outdoor"})
        self.assertEqual(self._kind(cfg, "table"), "corner_script")
        self.assertEqual(self._kind(cfg, ""), "corner_script")
        # 配置里没声明的场景也退回圆桌稿。旧代码在这里会判成实地稿 ——
        # 只要场景 id 不叫 table，就默认 5 站。
        self.assertEqual(self._kind(cfg, "rooftop"), "corner_script")

    def test_model_meta_wins_if_it_declares_a_kind(self) -> None:
        cfg = self._Cfg({"outdoor"})
        meta = _meta(cfg, {"meta": {"kind": "drill"}}, {"scenario": ["outdoor"]})
        self.assertEqual(meta["kind"], "drill")


class ExtractJsonTest(unittest.TestCase):
    def test_plain(self) -> None:
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})

    def test_fenced(self) -> None:
        text = '好的，结果如下：\n```json\n{"a": [1, 2]}\n```\n希望有帮助。'
        self.assertEqual(extract_json(text), {"a": [1, 2]})

    def test_braces_inside_strings(self) -> None:
        text = '{"text": "用 { 和 } 举例"}'
        self.assertEqual(extract_json(text)["text"], "用 { 和 } 举例")

    def test_truncated(self) -> None:
        with self.assertRaises(LlmError) as ctx:
            extract_json('{"a": {"b": 1}')
        self.assertEqual(ctx.exception.code, "llm_truncated")

    def test_not_json(self) -> None:
        with self.assertRaises(LlmError) as ctx:
            extract_json("抱歉，我无法完成。")
        self.assertEqual(ctx.exception.code, "llm_bad_json")


if __name__ == "__main__":
    unittest.main()
