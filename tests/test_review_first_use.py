from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from music_library_organizer.album_prune.personal_policy import PersonalPruningPolicy
from music_library_organizer.album_prune.service import (
    AlbumPruneService,
    PersonalPolicyInactiveError,
)
from music_library_organizer.album_prune.store import ReviewStore
from music_library_organizer.album_prune.webui import HTML as REVIEW_HTML
from music_library_organizer.album_prune.webui import ReviewHandler
from music_library_organizer.cli import main


class ReviewFirstUseTests(unittest.TestCase):
    @staticmethod
    def _get(service: AlbumPruneService, path: str) -> tuple[int, object]:
        handler = object.__new__(ReviewHandler)
        handler.server = SimpleNamespace(service=service, server_port=8765)
        handler.path = path
        handler.headers = {"Host": "127.0.0.1:8765"}
        captured: dict[str, object] = {}

        def capture(value: object, status: int = 200) -> None:
            captured["value"] = value
            captured["status"] = status

        handler._json = capture
        ReviewHandler.do_GET(handler)
        return int(captured["status"]), captured["value"]

    @staticmethod
    def _batch(service: AlbumPruneService) -> None:
        with ReviewStore(service.store_path) as store:
            store.save_batch(
                {
                    "batch_id": "batch_fixture",
                    "selection_id": "selection_fixture",
                    "status": "VERIFIED",
                    "created_at": "2026-11-30T00:00:00+00:00",
                    "album_count": 1,
                    "file_count": 2,
                    "size_bytes": 2048,
                }
            )

    @staticmethod
    def _active_empty_policy(service: AlbumPruneService) -> None:
        sample = service.state_root / "calibration" / "cal_fixture" / "sample.json"
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_text(json.dumps({"album_ids": [], "album_paths": []}), encoding="utf-8")
        with ReviewStore(service.store_path) as store:
            store.save_personal_policy(PersonalPruningPolicy("cal_fixture").to_dict())

    def test_unenabled_policy_is_a_normal_read_only_state_and_keeps_batches_visible(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = AlbumPruneService(root / "state")
            self._batch(service)
            with self.assertRaisesRegex(PersonalPolicyInactiveError, "no active personal pruning policy"):
                service.personal_candidate_report()
            reviews_status, reviews = self._get(service, "/api/reviews")
            summary_status, summary = self._get(service, "/api/personal-summary")
            batches_status, batches = self._get(service, "/api/batches")

            self.assertEqual(reviews_status, 200)
            self.assertEqual(summary_status, 200)
            self.assertEqual(reviews["status"], "PERSONAL_POLICY_INACTIVE")
            self.assertEqual(reviews["candidates"], [])
            self.assertEqual(summary["status"], "PERSONAL_POLICY_INACTIVE")
            self.assertEqual(summary["summary"]["total_unique_candidates"], 0)
            self.assertEqual(batches_status, 200)
            self.assertEqual([row["batch_id"] for row in batches], ["batch_fixture"])

            with ReviewStore(service.store_path) as store:
                self.assertIsNone(store.active_personal_policy())
                self.assertEqual(store.connection.execute("SELECT count(*) FROM selections").fetchone()[0], 0)

    def test_cli_still_reports_unenabled_policy_as_the_existing_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            error = StringIO()
            with redirect_stderr(error):
                exit_code = main(
                    [
                        "album-prune",
                        "--state-root",
                        str(Path(directory) / "state"),
                        "personal-candidates",
                    ]
                )
            self.assertEqual(exit_code, 3)
            self.assertIn("no active personal pruning policy", error.getvalue())

    def test_enabled_zero_candidates_keeps_success_shapes_and_distinct_ui_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = AlbumPruneService(root / "state")
            self._active_empty_policy(service)
            reviews_status, reviews = self._get(service, "/api/reviews")
            summary_status, summary = self._get(service, "/api/personal-summary")

            self.assertEqual(reviews_status, 200)
            self.assertEqual(reviews, [])
            self.assertEqual(summary_status, 200)
            self.assertEqual(summary["total_unique_candidates"], 0)
            self.assertNotIn("status", summary)
            self.assertIn("尚未启用个人审核策略", REVIEW_HTML)
            self.assertIn("个人审核策略已启用，但当前没有候选专辑", REVIEW_HTML)
            self.assertIn("Promise.allSettled", REVIEW_HTML)
            self.assertIn("历史清理批次读取失败", REVIEW_HTML)

    def test_other_service_errors_remain_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = AlbumPruneService(root / "state")
            with patch.object(service, "personal_candidates", side_effect=RuntimeError("synthetic backend failure")):
                reviews_status, reviews = self._get(service, "/api/reviews")
            self.assertEqual(reviews_status, 400)
            self.assertEqual(reviews, {"error": "synthetic backend failure"})


if __name__ == "__main__":
    unittest.main()
