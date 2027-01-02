"""Unit tests for Phase 8 unified backtest CLI and explicit MissionManager lifecycle."""

from __future__ import annotations

import datetime
import io
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from cli.main import main
from mission.manager import MissionManager
from mission.store.memory import InMemoryMissionStore
from preset.io import DEFAULT_PRESETS_DIR, load_preset_spec


def _make_manager(store: InMemoryMissionStore, preset_name: str = "test_preset") -> MissionManager:
    return MissionManager(
        store=store,
        builder=MagicMock(),
        preset_name=preset_name,
        window_size=1,
        window_unit="month",
        is_window_size=3,
        oos_window_size=1,
        cycle=1,
        start_date=datetime.date(2026, 1, 1),
        universe_provider=MagicMock(),
    )


class TestMissionManagerExplicitLifecycle(unittest.TestCase):
    def test_create_new_run_never_silently_resumes_and_resume_fails_fast(self) -> None:
        store = InMemoryMissionStore()
        spec = load_preset_spec(
            DEFAULT_PRESETS_DIR / "consolidation_and_breakout_example.toml"
        )
        mgr = _make_manager(store, preset_name=spec.name)

        # Two consecutive create_new_run calls MUST produce distinct UUIDs
        r1, meta1 = mgr.create_new_run(spec, mode="quick")
        r2, meta2 = mgr.create_new_run(spec, mode="quick", max_symbols=9, max_days=12)
        self.assertNotEqual(r1, r2)
        self.assertEqual(meta1["max_symbols"], spec.walk_forward.quick_test.max_symbols)
        self.assertEqual(meta1["max_days"], spec.walk_forward.quick_test.max_days)
        self.assertEqual(meta2["max_symbols"], 9)
        self.assertEqual(meta2["max_days"], 12)

        # Mode full and optimize accepted; unknown mode rejected
        r3, meta3 = mgr.create_new_run(spec, mode="full")
        r4, meta4 = mgr.create_new_run(spec, mode="optimize")
        self.assertEqual(meta3["mode"], "full")
        self.assertIsNone(meta3["max_symbols"])
        self.assertEqual(meta4["mode"], "optimize")
        self.assertNotEqual(r3, r4)
        with self.assertRaises(ValueError):
            mgr.create_new_run(spec, mode="bogus")

        # resume_run succeeds for active run
        resumed = mgr.resume_run(r1)
        self.assertEqual(resumed.run_id, r1)

        # resume_run fails fast on missing or completed runs
        with self.assertRaisesRegex(ValueError, "not found"):
            mgr.resume_run(uuid4())
        store.update_run_status(r1, "completed")
        with self.assertRaisesRegex(ValueError, "already finished"):
            mgr.resume_run(r1)


class TestUnifiedCLI(unittest.TestCase):
    def test_pyproject_has_backtest_script_and_no_streamlit(self) -> None:
        raw = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
        deps = [str(d).lower() for d in raw["project"]["dependencies"]]
        self.assertFalse(any("streamlit" in d for d in deps))
        self.assertEqual(raw["project"]["scripts"]["backtest"], "cli.main:main")
        self.assertIn("build-system", raw)

    def test_validate_only_valid_and_invalid_preset(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(
                ["run", "--preset", "consolidation_and_breakout_example", "--validate-only"]
            )
        self.assertEqual(code, 0)
        self.assertIn("OK:", out.getvalue())

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_path = Path(tmpdir) / "bad.toml"
            bad_path.write_text('schema_version = 2\nname = "bad"\n', encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                bad_code = main(["run", "--preset", str(bad_path), "--validate-only"])
            self.assertNotEqual(bad_code, 0)
            self.assertIn("Preset validation failed", err.getvalue())

    def test_run_requires_explicit_lifecycle_flag(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["run", "--preset", "consolidation_and_breakout_example"])
        self.assertEqual(code, 2)
        self.assertIn("--new-run", err.getvalue())

    def test_data_subcommand_help_routing(self) -> None:
        for subcmd in ("startup", "audit", "transform", "summary", "repair"):
            out = io.StringIO()
            with redirect_stdout(out):
                code = main(["data", subcmd, "--help"])
            self.assertEqual(code, 0, f"data {subcmd} --help failed")
            self.assertIn("usage:", out.getvalue().lower())

    def test_default_command_routes_to_gui(self) -> None:
        import unittest.mock as mock

        with mock.patch("cli.main._dispatch_gui", return_value=0) as mock_gui:
            self.assertEqual(main([]), 0)
            mock_gui.assert_called_once()

    def test_root_main_delegates_unified_subcommands(self) -> None:
        import main as root_main

        out = io.StringIO()
        with redirect_stdout(out):
            code = root_main.main(
                ["run", "--preset", "consolidation_and_breakout_example", "--validate-only"]
            )
        self.assertEqual(code, 0)
        self.assertIn("OK:", out.getvalue())

        data_out = io.StringIO()
        with redirect_stdout(data_out):
            data_code = root_main.main(["data", "startup", "--help"])
        self.assertEqual(data_code, 0)
        self.assertIn("usage:", data_out.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
