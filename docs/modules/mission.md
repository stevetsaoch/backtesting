# Module: `mission/`

## Purpose

The `mission/` module manages the lifecycle of backtesting runs and walk-forward IS/OOS missions: persisting runs/presets/missions in PostgreSQL (`backtesting.*` schema from `mission/sql/init.sql`), resolving or resuming active runs, expanding presets, and building concrete NautilusTrader `MissionOutbound` configs with calendar-aligned trading windows and fast-loaded catalog bars.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `mission/builder.py` | 441 | Stateless converter turning `MissionInbound` into runnable `MissionOutbound` with bars, venue, fee model, and rules | `MissionConfigBuilder` |
| `mission/manager.py` | 349 | Run preparation/resume, preset expansion, walk-forward IS/OOS window generation, pending mission iteration | `_local_now_naive()`, `MissionManager` |
| `mission/schemas.py` | 166 | Run/mission record models and inbound/outbound mission config DTOs | `RunParams`, `RunRecord`, `MissionInbound`, `MissionRecord`, `MissionOutbound` |
| `mission/store.py` | 686 | `MissionStore` protocol + `PostgresMissionStore` (uses `mission/sql/init.sql`) + `InMemoryMissionStore` | `INIT_SQL_PATH`, `_local_now_naive()`, `_mission_sort_key()`, `MissionStore`, `PostgresMissionStore`, `InMemoryMissionStore` |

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
        STO["store.py"]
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

### 2. `mission/manager.py` (349 lines)
**Purpose:** `MissionManager` handles `prepare_run()` (explicit `run_id`, resume latest active run, or create new UUID run), calls `expand_preset()`, generates walk-forward IS/OOS windows, persists via `MissionStore`, yields pending IS configs, and marks runs `completed`/`failed`. Uses naive local timestamps via `_local_now_naive()`.
- **Imports From This Repo:** `preset.{expander,schemas}`, `mission.{builder,schemas,store}`, `market_data.provider.{calendar,universe}`, `{candidate,indicator,trading_rule,trading_signal}.schemas`, `schemas`.
- **External Libraries:** `datetime`, `collections.abc.Iterator`, `decimal.Decimal`, `typing.Literal`, `uuid`, `loguru.logger`.
- **Used By (Callers):** `main.py` (line 132), `runner.py` (line 34), `tests/backtesting/{test_entry_point_and_runner,test_mission_refactor}.py`.

### 3. `mission/schemas.py` (166 lines)
**Purpose:** Defines Postgres record DTOs (`RunParams`, `RunRecord`, `MissionRecord`) and runtime config boundaries (`MissionInbound`, `MissionOutbound`).
- **Imports From This Repo:** `preset.schemas`, `{candidate,indicator,trading_rule,trading_signal}.schemas`, `schemas`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `typing.Literal`, `uuid.UUID`, `pydantic`.
- **Used By (Callers):** `mission/{builder,manager,store}.py`, `runner.py` (line 35).

### 4. `mission/store.py` (686 lines)
**Purpose:** Defines `MissionStore` protocol, `PostgresMissionStore` (parameterized CRUD over `backtesting.runs`, `backtesting.presets`, `backtesting.missions` created by `mission/sql/init.sql`), and `InMemoryMissionStore` test double.
- **Imports From This Repo:** `market_data.db.pool.DatabasePool`, `mission.schemas`, `preset.schemas`.
- **External Libraries:** `datetime`, `decimal.Decimal`, `pathlib.Path`, `typing.{Any, Protocol}`, `uuid.UUID`, `psycopg.types.json.Jsonb`.
- **Used By (Callers):** `main.py` (line 133), `mission/manager.py` (line 22), `tests/backtesting/{test_entry_point_and_runner,test_mission_refactor}.py`.

---

## Related Documentation
- End-to-end flow: [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Schema ER diagram: [architecture.md](../architecture.md)
