"""本机 uid：格式对才认，坏的一律当没有。

没有登录了，身份就是一个请求头。这里守两件事：只认小写十六进制，以及缺省/畸形
输入不能把「没有身份」变成「别人身份」。
"""

from __future__ import annotations

import unittest

from server import identity


class _Req:
    """够 `uid_of` 用就行：它只读 `request.headers.get`。"""

    def __init__(self, header: str | None) -> None:
        self.headers = {} if header is None else {identity.HEADER: header}


class UidTest(unittest.TestCase):
    def test_accepts_hex(self) -> None:
        uid = "0123456789abcdef0123456789abcdef"
        self.assertEqual(identity.uid_of(_Req(uid)), uid)

    def test_lowercases_and_trims(self) -> None:
        got = identity.uid_of(_Req("  ABCDEF0123456789  "))
        self.assertEqual(got, "abcdef0123456789")

    def test_rejects_bad_values(self) -> None:
        for bad in (None, "", "short", "z" * 32, "0123456789abcdef" + "-", "0" * 65):
            with self.subTest(bad=bad):
                self.assertEqual(identity.uid_of(_Req(bad)), "")

    def test_short_label(self) -> None:
        self.assertEqual(identity.short("abcdef0123456789"), "访客 abcdef")
        self.assertEqual(identity.short(""), "访客")


if __name__ == "__main__":
    unittest.main()
