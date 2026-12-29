# Candle & Volume Viewer (`/`)

The Candle & Volume Viewer displays interactive Plotly OHLCV candlesticks and volume bars directly from a Nautilus `ParquetDataCatalog`, with in-memory `RTH ↔ ETH` session filtering, `Compact ↔ Calendar` x-axis switching, and URL deep-link auto-loading.

## Sub-features

- `viewer-scan` discovers catalog symbols and timeframes on initial page load.
- `viewer-load` loads 1-minute bars for a chosen symbol and date range and updates the KPI summary strip.
- `viewer-session-toggle` switches between `RTH` and `ETH` in memory without reloading from disk.
- `viewer-axis-toggle` switches between gapless `Compact` and wall-clock `Calendar` x-axes in memory.
- `viewer-deeplink` auto-selects a symbol and date range from `/?symbol=AAPL&start=2024-03-28&end=2024-03-28` and loads bars automatically.

## How to get to it (user POV)

- Open `$BASE_URL/` directly in the browser.
- Click the `Viewer` link (`aria-label="Candle Viewer page"`) in the top navigation bar from `/events` or `/summary`.
- Click `Open in 1-Min Viewer` inside `/summary` → `Symbol Inspector`, which navigates to `/?symbol=<SYM>&start=<YYYY-MM-DD>&end=<YYYY-MM-DD>`.

## Driving it with orca browser

Preconditions:

- Isolated instance is healthy per `verify_env.py doctor --run-dir "$RUN_DIR"`.
- Seeded catalog contains `AAPL.SIM-1-MINUTE-LAST-EXTERNAL` on `2024-03-28` (5 RTH bars, 7 ETH bars).
- Dedicated browser tab `$PAGE_ID` is open.

- **Open Viewer via deep-link.** Navigate to the deep-link URL. Run `"$ORCA_BIN" browser goto --page "$PAGE_ID" --url "$BASE_URL/?symbol=AAPL&start=2024-03-28&end=2024-03-28"` and `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "Loaded 5 bars (7 ETH)" --timeout 15000`. The status bar shows `Loaded 5 bars (7 ETH)` and the summary strip shows `Bars: 5`.
- **Switch to ETH in memory.** Click the `ETH` toggle button. Run `"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[normalize-space()='ETH']"` and `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "7" --timeout 5000`. The summary strip updates from `Bars: 5` to `Bars: 7` (showing pre-market `08:00` and post-market `16:05` ET range).
- **Switch axis mode to Calendar.** Click the `Calendar` toggle button. Run `"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[normalize-space()='Calendar']"`. The chart re-renders on a wall-clock date axis without triggering a new disk load.
- **Capture proof.** Run `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/candle-viewer.snapshot.txt"` and copy the path printed by `"$ORCA_BIN" browser screenshot --page "$PAGE_ID" --json` to `"$RUN_DIR/evidence/candle-viewer.png"`.

## Gotchas

- Initial catalog scanning runs on a `0.1s` timer after the page connects; always wait for `Found` or `Loaded` text before clicking `Load`.
- Default date inputs initialize to the past 7 calendar days (`date.today() - 7d`), which will not overlap historical seeded data (`2024-03-28`) unless you fill Start/End or navigate with `?start=2024-03-28&end=2024-03-28`.
- `RTH ↔ ETH` and `Compact ↔ Calendar` redraw in memory; the bottom status line still reports the last disk load count, so verify bar count changes in the top KPI summary strip.
