"""Unit tests for Phase 11 RunJobManager, /runs, /results, and / helpers."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd

from urllib.parse import parse_qs, urlparse

from gui.app import TradeDeepLinkContext, resolve_catalog_default_dates
from gui.models import ChartTradeOverlay
from gui.results.leaderboard import (
    build_trade_viewer_url,
    build_trials_scatter_dict,
    load_run_artifacts,
)
from gui.results.page import register_results_page
from gui.runs.job_manager import RunJobManager, list_disk_runs
from gui.runs.page import register_runs_page


class TestRunJobManager(unittest.TestCase):
    def test_spawn_guard_duplicate_log_tail_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            logs_dir = Path(tmpdir) / "logs"
            mgr = RunJobManager(logs_dir)

            # Long-running subprocess to verify duplicate run_id guard + SIGTERM cancel
            job = mgr.start_job(
                preset_name="p1",
                mode="quick",
                run_id="run-123",
                command=[
                    sys.executable,
                    "-c",
                    "import time, sys; print('hello-job', flush=True); time.sleep(30)",
                ],
            )
            self.assertEqual(job.status, "running")
            with self.assertRaisesRegex(ValueError, "Conflicting active job"):
                mgr.start_job(
                    preset_name="p1",
                    mode="quick",
                    run_id="run-123",
                    command=[sys.executable, "-c", "pass"],
                )

            time.sleep(0.15)
            self.assertIn("hello-job", mgr.tail_log(job.job_id))
            self.assertTrue(mgr.cancel(job.job_id))
            time.sleep(0.15)
            polled = mgr.poll_all()
            self.assertEqual(polled[0].status, "canceled")

            # Short job finishes cleanly as completed
            done_job = mgr.start_job(
                preset_name="p2",
                mode="quick",
                run_id="run-456",
                command=[sys.executable, "-c", "print('done-ok', flush=True)"],
            )
            time.sleep(0.2)
            statuses = {j.job_id: j.status for j in mgr.poll_all()}
            self.assertEqual(statuses[done_job.job_id], "completed")

    def test_list_disk_runs_and_page_registration(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir) / "runs"
            rdir = root / "abc"
            rdir.mkdir(parents=True)
            (rdir / "oos_summary.json").write_text("{}", encoding="utf-8")
            items = list_disk_runs(root)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["run_id"], "abc")
            self.assertEqual(items[0]["has_summary"], "yes")

            register_runs_page(runs_root=root, logs_dir=Path(tmpdir) / "logs")
            register_results_page()


class TestResultsAndViewerHelpers(unittest.TestCase):
    def test_load_run_artifacts_and_deep_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            run_dir = Path(tmpdir)
            (run_dir / "oos_summary.json").write_text(
                json.dumps({"trials_count": 10, "mode": "prescreen"}),
                encoding="utf-8",
            )
            pd.DataFrame(
                [{"symbol": "AAPL.SIM", "mission_id": "m0", "trade_id": "t1", "final_score": 1.2}]
            ).to_parquet(run_dir / "preset_evaluations.parquet", index=False)
            pd.DataFrame(
                [{"trial_index": 0, "objective_score": 0.9, "promoted": True}]
            ).to_parquet(run_dir / "optimization_trials.parquet", index=False)
            (run_dir / "prefilter_audit.json").write_text(
                json.dumps({"passed": 5}), encoding="utf-8"
            )
            reports = run_dir / "reports"
            reports.mkdir()
            (reports / "m0.html").write_text("<html></html>", encoding="utf-8")

            artifacts = load_run_artifacts(run_dir)
            self.assertEqual(artifacts.oos_summary["trials_count"], 10)
            self.assertEqual(len(artifacts.evaluations), 1)
            self.assertEqual(len(artifacts.trials), 1)
            self.assertEqual(artifacts.prefilter_audit["passed"], 5)
            self.assertEqual(len(artifacts.report_paths), 1)

            fig_dict = build_trials_scatter_dict(artifacts.trials)
            self.assertIn("data", fig_dict)
            self.assertIn("data", build_trials_scatter_dict([]))

            url = build_trade_viewer_url(
                symbol="AAPL.SIM",
                start="2026-01-05",
                end="2026-01-06",
                run_dir=str(run_dir),
                mission_id="m0",
                trade_id="t1",
            )
            self.assertTrue(url.startswith("/viewer?"))
            self.assertIn("symbol=AAPL.SIM", url)
            self.assertIn("trade_id=t1", url)

    def test_catalog_default_dates_and_overlay_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bar_dir = Path(tmpdir) / "data" / "bar" / "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            bar_dir.mkdir(parents=True)
            (bar_dir / "2026-01-05T14-30-00-000000000Z_2026-01-09T21-00-00-000000000Z.parquet").write_bytes(b"")
            s, e = resolve_catalog_default_dates(
                Path(tmpdir), "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
            )
            self.assertEqual((s, e), ("2026-01-05", "2026-01-09"))

        overlay = ChartTradeOverlay(
            symbol="AAPL.SIM",
            entry_price=100.0,
            stop_price=99.0,
            take_profit_price=102.0,
        )
        self.assertEqual(overlay.symbol, "AAPL.SIM")

    def test_trade_deep_link_roundtrip_from_build_trade_viewer_url(self) -> None:
        url = build_trade_viewer_url(
            symbol="AAPL.SIM",
            run_dir="/tmp/runs/r1",
            mission_id="m42",
            trade_id="t99",
        )
        qs = parse_qs(urlparse(url).query)
        ctx = TradeDeepLinkContext(
            run_dir=qs["run_dir"][0],
            mission_id=qs["mission_id"][0],
            trade_id=qs["trade_id"][0],
        )
        self.assertTrue(ctx.is_active)
        self.assertEqual(ctx.run_dir, "/tmp/runs/r1")
        self.assertEqual(ctx.mission_id, "m42")
        self.assertEqual(ctx.trade_id, "t99")
        self.assertEqual(
            ctx.results_url,
            "/results?run_dir=%2Ftmp%2Fruns%2Fr1",
        )


if __name__ == "__main__":
    unittest.main()
