# Backtesting Entrypoint & Mission Lifecycle (`main.py`, `preset/`, `mission/`, `oos/`, `runner.py`)

This document describes how `main.py` loads a preset, initializes or resumes a run in PostgreSQL (`backtesting.*` schema), executes pending in-sample (`is`) missions in NautilusTrader, selects Top-K winning presets per walk-forward cycle, executes out-of-sample (`oos`) missions, and writes per-run Parquet events, HTML tearsheets, and OOS summary artifacts.

---

## 1. End-to-End Entry-Point Flow

```mermaid
flowchart TD
    CLI["python main.py [flags]\n(build_parser -> run_backtest)"] --> CFG["config.py\n(lazy load of env/config.toml)"]
    CFG --> PR["preset/loader.py (lazy)\nload_preset(args.preset)\n(only invoked on new run;\nskipped on resume)"]
    CFG --> POOL["DatabasePool(POSTGRES_CONFIG).open()"]

    POOL --> STORE["PostgresMissionStore(pool)\n.init_schema() (mission/sql/init.sql)"]
    POOL --> CAL["TradingCalendarService\n(MarketCalendarRepository)"]
    POOL --> NBI["NautilusBarIndexRepository"]
    POOL --> SYM_SW{"--symbols provided?"}

    SYM_SW -- "Yes" --> STAT["StaticUniverseProvider"]
    SYM_SW -- "No" --> PG_UNI["PostgresUniverseProvider\n(AssetRepository + NBI\n+ optional CorporateActionIndex)"]

    NBI --> LOAD["CatalogBarLoader\n(NAUTILUS_CONFIG.catalog_path)"]
    CAT[("Nautilus Parquet Catalog")] --> LOAD

    CAL --> MB["MissionConfigBuilder\n(stateless)"]
    LOAD --> MB

    PR --> MM["MissionManager.prepare_run(\nselected_preset, run_id, new_run)"]
    STORE --> MM
    MB --> MM
    CAL --> MM
    STAT --> MM
    PG_UNI --> MM

    MM --> RUN["BacktestingRunner(\nrun_id, output_dir=record_dir/preset/run_id)\ncycle_run() or debug_cycle_run()"]
    RUN --> OUT["Per-run outputs:\nrecord_dir/preset/run_id/<mission>/events/*.parquet\nrecord_dir/preset/run_id/reports/<mission>.html"]
    OUT --> OOS{"All IS done &\nnot --skip-oos?"}
    OOS -- "Yes (or --oos-only)" --> ORC["OOSOrchestrator.run()\n1. Stitch IS metrics + DSR\n2. Quality gates + Plateau selector\n3. Materialize & run Top-K OOS\n4. Compute WFE + write oos_summary.json\n   & preset_evaluations.parquet"]
    OOS -- "No / --skip-oos" --> FIN["MissionManager.finalize_run_if_done(run_id)"]
    ORC --> CLOSE["finally: DatabasePool.close()"]
    FIN --> CLOSE
```

---

## 2. Run Resolution & Resume Logic (`MissionManager.prepare_run`)

```mermaid
flowchart TD
    START["prepare_run(preset, run_id, new_run)"] --> BOTH{"run_id AND new_run?"}
    BOTH -- "Yes" --> ERR1["Raise ValueError"]
    BOTH -- "No" --> EXPLICIT{"run_id provided?"}

    EXPLICIT -- "Yes" --> LOOKUP["store.get_run(run_id)"]
    LOOKUP -- "Not found" --> ERR2["Raise ValueError"]
    LOOKUP -- "Found" --> RESUME["Resume existing run_id"]

    EXPLICIT -- "No" --> NEWFLAG{"new_run == True?"}
    NEWFLAG -- "No" --> LATEST["store.get_latest_active_run(preset_name)"]
    LATEST -- "Found (status='active')" --> RESUME
    LATEST -- "None" --> CREATE

    NEWFLAG -- "Yes" --> CREATE["Create new UUID run_id"]
    CREATE --> INS_RUN["INSERT INTO backtesting.runs (status='active')"]
    INS_RUN --> EXP["expand_preset(preset)\n(Cartesian product of SweepConfig axes)"]
    EXP --> INS_PRE["INSERT INTO backtesting.presets"]
    INS_PRE --> WF["Generate walk-forward IS & OOS windows"]
    WF --> INS_MIS["INSERT INTO backtesting.missions\n(IS with config_json, OOS with config_json=NULL,\nall status='pending')"]
```

---

## 3. Mission & Run Status Lifecycle

During execution, `BacktestingRunner._run_missions()` pulls missions from `MissionManager.iter_pending_mission_configs(run_id)`, which queries:

```sql
SELECT * FROM backtesting.missions
WHERE run_id = %s AND kind = 'is' AND status IN ('pending', 'failed')
```

For each mission (up to `--rounds` in debug mode, or all pending missions with `--full-run`):

```mermaid
stateDiagram-v2
    [*] --> pending: prepare_run() creates mission
    pending --> running: mark_running() before engine.run()
    running --> completed: engine.run() + tearsheet succeed -> mark_completed()
    running --> failed: exception -> mark_failed(error_message)
    failed --> running: next resume run retries failed mission
    completed --> [*]
```

### Why `backtesting.runs.status` stays `active` until both IS and OOS finish

After the IS mission loop ends, `BacktestingRunner` calls `MissionManager.finalize_run_if_done(run_id, require_oos=not args.skip_oos)`:

- **If any `is` mission is still `pending`, `running`, or `failed`** (for example, you ran `--rounds 1` out of 24 IS missions): the run **stays `active`** so the next `main.py` call automatically resumes from the next unfinished mission.
- **When all `is` missions are `completed`**:
  - With `--skip-oos`: `oos_status` is set to `'skipped'` and `runs.status` transitions to `'completed'`.
  - Without `--skip-oos` (default): `OOSOrchestrator.run()` evaluates IS presets per cycle (hard quality gates, `plateau_risk`, `composite`, or `sharpe` selector, and Deflated Sharpe Ratio), materializes Top-K OOS missions (`c|<cycle>|oos|r|<rank>|prest|<preset_index>`) with fresh preset starting balances, executes them through `BacktestingRunner.oos_run()`, computes Walk-Forward Efficiency (WFE), persists cycle evaluations incrementally, and transitions `oos_status = 'completed'` and `runs.status = 'completed'`.
  - `BacktestingRunner` flushes buffered event streams even when a mission raises an exception.
  - `oos/metrics.py` guards annualized return calculation against overflow and reconciles the terminal equity point against mission `ending_balance`.
  - If no preset passes the IS quality gates in a cycle (and `--allow-fallback` is not set), that cycle records `status = 'no_qualifying_preset'` and skips OOS execution.
- **Standalone OOS (`--oos-only --run-id <uuid>`):** Runs or re-runs `OOSOrchestrator` on any completed IS run without re-running IS missions.

---

## 4. Storage Layout

### PostgreSQL (`backtesting` schema, defined in `mission/sql/init.sql`)

| Table | Primary Key | Purpose |
|---|---|---|
| `backtesting.runs` | `run_id` | One row per walk-forward run (`preset_name`, `params_json` including `embargo_days`, `status`, `oos_status`, timestamps). |
| `backtesting.presets` | `(run_id, preset_index)` | Expanded `Preset` grid-search configs stored as `JSONB`. |
| `backtesting.missions` | `(run_id, mission_id)` | Individual `is` / `oos` missions with window timestamps, `config_json` (`NULL` for unmaterialized `oos` placeholders), `status`, `ending_balance`, `error_message`, `started_at`, `finished_at`. |
| `backtesting.preset_evaluations` | `(run_id, cycle, kind, preset_index)` | Stitched IS and OOS performance metrics (`metrics_json`), gate pass/fail reasons, base/neighbor/final scores, rank, `selected`, `is_fallback`, and inferred sweep coordinates. |
| `backtesting.oos_selections` | `(run_id, cycle)` | Per-cycle OOS selection config, `selector`, `status`, `trials_count`, `selected_preset_indices`, and Walk-Forward Efficiency (`wfe_return_json`, `wfe_sharpe_json`). |

### Disk Output (`record_dir/<preset>/<run_id>/`)
- `<mission_id>/events/events_<YYYY-MM-DD>_<chunk>.parquet`: Typed event chunks (lifecycle, funnel, orders, positions).
- `<mission_id>/references/<name>.parquet`: Universe, signal, and watchlist reference DataFrames.
- `reports/<mission_id>.html`: NautilusTrader tearsheet for each completed mission.
- `oos_summary.json`: Full `OOSRunSummary` JSON (per-cycle selections, IS evaluations, OOS metrics, WFE).
- `preset_evaluations.parquet`: Flattened IS + OOS preset evaluation table for Postgres-free GUI / DuckDB inspection.

---

## 5. CLI Usage & Inspection Queries

```bash
# Start a fresh run (IS + automatic OOS when all IS missions finish, with 2-day embargo gap)
.venv/bin/python main.py --preset docs/examples/consolidation_and_breakout_example.toml --symbols AAPL --cycle 1 --is-window-size 1 --oos-window-size 1 --embargo-days 2 --new-run

# Run IS only (skip OOS stage)
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --symbols AAPL --rounds 5 --skip-oos

# Run standalone OOS on an existing completed IS run (with selector / Top-K overrides)
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --run-id <uuid> --oos-only --oos-selector plateau_risk --oos-top-k 2

# Run all pending IS + OOS missions across Postgres universe with strict catalog coverage
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --strict-coverage --full-run
```

Inspect run progress and OOS selections in PostgreSQL:

```sql
-- Check run status, OOS status, and mission counts
SELECT r.run_id, r.preset_name, r.status AS run_status, r.oos_status,
       m.kind, m.status AS mission_status, COUNT(*) AS cnt
FROM backtesting.runs r
JOIN backtesting.missions m ON m.run_id = r.run_id
GROUP BY r.run_id, r.preset_name, r.status, r.oos_status, m.kind, m.status
ORDER BY r.run_id, m.kind, m.status;

-- Check per-cycle OOS selections and Walk-Forward Efficiency
SELECT run_id, cycle, selector, status, trials_count,
       selected_preset_indices, wfe_return_json, wfe_sharpe_json
FROM backtesting.oos_selections
ORDER BY created_at DESC, cycle ASC;
```

## Coarse Universal Pre-Filter (Pre-IS & Pre-OOS)

Before `MissionConfigBuilder` loads 1-minute Nautilus catalog bars, `main.py` can wrap `PostgresUniverseProvider` in `CoarsePreFilterUniverseProvider` to screen each IS and OOS window independently over a point-in-time trailing lookback `[lookback_start, lookback_end]` ending strictly before `window_start` (`lookback_end < window_start_date`, zero look-ahead).

### Configuration Sources

1. **Preset TOML (`[universe.prefilter]`)**:
   - Inline declarative rules (`timezone` — e.g. `"America/New_York"`, `"tokyo"`, `"utc"`; `timeframe` — any of the 12 canonical summary timeframes `5Sec`..`1Month` or case-insensitive aliases like `"5m"`, `"1wk"`; `sessions`, `min_close`, `min_avg_dollar_volume`, `extra_rules`, etc.), or `spec_json_path` pointing to an exported `/summary` Screener JSON file with optional inline overrides.
   - Named custom screener plugin: `screener = "<plugin_name>"` and `[universe.prefilter.screener_params]`.
   - Trailing lookback: `[universe.prefilter.lookback]` (`value`, `unit = "trading_days" | "months"`), and `on_missing_summary = "raise" | "empty" | "bypass"` (default `"raise"`).
2. **CLI Flags (`main.py`)**:
   - `--prefilter <PATH_TO_JSON>`: Load/override pre-filter from an exported `/summary` `ScreenerFilterSpec` JSON file.
   - `--screener <NAME>`: Select/override a registered `CustomScreenerPlugin` from `market_data/summary/screeners/`.
   - `--no-prefilter`: Disable any preset-configured pre-filter for ablation/debugging.
   - `--prefilter-lookback-days <INT>` / `--prefilter-lookback-months <INT>`: Mutually exclusive trailing lookback overrides.
   - `--summary-dir <PATH>`: Override the ET summary Parquet directory (defaults to `[market-data].summary_directory`).
   - `--prefilter-on-missing <raise|empty|bypass>`: Override missing-month policy.

### Auditability & Resumption

- Per-window IS and OOS diagnostics (lookback bounds, screener name/params, funnel counts, `missing_summary_months`, `bypassed`) are atomically written to `<record_dir>/<preset>/<run_id>/prefilter_audit.json`.
- Effective `UniversePreFilterConfig` is persisted on `backtesting.runs.params_json` so `--oos-only --run-id <UUID>` and resumed runs reuse the exact same pre-filter unless overridden via CLI.
