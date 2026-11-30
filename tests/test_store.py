"""历史库：写得进、列得出、取得到、删得掉。"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from server import store


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="anchor-store-")
        self.addCleanup(self.tmp.cleanup)
        self.patch = mock.patch.dict(os.environ, {"ANCHOR_DATA_DIR": self.tmp.name})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def _save(self, *, title: str = "咖啡馆闲聊") -> str:
        return store.save(
            member="小明",
            lang="fr",
            md="# 标题\n\n正文",
            stats={"questions": 28, "minutes": 88},
            answers={"scenario": ["table"]},
            title=title,
            slug="cafe",
        )["id"]

    def test_save_and_get(self) -> None:
        run_id = self._save()
        got = store.get(run_id)
        assert got is not None
        self.assertEqual(got["member"], "小明")
        self.assertEqual(got["questions"], 28)
        self.assertEqual(got["minutes"], 88)
        self.assertEqual(got["answers"]["scenario"], ["table"])
        self.assertEqual(got["md"], "# 标题\n\n正文")

    def test_missing_id_returns_none(self) -> None:
        self.assertIsNone(store.get("20200101-000000-abcdef"))

    def test_list_is_newest_first(self) -> None:
        first = self._save(title="一")
        second = self._save(title="二")
        runs = store.list_runs()
        self.assertEqual([r["id"] for r in runs[:2]], [second, first])
        self.assertNotIn("md", runs[0], "列表不该带正文")

    def test_delete(self) -> None:
        run_id = self._save()
        self.assertEqual(store.delete(run_id), "小明")
        self.assertIsNone(store.get(run_id))
        self.assertIsNone(store.delete(run_id), "重复删不该报错成「删掉了」")

    def test_store_survives_reopen(self) -> None:
        run_id = self._save()
        # 新连接、新进程视角：库文件里确实有东西
        self.assertTrue((store.data_dir() / store.DB_NAME).is_file())
        self.assertIsNotNone(store.get(run_id))


if __name__ == "__main__":
    unittest.main()
