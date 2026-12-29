# `backtesting` verification map

This directory is the maintained source for verifying the user-facing behavior of the `backtesting` NiceGUI + Plotly application (`launch_gui.py`). Read this index before driving the app, then follow the matching feature file.

## Baseline preconditions

- Launch an isolated instance with `.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py launch --run-dir "$RUN_DIR"`.
- Run `.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py doctor --run-dir "$RUN_DIR"` and require exit code `0` with `ok: true`.
- Seeded fixtures provide:
  - Catalog: `AAPL.SIM-1-MINUTE-LAST-EXTERNAL` on `2024-03-28` (pre-market, RTH, and post-market 1-minute bars).
  - Events: `demo_preset / run_verify_001 / m_001` (13 events covering mission start/end, watchlist, dropped `PENNY` opportunity, filled `AAPL` order, and opened/closed `AAPL` position).
  - Summary: `1Day` and `1Hour` Parquet files for `2016-03`, `2024-02`, and `2024-03` with `AAPL` (`pre` + `rth`, ~$170–$176 in 2024, ~$40 in 2016) and `PENNY` (`rth`, ~$2).
- Open a dedicated Orca browser tab (`orca browser tab create --url "$BASE_URL" --json`) and pass `--page "$PAGE_ID"` to every browser action.
- Never drive a user's existing server or browser tab.

## Driving conventions

- Start each recipe from the baseline state unless its preconditions state otherwise.
- Prefer `orca browser snapshot --page "$PAGE_ID" --interactive` refs (`@eN`), ARIA labels (`aria-label="..."`), and visible button/tab text over coordinates or brittle DOM positions.
- Always wait for asynchronous Parquet loads to settle via `orca browser wait --page "$PAGE_ID" --text "..."` before asserting or capturing screenshots.
- Keep all proof artifacts under `$RUN_DIR/evidence/`; run `verify_env.py cleanup` after every run (pass or fail) and confirm artifacts survive cleanup.

## Proof and skip reporting

- Capture both the user action and the resulting state, not only the initial page.
- UI proof includes an accessibility snapshot (`*.snapshot.txt`) and a PNG screenshot (`*.png`) showing the top navigation bar and verified content.
- Side-effect / CLI proof includes the command, stdout/stderr, exit code, and a read-only check of the written artifact.
- Record the feature ID and entry point used with every artifact.
- If a precondition is unmet or an entry point fails, report the attempted command and exact error; never report a skipped entry point as verified via another path.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior, followed by exactly four H2 sections in order:

1. `Sub-features` — short IDs with one line per behavior.
2. `How to get to it (user POV)` — every user entry point.
3. `Driving it with orca browser` — begins with `Preconditions:` and pairs each user action with a concrete command and observable result.
4. `Gotchas` — known traps that can invalidate a verification run.

## Features

- [Candle & Volume Viewer (`/` )](./candle-viewer.md) covers catalog scanning, symbol/date loading, `RTH ↔ ETH` and `Compact ↔ Calendar` toggles, and URL deep-link auto-loading.
- [Run Events Dashboard (`/events`)](./events-dashboard.md) covers mission discovery, opportunity funnel rendering, Orders table and Order-to-Position lifetime visualization, and event detail inspection.
- [Summary Coverage & Universe Screener (`/summary`)](./summary-coverage-and-screener.md) covers the Year × Month coverage heatmap, deep symbol/session scanning, `Open in Screener` drill-down, streaming screening, in-memory filter tuning, and JSON/CSV exports.
- [Summary Symbol Inspector (`/summary`)](./summary-symbol-inspector.md) covers single-symbol `1Day`/`1Hour` inspection, VWAP/SMA/EMA warm-up and insufficient-data omission, `Combined Daily` vs. `Per-Session`, `Compact ↔ Calendar` x-axis toggling, and deep-linking to `/`.
