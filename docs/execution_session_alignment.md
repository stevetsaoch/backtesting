# Execution Layer UTC ↔ ET Session Alignment (`runner.py`, `order/`, `position/`, `strategy/`, `actor/`)

Phase 3 aligns the NautilusTrader execution layer with UTC-timestamped catalog bars, adds optional `TradingCalendarService` early-close clamping, deduplicates `BacktestingRunner`, and fixes latent bugs in `runner.py`, `order/validator.py`, `order/composer.py`, `position/evaluator.py`, and `actor/intraday.py`.

## Session Time Resolution Flow

```mermaid
flowchart TD
    CLK["Nautilus Clock\nclock.utc_now() (UTC)"] --> CONV["market_data/provider/calendar.py\nutc_to_ny_time() / et_datetime_to_naive_utc()"]
    CAL["TradingCalendarService\n(optional, passed via\nBacktestingRunner -> Strategy)"] --> CONV

    subgraph Runner["runner.py"]
        R1["cycle_run() / debug_cycle_run()\n-> unified _run_missions()"]
        R2{"mission_config.oos?"}
        R1 --> R2
        R2 -- "Yes" --> SKIP["continue\n(no longer returns early)"]
        R2 -- "No" --> INIT["Init Strategy\n(passes calendar_service)"]
    end

    INIT --> VAL["ORBLongOrderValidator\n• compares now_et vs session_rule\n• clamps close on early-close days\n• fixes ts_opened.date() == date"]
    INIT --> CMP["ORBOrderTicketComposer\n• _resolve_forced_close_utc()\n  (EST 20:30 / EDT 19:30 / early close 18:00 UTC)\n• sets parent & child expire_time in UTC"]
    INIT --> EV["ORBPositionEvaluator\n• _check_forced_close_time_trigger()\n  (compares now_et vs clamped forced_close_et)\n• fixes _get_signals() (removed finally: return)"]
    INIT --> ACT["actor/intraday.py\n• _daily_reset() resets _current_session_datetime"]

    CONV --> VAL
    CONV --> CMP
    CONV --> EV
```

## Key Changes

| File | Change |
|---|---|
| `runner.py` | Accepts optional `calendar_service`; merges `cycle_run()` & `debug_cycle_run()` into `_run_missions()`; skips `oos` missions with `continue` instead of returning early; forwards `calendar_service` to `Strategy`. |
| `strategy/base.py` | Accepts optional `calendar_service` and passes it into `OrderValidator`, `OrderTicketComposer`, and `PositionEvaluator`. |
| `order/validator.py` | Compares `utc_to_ny_time(utc_now)` against ET session times (with optional early-close clamping); fixes `unix_nanos_to_dt(p.ts_opened).date() == date`. |
| `order/composer.py` | Computes `expire_time` in true UTC via `_resolve_forced_close_utc()` (DST-aware + early-close clamp). |
| `position/evaluator.py` | Aligns `_check_forced_close_time_trigger()` to ET + early-close clamp; fixes `_get_signals()` by removing `finally: return`. |
| `actor/intraday.py` | Fixes `_daily_reset()` typo (`_current_session_time` → `_current_session_datetime`). |
| `tests/backtesting/test_session_alignment.py` | Unit tests verifying EST, EDT, early-close clamping, UTC `expire_time`, and `_get_signals()`. |

## Verification

```bash
python -m unittest tests/backtesting/test_session_alignment.py -v
```
