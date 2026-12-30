# Bar data auditor and updater

Entrypoints: `audit_data.py` and `python -m market_data.data.auditor`. The implementation lives in the `market_data/data/auditor/` package.

## Package layout

| File | Responsibility |
|---|---|
| `market_data/data/auditor/__init__.py` | Re-exports public symbols (`BarDataAuditor`, `AlpacaRateLimiter`, `run_data_audit`, `launch_audit_background`, `main`, and helper functions) |
| `market_data/data/auditor/__main__.py` | Supports `python -m market_data.data.auditor` |
| `market_data/data/auditor/cli.py` | Argument parser, `run_data_audit()`, and `launch_audit_background()` |
| `market_data/data/auditor/core.py` | `BarDataAuditor` orchestration, symbol filtering, progressive 4-count rule, and mismatch checks |
| `market_data/data/auditor/fetcher.py` | Alpaca historical bar fetch helpers and batched month discovery |
| `market_data/data/auditor/helpers.py` | Timeframe/feed/adjustment/`asof` parsers, UTC month bounds, half-open window filtering, atomic Parquet writer, and bar comparison helpers |

## Month boundary contract

Monthly raw Parquet files follow the half-open UTC interval `[month_start, month_end)` (for example, `2025-12` covers `[2025-12-01T00:00:00Z, 2026-01-01T00:00:00Z)`). Because Alpaca's `StockBarsRequest` treats `end` as inclusive, `BarDataAuditor._fetch_month_bars()` subtracts `1µs` from `month_end` when fetching through the end of a month (leaving `end_cap_utc` untouched for the current in-progress month) and applies `filter_bars_to_window()` to the returned DataFrame for both downloads and audit comparisons. Existing local Parquets are compared without filtering so stray boundary bars (e.g. a duplicate `2026-01-01T00:00:00Z` bar in `2025-12`) trigger a mismatch and are atomically rewritten cleanly.

## Targeted month repair (`audit_target_months()`)

`BarDataAuditor.audit_target_months(target_months, timeframe=...)` (used by `repair_errors.py` / `market_data/repair.py`) audits or re-downloads only the exact targeted `(symbol, year, month)` pairs:
- Bypasses symbol-level `freshness_hours` and `is_inactive_complete` checks, as well as month-level `is_audited` and `audit_every_n` skips.
- Re-downloads missing canonical Parquet files (`missing_raw`), compares/replaces mismatched local files, and upserts `market_data.bar_index`.
- Preserves the `[month_start, month_end)` half-open boundary contract and leaves unrelated healthy months and `symbol_audit_state` untouched.

## Audit and update decision tree

```mermaid
flowchart TD
    S["BarDataAuditor.run()"] --> S1["Fetch target symbols from market_data.assets\n(exchanges, statuses)"]
    S1 --> S2{"force OR full_audit?"}
    S2 -- "No" --> S3["Filter via symbol_audit_state:\nSkip is_inactive_complete=TRUE\nSkip last_checked_at within freshness_hours (12h)"]
    S2 -- "Yes" --> S4["Keep all target symbols"]
    S3 --> DISC["Batched TimeFrame.Month discovery\n(100 symbols/call, start=2016-01-01, asof='-')"]
    S4 --> DISC
    DISC --> POOL["ThreadPoolExecutor (max_workers=4)\nsharing AlpacaRateLimiter (190 req/min)"]
    POOL --> SYM["audit_symbol(sym)"]
    SYM --> NO{"Any active months?"}
    NO -- "No" --> SKIP0["Mark has_no_data=TRUE\nin symbol_audit_state and skip"]
    NO -- "Yes" --> LOOP["For each (year, month) in active_months"]

    LOOP --> T1{"Trigger 1: Current month?\nOR\nTrigger 2: Last existing file\n(older than current month)?"}
    T1 -- "Yes" --> DL["Download 1Min bars from Alpaca\nWrite canonical parquet atomically\nDelete stale partial files\nUpsert bar_index (is_checked=T, is_audited=T)"]

    T1 -- "No" --> T3{"Trigger 3: Canonical\nparquet missing locally?"}
    T3 -- "Yes" --> DL

    T3 -- "No (file exists)" --> FA{"full_audit=True?"}
    FA -- "Yes" --> AUD["Trigger 4: Audit\nDownload full month 1Min bars\nCompare row count + first and last bar\nReplace local file ONLY on mismatch\nUpsert bar_index (is_checked=T, is_audited=T)"]

    FA -- "No (normal mode)" --> DONE_A{"bar_index already has\nis_audited=TRUE?"}
    DONE_A -- "Yes" --> SKIP_A["check_counter += 1\nIf check_counter % 4 == 0:\n  audit_next_unaudited = True\nSkip (0 API calls)"]
    DONE_A -- "No" --> CHECK_N{"check_counter += 1\nOldest month OR\naudit_next_unaudited OR\ncheck_counter % 4 == 0?"}
    CHECK_N -- "Yes" --> AUD2["Trigger 4: Audit\nDownload + compare first/last bar and row count\nReplace on mismatch\nUpsert bar_index (is_checked=T, is_audited=T)\naudit_next_unaudited = False"]
    CHECK_N -- "No" --> CHK["Existence check only (0 API calls)\nUpsert bar_index (is_checked=T,\npreserve prior is_audited)"]
```

## Progressive 4-count audit rule

```mermaid
stateDiagram-v2
    [*] --> Counting : Start symbol (counter = 0, audit_next = False)
    Counting --> SkipAudited : Existing file has is_audited = TRUE
    SkipAudited --> ArmNext : counter += 1, counter % 4 == 0
    SkipAudited --> Counting : counter += 1, counter % 4 != 0
    ArmNext --> Counting : audit_next = True (skip file)

    Counting --> CheckOnly : Existing file has is_audited = FALSE\n(not oldest, not % 4, audit_next = False)
    CheckOnly --> Counting : counter += 1, upsert_checked()

    Counting --> AuditFile : Oldest month OR counter % 4 == 0\nOR audit_next = True
    AuditFile --> Counting : Download and compare, replace on mismatch,\nupsert_audited(), audit_next = False
```

Across repeated runs, already-audited historical months (`is_audited = TRUE`) are not downloaded again. Every fourth count progressively audits the next unaudited (`is_checked = TRUE, is_audited = FALSE`) month until all history is audited.

## Normal mode compared with `--full-audit`

| Rule | Normal mode (`python audit_data.py`) | Full audit (`python audit_data.py --full-audit`) |
|---|---|---|
| Symbol skips (`symbol_audit_state`) | Skips `is_inactive_complete=TRUE` and symbols checked within `freshness_hours` | No skips. Processes all target symbols |
| Already-audited months (`is_audited=TRUE`) | Skipped with zero API calls (still increments counter) | Re-audited every month |
| Unaudited historical months | Oldest month and every fourth count | Every month |
| Replace condition on existing historical file | Only replaced if row count or first and last bar differ | Same. Only replaced on mismatch |
| Current month and last existing file | Always re-downloaded and replaced | Same. Always re-downloaded and replaced |

## Adaptive rate limiter (`AlpacaRateLimiter`)

```mermaid
flowchart LR
    REQ["Any HTTP request\n(incl. alpaca-py pagination)"] --> SEND["Wrapped session.send()"]
    SEND --> ACQ["AlpacaRateLimiter.acquire()\n(Token Bucket: 190 req/min, burst=10)"]
    ACQ --> HTTP["Send HTTP to Alpaca"]
    HTTP --> HOOK["on_response() hook\nRead X-RateLimit-Remaining and Reset"]
    HOOK -- "Remaining > safety_buffer (5)" --> OK["Return response"]
    HOOK -- "Remaining <= 5" --> PAUSE["Set shared _pause_until\n(~4.7s cushion pause for all workers)"]
    PAUSE --> OK
```

Wrapping `client._session.send` enforces 1:1 pacing even when `alpaca-py` paginates multiple 10,000-bar pages internally. When `X-RateLimit-Remaining <= safety_buffer`, all workers share a short cushion pause (~4.7 seconds) rather than stalling for a full 60-second reset.

## Configuration (`[market-data.audit]` in `env/config.toml`)

| Key | Default | Meaning |
|---|---|---|
| `exchanges` | `["AMEX", "NASDAQ", "NYSE"]` | Target exchanges queried from `market_data.assets` |
| `statuses` | `["active", "inactive"]` | Target asset statuses |
| `timeframe` | `"1Min"` | Target bar size (`1Min`, `5Min`, `1Hour`, `1Day`) |
| `feed` | `"sip"` | Alpaca market data feed (`sip`, `iex`, `otc`) |
| `adjustment` | `"raw"` | Price adjustment (`raw`, `split`, `dividend`, `all`) |
| `asof` | `"-"` | Ticker resolution (`"-"` for literal ticker, `"YYYY-MM-DD"`, or `None`) |
| `start_date` | `"2016-01-01"` | Earliest date to discover and audit |
| `audit_every_n` | `4` | Audit interval in normal mode |
| `requests_per_minute` | `190` | Token-bucket rate (`190` for Basic 200 per minute, `9500` for Algo Trader Plus) |
| `rate_limit_burst` | `10` | Token-bucket burst capacity |
| `rate_limit_safety_buffer` | `5` | Remaining-quota threshold triggering shared cushion pause |
| `discovery_batch_size` | `100` | Symbols per batched `TimeFrame.Month` discovery call |
| `max_workers` | `4` | Concurrent worker threads |
| `freshness_hours` | `12` | Skip symbols checked within this many hours (`0` disables) |
| `sip_delay_minutes` | `20` | Cap current-month `end` at `now_utc - 20m` (safe for free SIP) |

## CLI reference (`python audit_data.py`)

| Flag | Description |
|---|---|
| `--symbols SYM [SYM ...]` | Audit an explicit list of symbols |
| `--exchanges EX [EX ...]` | Override exchanges filter |
| `--statuses ST [ST ...]` | Override statuses filter (`active`, `inactive`) |
| `--timeframe TF` | Override bar size (`1Min`, `5Min`, `1Day`) |
| `--feed FEED` | Override feed (`sip`, `iex`) |
| `--adjustment ADJ` | Override adjustment (`raw`, `split`, `all`) |
| `--asof VAL` | Override Alpaca `asof` (`'-'`, `'YYYY-MM-DD'`, or `'none'`) |
| `--start-date YYYY-MM-DD` | Override earliest start date |
| `--audit-every-n N` | Override 4-count audit interval |
| `--rpm N` | Override requests per minute pacing limit |
| `--workers N` | Override concurrent worker threads |
| `--freshness-hours H` | Override freshness skip window |
| `--force` | Ignore freshness and `is_inactive_complete` state |
| `--full-audit` | Audit every month of every target symbol |
| `--bg` or `--background` | Run detached in the background (forwards all other flags) |
| `--log-file PATH` | Log path for `--bg` (default: `logs/audit_data.log`) |
| `--limit N` | Cap number of symbols processed for smoke testing |
