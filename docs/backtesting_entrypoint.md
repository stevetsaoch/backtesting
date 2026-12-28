# Backtesting Entrypoint & Mission Lifecycle (`main.py`, `preset/`, `mission/`, `runner.py`)

This document describes how `main.py` loads a preset, initializes or resumes a run in PostgreSQL (`backtesting.*` schema), executes pending in-sample (`is`) missions in NautilusTrader, and writes per-run Parquet events and HTML tearsheets.

---

## 1. End-to-End Entry-Point Flow

```mermaid
flowchart TD
    CLI["python main.py [flags]\n(build_parser -> run_backtest)"] --> CFG["config.py\n(env/config.toml resolved via __file__)"]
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
    OUT --> FIN["MissionManager.finalize_run_if_done(run_id)"]
    FIN --> CLOSE["finally: DatabasePool.close()"]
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

### Why `backtesting.runs.status` stays `active` after `--rounds N`

After the mission loop ends, `BacktestingRunner` calls `MissionManager.finalize_run_if_done(run_id)`, which runs:

```sql
SELECT 1 FROM backtesting.missions
WHERE run_id = %s AND kind = 'is' AND status != 'completed'
LIMIT 1
```

- **If any `is` mission is still `pending`, `running`, or `failed`** (for example, you ran `--rounds 1` out of 24 IS missions): the run **stays `active`** so the next `main.py` call automatically resumes from the next unfinished mission.
- **Only when all `is` missions in the run are `completed`**: `backtesting.runs.status` transitions from `active` to `completed`.

---

## 4. Storage Layout

### PostgreSQL (`backtesting` schema, defined in `mission/sql/init.sql`)

| Table | Primary Key | Purpose |
|---|---|---|
| `backtesting.runs` | `run_id` | One row per walk-forward run (`preset_name`, `params_json`, `status`, timestamps). |
| `backtesting.presets` | `(run_id, preset_index)` | Expanded `Preset` grid-search configs stored as `JSONB`. |
| `backtesting.missions` | `(run_id, mission_id)` | Individual `is` / `oos` missions with window timestamps, `config_json` (`NULL` for `oos`), `status`, `error_message`, `started_at`, `finished_at`. |

### Disk Output (`record_dir/<preset>/<run_id>/`)
- `<mission_id>/events/<YYYY-MM-DD>.parquet` — Daily serialized strategy/order/signal events.
- `<mission_id>/references/<YYYY-MM-DD>_<name>.parquet` — Signal/watchlist reference DataFrames.
- `reports/<mission_id>.html` — NautilusTrader tearsheet for each completed mission.

---

## 5. CLI Usage & Inspection Queries

```bash
# Start a fresh run (1 mission round in debug mode)
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --symbols AAPL --rounds 1 --new-run

# Resume the latest active run (automatically skips completed missions & retries failed ones)
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --symbols AAPL --rounds 5

# Resume a specific run UUID
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --run-id <uuid> --full-run

# Run all pending IS missions across Postgres universe with strict catalog coverage
.venv/bin/python main.py --preset consolidation_and_breakout_v1 --strict-coverage --full-run
```

Inspect run progress in PostgreSQL:

```sql
-- Check run status and mission counts by status
SELECT r.run_id, r.preset_name, r.status AS run_status,
       m.kind, m.status AS mission_status, COUNT(*) AS cnt
FROM backtesting.runs r
JOIN backtesting.missions m ON m.run_id = r.run_id
GROUP BY r.run_id, r.preset_name, r.status, m.kind, m.status
ORDER BY r.run_id, m.kind, m.status;
```
