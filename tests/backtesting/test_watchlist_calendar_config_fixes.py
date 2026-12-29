from __future__ import annotations

import datetime
import operator
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
from loguru import logger
from nautilus_trader.model import InstrumentId

import config as config_mod
import event.store as event_store_mod
import log_config as log_config_mod
from event.schemas import EventRecordLevel
from indicator.schemas import IndicatorFieldConfig
from market_data.provider.calendar import TradingCalendarService
from market_data.schemas import MarketCalendarFields
from schemas import Operator
from watchlist.manager import ORBWatchListManager


class _FakeClockProvider:
    def utc_now(self) -> datetime.datetime:
        return datetime.datetime(2026, 1, 5, 14, 30, 0, tzinfo=datetime.timezone.utc)


class _FakeEventManager:
    record_level = EventRecordLevel.SUMMARY

    def emit(self, **kwargs: Any) -> None:
        return None


class _FakeIndicator:
    def __init__(self, values: dict[str, Any]) -> None:
        self._values = values

    def get(self) -> dict[str, Any]:
        return dict(self._values)


class _FakeOperator:
    """Test helper simulating an operator such as != to ensure NaN never matches."""

    value = "ne"

    def to_operator(self) -> Any:
        return operator.ne


class _FakeCalendarRepo:
    def __init__(self, dates: list[datetime.date]) -> None:
        self._dates = dates

    def get_range(
        self,
        start_date: datetime.date,
        end_date: datetime.date,
    ) -> list[MarketCalendarFields]:
        rows: list[MarketCalendarFields] = []
        for d in self._dates:
            if start_date <= d <= end_date:
                rows.append(
                    MarketCalendarFields(
                        date=d,
                        open=datetime.datetime.combine(d, datetime.time(9, 30)),
                        close=datetime.datetime.combine(d, datetime.time(16, 0)),
                        open_utc=datetime.datetime.combine(d, datetime.time(14, 30)),
                        close_utc=datetime.datetime.combine(d, datetime.time(21, 0)),
                        settlement_date=d + datetime.timedelta(days=1),
                        session_open_utc=datetime.datetime.combine(d, datetime.time(9, 0)),
                        session_close_utc=datetime.datetime.combine(
                            d + datetime.timedelta(days=1), datetime.time(1, 0)
                        ),
                    )
                )
        return rows


def _make_watchlist_manager(
    field_configs: dict[str, IndicatorFieldConfig],
    indicator_instrument_map: dict[str, dict[InstrumentId, Any]],
) -> ORBWatchListManager:
    mgr = ORBWatchListManager(
        indicator_meta_set=[],
        snapshot_time=datetime.time(9, 45),
        indicator_instrument_map=indicator_instrument_map,
        clock_provider=_FakeClockProvider(),  # type: ignore[arg-type]
        event_manager=_FakeEventManager(),  # type: ignore[arg-type]
    )
    mgr._field_configs = field_configs
    return mgr


def _make_field_config(
    name: str,
    field_type: str,
    *,
    operator_value: Any = None,
    threshold: float | None = None,
) -> IndicatorFieldConfig:
    return IndicatorFieldConfig(
        name=name,
        field_name=name,
        field_type=field_type,
        depends_on=(),
        bar_spec_requirement="1-MINUTE",
        operator=operator_value,
        threshold=threshold,
    )


class TestWatchlistManagerFixes(unittest.TestCase):
    def test_build_watchlist_handles_none_and_nan_without_error(self) -> None:
        aapl = InstrumentId.from_str("AAPL.NASDAQ")
        msft = InstrumentId.from_str("MSFT.NASDAQ")
        goog = InstrumentId.from_str("GOOG.NASDAQ")
        tsla = InstrumentId.from_str("TSLA.NASDAQ")
        nvda = InstrumentId.from_str("NVDA.NASDAQ")

        field_configs = {
            "score": _make_field_config(
                "score",
                "float",
                operator_value=Operator.GT,
                threshold=1.0,
            ),
        }
        ind_map: dict[str, dict[InstrumentId, Any]] = {
            "ind": {
                aapl: _FakeIndicator({"score": 2.5}),
                msft: _FakeIndicator({"score": None}),
                goog: _FakeIndicator({"score": float("nan")}),
                tsla: _FakeIndicator({"score": np.float64("nan")}),
                nvda: _FakeIndicator({"score": 0.5}),
            }
        }
        mgr = _make_watchlist_manager(field_configs, ind_map)
        self.assertEqual(mgr._build_watchlist(), [aapl])

    def test_build_watchlist_nan_does_not_match_not_equal_operator(self) -> None:
        aapl = InstrumentId.from_str("AAPL.NASDAQ")
        msft = InstrumentId.from_str("MSFT.NASDAQ")
        goog = InstrumentId.from_str("GOOG.NASDAQ")

        ne_cfg = _make_field_config(
            "score",
            "float",
            operator_value=_FakeOperator(),
            threshold=0.0,
        )
        ind_map: dict[str, dict[InstrumentId, Any]] = {
            "ind": {
                aapl: _FakeIndicator({"score": float("nan")}),
                msft: _FakeIndicator({"score": pd.NA}),
                goog: _FakeIndicator({"score": 5.0}),
            }
        }
        mgr = _make_watchlist_manager({"score": ne_cfg}, ind_map)
        self.assertEqual(mgr._build_watchlist(), [goog])

    def test_build_dataframe_preserves_columns_dtypes_order_and_empty(self) -> None:
        field_configs = {
            "count": _make_field_config("count", "int"),
            "ratio": _make_field_config("ratio", "float"),
            "flag": _make_field_config("flag", "bool"),
            "label": _make_field_config("label", "str"),
            "ts": _make_field_config("ts", "datetime.datetime"),
            "t": _make_field_config("t", "datetime.time"),
        }

        empty_mgr = _make_watchlist_manager(field_configs, {})
        empty_df = empty_mgr._build_dataframe()
        expected_cols = ["instrument_id", "count", "ratio", "flag", "label", "ts", "t"]
        self.assertTrue(empty_df.empty)
        self.assertEqual(list(empty_df.columns), expected_cols)
        self.assertEqual(str(empty_df["instrument_id"].dtype), "string")
        self.assertEqual(empty_df["count"].dtype, np.dtype("int64"))
        self.assertEqual(empty_df["ratio"].dtype, np.dtype("float64"))
        self.assertEqual(empty_df["flag"].dtype, np.dtype("bool"))
        self.assertEqual(empty_df["ts"].dtype, np.dtype("datetime64[ns]"))

        aapl = InstrumentId.from_str("AAPL.NASDAQ")
        msft = InstrumentId.from_str("MSFT.NASDAQ")
        dt1 = datetime.datetime(2026, 1, 5, 14, 30, 0)
        dt2 = datetime.datetime(2026, 1, 5, 14, 31, 0)
        t1 = datetime.time(9, 30)
        t2 = datetime.time(9, 31)

        ind_map: dict[str, dict[InstrumentId, Any]] = {
            "ind_a": {
                aapl: _FakeIndicator({"count": 10, "ratio": 1.5, "flag": True}),
                msft: _FakeIndicator({"count": 20, "ratio": 2.5, "flag": False}),
            },
            "ind_b": {
                aapl: _FakeIndicator({"label": "up", "ts": dt1, "t": t1}),
                msft: _FakeIndicator({"label": "down", "ts": dt2, "t": t2}),
            },
        }
        mgr = _make_watchlist_manager(field_configs, ind_map)
        df = mgr._build_dataframe()
        self.assertEqual(list(df.columns), expected_cols)
        self.assertEqual(df["instrument_id"].tolist(), ["AAPL.NASDAQ", "MSFT.NASDAQ"])
        self.assertEqual(str(df["instrument_id"].dtype), "string")
        self.assertEqual(df["count"].dtype, np.dtype("int64"))
        self.assertEqual(df["ratio"].dtype, np.dtype("float64"))
        self.assertEqual(df["flag"].dtype, np.dtype("bool"))
        self.assertEqual(df["ts"].dtype, np.dtype("datetime64[ns]"))
        self.assertEqual(df["label"].tolist(), ["up", "down"])
        self.assertEqual(df["t"].tolist(), [t1, t2])

    def test_build_dataframe_handles_missing_int_field(self) -> None:
        aapl = InstrumentId.from_str("AAPL.NASDAQ")
        msft = InstrumentId.from_str("MSFT.NASDAQ")
        field_configs = {
            "count": _make_field_config("count", "int"),
            "ratio": _make_field_config("ratio", "float"),
        }
        ind_map: dict[str, dict[InstrumentId, Any]] = {
            "ind": {
                aapl: _FakeIndicator({"count": 5, "ratio": 1.0}),
                msft: _FakeIndicator({"ratio": 2.0}),
            }
        }
        mgr = _make_watchlist_manager(field_configs, ind_map)
        df = mgr._build_dataframe()
        self.assertEqual(list(df.columns), ["instrument_id", "count", "ratio"])
        self.assertEqual(df.loc[0, "count"], 5.0)
        self.assertTrue(bool(pd.isna(df.loc[1, "count"])))


class TestCalendarFallbackWarning(unittest.TestCase):
    def test_shift_trading_days_logs_warning_on_fallback(self) -> None:
        svc = TradingCalendarService(_FakeCalendarRepo([]))
        messages: list[str] = []
        handler_id = logger.add(
            lambda msg: messages.append(str(msg)),
            level="WARNING",
            format="{level}: {message}",
        )
        try:
            d = datetime.date(2026, 1, 10)
            self.assertEqual(
                svc.shift_trading_days(d, -3),
                datetime.date(2026, 1, 7),
            )
            self.assertEqual(
                svc.shift_trading_days(d, 2),
                datetime.date(2026, 1, 12),
            )
        finally:
            logger.remove(handler_id)

        self.assertEqual(len(messages), 2)
        self.assertIn("Insufficient trading calendar rows", messages[0])
        self.assertIn("Insufficient trading calendar rows", messages[1])

    def test_shift_trading_days_does_not_warn_when_rows_sufficient(self) -> None:
        trading_days = [
            datetime.date(2026, 1, 5),
            datetime.date(2026, 1, 6),
            datetime.date(2026, 1, 7),
            datetime.date(2026, 1, 8),
        ]
        svc = TradingCalendarService(_FakeCalendarRepo(trading_days))
        messages: list[str] = []
        handler_id = logger.add(
            lambda msg: messages.append(str(msg)),
            level="WARNING",
            format="{level}: {message}",
        )
        try:
            self.assertEqual(
                svc.shift_trading_days(datetime.date(2026, 1, 8), -2),
                datetime.date(2026, 1, 6),
            )
        finally:
            logger.remove(handler_id)

        self.assertEqual(messages, [])


class TestConfigAndLogConfigNoSideEffects(unittest.TestCase):
    def test_import_config_and_log_config_have_no_import_side_effects(self) -> None:
        repo_root = str(Path(__file__).resolve().parents[2])
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONPATH"] = repo_root
            proc = subprocess.run(
                [sys.executable, "-c", "import config, log_config"],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertFalse((Path(tmp) / "logs").exists())

    def test_config_lazy_loads_and_handles_ib_live_and_paper(self) -> None:
        sample_toml = """
[project]
data_dir = "/tmp/data"
mission_filetype = "json"
mission_dir = "/tmp/missions"
task_filetype = "json"
task_dir = "/tmp/tasks"
data_filetype = "parquet"
index_path = "/tmp/index"
universal_equity_dir = "/tmp/univ"
catalog_mission_dir = "/tmp/cat"
catalog_mission_filetype = "json"
cooldown = 1
flag = "live"
proxy = "gateway"

[database.postgres]
host = "localhost"
port = 5432
username = "u"
password = "p"
database = "db"
pool_min = 1
pool_max = 2
pgdata_dir = "/tmp/pg"

[IB]
host = "127.0.0.1"
paper_gateway_port = 4002
size = 2

[symbol]
ib_us_stock_etf_path = "/tmp/sym"

[nautilus]
catalog_path = "/tmp/catalog"
record_path = "/tmp/records"

[venue]
name = "NASDAQ"
oms_type = "NETTING"
account_type = "CASH"
base_currency = "USD"
starting_balances = 100000.0
prob_fill_on_limit = 1.0
prob_slippage = 0.0
random_seed = 42
fee_model_path = "/tmp/fee.py"
fee_model_config_path = "/tmp/fee.toml"
base_latency_nanos = 0

[alpaca]
api_key = "k"
secret_key = "s"

[market-data]
root_directory = "/tmp/md"
assets_file = "assets.parquet"
index_file = "index.parquet"
aggregated_data_monthly_file = "m.parquet"
aggregated_data_daily_file = "d.parquet"
"""
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(sample_toml, encoding="utf-8")
            config_mod.clear_config_cache()
            with patch.object(config_mod, "ENV_PATH", cfg_path):
                self.assertEqual(config_mod.PROJECT_CONFIG.flag, "live")
                self.assertIsNone(config_mod.IB_CONFIG)
                self.assertEqual(config_mod.POSTGRES_CONFIG.database, "db")
                with self.assertRaises(AttributeError):
                    _ = getattr(config_mod, "DOES_NOT_EXIST")

            live_toml = sample_toml.replace(
                "paper_gateway_port = 4002",
                "live_gateway_port = 4001",
            )
            cfg_path.write_text(live_toml, encoding="utf-8")
            config_mod.clear_config_cache()
            with patch.object(config_mod, "ENV_PATH", cfg_path):
                ib_cfg = config_mod.IB_CONFIG
                self.assertIsNotNone(ib_cfg)
                assert ib_cfg is not None
                self.assertEqual(ib_cfg.port, 4001)
            config_mod.clear_config_cache()

    def test_configure_logging_creates_dir_only_when_file_logging_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "custom_logs"
            try:
                log_config_mod.configure_logging(
                    log_dir=log_dir,
                    enable_file_logging=False,
                )
                self.assertFalse(log_dir.exists())

                log_config_mod.configure_logging(
                    log_dir=log_dir,
                    enable_file_logging=True,
                )
                self.assertTrue(log_dir.is_dir())
                log_config_mod.logger.info("hello plain")
                log_config_mod.logger.bind(payload={"k": "v"}).info("hello structured")
                app_logs = list(log_dir.glob("app_*.log"))
                jsonl_logs = list(log_dir.glob("structured_*.jsonl"))
                self.assertEqual(len(app_logs), 1)
                self.assertEqual(len(jsonl_logs), 1)
            finally:
                logger.remove()


class TestEventStoreAtomicWrite(unittest.TestCase):
    def test_atomic_write_temp_filename_includes_pid_and_uuid(self) -> None:
        seen_tmp_paths: list[Path] = []
        original_replace = os.replace

        def _capture_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
            seen_tmp_paths.append(Path(src))
            original_replace(src, dst)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "events.parquet"
            table = pa.table({"x": [1, 2, 3]})
            with patch("event.store.os.replace", side_effect=_capture_replace):
                event_store_mod._atomic_write_table(table, target)
                event_store_mod._atomic_write_table(table, target)

            self.assertEqual(len(seen_tmp_paths), 2)
            self.assertNotEqual(seen_tmp_paths[0].name, seen_tmp_paths[1].name)
            pid_token = f".{os.getpid()}."
            for p in seen_tmp_paths:
                self.assertTrue(p.name.startswith(f".{target.name}{pid_token}"))
                self.assertTrue(p.name.endswith(".tmp"))
                suffix = p.name.split(pid_token, 1)[1][:-4]
                self.assertEqual(len(suffix), 32)
                int(suffix, 16)

    def test_atomic_write_concurrent_threads_do_not_collide(self) -> None:
        errors: list[Exception] = []
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "concurrent.parquet"
            table = pa.table({"x": [1, 2, 3]})

            def _writer() -> None:
                try:
                    for _ in range(5):
                        event_store_mod._atomic_write_table(table, target)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_writer) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            self.assertTrue(target.is_file())
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
