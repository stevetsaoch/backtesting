from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import toml
from pydantic import ValidationError

import config as app_config
from market_data.schemas import SummaryRunReport
from market_data.summary.runner import (
    _build_arg_parser,
    main as runner_main,
    parse_assign_spec,
    resolve_cli_summary_plan,
)
from schemas import SummaryConfig


def _minimal_config_toml(summary_block: str = "") -> str:
    return f"""
[project]
data_dir = "/tmp/data"
mission_filetype = ".parquet"
mission_dir = "/tmp/missions"
task_filetype = ".parquet"
task_dir = "/tmp/tasks"
data_filetype = ".parquet"
index_path = "/tmp/index.parquet"
universal_equity_dir = "/tmp/eq"
catalog_mission_dir = "/tmp/cat_missions"
catalog_mission_filetype = ".parquet"
cooldown = 1
flag = "paper"
proxy = "tws"

[database.postgres]
host = "127.0.0.1"
port = 5432
username = "bt"
password = "pw"
database = "bt"
pool_min = 1
pool_max = 4
pgdata_dir = "/tmp/pgdata"

[symbol]
ib_us_stock_etf_path = "/tmp/symbols.csv"

[nautilus]
catalog_path = "/tmp/catalog"
record_path = "/tmp/record"

[venue]
name = "XNAS"
oms_type = "NETTING"
account_type = "MARGIN"
base_currency = "USD"
starting_balances = 100000.0
prob_fill_on_limit = 1.0
prob_slippage = 0.0
random_seed = 42
fee_model_path = "/tmp/fee.py"
fee_model_config_path = "/tmp/fee.toml"
base_latency_nanos = 0

[alpaca]
api_key = "key"
secret_key = "secret"

[market-data]
root_directory = "/tmp/raw"
assets_file = "assets.parquet"
index_file = "index.parquet"
aggregated_data_monthly_file = "m.parquet"
aggregated_data_daily_file = "d.parquet"

{summary_block}
"""


class TestSummaryConfig(unittest.TestCase):
    def test_defaults_when_summary_section_omitted(self) -> None:
        cfg = SummaryConfig.model_validate({})
        self.assertEqual(cfg.market_timezone, "America/New_York")
        self.assertEqual(cfg.timezone_slug, "new_york")
        self.assertEqual(cfg.assignments, {"1Min": ["1Hour", "1Day"]})
        self.assertEqual(cfg.all_target_timeframes(), ("1Hour", "1Day"))
        assignments = cfg.iter_assignments()
        self.assertEqual(len(assignments), 1)
        self.assertEqual(assignments[0].source_timeframe, "1Min")
        self.assertEqual(assignments[0].target_timeframes, ("1Hour", "1Day"))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(_minimal_config_toml(), encoding="utf-8")
            loaded = app_config._load_all_configs(cfg_path)
            summary_cfg = loaded["SUMMARY_CONFIG"]
            self.assertIsInstance(summary_cfg, SummaryConfig)
            self.assertEqual(summary_cfg.market_timezone, "America/New_York")
            self.assertEqual(summary_cfg.assignments, {"1Min": ["1Hour", "1Day"]})
            app_config.clear_config_cache()

    def test_valid_toml_normalizes_timezones_and_aliases(self) -> None:
        cases = [
            ("tokyo", "Asia/Tokyo", "tokyo"),
            ("jst", "Asia/Tokyo", "tokyo"),
            ("Asia/Taipei", "Asia/Taipei", "taipei"),
            ("America/Chicago", "America/Chicago", "america__chicago"),
        ]
        for raw_tz, expected_iana, expected_slug in cases:
            toml_str = f"""
[market-data.summary]
market_timezone = "{raw_tz}"

[market-data.summary.assignments]
1m = ["5m", "1h", "1d", "1wk", "1mo"]
1s = ["5s", "15sec"]
"""
            parsed = toml.loads(toml_str)
            cfg = SummaryConfig.model_validate(parsed["market-data"]["summary"])
            self.assertEqual(cfg.market_timezone, expected_iana)
            self.assertEqual(cfg.timezone_slug, expected_slug)
            self.assertEqual(
                cfg.assignments,
                {
                    "1Sec": ["5Sec", "15Sec"],
                    "1Min": ["5Min", "1Hour", "1Day", "1Week", "1Month"],
                },
            )
            self.assertEqual(
                cfg.all_target_timeframes(),
                ("5Sec", "15Sec", "5Min", "1Hour", "1Day", "1Week", "1Month"),
            )

    def test_invalid_toml_fails_fast(self) -> None:
        # 1Tick targets rejected
        with self.assertRaises(ValidationError):
            SummaryConfig.model_validate({"assignments": {"1Tick": ["5Sec"]}})

        # Cross-source mismatch rejected
        with self.assertRaises(ValidationError):
            SummaryConfig.model_validate({"assignments": {"1Sec": ["5Min"]}})

        # Chaining rejected
        with self.assertRaises(ValidationError):
            SummaryConfig.model_validate({"assignments": {"5Min": ["1Hour"]}})

        # Invalid timezone rejected
        with self.assertRaises(ValidationError):
            SummaryConfig.model_validate({"market_timezone": "Mars/Olympus"})

        # Extra unknown field rejected
        with self.assertRaises(ValidationError):
            SummaryConfig.model_validate({"unknown_key": True})


class TestSummaryRunnerCLIPlan(unittest.TestCase):
    def test_parse_assign_spec_and_resolve_defaults(self) -> None:
        a = parse_assign_spec("1s=5s,15Sec")
        self.assertEqual(a.source_timeframe, "1Sec")
        self.assertEqual(a.target_timeframes, ("5Sec", "15Sec"))

        cfg = SummaryConfig(
            market_timezone="tokyo",
            assignments={"1Min": ["5Min", "1Day"]},
        )
        plan = resolve_cli_summary_plan(summary_config=cfg)
        self.assertEqual(plan.market_timezone, "Asia/Tokyo")
        self.assertEqual(plan.timezone_slug, "tokyo")
        self.assertEqual(len(plan.assignments), 1)
        self.assertEqual(plan.assignments[0].source_timeframe, "1Min")
        self.assertEqual(plan.assignments[0].target_timeframes, ("5Min", "1Day"))

    def test_resolve_cli_with_assign_and_timezone_override(self) -> None:
        plan = resolve_cli_summary_plan(
            timezone="hkt",
            assign=["1m=5m,1h,1d,1w", "1s=5s,30s"],
        )
        self.assertEqual(plan.market_timezone, "Asia/Hong_Kong")
        self.assertEqual(plan.timezone_slug, "hong_kong")
        self.assertEqual(len(plan.assignments), 2)
        self.assertEqual(plan.assignments[0].source_timeframe, "1Sec")
        self.assertEqual(plan.assignments[0].target_timeframes, ("5Sec", "30Sec"))
        self.assertEqual(plan.assignments[1].source_timeframe, "1Min")
        self.assertEqual(
            plan.assignments[1].target_timeframes, ("5Min", "1Hour", "1Day", "1Week")
        )

    def test_resolve_cli_legacy_timeframe_and_jobs(self) -> None:
        plan = resolve_cli_summary_plan(
            timeframe="1s",
            jobs=["5s", "10s"],
        )
        self.assertEqual(plan.market_timezone, "America/New_York")
        self.assertEqual(len(plan.assignments), 1)
        self.assertEqual(plan.assignments[0].source_timeframe, "1Sec")
        self.assertEqual(plan.assignments[0].target_timeframes, ("5Sec", "10Sec"))

        # Legacy mismatch fails fast
        with self.assertRaises(ValueError):
            resolve_cli_summary_plan(timeframe="1Tick", jobs=["5Sec"])
        with self.assertRaises(ValueError):
            resolve_cli_summary_plan(timeframe="1Sec", jobs=["1Hour"])

    def test_reject_mutually_exclusive_and_malformed_flags(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            resolve_cli_summary_plan(
                assign=["1Min=1Day"],
                jobs=["1Day"],
            )
        self.assertIn("--assign", str(ctx.exception))

        with self.assertRaises(ValueError):
            resolve_cli_summary_plan(
                assign=["1Min=1Day"],
                timeframe="1Min",
            )

        with self.assertRaises(ValueError):
            resolve_cli_summary_plan(assign=["1Min=1Day", "1m=1Hour"])

        with self.assertRaises(ValueError):
            parse_assign_spec("1Min")

        with self.assertRaises(ValueError):
            parse_assign_spec("1Min=")

    def test_runner_main_cli_parsing_and_fail_fast(self) -> None:
        parser = _build_arg_parser()
        args = parser.parse_args(
            ["--timezone", "tokyo", "--assign", "1Min=5Min,1Day", "--dry-run"]
        )
        self.assertEqual(args.timezone, "tokyo")
        self.assertEqual(args.assign, ["1Min=5Min,1Day"])
        self.assertTrue(args.dry_run)

        fake_report = SummaryRunReport(
            summary_dir="/tmp/summary",
            source_timeframe="1Min",
            jobs=["5Min", "1Day"],
            dry_run=True,
        )
        with mock.patch(
            "market_data.summary.runner.run_market_data_summary",
            return_value=fake_report,
        ) as mock_run:
            rc = runner_main(
                ["--timezone", "tokyo", "--assign", "1m=5m,1d", "--dry-run"],
                summary_config=SummaryConfig(),
            )
        self.assertEqual(rc, 0)
        mock_run.assert_called_once()
        kwargs = mock_run.call_args.kwargs
        self.assertEqual(kwargs["market_timezone"], "Asia/Tokyo")
        self.assertEqual(len(kwargs["assignments"]), 1)
        self.assertEqual(kwargs["assignments"][0].source_timeframe, "1Min")
        self.assertEqual(kwargs["assignments"][0].target_timeframes, ("5Min", "1Day"))

        # Invalid CLI flag combination exits with code 2 before DB access
        buf = io.StringIO()
        with redirect_stderr(buf), self.assertRaises(SystemExit) as sys_exit:
            runner_main(
                ["--assign", "1Min=1Day", "--jobs", "1Day"],
                summary_config=SummaryConfig(),
            )
        self.assertEqual(sys_exit.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
