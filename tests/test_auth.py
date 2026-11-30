"""邀请码与签名会话：算得出、改不动、过期即失效。"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from server import auth


class TeamTest(unittest.TestCase):
    def setUp(self) -> None:
        self.team = auth.Team(codes=("alpha", "beta"), secret=b"k" * 32)

    def test_matches(self) -> None:
        self.assertTrue(self.team.matches("alpha"))
        self.assertTrue(self.team.matches(" beta "))
        self.assertFalse(self.team.matches("gamma"))
        self.assertFalse(self.team.matches(""))

    def test_issue_and_verify(self) -> None:
        token = self.team.issue("小明")
        self.assertEqual(self.team.verify(token), "小明")

    def test_tampered_token_is_rejected(self) -> None:
        token = self.team.issue("小明")
        body, _, sig = token.partition(".")
        flipped = "1" if sig[-1] != "1" else "2"
        self.assertIsNone(self.team.verify(f"{body}.{sig[:-1]}{flipped}"))
        self.assertIsNone(self.team.verify(f"{body}.x.{sig}"))
        self.assertIsNone(self.team.verify("garbage"))

    def test_secret_change_invalidates(self) -> None:
        token = self.team.issue("小明")
        other = auth.Team(codes=("alpha",), secret=b"z" * 32)
        self.assertIsNone(other.verify(token))

    def test_expired_token_is_rejected(self) -> None:
        with mock.patch.object(auth.time, "time", return_value=1000.0):
            token = self.team.issue("小明")
        with mock.patch.object(
            auth.time, "time", return_value=1000.0 + auth.SESSION_TTL + 1
        ):
            self.assertIsNone(self.team.verify(token))


class LoadTeamTest(unittest.TestCase):
    def test_env_codes_win(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"ANCHOR_TEAM_CODES": "a,b;c", "ANCHOR_DATA_DIR": tmp}
            with mock.patch.dict(os.environ, env):
                team = auth.load_team()
            assert team is not None
            self.assertEqual(team.codes, ("a", "b", "c"))

    def test_secret_persists_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "ANCHOR_TEAM_CODES": "a",
                "ANCHOR_DATA_DIR": tmp,
                "ANCHOR_SECRET": "",
            }
            with mock.patch.dict(os.environ, env):
                first = auth.load_team()
                second = auth.load_team()
            assert first is not None and second is not None
            self.assertEqual(first.secret, second.secret)
            self.assertEqual(len(first.secret), 32)

    def test_env_secret_overrides(self) -> None:
        env = {"ANCHOR_TEAM_CODES": "a", "ANCHOR_SECRET": "fixed"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {**env, "ANCHOR_DATA_DIR": tmp}),
        ):
            team = auth.load_team()
        assert team is not None
        self.assertEqual(team.secret, b"fixed")


if __name__ == "__main__":
    unittest.main()
