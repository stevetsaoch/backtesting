# Summary Symbol Inspector (`/summary`)

The Symbol Inspector tab on `/summary` plots a single symbol's `1Day` or `1Hour` summary candles with pluggable `VWAP`, `SMA`, and `EMA` overlays (using strictly contiguous prior-month warm-up), `Combined Daily` vs. `Per-Session` mode, `Compact ↔ Calendar` x-axis toggling, switchable sub-panes, a raw row table, and a deep-link into `/`.

## Sub-features

- `inspector-load` loads a symbol across the selected month range via PyArrow predicate pushdown and renders OHLCV + KPIs + raw rows.
- `inspector-warmup-contiguous` automatically prepends contiguous prior months (`2024-02` for `2024-03`) for rolling indicators, and omits lines/dots when data is insufficient or prior months are non-contiguous (`2016-03` never warms up `2024-02`).
- `inspector-combine-daily` toggles between `Combined Daily` and `Per-Session` bars when multiple sessions (`pre` + `rth`) are enabled on `1Day`.
- `inspector-axis-mode` toggles between gapless `Compact` and wall-clock `Calendar` x-axes in memory.
- `inspector-deeplink` opens the inspected symbol and date range in `/` via `Open in 1-Min Viewer`.

## How to get to it (user POV)

- Open `$BASE_URL/summary` and click the `Symbol Inspector` tab.
- Click any symbol row in `Universe Screener` to jump straight into `Symbol Inspector` and auto-load that symbol.

## Driving it with orca browser

Preconditions:

- Isolated instance is healthy per `verify_env.py doctor --run-dir "$RUN_DIR"`.
- Seeded summary data includes `AAPL` in `2016-03` (~$40), `2024-02` (~$170–$176), and `2024-03` (~$172–$178).
- Dedicated browser tab `$PAGE_ID` is open on `/summary`.

- **Switch to Symbol Inspector & load `AAPL` (`2024-03`).** Click `Symbol Inspector` tab (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//div[@role='tab'][contains(., 'Symbol Inspector')]"`), ensure `Start Month` and `End Month` are `2024-03` and `Symbol` is `AAPL`, then click `Load` (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[contains(., 'Load')]"`). Wait for `"Warm-up:"` (`"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "2024-02..2024-02 (1m)" --timeout 15000`). The KPI strip shows `Symbol: AAPL`, `Warm-up: 2024-02..2024-02 (1m)` (proving `2016-03` was NOT used as warm-up!), and the raw table populates.
- **Toggle Sub-Pane and Axis Mode in memory.** Switch `Compact` → `Calendar` (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[normalize-space()='Calendar']"`), then back to `Compact`. Verify the chart updates cleanly without errors.
- **Capture proof.** Save `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/summary-inspector.snapshot.txt"` and copy the path from `"$ORCA_BIN" browser screenshot --page "$PAGE_ID" --json` into `"$RUN_DIR/evidence/summary-inspector.png"`.

## Gotchas

- `SMA periods` defaults to `20, 50`. On `2024-03` with 1 contiguous warm-up month (`2024-02`, ~41 cumulative trading days), `SMA 20` plots across all March bars while `SMA 50` is intentionally hidden because fewer than 50 contiguous bars exist.
- `Open in 1-Min Viewer` opens in a new browser tab (`new_tab=True`); to keep verification deterministic inside `$PAGE_ID`, either inspect the new tab via `orca browser tab list --json` or navigate `$PAGE_ID` directly to `/?symbol=AAPL&start=...&end=...`.
- Changing `SMA periods`, `EMA periods`, `VWAP`, `Combined Daily`, or session checkboxes takes effect when you click `Load`; changing `Sub-Pane` or `Compact | Calendar` updates immediately in memory.
