# Summary Coverage & Universe Screener (`/summary`)

The Coverage & Health and Universe Screener tabs on `/summary` let users audit built `1Day` and `1Hour` ET summary Parquet files, inspect per-month symbol and session counts, test coarse universe pre-filter thresholds in memory with Filter Funnel and WebGL scatter feedback, and export reproducible JSON filter specs and CSV symbol lists.

## Sub-features

- `summary-coverage-heatmap` scans Parquet footers on load to display the Year × Month coverage heatmap and monthly table.
- `summary-coverage-deep-scan` runs cached column scans for exact unique symbol and 4-session counts (`overnight`, `pre`, `rth`, `post`).
- `summary-coverage-to-screener` drills down from a selected month directly into the Universe Screener via `Open in Screener`.
- `summary-screener-filter` evaluates price/liquidity/activity thresholds in memory without disk I/O, updating KPIs, Filter Funnel, Pass/Fail scatter, and ranked table.
- `summary-screener-export` opens the JSON filter spec modal (`schema_version: 1`) and provides JSON/CSV downloads.

## How to get to it (user POV)

- Open `$BASE_URL/summary` directly (lands on `Coverage & Health` by default).
- Click the `Summary` link (`aria-label="Market Data Summary page"`) in the top navigation bar from `/` or `/events`.
- Click the `Universe Screener` tab inside `/summary`, or click a month row in `Coverage & Health` and click `Open in Screener`.

## Driving it with orca browser

Preconditions:

- Isolated instance is healthy per `verify_env.py doctor --run-dir "$RUN_DIR"`.
- Seeded summary files exist for `1Day` and `1Hour` across `2016-03`, `2024-02`, and `2024-03` (`AAPL` ~$175 liquid, `PENNY` ~$2 illiquid).
- Dedicated browser tab `$PAGE_ID` is open.

- **Open `/summary` and confirm footer scan.** Run `"$ORCA_BIN" browser goto --page "$PAGE_ID" --url "$BASE_URL/summary"` and `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "Discovered 6 summary files" --timeout 15000`. The KPI strip shows `Months Built: 3` (`1Day`) and the Coverage table lists `2024-03`, `2024-02`, and `2016-03`.
- **Inspect a month & drill into Screener.** Click the `2024-03` cell in the Coverage table (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//td[normalize-space()='2024-03']"`), wait for `"Selected Month: 2024-03 (1Day)"`, and verify `Symbols: 2`. Capture `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/summary-coverage.snapshot.txt"` and screenshot to `"$RUN_DIR/evidence/summary-coverage.png"`.
- **Open in Screener.** Click `Open in Screener` (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[contains(., 'Open in Screener')]"`), and wait for `"Screened 2 symbols"` (`"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "Screened 2 symbols" --timeout 15000`). Both `AAPL` and `PENNY` appear with `Universe: 2` and `Passed: 2`.
- **Apply in-memory price filter.** Fill `Min Close ($)` with `10` using the ref from `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --interactive` (`"$ORCA_BIN" browser fill --page "$PAGE_ID" --element @eN --value "10"`), then wait for `"Pass Rate:"` / `50.0%`. `Passed` drops from `2` to `1` (`AAPL` remains; `PENNY` is filtered out) with zero new disk scan.
- **Open Export JSON dialog.** Click `Export JSON` (`"$ORCA_BIN" browser click --page "$PAGE_ID" --selector "xpath=//button[contains(., 'Export JSON')]"`), wait for `"Universe Pre-Filter JSON Spec"`, and verify `"min_close": 10.0` appears in the modal.
- **Capture proof.** Save `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/summary-screener.snapshot.txt"` and copy the path from `"$ORCA_BIN" browser screenshot --page "$PAGE_ID" --json` into `"$RUN_DIR/evidence/summary-screener.png"`.

## Gotchas

- `Min Close ($)` and other screener filter inputs trigger instant in-memory filtering on change; the bottom status line still shows the last `Run Screener` disk-scan timing, so verify updated pass counts in the Screener KPI strip (`Universe`, `Passed`, `Pass Rate`) and table rows.
- Clicking `Scan All Symbols & Sessions` inspects every file for the active timeframe; when testing against a full 132-month live archive, prefer clicking a single month row instead of `Scan All`.
