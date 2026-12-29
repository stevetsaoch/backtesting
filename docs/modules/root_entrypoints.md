# Module: Root Entrypoints & Shared Files (`(root)`)

## Purpose

The root directory hosts the 5 CLI entrypoints (`startup.py`, `audit_data.py`, `transform_data.py`, `main.py`, `launch_gui.py`), the backtesting engine orchestrator (`runner.py`), and 4 shared foundation files (`config.py`, `log_config.py`, `schemas.py`, `util.py`).

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `main.py` | 360 | Refactored backtesting CLI wiring Postgres, providers, `preset/loader.py`, `MissionManager`, `BacktestingRunner`, and `OOSOrchestrator` (with `--skip-oos`, `--oos-only`, `--embargo-days`, and selector/gate overrides) | `PROJECT_ROOT`, `DEFAULT_PRESETS_DIR`, `build_parser()`, `run_backtest()`, `main()` |
| `runner.py` | 444 | Builds Nautilus `BacktestEngine` per IS or OOS mission (`cycle_run`, `debug_cycle_run`, `oos_run`), attaches actor, strategy, and events, flushes events on exceptions, and saves HTML tearsheets | `SharedInfo`, `BacktestingRunner` |
| `startup.py` | 6 | CLI shim → `market_data.startup:main` | None |
| `audit_data.py` | 6 | CLI shim → `market_data.data.auditor:main` | None |
| `transform_data.py` | 6 | CLI shim → `market_data.transformer.runner:main` | None |
| `launch_gui.py` | 68 | CLI launcher for NiceGUI viewer (`/`, `/events`, and `/summary`) | `parse_args()`, `main()` |
| `config.py` | 108 | Lazily loads `env/config.toml` through `__getattr__` and `@lru_cache` into typed Pydantic singletons | `PROJECT_ROOT`, `ENV_PATH`, `clear_config_cache()`, `*_CONFIG` |
| `log_config.py` | 45 | Exposes `configure_logging()` to attach `loguru` stderr, rotating log, and JSONL structured sinks explicitly | `DEFAULT_LOG_DIR`, `configure_logging()`, `logger` |
| `schemas.py` | 667 | Central Pydantic V2 schema library (env, IBKR legacy, Nautilus, unified preset/sweep DTOs, `Operator`) | `AlpacaConfig`, `PostgresConfig`, `Operator`, `SweepConfig`, `*Preset`, etc. |
| `util.py` | 173 | Thread-safe pacing/ID helpers, file finder, dynamic class loader, Pydantic↔DataFrame converter | `PacingController`, `RequestIdManager`, `find_files()`, `load_class_from_path()`, `enum_value_factory()`, `PydanticModelPandasDataframeTransformer` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph CLI["CLI Entrypoints"]
        S["startup.py"]
        A["audit_data.py"]
        T["transform_data.py"]
        M["main.py"]
        G["launch_gui.py"]
    end

    subgraph Orch["Orchestration"]
        RUN["runner.py"]
    end

    subgraph Found["Shared Foundation"]
        CFG["config.py"]
        SCH["schemas.py"]
        UTIL["util.py"]
        LOG["log_config.py"]
    end

    subgraph Repo["Target Subsystems"]
        MD["market_data/*"]
        MIS["mission/* & preset/*"]
        ENG["actor/ | strategy/ | event/"]
        GUI["gui/*"]
    end

    S --> MD
    A --> MD
    T --> MD
    G --> GUI
    M --> CFG
    M --> MIS
    M --> MD
    M --> ENG
    M --> RUN
    RUN --> ENG
    RUN --> MIS
    RUN --> MD
    RUN --> SCH
    CFG --> SCH
```

---

## Per-File Documentation & Connections

### Entrypoints
- **`main.py` (360L)**
  - *Imports From This Repo:* `config`, `event.{schemas,store}`, `market_data.{asset,calendar,corporate_actions,transformer}/repository`, `market_data/db/pool`, `market_data/provider`, `mission/{builder,manager,store}`, `oos/{orchestrator,schemas}`, `preset/loader`, `runner`.
  - *External Libraries:* `argparse`, `datetime`, `pathlib.Path`, `typing.Literal`, `uuid.UUID`.
  - *Used By (Callers):* `tests/backtesting/{test_entry_point_and_runner,test_oos_selection_and_execution}.py`.
- **`runner.py` (414L)**
  - *Imports From This Repo:* `actor.{base,registry}`, `strategy.{base,registry}`, `event.{manager,schemas,store}`, `market_data/provider/calendar`, `mission.{manager,schemas}`, `order/order`, `schemas`, `trading_rule/schemas`, `watchlist/interfaces`.
  - *External Libraries:* `nautilus_trader` (`BacktestEngine`, `create_tearsheet`, configs, models), `pydantic`, `pandas`, `loguru`.
  - *Used By (Callers):* `main.py`, `tests/backtesting/test_entry_point_and_runner.py`.
- **`startup.py` (6L)** → delegates to `market_data.startup.main`.
- **`audit_data.py` (6L)** → delegates to `market_data.data.auditor.main`.
- **`transform_data.py` (6L)** → delegates to `market_data.transformer.runner.main`.
- **`launch_gui.py` (61L)** → imports `gui.app.build_ui`, `gui.settings.load_settings`, `argparse`, `nicegui.ui`.

### Shared Foundation
- **`config.py` (108L)**
  - Imports from this repo: `schemas` (9 config models).
  - External libraries: `functools.lru_cache`, `pathlib.Path`, `typing.Any`, `toml`.
  - Used by: `main.py`, `market_data/{startup,db/compose,db/init_db,calendar/manager,corporate_actions/manager,data/auditor/cli,transformer/runner}.py`, and tests.
- **`log_config.py` (45L)** is a leaf module (`sys`, `pathlib.Path`, `loguru.logger`) with no import-time side effects. Call `configure_logging()` explicitly.
- **`schemas.py` (667L)**: leaf schema hub imported across `config.py`, `market_data/*`, `mission/*`, `preset/*`, `indicator/schemas.py`, `trading_rule/schemas.py`, `trading_signal/*`, `runner.py`, and tests.
- **`util.py` (173L)**: leaf utility module; `enum_value_factory` is imported by `candidate/schemas.py` (line 5).

---

## Related Documentation
- Foundation overview: [core_infrastructure.md](../core_infrastructure.md)
- Entrypoint lifecycle: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
