# Module: `mission/`

## Purpose

The `mission/` module manages the lifecycle of backtesting runs and walk-forward IS/OOS missions: persisting runs/presets/missions in PostgreSQL (`backtesting.*` schema from `mission/sql/init.sql`), resolving or resuming active runs, expanding presets, and building concrete NautilusTrader `MissionOutbound` configs with calendar-aligned trading windows and fast-loaded catalog bars.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `mission/builder.py` | 441 | Stateless converter turning `MissionInbound` into runnable `MissionOutbound` with bars, venue, fee model, and rules | `MissionConfigBuilder` |
| `mission/manager.py` | 570 | Run preparation/resume, preset expansion, walk-forward IS/OOS window generation (with optional `embargo_days`), Top-K OOS mission materialization, pending IS/OOS iteration | `_local_now_naive()`, `MissionManager` |
| `mission/schemas.py` | 169 | Run/mission record models (`RunParams.embargo_days`, `RunRecord.oos_status`) and inbound/outbound mission config DTOs | `RunParams`, `RunRecord`, `MissionInbound`, `MissionRecord`, `MissionOutbound` |
| `mission/store/__init__.py` | 19 | Re-exports `MissionStore`, `PostgresMissionStore`, `InMemoryMissionStore`, and shared helpers | `INIT_SQL_PATH`, `_local_now_naive()`, `_mission_sort_key()`, `MissionStore`, `PostgresMissionStore`, `InMemoryMissionStore` |
| `mission/store/common.py` | 111 | Shared `MissionStore` protocol, SQL path, and sorting or timestamp helpers | `INIT_SQL_PATH`, `MissionStore`, `_local_now_naive()`, `_mission_sort_key()` |
| `mission/store/memory.py` | 254 | In-memory `MissionStore` implementation for unit tests | `InMemoryMissionStore` |
| `mission/store/postgres.py` | 421 | Parameterized PostgreSQL CRUD over `backtesting.*` tables | `PostgresMissionStore` |
| `mission/store/postgres_mappers.py` | 232 | Row-to-model mapping helpers for `PostgresMissionStore` | PostgreSQL row mappers |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        MAIN["main.py"]
        RUN["runner.py"]
        TST["tests/backtesting/\ntest_entry_point_and_runner.py\ntest_mission_refactor.py"]
    end

    subgraph Mis["mission/"]
        MGR["manager.py"]
        BLD["builder.py"]
        STO["store/"]
        SCH["schemas.py"]
    end

    subgraph Repo["Imports From This Repo"]
        PRE["preset/{expander,schemas}.py"]
        MD_P["market_data/provider/\n{calendar,catalog_loader,universe}.py"]
        MD_DB["market_data/db/pool.py"]
        FEE["fee/fee.py"]
        ENG_S["{indicator,trading_signal,candidate,trading_rule}/schemas.py"]
        RSCH["schemas.py"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nFillModel, LatencyModel, Venue, Currency, BarType"]
        PG["psycopg / pydantic / loguru"]
    end

    MAIN --> MGR
    MAIN --> BLD
    MAIN --> STO
    RUN --> MGR
    RUN --> SCH
    TST --> MGR
    TST --> BLD
    TST --> STO

    MGR --> BLD
    MGR --> STO
    MGR --> SCH
    MGR --> PRE
    MGR --> MD_P
    MGR --> ENG_S
    MGR --> RSCH
    BLD --> SCH
    BLD --> MD_P
    BLD --> FEE
    BLD --> ENG_S
    BLD --> RSCH
    STO --> MD_DB
    STO --> SCH
    STO --> PRE
    SCH --> PRE
    SCH --> ENG_S
    SCH --> RSCH
    BLD --> NT
    STO --> PG
```

---

## Per-File Documentation & Connections

### 1. `mission/builder.py` (441 lines)
**Purpose:** Stateless `MissionConfigBuilder` translating `MissionInbound` into concrete `MissionOutbound` (hydrating `TradingRule` including `SessionRule.daily_reset_at`, `IndicatorMeta`, `SignalMeta`, `RankingConfig`, `IbkrTieredFeeModel`, Nautilus `VenueConfig`, and loading bars via `CatalogBarLoader`).
- **Imports From This Repo:** `candidate.schemas`, `indicator.schemas`, `trading_rule.schemas`, `trading_signal.schemas`, `schemas`, `fee.fee.{IbkrTieredFeeConfig, IbkrTieredFeeModel}`, `market_data.provider.calendar.TradingCalendarService`, `market_data.provider.catalog_loader.CatalogBarLoader`, `mission.schemas.{MissionInbound, MissionOutbound}`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `nautilus_trader.backtest.models.{FillModel, LatencyModel}`, `nautilus_trader.model.{BarType, Currency, InstrumentId, Money, Venue}`, `nautilus_trader.model.enums.{AccountType, OmsType}`.
- **Used By (Callers):** `main.py` (line 131), `mission/manager.py` (line 15), `tests/backtesting/{test_entry_point_and_runner,test_mission_refactor}.py`.

### 2. `mission/manager.py` (570 lines)
**Purpose:** `MissionManager` handles `prepare_run()` (explicit `run_id`, resume latest active run, or create new UUID run; supports `allow_completed=True` for `--oos-only`), calls `expand_preset()`, generates walk-forward IS/OOS windows (shifting OOS start by `embargo_days` trading days when configured), materializes Top-K OOS missions via `materialize_oos_missions()`, yields pending IS or materialized OOS configs, and coordinates `finalize_run_if_done()` across IS and OOS.
- **Imports From This Repo:** `preset.{expander,schemas}`, `mission.{builder,schemas,store}`, `oos.schemas.{OOSCycleReport, OOSStatus, PresetEvaluation}`, `market_data.provider.{calendar,universe}`.
- **External Libraries:** `datetime`, `collections.abc.{Callable, Iterator}`, `decimal.Decimal`, `typing.Literal`, `uuid`, `loguru.logger`.
- **Used By (Callers):** `main.py`, `runner.py`, `oos/orchestrator.py`, `tests/backtesting/{test_entry_point_and_runner,test_mission_refactor,test_oos_selection_and_execution}.py`.

### 3. `mission/schemas.py` (169 lines)
**Purpose:** Defines Postgres record DTOs (`RunParams` with `embargo_days`, `RunRecord` with `oos_status`, `MissionRecord`) and runtime config boundaries (`MissionInbound`, `MissionOutbound`).
- **Imports From This Repo:** `oos.schemas.OOSStatus`, `preset.schemas`, `{candidate,indicator,trading_rule,trading_signal}.schemas`, `schemas`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `typing.Literal`, `uuid.UUID`, `pydantic`.
- **Used By (Callers):** `mission/{builder,manager,store}.py`, `oos/{metrics,orchestrator}.py`, `runner.py`.

### 4. `mission/store/` package
**Purpose:** Replaces the former monolithic `mission/store.py` with five focused modules. It defines the `MissionStore` protocol (`common.py`), `PostgresMissionStore` (`postgres.py` plus row mappers in `postgres_mappers.py`), and `InMemoryMissionStore` (`memory.py`). `mission/store/__init__.py` re-exports the public symbols. `list_pending_missions()` filters to rows with `config_json IS NOT NULL`.
- **Imports From This Repo:** `market_data.db.pool.DatabasePool`, `mission.schemas`, `oos.schemas`, `preset.schemas`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `pathlib.Path`, `typing.{Any, Protocol}`, `uuid.UUID`, `psycopg.types.json.Jsonb`.
- **Used By (Callers):** `main.py`, `mission/manager.py`, `tests/backtesting/{test_entry_point_and_runner,test_mission_refactor,test_oos_selection_and_execution}.py`.

---

## Related Documentation
- End-to-end flow: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Schema ER diagram: [architecture.md](../architecture.md)
