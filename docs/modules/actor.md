# Module: `actor/`

## Purpose

The `actor/` module owns the NautilusTrader `Actor` layer that runs alongside the `Strategy` during each backtest mission. It:

- Subscribes to market bars for every instrument/bar type in the mission catalog.
- Instantiates and registers intraday indicators from mission metadata (`IndicatorMeta`).
- Creates and owns the session's watchlist manager via `WATCHLIST_MANAGER_REGISTRY`.
- Schedules two clock-driven hooks: a per-timestamp `+1s` `post_on_bar` alert (`POST_ON_BAR_DELAY`, strictly before `BaseCustomStrategy.POST_ON_BAR_DELAY` at `+2s`) and a DST-aware `daily_reset` time alert at `daily_reset_at` (ET, default `23:59:59`).
- Exposes `get_watchlist_manager()` so `strategy/` can consume the watchlist without coupling to actor internals.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `actor/base.py` | 153 | Abstract base actor and frozen config handling subscriptions, indicator registration, watchlist initialization, and DST-aware clock scheduling | `BaseCustomActorConfig`, `BaseCustomActor` |
| `actor/intraday.py` | 37 | Concrete intraday actor implementing UTC→ET snapshot updates and reset callback execution | `ConsolidationAndBreakoutIndicatorManageActorConfig`, `ConsolidationAndBreakoutIndicatorManageActor` |
| `actor/registry.py` | 12 | Registry dicts mapping preset string keys to actor & config classes | `ACTOR_REGISTRY`, `ACTOR_CONFIG_REGISTRY` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Inbound["Used By (Callers)"]
        RUN["runner.py\n(_init_actor)"]
        TST["tests/backtesting/\ntest_session_alignment.py"]
    end

    subgraph Actor["actor/"]
        REG["actor/registry.py\nACTOR_REGISTRY\nACTOR_CONFIG_REGISTRY"]
        INT["actor/intraday.py\nConsolidationAndBreakoutIndicatorManageActor"]
        BASE["actor/base.py\nBaseCustomActor\nBaseCustomActorConfig"]
    end

    subgraph OutboundRepo["Imports From This Repo"]
        IND_M["indicator/schemas.py\nIndicatorMeta"]
        IND_R["indicator/indicator_registry.py\nINDICATOR_REGISTRY"]
        WL_I["watchlist/interfaces.py\nT_WL_CO\nORBWatchlistManagerInterface"]
        WL_R["watchlist/registry.py\nWATCHLIST_MANAGER_REGISTRY"]
        EVT["event/manager.py\nEventManager"]
        CAL["market_data/provider/calendar.py\nutc_to_ny_time\nnext_et_time_utc"]
    end

    subgraph External["External Libraries (nautilus_trader)"]
        NT["Actor, ActorConfig,\nIndicator, Bar, BarType, InstrumentId"]
    end

    RUN --> REG
    RUN --> BASE
    TST --> INT

    REG --> BASE
    REG --> INT
    INT --> BASE

    BASE --> IND_M
    BASE --> IND_R
    BASE --> WL_I
    BASE --> WL_R
    BASE --> EVT
    BASE --> CAL
    BASE --> NT
    INT --> CAL
    INT --> WL_I
```

---

## Runtime Lifecycle & Timing

```mermaid
sequenceDiagram
    participant ENG as BacktestEngine
    participant ACT as BaseCustomActor<br/>(ConsolidationAndBreakoutIndicatorManageActor)
    participant CLK as self.clock
    participant IND as Registered Indicator
    participant WL as WatchListManager<br/>(ORBWatchlistManagerInterface)
    participant CAL as utc_to_ny_time()

    ENG->>ACT: on_start()
    ACT->>ENG: subscribe_bars(bt) [for all bar_types]
    ACT->>WL: instantiate via WATCHLIST_MANAGER_REGISTRY
    ACT->>CLK: _schedule_next_daily_reset(data_start_datetime) -> set_time_alert("daily_reset", next_et_time_utc)
    ACT->>ACT: _register_daily_reset(watchlist_manager.reset)
    ACT->>ACT: _register_indicator() [validate bar specs + register_indicator_for_bars]

    loop Every Bar
        ENG->>IND: handle_bar(bar)
        ENG->>ACT: on_bar(bar)
        ACT->>CLK: utc_now()
        opt First bar or newer timestamp
            ACT->>CLK: set_time_alert("post_on_bar", now + 1s)
            CLK->>ACT: _post_on_bar(event)
            ACT->>CAL: utc_to_ny_time(_current_session_datetime)
            CAL-->>ACT: datetime.time (America/New_York)
            ACT->>WL: update(ny_time)
        end
    end

    CLK->>ACT: _on_daily_reset(event) -> _daily_reset(event)
    ACT->>ACT: invoke all _reset_callbacks (watchlist + indicators)
    ACT->>ACT: _current_session_datetime = None
    ACT->>CLK: _schedule_next_daily_reset(clock.utc_now())

    ENG->>ACT: on_stop()
```

---

## Per-File Documentation & Connections

### 1. `actor/base.py`

**Purpose:** Abstract generic NautilusTrader `Actor` (`BaseCustomActor[T_WL_CO]`) and its frozen config (`BaseCustomActorConfig`). Centralizes bar subscriptions, dynamic indicator wiring, watchlist manager creation, and clock scheduling so concrete actors only define `_post_on_bar()`, `_register_daily_reset()`, and `_daily_reset()`.

**Symbols:**
- `BaseCustomActorConfig(ActorConfig, frozen=True)`: marker config class (currently no extra fields).
- `BaseCustomActor(Actor, ABC, Generic[T_WL_CO])`
  - `__init__(config, event_manager, warmup_data_start_datetime, data_start_datetime, bar_types, indicator_meta_set, snapshot_time, watchlist_manager_name, daily_reset_at=datetime.time(23, 59, 59))`: stores runtime references, initializes `_reset_callbacks`, `_current_session_datetime = None`, `_daily_reset_at`, and `_indicator_instrument_map`.
  - `on_start()`: subscribes to all `bar_types`, builds `self._watchlist_manager` from `WATCHLIST_MANAGER_REGISTRY`, schedules the first `daily_reset` alert via `_schedule_next_daily_reset(self._data_start_datetime)`, registers `watchlist_manager.reset`, and calls `_register_indicator()`.
  - `_schedule_next_daily_reset(reference_utc)`: computes `next_et_time_utc(reference_utc, self._daily_reset_at)` and calls `self.clock.set_time_alert("daily_reset", ...)`.
  - `_on_daily_reset(event)`: calls `self._daily_reset(event)` and re-schedules the next day's alert from `self.clock.utc_now()`.
  - `on_bar(bar)` advances `_current_session_datetime` and schedules a `+1s` `post_on_bar` alert (`POST_ON_BAR_DELAY`) whenever `current_datetime` moves forward.
  - `get_watchlist_manager() -> T_WL_CO`: accessor used by `BaseCustomStrategy` via `WatchlistManagerProvider`.
  - `_register_indicator()`: resolves each `IndicatorMeta` via `INDICATOR_REGISTRY`, verifies required bar specs are subscribed for every instrument, instantiates one indicator per `(meta.name, instrument_id)`, registers its `reset` callback, and calls `self.register_indicator_for_bars(bt, t_ind)`.
  - Abstract hooks: `_post_on_bar(event)`, `_register_daily_reset(callback)`, `_daily_reset(event)`.

#### Outbound Connections (`actor/base.py` depends on)

| Target Module / Symbol | Category | Reason |
|---|---|---|
| `indicator.schemas.IndicatorMeta` | Repo schema | Describes each indicator's `name`, `indicator_name` registry key, and `field_configs` (including `bar_spec_requirement`). |
| `indicator.indicator_registry.INDICATOR_REGISTRY` | Repo registry | Resolves `indm.indicator_name` string keys to concrete `Indicator` classes inside `_register_indicator()`. |
| `event.manager.EventManager` | Repo service | Forwarded to the constructed watchlist manager so `WATCHLIST_CREATED` events are recorded under the active run/mission. |
| `market_data.provider.calendar.next_et_time_utc` | Repo helper | Computes the next DST-aware naive UTC timestamp matching `daily_reset_at` in `America/New_York`. |
| `watchlist.interfaces.T_WL_CO` | Repo protocol | Covariant generic type variable binding `BaseCustomActor` and `get_watchlist_manager()` to the concrete watchlist protocol. |
| `watchlist.registry.WATCHLIST_MANAGER_REGISTRY` | Repo registry | Resolves `self._watchlist_manager_name` to a concrete watchlist manager class during `on_start()`. |
| `nautilus_trader.common.actor.Actor` | External | Base event-loop component providing `self.clock`, `subscribe_bars()`, and `register_indicator_for_bars()`. |
| `nautilus_trader.config.ActorConfig` | External | Frozen base configuration class required by NautilusTrader actors. |
| `nautilus_trader.indicators.base.Indicator` | External | Type annotation for `_indicator_instrument_map` values registered with the engine. |
| `nautilus_trader.model.{Bar, BarType, InstrumentId}` | External | Core bar/instrument types passed into `on_bar()` and used to key subscriptions and indicators. |

#### Inbound Connections (who uses `actor/base.py`)

| Caller | Reference | Reason |
|---|---|---|
| `actor/intraday.py` | Lines 6, 12, 18 | Subclasses `BaseCustomActorConfig` and `BaseCustomActor[ORBWatchlistManagerInterface]`. |
| `actor/registry.py` | Lines 1, 7, 10 | Uses `BaseCustomActor` and `BaseCustomActorConfig` as dict value type annotations. |
| `runner.py` | Lines 23, 95, 333 to 347 | Type-annotates `self._actor` and `_init_actor()` return type, and constructs the actor with mission config and `EventManager`. |

#### Invariants & Gotchas
- **Strict bar-spec check:** `_register_indicator()` computes `bar_spec_requirement_from_fields` across all `field_configs` and checks `.issubset(bts_spec)` using `"{step}-{aggregation}"`. Missing bar specs fail fast with `ValueError`.
- **Daily reset timing:** `_schedule_next_daily_reset()` schedules a one-shot `set_time_alert("daily_reset", ...)` via `next_et_time_utc(reference_utc, self._daily_reset_at)` and `_on_daily_reset()` re-schedules the next day's alert after each reset so EST/EDT transitions stay aligned to `America/New_York` wall-clock time.
- **Alert batching:** Scheduling `post_on_bar` at `current_datetime + 1s` (`POST_ON_BAR_DELAY`) ensures all instruments sharing a bar timestamp update their indicators before `_post_on_bar()` evaluates the watchlist, and before `BaseCustomStrategy._post_on_bar()` reads it at `+2s`.
- **Registry lookup failure:** An unknown `indm.indicator_name` raises `Exception("Not valid indicator")` rather than `KeyError`.

---

### 2. `actor/intraday.py`

**Purpose:** Concrete intraday actor for the consolidation-and-breakout strategy. Binds `T_WL_CO` to `ORBWatchlistManagerInterface`, converts UTC clock timestamps to US/Eastern time before updating the watchlist, and executes all registered daily reset callbacks.

**Symbols:**
- `ConsolidationAndBreakoutIndicatorManageActorConfig(BaseCustomActorConfig, frozen=True)`: concrete marker config.
- `ConsolidationAndBreakoutIndicatorManageActor(BaseCustomActor[ORBWatchlistManagerInterface])`
  - `_post_on_bar(event)`: returns early if `_current_session_datetime is None`; otherwise calls `self._watchlist_manager.update(utc_to_ny_time(self._current_session_datetime))`.
  - `_register_daily_reset(callback)`: appends reset callbacks (watchlist + indicators) to `self._reset_callbacks`.
  - `_daily_reset(event)`: runs every callback in `self._reset_callbacks` and resets `self._current_session_datetime = None`.
  - `on_stop()`: no-op hook satisfying actor lifecycle.

#### Outbound Connections (`actor/intraday.py` depends on)

| Target Module / Symbol | Category | Reason |
|---|---|---|
| `actor.base.{BaseCustomActor, BaseCustomActorConfig}` | Internal (`actor/`) | Inherits bar subscriptions, timer scheduling, and indicator registration. |
| `market_data.provider.calendar.utc_to_ny_time` | Repo helper | Converts UTC `_current_session_datetime` to DST-aware `America/New_York` `datetime.time` so watchlist `snapshot_time` comparisons align correctly in both EST (UTC-5) and EDT (UTC-4). |
| `watchlist.interfaces.ORBWatchlistManagerInterface` | Repo protocol | Binds generic `T_WL_CO` so `get_watchlist_manager()` exposes ORB-specific snapshot accessors (`get_snapshot_intraday_high/low`). |

#### Inbound Connections (who uses `actor/intraday.py`)

| Caller | Reference | Reason |
|---|---|---|
| `actor/registry.py` | Lines 2 to 4, 8, 11 | Registers both classes under the `"consolidation_and_breakout"` preset key. |
| `tests/backtesting/test_session_alignment.py` | Lines 217 to 250 | Direct unit test of `_post_on_bar()` verifying the `None` guard and EST/EDT UTC→ET conversion. |

---

### 3. `actor/registry.py`

**Purpose:** Central string-key lookup mapping preset actor names to their concrete `Actor` and `ActorConfig` classes so `runner.py` stays decoupled from concrete implementations.

**Symbols:**
- `ACTOR_REGISTRY: dict[str, type[BaseCustomActor]]`: currently contains `"consolidation_and_breakout": ConsolidationAndBreakoutIndicatorManageActor`.
- `ACTOR_CONFIG_REGISTRY: dict[str, type[BaseCustomActorConfig]]`: currently contains `"consolidation_and_breakout": ConsolidationAndBreakoutIndicatorManageActorConfig`.

#### Outbound Connections (`actor/registry.py` depends on)

| Target Module / Symbol | Category | Reason |
|---|---|---|
| `actor.base.{BaseCustomActor, BaseCustomActorConfig}` | Internal (`actor/`) | Type annotations constraining registered classes to the base actor/config contract. |
| `actor.intraday.{ConsolidationAndBreakoutIndicatorManageActor, ConsolidationAndBreakoutIndicatorManageActorConfig}` | Internal (`actor/`) | Concrete actor implementation wired to key `"consolidation_and_breakout"`. |

#### Inbound Connections (who uses `actor/registry.py`)

| Caller | Reference | Reason |
|---|---|---|
| `runner.py` | Lines 24, 338 to 339 | Dynamically instantiates the configured actor config and actor class inside `BacktestingRunner._init_actor()`. |

---

## Test Coverage

| Test File | Test Function | What It Verifies |
|---|---|---|
| `tests/backtesting/test_session_alignment.py` | `test_actor_post_on_bar_converts_utc_to_et_for_snapshot_time` | `_post_on_bar(None)` ignores `None` session datetime, converts EST (`14:30 UTC → 09:30 ET`, `15:30 UTC → 10:30 ET`) and EDT (`14:29 UTC → 10:29 ET`, `14:30 UTC → 10:30 ET`) accurately before calling `watchlist_manager.update()`. |

---

## Related Documentation
- Subsystem overview: [trading_engine_runtime.md](../trading_engine_runtime.md)
- Entrypoint caller (`runner.py`): [backtesting_entrypoint.md](../backtesting_entrypoint.md)
- Session UTC↔ET alignment notes: [execution_session_alignment.md](../execution_session_alignment.md)
