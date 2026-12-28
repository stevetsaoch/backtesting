# Module: `strategy/`

## Purpose

The `strategy/` module owns the NautilusTrader `Strategy` layer executed inside `BacktestEngine`. It wires all domain managers from registries on `on_start()`, collects bars per timestamp, coordinates the per-bar decision pipeline (signals → MAE/MFE → exit/forced close → candidate ranking → pre-order validation → order composition → post-order validation → order submission), and emits session/account lifecycle events.

## Files Inventory

| File | Lines | Role | Key Symbols |
|---|---|---|---|
| `strategy/base.py` | 443 | Abstract generic strategy wiring all registries, session lifecycle, order/position event callbacks, and DST-aware ET daily reset | `UTC_TZ`, `BaseCustomStrategyConfig`, `BaseCustomStrategy` |
| `strategy/intraday.py` | 166 | Concrete intraday strategy implementing `_post_on_bar()` and `_forced_close()` | `ConsolidationAndBreakoutConfig`, `ConsolidationAndBreakout` |
| `strategy/registry.py` | 8 | Registry dicts mapping preset keys to concrete strategy & config classes | `STRATEGY_REGISTRY`, `STRATEGY_CONFIG_REGISTRY` |

---

## Module Connection Graph

```mermaid
flowchart LR
    subgraph Callers["Used By (Callers)"]
        RUN["runner.py\n(_init_strategy)"]
    end

    subgraph Strategy["strategy/"]
        REG["strategy/registry.py\nSTRATEGY_REGISTRY\nSTRATEGY_CONFIG_REGISTRY"]
        INT["strategy/intraday.py\nConsolidationAndBreakout"]
        BASE["strategy/base.py\nBaseCustomStrategy"]
    end

    subgraph Repo["Imports From This Repo"]
        WL["watchlist/interfaces.py"]
        SIG["trading_signal/{schemas,manager,manager_registry}.py"]
        TR["trading_rule/{schemas,registry}.py"]
        CAN["candidate/{ranking,registry}.py"]
        ORD["order/{order,composer,registry}.py"]
        POS["position/registry.py"]
        CAL["market_data/provider/calendar.py"]
        EVT["event/{manager,schemas}.py"]
    end

    subgraph Ext["External Libraries"]
        NT["nautilus_trader\nStrategy, StrategyConfig, model events"]
    end

    RUN --> REG
    RUN --> BASE
    REG --> INT
    INT --> BASE
    INT --> ORD

    BASE --> WL
    BASE --> SIG
    BASE --> TR
    BASE --> CAN
    BASE --> ORD
    BASE --> POS
    BASE --> CAL
    BASE --> EVT
    BASE --> NT
```

---

## Per-File Documentation & Connections

### 1. `strategy/base.py` (443 lines)

**Purpose:** Abstract generic NautilusTrader `Strategy` (`BaseCustomStrategy[T_WL_CO]`) that constructs all runtime managers from registries in `on_start()`, schedules DST-aware ET daily resets via `_schedule_next_daily_reset()` (using `SessionRule.daily_reset_at` and `next_et_time_utc`), manages session start/end accounting, delegates order/position event hooks to `OrderTicketManager`, and flushes `EventManager` on daily reset.

**Symbols:** `UTC_TZ`, `BaseCustomStrategyConfig`, `BaseCustomStrategy` (`__init__`, `on_start`, `_schedule_next_daily_reset`, `_et_time_to_naive_utc`, `_ensure_session_started`, `_emit_account_state`, `on_bar`, `on_order_initialized`, `on_order_submitted`, `on_order_accepted`, `on_order_rejected`, `on_order_canceled`, `on_order_expired`, `on_order_filled`, `on_position_opened`, `on_position_closed`, `on_stop`, `_daily_reset`, `_register_daily_reset`, `_post_on_bar`, `_forced_close`).

#### Imports From This Repo
| Target | Imported Symbols | Reason |
|---|---|---|
| `watchlist.interfaces` | `WatchlistManagerProvider`, `T_WL_CO` | Receives the actor's watchlist manager via protocol without coupling to `actor/`. |
| `trading_signal.schemas` | `SignalMeta`, `AggregationMethod` | Config metadata passed to signal manager and ranking method. |
| `trading_signal.manager` | `SignalManager` | Type annotation for `self._signal_manager`. |
| `trading_signal.manager_registry` | `SIGNAL_MANAGER_REGISTRY` | Instantiates concrete signal manager from preset key. |
| `trading_rule.schemas` | `TradingRule` | Holds risk/position/order/session rule limits shared across managers. |
| `trading_rule.registry` | `TRADING_RULE_MANAGER_REGISTRY` | Instantiates concrete trading rule manager in `on_start()`. |
| `candidate.ranking` | `CandidateRankingMethod` | Type annotation for `self._candidate_ranking_method`. |
| `candidate.registry` | `RANKING_METHOD_REGISTRY`, `CANDIDATE_MANAGER_REGISTRY` | Instantiates ranking method and candidate manager from preset keys. |
| `order.registry` | `ORDER_VALIDATOR_REGISTRY`, `ORDER_COMPOSER_REGISTRY` | Instantiates order validator and composer in `on_start()`. |
| `order.order` | `OrderState`, `OrderTicket`, `OrderTicketManager` | Creates `OrderTicketManager` over the shared `order_ticket_book`. |
| `order.composer` | `OrderTicketComposer` | Type annotation for `self._order_composer`. |
| `position.registry` | `POSITION_EVALUATOR_REGISTRY` | Instantiates position evaluator in `on_start()`. |
| `market_data.provider.calendar` | `NY_TZ`, `TradingCalendarService`, `next_et_time_utc` | Converts ET session times to UTC, schedules DST-aware `daily_reset_at` alerts, and handles early-close clamping. |
| `event.manager` | `EventManager` | Records lifecycle/account events and flushes via `_register_daily_reset`. |
| `event.schemas` | `AccountStateUpdatedPayload`, `EventType`, `SessionEndedPayload`, `SessionStartedPayload` | Typed payloads for session and account events. |

**External Libraries:** `datetime`, `abc`, `decimal`, `typing`, `zoneinfo`, `nautilus_trader.config.StrategyConfig`, `nautilus_trader.trading.strategy.Strategy`, `nautilus_trader.model` (`InstrumentId`, `Bar`, `BarType`, `ClientOrderId`), `nautilus_trader.model.events` (order & position events).

#### Used By (Callers)
| Caller | Line | Reason |
|---|---|---|
| `runner.py` | 38 | Type-annotates `_init_strategy()` and constructs strategy instance. |
| `strategy/intraday.py` | 7 | Subclasses `BaseCustomStrategy` and `BaseCustomStrategyConfig`. |

---

### 2. `strategy/intraday.py` (166 lines)

**Purpose:** Concrete consolidation-and-breakout strategy implementing the full `_post_on_bar()` decision pipeline and `_forced_close()` order-cancellation + market-close workflow.

**Symbols:** `ConsolidationAndBreakoutConfig`, `ConsolidationAndBreakout` (`_post_on_bar`, `_forced_close`).

#### Imports From This Repo
| Target | Imported Symbols | Reason |
|---|---|---|
| `strategy.base` | `BaseCustomStrategy`, `BaseCustomStrategyConfig` | Inherits lifecycle, managers, and reset hooks. |
| `order.order` | `OrderRole`, `OrderState`, `OrderTicket` | Filters parent/created/validated tickets during submission and forced-close. |

**External Libraries:** `datetime`, `typing.Any`.

#### Used By (Callers)
| Caller | Line | Reason |
|---|---|---|
| `strategy/registry.py` | 1 | Registers concrete strategy and config under `"consolidation_and_breakout"`. |

---

### 3. `strategy/registry.py` (8 lines)

**Purpose:** String-key lookup mapping preset strategy names to classes.

**Symbols:** `STRATEGY_REGISTRY`, `STRATEGY_CONFIG_REGISTRY` (key: `"consolidation_and_breakout"`).

#### Imports From This Repo
| Target | Imported Symbols | Reason |
|---|---|---|
| `strategy.intraday` | `ConsolidationAndBreakout`, `ConsolidationAndBreakoutConfig` | Concrete classes registered for dynamic lookup. |

#### Used By (Callers)
| Caller | Line | Reason |
|---|---|---|
| `runner.py` | 39 | Dynamically instantiates strategy & config in `_init_strategy()`. |

---

## Related Documentation
- Subsystem overview: [trading_engine_runtime.md](../trading_engine_runtime.md)
- Companion actor: [actor.md](actor.md)
