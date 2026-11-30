"""生成链路的纯函数测试：题量分配与模型输出的 JSON 提取。

不碰网络、不碰 fastapi —— 这两处最容易在真实调用里出错，但都能脱离服务测。
"""

from __future__ import annotations

import unittest

from server.generate import part_sizes
from server.llm import LlmError, extract_json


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
