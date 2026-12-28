# Order & Position Lifecycle (`order/`, `position/`)

This document covers ticket composition, pre/post-order validation, state tracking (`OrderState` / `PositionState`), MAE/MFE updates, and exit / forced-close evaluation.

---

## `OrderState` & `PositionState` Transitions

```mermaid
stateDiagram-v2
    [*] --> REQUEST : OrderTicket instantiated
    REQUEST --> CREATED : composer builds order group
    CREATED --> VALIDATION_SUCCESSED : post_order_validate passed
    CREATED --> VALIDATION_FAILED : post_order_validate failed
    VALIDATION_SUCCESSED --> SUBMITTED : strategy.submit_order()
    SUBMITTED --> ACCEPTED : OrderAccepted
    SUBMITTED --> REJECTED : OrderRejected
    ACCEPTED --> FILLED : OrderFilled
    ACCEPTED --> CANCELED : OrderCanceled
    ACCEPTED --> EXPIRED : OrderExpired
    FILLED --> OPENED : PositionOpened
    OPENED --> CLOSED : PositionClosed (SL / exit signal / forced close)
    VALIDATION_FAILED --> [*]
    REJECTED --> [*]
    CANCELED --> [*]
    EXPIRED --> [*]
    CLOSED --> [*]
```

---

## Composition & Validation Pipeline

```mermaid
flowchart TD
    CAN["Ranked candidates\nlist[InstrumentId]"] --> PRE["ORBLongOrderValidator.pre_order_validate()"]
    PRE --> PRE_CHK["Checks via validation_result decorator:\ntrading_session | kill_switch | available_chance\nnot_in_open_orders | not_in_open_positions\nintraday_profit_and_loss"]
    PRE_CHK -- "pass" --> CMP["ORBOrderTicketComposer.compose()\n(emits RANKED_OUT for candidates[1:])"]
    CMP --> GRP["OrderTicketGroup\nPARENT (entry) + CHILD (stop-loss)"]
    GRP --> REG["OrderTicketManager.register_ticket()\n(both PARENT and CHILD)"]
    REG --> POST["ORBLongOrderValidator.post_order_validate(parent)\ncost_minimum_and_risk_value_minimum"]
    POST -- "all True" --> OK["OrderState.VALIDATION_SUCCESSED\n-> strategy.submit_order(parent.order)"]
    POST -- "any False" --> FAIL["OrderState.VALIDATION_FAILED\n-> OPPORTUNITY_DROPPED"]

    POS["Open Positions"] --> EVAL["ORBPositionEvaluator\nevaluate_forced_close_triggered()\nevaluate_exit_signal_triggered()"]
    EVAL -- "eod_time or exit signal" --> FC["ForcedCloseOrderComposer\n/ compose_forced_close_order_ticket()"]
    FC --> SUBMIT_FC["Cancel open orders & submit FORCED_CLOSE"]
```

---

## Module Breakdown

### `order/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `order/order.py` | Order/position state enums, `OrderTicket` Pydantic DTO, and `OrderTicketManager` bookkeeping (timestamps, MAE/MFE, fees, realized PnL, event emission) | `OrderState`, `OrderRole`, `PositionState`, `OrderTicket`, `OrderTicketManager` |
| `order/composer.py` | Builds parent entry + child stop-loss `OrderTicketGroup`s and forced-close tickets; resolves EOD close time via `TradingCalendarService` (clamped for early closes) | `OrderTicketGroup`, `OrderTicketComposer`, `ORBOrderTicketComposer`, `ForcedCloseOrderComposer` |
| `order/validator.py` | Pre-order (instrument-level) and post-order (ticket-level) validation checks using the `validation_result` decorator; emits `PRE_ORDER_VALIDATED`, `POST_ORDER_VALIDATED`, and `OPPORTUNITY_DROPPED` | `OrderValidator`, `ORBLongOrderValidator` |
| `order/registry.py` | Maps `"orb_order_composer"` and `"orb_long_order_validator"` | `ORDER_COMPOSER_REGISTRY`, `ORDER_VALIDATOR_REGISTRY` |

> **Shared-book invariant:** `OrderTicketManager.reset()` clears `self._books` in place rather than rebinding it, preserving the shared dict reference held by `BaseCustomStrategy` and `BacktestingRunner`.

### `position/`
| File | Responsibility | Key Symbols |
|---|---|---|
| `position/evaluator.py` | Checks whether EOD forced-close time has been reached or any open position's exit signal has fired; emits `FORCED_CLOSE_TRIGGERED` / `EXIT_SIGNAL_TRIGGERED` | `PositionEvaluator`, `ORBPositionEvaluator` |
| `position/registry.py` | Maps `"orb_position_evaluator"` | `POSITION_EVALUATOR_REGISTRY` |

---

## Related Documentation
- Upstream signals & rule budgets: [signals_candidates_rules.md](signals_candidates_rules.md)
- Order & position events logged to Parquet: [event_system.md](event_system.md)
- Visualizing order lifetimes & linked positions: [gui_viewer.md](gui_viewer.md)
