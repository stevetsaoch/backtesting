from __future__ import annotations

import datetime
import tempfile
import unittest
from pathlib import Path

from nautilus_trader.model.enums import BarAggregation

from preset.expander import expand_preset
from preset.loader import list_preset_names, load_preset
from preset.schemas import Preset
from schemas import (
    NautilusConfig,
    SweepConfig,
    VenueEnvConfig,
    normalize_bar_spec_requirement,
)

EXAMPLE_TOML = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "examples"
    / "consolidation_and_breakout_example.toml"
)


def _venue_defaults() -> VenueEnvConfig:
    return VenueEnvConfig(
        name="SIM",
        oms_type="NETTING",
        account_type="MARGIN",
        base_currency="USD",
        starting_balances=100_000.0,
        prob_fill_on_limit=0.8,
        prob_slippage=0.25,
        random_seed=42,
        fee_model_path="fee.fee:IbkrTieredFeeModel",
        fee_model_config_path="fee.fee:IbkrTieredFeeConfig",
        base_latency_nanos=0,
    )


def _nautilus_defaults() -> NautilusConfig:
    return NautilusConfig(
        catalog_path="/tmp/test_catalog",
        record_path="/tmp/test_record",
    )


class TestPresetLoaderAndExpander(unittest.TestCase):
    def test_normalize_bar_spec_requirement(self) -> None:
        self.assertEqual(
            normalize_bar_spec_requirement("1-MINUTE"),
            f"1-{BarAggregation.MINUTE}",
        )
        self.assertEqual(
            normalize_bar_spec_requirement("5-day"),
            f"5-{BarAggregation.DAY}",
        )
        # Legacy numeric form remains valid
        self.assertEqual(
            normalize_bar_spec_requirement(f"1-{BarAggregation.MINUTE}"),
            f"1-{BarAggregation.MINUTE}",
        )
        with self.assertRaises(ValueError):
            normalize_bar_spec_requirement("1-INVALID_UNIT")
        with self.assertRaises(ValueError):
            normalize_bar_spec_requirement("bad_spec")

    def test_load_example_toml_with_env_defaults_and_expand(self) -> None:
        preset = load_preset(
            EXAMPLE_TOML,
            presets_dir=EXAMPLE_TOML.parent,
            venue_defaults=_venue_defaults(),
            nautilus_defaults=_nautilus_defaults(),
        )
        self.assertEqual(preset.actor_name, "consolidation_and_breakout")
        self.assertEqual(preset.strategy_name, "consolidation_and_breakout")
        # Env defaults applied for omitted venue_preset, catalog_path, trading_rule venue/currency/balance
        self.assertEqual(preset.venue_preset.name, "SIM")
        self.assertEqual(preset.catalog_preset.catalog_path, "/tmp/test_catalog")
        self.assertEqual(preset.trading_rule_preset.venue, "SIM")
        self.assertEqual(preset.trading_rule_preset.currency, "USD")
        self.assertEqual(preset.trading_rule_preset.balance, "100000.0")
        self.assertEqual(
            preset.trading_rule_preset.daily_reset_at, datetime.time(23, 59, 59)
        )
        # Human-readable '1-MINUTE' normalized to Nautilus BarAggregation string
        self.assertEqual(
            preset.indicator_field_presets[0].bar_spec_requirement,
            f"1-{BarAggregation.MINUTE}",
        )
        # 2x2 sweep axes -> 4 expanded presets with sweeps cleared
        expanded = expand_preset(preset)
        self.assertEqual(len(expanded), 4)
        self.assertTrue(
            all(
                f.sweep is None
                for p in expanded
                for f in p.indicator_field_presets
            )
        )

    def test_load_preset_by_name_ignores_broken_sibling_and_overrides_defaults(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            presets_dir = Path(tmp)
            # Broken sibling file must NOT affect loading the requested preset
            (presets_dir / "broken.toml").write_text(
                "this is = [not valid toml", encoding="utf-8"
            )
            (presets_dir / "_ignored.toml").write_text("x = 1", encoding="utf-8")

            custom_toml = EXAMPLE_TOML.read_text(encoding="utf-8") + (
                '\n[venue_preset]\nname = "NASDAQ"\nstarting_balances = 50000.0\n'
            )
            (presets_dir / "my_strat.toml").write_text(custom_toml, encoding="utf-8")

            self.assertEqual(
                list_preset_names(presets_dir), ["broken", "my_strat"]
            )
            preset = load_preset(
                "my_strat",
                presets_dir=presets_dir,
                venue_defaults=_venue_defaults(),
                nautilus_defaults=_nautilus_defaults(),
            )
            self.assertEqual(preset.venue_preset.name, "NASDAQ")
            self.assertEqual(preset.venue_preset.starting_balances, 50_000.0)
            # Non-overridden venue fields still inherit defaults
            self.assertEqual(preset.venue_preset.oms_type, "NETTING")

            with self.assertRaises(FileNotFoundError):
                load_preset("does_not_exist", presets_dir=presets_dir)

    def test_expand_preset_multi_sweep_list_on_single_block(self) -> None:
        preset = load_preset(
            EXAMPLE_TOML,
            presets_dir=EXAMPLE_TOML.parent,
            venue_defaults=_venue_defaults(),
            nautilus_defaults=_nautilus_defaults(),
        )
        for field_preset in preset.indicator_field_presets:
            field_preset.sweep = None
        preset.trading_rule_preset.sweep = [
            SweepConfig(
                field_name="trading_start_at",
                values=[datetime.time(10, 0), datetime.time(10, 30)],
            ),
            SweepConfig(
                field_name="forced_close_at",
                values=[datetime.time(15, 0), datetime.time(15, 30)],
            ),
        ]
        expanded = expand_preset(preset)
        self.assertEqual(len(expanded), 4)
        pairs = {
            (p.trading_rule_preset.trading_start_at, p.trading_rule_preset.forced_close_at)
            for p in expanded
        }
        self.assertEqual(
            pairs,
            {
                (datetime.time(10, 0), datetime.time(15, 0)),
                (datetime.time(10, 0), datetime.time(15, 30)),
                (datetime.time(10, 30), datetime.time(15, 0)),
                (datetime.time(10, 30), datetime.time(15, 30)),
            },
        )
        self.assertTrue(all(p.trading_rule_preset.sweep is None for p in expanded))

    def test_legacy_postgres_jsonb_payload_backwards_compatible(self) -> None:
        preset = load_preset(
            EXAMPLE_TOML,
            presets_dir=EXAMPLE_TOML.parent,
            venue_defaults=_venue_defaults(),
            nautilus_defaults=_nautilus_defaults(),
        )
        legacy_json = preset.model_dump(mode="json")
        # Simulate pre-refactor Postgres row missing newer fields
        legacy_json.pop("actor_name")
        legacy_json.pop("strategy_name")
        legacy_json["trading_rule_preset"].pop("daily_reset_at")
        legacy_json["catalog_preset"].pop("symbols")

        restored = Preset.model_validate(legacy_json)
        self.assertEqual(restored.actor_name, "consolidation_and_breakout")
        self.assertEqual(restored.strategy_name, "consolidation_and_breakout")
        self.assertEqual(
            restored.trading_rule_preset.daily_reset_at, datetime.time(23, 59, 59)
        )
        self.assertEqual(restored.catalog_preset.symbols, [])


if __name__ == "__main__":
    unittest.main()
