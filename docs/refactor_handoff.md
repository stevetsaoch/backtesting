# Refactor Handoff Specification (`backtesting` Core)

> [!NOTE]
> **Historical document:** Point-in-time refactor specification captured during cleanup of the core engine. See [architecture.md](architecture.md) and the module docs linked there for current architecture.

## Scope & Constraints
- **In scope:** `actor/`, `analysis/`, `candidate/`, `event/`, `fee/`, `indicator/`, `mission/`, `mixin/`, `order/`, `position/`, `preset/`, `protocols/`, `strategy/`, `trading_rule/`, `trading_signal/`, `watchlist/`, `tests/backtesting/`, root scripts (`config.py`, `log_config.py`, `main.py`, `runner.py`, `schemas.py`, `startup.py`, `util.py`, `audit_data.py`, `transform_data.py`, `launch_gui.py`), `pyproject.toml`, and `pyrightconfig.json`.
- **Out of scope:** Do **not** modify `market_data/` or `gui/`.
- **Repo conventions (follow `AGENTS.md`):**
  - Python 3.13+ via `.venv` / `uv run`.
  - Annotate all new/modified parameters and return types; avoid implicit `Any` and `# type: ignore`.
  - No bare `except:`, no silent exception swallowing, no mutable default arguments.
  - Pydantic V2 APIs only (`model_validate()`, `model_dump()`, `Field(default_factory=...)`, `ConfigDict`).
  - Use `loguru` (`log_config.py`) instead of `print()`.
  - Test framework: `unittest`.
- **Baseline:**
  - `tests/backtesting/`: `4/4 OK` (note: `test_mission_refactor.py:251-253` strips OOS rows to mask a bug below).
  - `uv run pyright <in-scope paths>`: **110 errors across 19 files** (and `pyrightconfig.json` lacks `"pythonVersion": "3.13"`).

---

## Phase 1: Tooling Baseline
- **`pyrightconfig.json`**: Add `"pythonVersion": "3.13"` to eliminate spurious Python 3.10 union-syntax errors.
- **`pyproject.toml`**: Remove obsolete `pathlib>=1.0.1` backport; move `pyright` into a dev dependency group (`[dependency-groups]`).

---

## Phase 2: Critical Runtime Bugs & Logic Fixes (Do First)

### 2.1 Mission, Runner & Event Persistence
- **`mission/manager.py:118-130, 224-238, 261-266`** — `_read_missions()` only filters `("is_finished", "=", False)`, so null OOS rows crash `MissionInbound.model_validate()`.
  - **Fix:** Filter `("oos", "=", False)` in `_read_missions()` (or separate OOS schema/validation). Update `tests/backtesting/test_mission_refactor.py:251-253` so it no longer strips OOS rows, confirming the regression test fails before and passes after.
- **`runner.py:38, 91-92, 116-144, 158-162, 181-183, 203-205, 221, 250`** —
  - Missing `else:` branch when `name` exists in `_mission_name_shared_info_pair` and `self._current_mission == mission_config.mission` causes `UnboundLocalError` on `trading_rule`, `order_ticket_book`, `venue`.
  - Initialize `self._current_mission: str | None = None`; narrow `mission_info` before accessing `.order_ticket_book` / `.trading_rule`.
  - Fix `rounds <= 0` off-by-one (currently executes 1 mission when `rounds=0`).
  - Replace bare `defaultdict()` with `dict` or typed `Field(default_factory=dict)`.
  - Fix `_add_instrument` annotation (`list[Instrument]`, not `list[str]`) and guard `bar_types` against `None`.
  - Call `engine.dispose()` after `engine.run()` and `_save_report()` in a `try/finally`.
- **`event/manager.py:49-53, 60-68, 101-109, 121-133`** —
  - `save_and_reset()` never clears `self._events` (O(N²) rewrites + unbounded memory). **Fix:** clear `self._events` after saving, and append/merge in `_save()` if invoked more than once on the same date so same-day events are not overwritten.
  - Stop mutating `e.payload` in place and avoid silently overwriting two events sharing `reference_file_name`.
  - Guard `pd.concat` against `None` DataFrames.
  - Sanitize all object columns properly (not just `.iloc[0]` and `InstrumentId`; handle `ClientOrderId`, `Enum`, mixed types).

### 2.2 Actor, Watchlist, Indicator & Candidate
- **`actor/base.py:112`** — `if set(bts_spec) in bar_spec_requirement_from_fields:` raises `TypeError: unhashable type: 'set'`.
  - **Fix:** Check set intersection/disjointness against `bar_spec_requirement_from_fields` (e.g. `not bar_spec_requirement_from_fields.intersection(bts_spec)` or explicit subset check per intended requirement).
- **`actor/intraday.py:19`** — Guard `self._current_session_datetime is None` before calling `.time()`.
- **`watchlist/manager.py:163, 178, 202`** —
  - Line 178: fix `NameError` (`df` → `edf`).
  - Line 163: guard `cfg.operator is None` before calling `.to_operator()`.
  - Line 202: raise `ValueError` for unknown `field_type` (prevents unbound `dtype`).
  - Line 169: return `False` when `results` is empty.
- **`indicator/field.py:124, 132, 149, 157, 206, 230`** —
  - Reset `self._last_value` in `IntradayHighUpdatedAtField.reset()` and `IntradayLowUpdatedAtField.reset()`.
  - Standardize timestamp source (`ts_event` vs `ts_init`) between high and low fields.
  - Guard `IntradayAmplitudeField.update()` against `open == 0` and uninitialized `-inf`/`inf`.
  - Guard `self.bar_buffer_size is None` in `IntradayATRField.update()` and clean up identical `elif`/`else` branches (lines 232-235).
- **`candidate/ranking.py:151, 160` & `candidate/schemas.py:19-20`** — Implement `AggregationMethod.MAXIMUM` (currently raises `ValueError`); fix `AVGERAGE` typo (check callers if renaming).

### 2.3 Trading Signals & Factors
- **`trading_signal/manager.py:75-77, 91-93, 153-159`** —
  - Invert condition bug: `if bar.bar_type.instrument_id == exs.instrument_id: continue` currently updates exit signals with *other* instruments' bars only; also un-nest exit-signal updates from the entry-signal `else` branch.
  - Guard `REGISTRY.get(...)` for `None` and raise `ValueError` with the unknown name.
- **`trading_signal/signal.py:14-15, 85-91`** —
  - Guard `REGISTRY.get(...)` for `None`.
  - `ORBEntrySignal.condition`: return the built dict instead of `{}`.
- **`trading_signal/factor.py:75-97, 112-144, 162, 171`** —
  - `CLVFactor.update`: replace bare `except:` with explicit `if high == low:` guard; read latest bar (`bars[-1]`) instead of `bars[0]`; respect `self.bar_buffer_size` instead of hardcoding `2`.
  - `TwoBarHigherCloseFactor.signal`: change `if` to `elif` after buffer-size check; respect `self.bar_buffer_size` in `update`.
  - `OneHourNoNewHigh.value`: guard `self._current_datetime is None` before `.replace()`; check whether `signal` should use `self.threshold`/`self.operator` instead of hardcoded `timedelta(hours=1)`.
  - Delete duplicated `_check_bar_spec` overrides (already on base `Factor`).

### 2.4 Order, Validator, Composer, Fee & Trading Rule
- **`order/order.py:272, 301-304, 466-476, 482-528`** —
  - `OrderTicketManager.reset()`: mutate/clear `self._books.clear()` instead of rebinding to a new `defaultdict()`, preserving the shared reference with `BaseCustomStrategy`.
  - Guard `None` on `get_ticket(...)` and `ot.order_child_order_id`.
  - `update_mae_mfe`: change `return` to `continue` on unmatched instrument; convert Nautilus `Price` / `Quantity` via `.as_decimal()` before arithmetic; change `elif` chain to separate `if/elif` blocks for MFE and MAE so both update on the same bar; initialize/guard `tmp_mfe`/`tmp_mae` and compare against `Decimal("0")`.
  - `update_cost` & `update_position_realized_profit_and_loss`: store `Decimal` (`cost.as_decimal()`) or update field types to match `Money`.
- **`order/validator.py:109-114, 210, 253-254, 261, 305`** —
  - Fix `validation_result` decorator to extract `OrderTicket` consistently for both positional and keyword calls (currently positional calls key by `instrument_id`, causing validation to silently pass).
  - Change `c_pnl = abs(unr_pnl + r_pnl)` to only block when **loss** exceeds limit (e.g., `unr_pnl + r_pnl <= -limit`), not large profits.
  - Guard empty `instrument_ids` (remove dead `instrument_id = instrument_ids[0]` at line 305).
  - Change `== Decimal("0")` to `<= Decimal("0")` in `_validate_remaining_trade`.
  - Replace inline `__import__("market_data.provider.calendar", ...)` (line 172) with top-level import.
- **`order/composer.py:211-222, 246-249, 291, 334, 383`** —
  - Line 221: pass `instrument_id=instrument_id` (variable), not `InstrumentId` (class).
  - Line 334: compare `unix_nanos_to_dt(p.ts_opened).date() == date` (currently compares `datetime == date`, always `False`).
  - Line 216-220: verify/fix `theo_cost > budget` cap (currently caps notional at risk `budget` instead of available balance).
  - Clamp `_calculate_budget` to `>= Decimal("0")` and review whether `_get_deployed_balance` should sum across all instruments.
  - Align `orders_inflight()` and `market(..., reduce_only=True)` with `protocols/provider.py`.
  - Guard `bars(bar_type)` non-empty before indexing `[0]`; ensure `compose()` does not leave partial ticket state when `quantity is None`.
- **`trading_rule/manager.py:52-63` & `mission/builder.py:345-353`** —
  - Fix fee estimation formula so share-based fees between min and max are not dropped: `min(max(min_fee, est_share_fee), max_fee)`.
  - Add zero-division guards for `open_position_maximum`, `target_profit_minimum`, `cost_ratio_maximum`, and `None` guard for `balance_total`.
  - Ensure `MissionConfigBuilder._reset()` runs in `try/finally` and actually resets attributes (lines 501-505 are bare annotations/no-ops).
  - Extract shared `build_bar_type_str()` used by both `mission/builder.py:511-520` and `schemas.py:440-450` handling `"bid"`, `"ask"`, `"trade"`, and guarding `internal_bar_unit is None`.
  - Unify duplicated `mission_build()` / `debug_build()` logic.
- **`fee/fee.py:7-34`** — Align `get_commission` param names with Nautilus `FeeModel.get_commission(self, order, fill_qty, fill_px, instrument)`, wire `self.fee_rate` instead of hardcoded `0.005` / `0.01`, and verify whether 1% cap applies when `trade_value * max_fee_ratio < fixed_fee`.

### 2.5 Strategy, Position Evaluator, Preset & Analysis
- **`strategy/intraday.py:28-35, 39, 48, 59, 107-108, 118, 140-142`** —
  - Add missing `return` after `elif self._position_evaluator.evaluate_exit_signal_triggered():` and use a distinct alert name (not `"forced_close"`).
  - Move clearing `self._current_session_bars` and resetting per-bar managers into a `try/finally` so early `return`s cannot leak stale bars across bars.
  - Cancel both `OrderState.SUBMITTED` and `OrderState.ACCEPTED` in `_forced_close` and avoid calling `cancel_all_orders` repeatedly per order in a loop.
  - Guard `None` on `get_ticket(...)` and `order_child_order_id`.
- **`strategy/base.py:266, 286`** — Guard duplicate child-order submission on partial fills; declare `update_remaining_trade` on `TradingRuleManager` ABC.
- **`position/evaluator.py:144-149, 166-180`** — Change `if sigs is None: return False` to `continue`; deduplicate `opening_order_id` appends so duplicate forced-close orders cannot be emitted.
- **`preset/repository.py:44-80`** — Replace `pathlib.Path` annotation with a path-tuple alias (e.g. `type FieldPath = tuple[str | int, ...]`) in `_find_sweeps` and `_get_at`; validate target field exists in `_expand()`.
- **`preset/registry.py:65-70`** — Pop `sys.modules[module_name]` on `exec_module()` failure; avoid registering imported `PresetOutbound` objects from other modules.
- **`schemas.py:80-102, 165-202, 461-472`** — Fix `IBHistoricalBarRequest` (`con` unbound for non-stock, `tz is None`, tz-aware `edt`), `HistoricalBarRequest` (`valid_size` checks never enforced, dead `"secs"` branch, silent time truncation), and `DataConfig.to_backtest_data_config()` argument types.
- **`analysis/filter_analysis.py:97-98, 154-155, 211-212, 238, 255-273`** — Fix x/y length mismatch (filter `x` and `y` together), fix gap calculation (use prior `close`, `ABS`, zero guard, matching `date` keys), fix copy-pasted `"Amplitude Analysis"` header, parameterize DuckDB SQL instead of f-strings, and avoid hardcoded `/Volumes/...` paths.

---

## Phase 3: Type Safety, Pydantic V2 & Structural Cleanup
1. **Break circular import:** Move shared ranking enums (`AggregationMethod`, etc.) out of `candidate/schemas.py` into a neutral module so `candidate/ranking.py` ↔ `trading_signal/schemas.py` no longer cycle.
2. **Fix `Event.event_type` overrides** (20+ pyright errors across `event/`, `candidate/`, `order/`, `position/`, `watchlist/`): type `Event.event_type` as immutable/frozen or narrow consistently with Pydantic V2.
3. **Deduplicate schemas & remove god-file sprawl:** Collapse identical `Venue*`, `Manager*`, `Backtesting*`, and `Warmup*` Inbound/Outbound DTOs in `schemas.py` (removes the 63-line manual copy in `mission/manager.py:157-220`). Fix mutable list defaults (`schemas.py:44-45`), legacy `model_config = {...}` (`event/schemas.py:53`), and `Model(**dict)` calls (`config.py:20-44`).
4. **Remove import-time side effects & relative paths:** Load `env/config.toml` lazily relative to `__file__` in `config.py`; resolve `./preset/presets` relative to `__file__` in `main.py:116` and only save the selected preset; turn `log_config.py` into an explicit `configure_logging()` call and wire `loguru` into core modules.
5. **Remove dead stubs / scratch artifacts (confirm with user before deleting):** `test.py`, `protocols/recoder.py`, `protocols/validator.py`, `preset/util.py`, empty classes in `protocols/provider.py`, move `consolidation_and_breakout_example.py` out of live `preset/presets/`, replace hardcoded catalog path in `consolidation_and_breakout_v1.py:191` with `NAUTILUS_CONFIG.catalog_path`.
6. **Fix clock consistency for daily PnL checks:** Standardize tz-aware UTC internally and convert explicitly to NY time/date at daily PnL/session boundaries (`actor/base.py:82`, `strategy/base.py:209`, `order/validator.py:275, 285`).

---

## Phase 4: Verification & Test Coverage
Add deterministic `unittest` modules under `tests/backtesting/` covering:
- `MissionManager` OOS row filtering + `BacktestingRunner` round limits / mission revisit / `engine.dispose()`.
- `EventManager.save_and_reset()` clearing `_events` + same-date re-save merge + `None` payload guard.
- `OrderValidator` positional & keyword decorator keying + PnL loss vs profit sign + empty `instrument_ids`.
- `OrderComposer` sizing, `instrument_id` pass-through, unrealized PnL date match, protocol compliance.
- `OrderTicketManager.update_mae_mfe` (both BUY/SELL, MFE & MAE updating together, unmatched instrument continues) and `reset()` preserving shared dict ref.
- `SignalManager.update_signals` exit-signal routing + `ORBEntrySignal.condition` + factor buffer sizes.
- `PositionEvaluator` `None` signal skipping + duplicate ID prevention.
- `IntradayHighUpdatedAtField` / `IntradayLowUpdatedAtField` resets + `IntradayAmplitudeField` zero guard.

### Acceptance Commands
```bash
source .venv/bin/activate
uv run pyright actor analysis candidate event fee indicator mission mixin order position preset protocols strategy trading_rule trading_signal watchlist tests/backtesting config.py log_config.py main.py runner.py schemas.py startup.py util.py audit_data.py transform_data.py launch_gui.py
python -m unittest discover -s tests/backtesting -v
```
Target: **0 pyright errors** across all in-scope files and all `tests/backtesting/` tests passing.
