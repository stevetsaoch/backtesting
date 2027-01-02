"""Unit tests for Phase 2 built-in discovery, metadata descriptors, and registry locks."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
from pathlib import Path

from gui.studio.indicators_page import INDICATOR_TEMPLATE_SOURCE
from gui.studio.signals_page import SIGNAL_TEMPLATE_SOURCE
from indicator.plugins.registry import (
    IndicatorPluginSummary,
    list_indicator_plugin_metadata,
    list_indicator_plugins,
)
from indicator.validator import validate_indicator_source
from trading_signal.contract import (
    SignalPluginSummary,
    list_signal_plugin_metadata,
    validate_signal_source,
)
from trading_signal.plugins.registry import discover_signal_plugins

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXPECTED_BUILTINS = {"sma", "ema", "rsi", "atr", "bollinger_bands", "macd", "vwap"}
_EXPECTED_INTRADAY = {
    "session_open",
    "session_high",
    "session_low",
    "session_amplitude",
}


class TestRegistryDiscoveryMetadataAndLocks(unittest.TestCase):
    def test_fresh_process_discovers_builtins_and_intraday_without_manual_import(
        self,
    ) -> None:
        code = (
            "import json; "
            "from indicator.plugins.registry import list_indicator_plugins; "
            "print(json.dumps([p.name for p in list_indicator_plugins()]))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(_REPO_ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        names = set(json.loads(proc.stdout.strip()))
        self.assertTrue(_EXPECTED_BUILTINS.issubset(names), names)
        self.assertTrue(_EXPECTED_INTRADAY.issubset(names), names)

    def test_indicator_and_signal_metadata_classification(self) -> None:
        meta = {item.name: item for item in list_indicator_plugin_metadata()}
        self.assertIsInstance(meta["sma"], IndicatorPluginSummary)
        self.assertEqual(meta["sma"].kind, "field")
        self.assertTrue(meta["sma"].is_builtin)
        self.assertIsNone(meta["sma"].source_path)
        self.assertEqual(meta["sma"].upstream_slots, ())
        self.assertTrue(len(meta["sma"].default_outputs) >= 1)
        self.assertIn("properties", meta["sma"].params_schema)

        self.assertEqual(meta["session_open"].kind, "field")
        self.assertFalse(meta["session_open"].is_builtin)
        self.assertIsNotNone(meta["session_open"].source_path)

        self.assertEqual(meta["session_amplitude"].kind, "composite")
        self.assertFalse(meta["session_amplitude"].is_builtin)
        self.assertTrue(len(meta["session_amplitude"].upstream_slots) > 0)
        self.assertTrue(len(meta["session_amplitude"].default_outputs) >= 1)

        discover_signal_plugins()
        sig_meta = list_signal_plugin_metadata()
        self.assertTrue(len(sig_meta) >= 1)
        self.assertIsInstance(sig_meta[0], SignalPluginSummary)
        self.assertIn("properties", sig_meta[0].params_schema)

    def test_concurrent_validation_does_not_corrupt_indicator_registry(self) -> None:
        baseline = {p.name for p in list_indicator_plugins()}
        self.assertTrue(_EXPECTED_BUILTINS.issubset(baseline))

        errors: list[BaseException] = []
        stop = threading.Event()

        def _validator() -> None:
            try:
                for _ in range(10):
                    report = validate_indicator_source(INDICATOR_TEMPLATE_SOURCE)
                    if not report.ok:
                        raise AssertionError(f"Validation failed: {report.diagnostics}")
            except BaseException as exc:  # noqa: BLE001 - capture worker thread failure
                errors.append(exc)
            finally:
                stop.set()

        def _reader() -> None:
            try:
                while not stop.is_set():
                    seen = {p.name for p in list_indicator_plugins()}
                    if seen != baseline:
                        raise AssertionError(
                            f"Registry race observed: expected {sorted(baseline)}, got {sorted(seen)}"
                        )
            except BaseException as exc:  # noqa: BLE001 - capture worker thread failure
                errors.append(exc)

        writers = [threading.Thread(target=_validator) for _ in range(2)]
        readers = [threading.Thread(target=_reader) for _ in range(2)]
        for t in [*writers, *readers]:
            t.start()
        for t in [*writers, *readers]:
            t.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual({p.name for p in list_indicator_plugins()}, baseline)

    def test_concurrent_signal_validation_preserves_registry(self) -> None:
        discover_signal_plugins()
        baseline = {item.name for item in list_signal_plugin_metadata()}
        self.assertTrue(len(baseline) >= 1)

        errors: list[BaseException] = []
        stop = threading.Event()

        def _validator() -> None:
            try:
                for _ in range(10):
                    report = validate_signal_source(SIGNAL_TEMPLATE_SOURCE)
                    if not report.ok:
                        raise AssertionError(f"Validation failed: {report.diagnostics}")
            except BaseException as exc:  # noqa: BLE001 - capture worker thread failure
                errors.append(exc)
            finally:
                stop.set()

        def _reader() -> None:
            try:
                while not stop.is_set():
                    seen = {item.name for item in list_signal_plugin_metadata()}
                    if seen != baseline:
                        raise AssertionError(
                            f"Signal registry race: expected {sorted(baseline)}, got {sorted(seen)}"
                        )
            except BaseException as exc:  # noqa: BLE001 - capture worker thread failure
                errors.append(exc)

        threads = [
            threading.Thread(target=_validator),
            threading.Thread(target=_reader),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual({item.name for item in list_signal_plugin_metadata()}, baseline)


if __name__ == "__main__":
    unittest.main()
