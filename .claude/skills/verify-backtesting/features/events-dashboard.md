# Run Events Dashboard (`/events`)

The Run Events Dashboard lets users inspect backtesting mission event Parquet streams, review the opportunity funnel, examine orders and connected order-to-position lifetime timelines, and inspect individual event JSON payloads.

## Sub-features

- `events-discover` discovers `<preset>/<run_id>/<mission_id>` event runs under `events_dir`.
- `events-funnel` displays the opportunity funnel chart and mission KPI summary.
- `events-orders-lifetime` lists mission orders and renders the connected Order → Position lifetime chart when a filled order is selected.
- `events-filter-detail` filters the event table by category/type/symbol and opens the full JSON payload dialog on row click.

## How to get to it (user POV)

- Open `$BASE_URL/events` directly.
- Click the `Events` link (`aria-label="Run Events Dashboard page"`) in the top navigation bar from `/` or `/summary`.

## Driving it with orca browser

Preconditions:

- Isolated instance is healthy per `verify_env.py doctor --run-dir "$RUN_DIR"`.
- Seeded events contain `demo_preset / run_verify_001 / m_001` with 13 events, including dropped `PENNY` and filled/closed `AAPL` (`ord_aapl_1` → `pos_aapl_1`).
- Dedicated browser tab `$PAGE_ID` is open.

- **Open `/events`.** Navigate to `/events` and wait for mission discovery/load. Run `"$ORCA_BIN" browser goto --page "$PAGE_ID" --url "$BASE_URL/events"` and `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "demo_preset" --timeout 15000`. The preset selector shows `demo_preset` and mission `m_001` loads.
- **Verify funnel & KPIs.** Wait for loaded event count. Run `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "13" --timeout 15000` and capture snapshot `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/events-loaded.snapshot.txt"`. The KPI strip and event table show `AAPL` and `PENNY` events.
- **Inspect order lifetime.** Click the `ord_aapl_1` / `AAPL` row in the Orders table (or locate its ref via `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --interactive`). The Order Lifetime chart displays `AAPL` order milestones connected to position `pos_aapl_1` (`+$150.00`).
- **Capture proof.** Save snapshot `"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --compact > "$RUN_DIR/evidence/events-dashboard.snapshot.txt"` and copy the path from `"$ORCA_BIN" browser screenshot --page "$PAGE_ID" --json` into `"$RUN_DIR/evidence/events-dashboard.png"`.

## Gotchas

- If `--events-dir` is omitted and `env/config.toml` has no `[nautilus].record_path`, `/events` opens with an empty prompt until a directory is supplied via the `Events Dir` popover.
- Plotly charts inside Quasar cards render as SVG/WebGL canvases; verify both visible text in the accessibility snapshot and rendered traces in the PNG screenshot.
