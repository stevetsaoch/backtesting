# Module: `watchlist/`

## Purpose

The `watchlist/` module evaluates configured indicator thresholds once the market clock (converted to US/Eastern) reaches `snapshot_time`, locks the day's tradable watchlist snapshot, emits `WATCHLIST_CREATED` telemetry, and exposes clean `Protocol` interfaces so `actor/`, `strategy/`, and `order/` never depend directly on concrete watchlist classes.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `watchlist/interfaces.py` | 36 | Covariant `Protocol` contracts decoupling consumers from concrete implementations | `WatchlistManagerBaseInterface`, `ORBWatchlistManagerInterface`, `T_WL_CO`, `WatchlistManagerProvider` |
| `watchlist/manager.py` | 234 | Abstract `WatchListManager` and concrete `ORBWatchListManager` snapshot/filter logic | `WatchListManagerMeta`, `WatchListManager`, `ORBWatchListManager` |
| `watchlist/registry.py` | 5 | Maps `"orb_watchlist_manager"` to `ORBWatchListManager` | `WATCHLIST_MANAGER_REGISTRY` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        ACT_B["actor/base.py"]
        ACT_I["actor/intraday.py"]
        STR["strategy/base.py"]
        CMP["order/composer.py"]
        RUN["runner.py"]
        TST["tests/backtesting/\ntest_trading_engine_fixes.py"]
    end

    subgraph WL["watchlist/"]
        REG["registry.py"]
        MGR["manager.py"]
        INTF["interfaces.py"]
    end

    subgraph Repo["Imports From This Repo"]
        IND_F["indicator/field.py (TYPE_REGISTRY)"]
        IND_S["indicator/schemas.py"]
        EVT["event/{manager,schemas}.py"]
        PROT["protocols/provider.py (ClockProvider)"]
    end

    subgraph Ext["External Libraries"]
        PD["pandas"]
        NT["nautilus_trader\nIndicator, InstrumentId"]
    end

    ACT_B --> REG
    ACT_B --> INTF
    ACT_I --> INTF
    STR --> INTF
    CMP --> INTF
    RUN --> INTF
    TST --> MGR

    REG --> MGR
    MGR --> IND_F
    MGR --> IND_S
    MGR --> EVT
    MGR --> PROT
    MGR --> PD
    MGR --> NT
    INTF --> PD
    INTF --> NT
```

---

## Per-File Documentation & Connections

### 1. `watchlist/interfaces.py` (36 lines)
**Purpose:** Structural `Protocol` contracts (`WatchlistManagerBaseInterface`, `ORBWatchlistManagerInterface`, `WatchlistManagerProvider`) plus covariant `TypeVar` `T_WL_CO`.
- **Imports From This Repo:** None (pure interface leaf).
- **External Libraries:** `datetime`, `pandas`, `abc.abstractmethod`, `typing.{Protocol, TypeVar}`, `nautilus_trader.model.InstrumentId`.
- **Used By (Callers):**
  - `actor/base.py` (line 13) — binds generic `T_WL_CO`.
  - `actor/intraday.py` (line 8) — binds `ORBWatchlistManagerInterface`.
  - `order/composer.py` (line 12) — reads snapshot intraday high/low for stop/entry calculations.
  - `runner.py` (line 41) — types `watchlist_manager_provider` passed into strategy.
  - `strategy/base.py` (line 21) — fetches the actor's watchlist manager in `on_start()`.

### 2. `watchlist/manager.py` (234 lines)
**Purpose:** Evaluates indicator conditions at/after `snapshot_time` (ET), snapshots the indicator DataFrame, builds the passing `list[InstrumentId]`, and emits `WATCHLIST_CREATED` (attaching full or filtered reference DataFrame according to `EventRecordLevel`).
- **Imports From This Repo:**
  - `event.manager.EventManager` & `event.schemas.{EventRecordLevel, EventType, WatchlistCreatedPayload}` — records `WATCHLIST_CREATED` and optional snapshot Parquet table.
  - `indicator.field.TYPE_REGISTRY` — maps field-type strings to pandas dtypes when constructing empty DataFrames.
  - `indicator.schemas.{IndicatorFieldConfig, IndicatorMeta}` — provides operator/threshold rules.
  - `protocols.provider.ClockProvider` — reads UTC timestamp for emitted events.
- **External Libraries:** `datetime`, `abc`, `collections.defaultdict`, `dataclasses`, `typing.Any`, `pandas`, `nautilus_trader.indicators.base.Indicator`, `nautilus_trader.model.InstrumentId`.
- **Used By (Callers):**
  - `watchlist/registry.py` (line 1) — registers `ORBWatchListManager`.
  - `tests/backtesting/test_trading_engine_fixes.py` (line 375) — verifies filtering/empty-result/unknown-dtype handling.

### 3. `watchlist/registry.py` (5 lines)
**Purpose:** Maps `"orb_watchlist_manager"` to `ORBWatchListManager`.
- **Imports From This Repo:** `watchlist.manager.ORBWatchListManager`.
- **Used By (Callers):** `actor/base.py` (line 14) — resolves watchlist manager class in `on_start()`.

---

## Related Documentation
- Subsystem overview: [trading_engine_runtime.md](../trading_engine_runtime.md)
- Upstream actor: [actor.md](actor.md)
- Indicator definitions: [indicator.md](indicator.md)
