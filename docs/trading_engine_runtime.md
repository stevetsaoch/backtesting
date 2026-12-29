# Trading engine runtime (`actor/`, `strategy/`, `indicator/`, `watchlist/`)

This reference document describes the NautilusTrader runtime layer that consumes `Bar` events during each mission, maintains intraday indicator state, snapshots the daily watchlist, and runs the per-bar decision pipeline.

---

## Per-Bar & Per-Session Runtime Sequence

```mermaid
sequenceDiagram
    participant ENG as BacktestEngine
    participant ACT as BaseCustomActor<br/>(ConsolidationAndBreakoutIndicatorManageActor)
    participant IND as IntradayShortPeriodIndicator<br/>(IndicatorField[])
    participant WL as ORBWatchListManager
    participant STR as BaseCustomStrategy<br/>(ConsolidationAndBreakout)
    participant SIG as ORBSignalManager
    participant CAN as ORBCandidateManager
    participant VAL as ORBLongOrderValidator
    participant CMP as ORBOrderTicketComposer
    participant OTM as OrderTicketManager
    participant POS as ORBPositionEvaluator
    participant EVT as EventManager

    ENG->>ACT: on_bar(bar)
    ACT->>IND: handle_bar(bar) [registered via register_indicator_for_bars]
    ACT-->>ACT: schedule _post_on_bar (+1s POST_ON_BAR_DELAY)
    ACT->>WL: update(utc_to_ny_time(current_dt))
    WL->>EVT: emit(WATCHLIST_CREATED) when time >= snapshot_time

    ENG->>STR: on_bar(bar)
    STR-->>STR: collect _current_session_bars + schedule _post_on_bar (+2s POST_ON_BAR_DELAY)
    STR->>SIG: update_signals(bars)
    STR->>OTM: update_mae_mfe(bars)
    STR->>POS: evaluate_forced_close_triggered() / evaluate_exit_signal_triggered()
    alt Exit or forced close triggered
        STR-->>STR: schedule _forced_close (+2s) -> cancel open orders & submit close
    else Watchlist ready
        STR->>SIG: register_entry_signal(watchlist)
        STR->>CAN: rank_candidate()
        STR->>VAL: pre_order_validate(ranked_candidates)
        STR->>CMP: compose(final_candidates)
        STR->>OTM: register_ticket(parent & child)
        STR->>VAL: post_order_validate(parent_ticket)
        STR->>ENG: submit_order(parent.order) [if VALIDATION_SUCCESSED]
        STR->>STR: reset per-bar managers & clear _current_session_bars
    end

    Note over ACT,STR: Daily rollover alert fires at daily_reset_at (ET, default 23:59:59, DST-aware)
    ACT->>IND: reset()
    ACT->>WL: reset()
    STR->>EVT: save_and_reset() [atomic Parquet flush]
```

---

## Registry & Dynamic Wiring

Presets select concrete implementations by string key rather than hardcoded imports:

```mermaid
flowchart LR
    PRE["Preset Config JSON"] --> AR["actor/registry.py\nACTOR_REGISTRY"]
    PRE --> SR["strategy/registry.py\nSTRATEGY_REGISTRY"]
    PRE --> IR["indicator/indicator_registry.py\nINDICATOR_REGISTRY"]
    PRE --> FR["indicator/field_registry.py\nFIELD_REGISTRY"]
    PRE --> WR["watchlist/registry.py\nWATCHLIST_MANAGER_REGISTRY"]

    AR --> A1["consolidation_and_breakout"]
    SR --> S1["consolidation_and_breakout"]
    IR --> I1["intraday_short_period"]
    WR --> W1["orb_watchlist_manager"]
    FR --> F1["intraday_open | intraday_high | intraday_low\nintraday_high_updated_at | intraday_low_updated_at\nintraday_trading_value | intraday_amplitude | intraday_atr"]
```

---

## Module Breakdown

### `actor/`
Detailed file-by-file connection doc: [modules/actor.md](modules/actor.md)

| File | Responsibility | Key Symbols |
|---|---|---|
| `actor/base.py` | Abstract Nautilus `Actor` managing bar subscriptions, indicator registration, DST-aware ET daily reset alert (`daily_reset_at`, default `23:59:59`), and `post_on_bar` time alert (`+1s` via `POST_ON_BAR_DELAY`) | `BaseCustomActorConfig`, `BaseCustomActor` |
| `actor/intraday.py` | Concrete actor converting UTC session time to US/Eastern (`utc_to_ny_time`) before updating `ORBWatchListManager` | `ConsolidationAndBreakoutIndicatorManageActorConfig`, `ConsolidationAndBreakoutIndicatorManageActor` |
| `actor/registry.py` | Maps actor name keys (`"consolidation_and_breakout"`) to actor & config classes | `ACTOR_REGISTRY`, `ACTOR_CONFIG_REGISTRY` |

> **Gotcha:** `_register_indicator()` verifies that every field's `bar_spec_requirement` is a subset of the instrument's subscribed bar specs (`"{step}-{aggregation}"`) and raises `ValueError` otherwise.

### `strategy/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `strategy/base.py` | Abstract Nautilus `Strategy` wiring registries in `on_start()`, registering daily reset callbacks (including `event_manager.save_and_reset`), handling session/order/position event hooks, and scheduling `_post_on_bar` at `+2s` (`POST_ON_BAR_DELAY`, strictly after the actor) | `BaseCustomStrategyConfig`, `BaseCustomStrategy` |
| `strategy/intraday.py` | Concrete intraday strategy implementing the `_post_on_bar()` decision pipeline, `_forced_close()` workflow, and guaranteed per-bar reset in `finally` | `ConsolidationAndBreakoutConfig`, `ConsolidationAndBreakout` |
| `strategy/registry.py` | Maps strategy name keys (`"consolidation_and_breakout"`) to strategy & config classes | `STRATEGY_REGISTRY`, `STRATEGY_CONFIG_REGISTRY` |

### `indicator/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `indicator/indicator.py` | Nautilus `Indicator` wrapper holding a dict of `IndicatorField` instances updated on `handle_bar(bar)` | `CustomIndicator`, `IntradayShortPeriodIndicator` |
| `indicator/field.py` | Stateful intraday indicator fields (OHLC, high/low timestamps, trading value, amplitude, ATR) + `TYPE_REGISTRY` | `IndicatorField`, `IntradayOpenField`, `IntradayHighField`, `IntradayLowField`, `IntradayHighUpdatedAtField`, `IntradayLowUpdatedAtField`, `IntradayTradingValueField`, `IntradayAmplitudeField`, `IntradayATRField` |
| `indicator/field_registry.py` | Maps field names to `IndicatorField` classes | `FIELD_REGISTRY` |
| `indicator/indicator_registry.py` | Maps indicator names to `CustomIndicator` classes | `INDICATOR_REGISTRY` |
| `indicator/schemas.py` | Pydantic V2 configs & unified preset schemas | `IndicatorFieldConfig`, `IndicatorFieldPreset`, `IndicatorMeta`, `IndicatorMetaPreset` |
| `indicator/util.py` | Factory building field instances from `IndicatorFieldConfig` list | `build_fields()` |

### `watchlist/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `watchlist/interfaces.py` | Covariant `Protocol` contracts (`T_WL_CO`) decoupling `actor/` and `strategy/` from concrete watchlist implementations | `WatchlistManagerBaseInterface`, `ORBWatchlistManagerInterface`, `WatchlistManagerProvider` |
| `watchlist/manager.py` | Evaluates configured operator and threshold rules across all indicators once `time >= snapshot_time` (ET), guards missing values (`None`, `NaN`), snapshots DataFrame, and emits `WATCHLIST_CREATED` | `WatchListManagerMeta`, `WatchListManager`, `ORBWatchListManager` |
| `watchlist/registry.py` | Maps watchlist manager name keys (`"orb_watchlist_manager"`) | `WATCHLIST_MANAGER_REGISTRY` |

> **Event Recording Detail:** `ORBWatchListManager._emit_watchlist_created_event()` attaches the full snapshot DataFrame at `EventRecordLevel.FULL`, only passed rows at `EventRecordLevel.STANDARD`, and no reference DataFrame below that.

---

## Related Documentation
- Next stages in the same bar loop: [signals_candidates_rules.md](signals_candidates_rules.md), [order_position_lifecycle.md](order_position_lifecycle.md)
- Telemetry produced by runtime hooks: [event_system.md](event_system.md)
- Session UTC↔ET alignment: [execution_session_alignment.md](execution_session_alignment.md)
