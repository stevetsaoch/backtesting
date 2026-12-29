---
name: verify-backtesting
description: "Drive and verify the backtesting NiceGUI + Plotly web app (/, /events, /summary) and read-only CLI pipelines in an isolated local instance with seeded Parquet fixtures and Orca browser proof capture. Use when proving GUI changes, chart interactions, screener behavior, or regressions end to end."
disable-model-invocation: true
---

# Verify `backtesting`

Use this skill to prove user-facing behavior of the `backtesting` NiceGUI + Plotly application (`launch_gui.py`: `/`, `/events`, `/summary`) and its read-only summary/backtest CLI surfaces. Read the feature map under [features/README.md](features/README.md) before driving a feature.

## Surfaces & Isolation

- **Primary surface:** Read-only, Postgres-free NiceGUI + Plotly web app (`launch_gui.py`) with three routes sharing top navigation (`Viewer`, `Events`, `Summary`):
  - `/` — Candle & Volume Viewer (Nautilus `ParquetDataCatalog`)
  - `/events` — Run Review Dashboard (Parquet event streams)
  - `/summary` — Market Data Summary & Universe Sandbox (`1Day` & `1Hour` ET summary Parquets)
- **Secondary CLI surfaces:**
  - `.venv/bin/python -m market_data.summary.runner --dry-run ...` (note: `--dry-run` still queries Postgres `bar_index` and `market_calendar`; pass `--summary-dir <tmp>` to verify writes without touching Postgres `summary_index`)
  - `.venv/bin/python -m unittest ...` and `uv run pyright ...`
- **Multi-instance isolation:** Concurrent runs stay completely isolated by using a unique `RUN_DIR` (e.g., `/tmp/backtesting-verify-$RUN_ID`), an ephemeral localhost port, disposable seeded Parquet fixtures, and a dedicated Orca browser tab (`--page <page-id>`). Never drive a pre-existing user server on `:8080` unless explicitly asked to audit live data.

## Launch

Start an isolated, seeded GUI server from an empty directory using the bundled helper:

```bash
RUN_ID=$(date +%s)
RUN_DIR="/tmp/backtesting-verify-${RUN_ID}"
.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py launch --run-dir "$RUN_DIR"
```

What `launch` does:
1. Deterministically seeds `$RUN_DIR/data/{catalog,events,summary}` (fixed-128 `AAPL.SIM` 1-minute bars, a complete `demo_preset/run_verify_001/m_001` event run, and `1Day`/`1Hour` summary Parquets for `2016-03`, `2024-02`, and `2024-03` with `AAPL` and `PENNY`).
2. Launches `.venv/bin/python launch_gui.py --catalog ... --events-dir ... --summary-dir ... --host 127.0.0.1 --port <free-port>` with output logged to `$RUN_DIR/server.log`.
3. Polls `/`, `/events`, and `/summary` until all three return HTTP `200` with the rendered NiceGUI shell.
4. Writes `$RUN_DIR/instance.json` (`pid`, `port`, `url`, `git_rev`, `data_dir`, `evidence_dir`, `log_path`) and prints the JSON to stdout.

To verify against existing local data instead of seeded fixtures, pass `--data-dir <path-containing-catalog-events-summary>` to `launch`.

## Doctor

Run this read-only check before driving (and whenever anything looks off):

```bash
.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py doctor --run-dir "$RUN_DIR"
```

Doctor verifies:
- `instance.json` exists and its recorded `pid` is alive and running `launch_gui.py`.
- `git_rev` matches the workspace's current `HEAD`.
- `/`, `/events`, and `/summary` all respond HTTP `200` with NiceGUI markup.
- `catalog_dir`, `events_dir`, and `summary_dir` all exist on disk.

Exit code `0` means the instance is healthy and safe to drive. Any non-zero exit prints the failing check in JSON.

## Drive

Drive the browser through **`orca browser`** using a dedicated tab so user tabs remain untouched. Resolve `ORCA_BIN` once:

```bash
ORCA_BIN=$(command -v orca || echo /Applications/Orca.app/Contents/Resources/bin/orca)
BASE_URL=$(.venv/bin/python -c "import json; print(json.load(open('$RUN_DIR/instance.json'))['url'])")
PAGE_ID=$("$ORCA_BIN" browser tab create --url "$BASE_URL/summary" --json | .venv/bin/python -c "import sys,json; r=json.load(sys.stdin)['result']; print(r['browserPageId'])")
```

Driving conventions:
- Pass `--page "$PAGE_ID"` on every `orca browser` command.
- After navigating or clicking a button that triggers `run.io_bound(...)` Parquet loading, wait for the real visible state with `"$ORCA_BIN" browser wait --page "$PAGE_ID" --text "<expected text>" --timeout 15000`.
- Capture an interactive accessibility snapshot (`"$ORCA_BIN" browser snapshot --page "$PAGE_ID" --interactive`) to get stable element refs (`@eN`), or target stable ARIA labels (`aria-label="Market Data Summary page"`) and visible Quasar button/tab labels via `xpath=//button[contains(., 'Run Screener')]`.
- Follow the exact step-by-step recipe in the matching feature file under [features/](features/README.md).

## Evidence

Save all proof artifacts under `$RUN_DIR/evidence/` (which survives cleanup):

- **UI proof** must include:
  1. An accessibility snapshot saved to `$RUN_DIR/evidence/<feature>-<step>.snapshot.txt`, showing both the action state and resulting UI text.
  2. A viewport or full-page screenshot copied from the path returned by `"$ORCA_BIN" browser screenshot --page "$PAGE_ID" --json` into `$RUN_DIR/evidence/<feature>-<step>.png`, with the page nav bar and result visible.
- **CLI / side-effect proof** must record the exact command, stdout/stderr, exit code, and a read-only check of any written file (e.g., exported JSON/CSV or Parquet schema).
- **Proof standards:**
  - Exercise the real user path (browser click/toggle/navigation or real CLI flags), never internal Python setters.
  - Capture the action and resulting state, not only an initial screenshot.
  - Never weaken a check or skip a broken entry point; if a precondition is unmet, report the attempted command and failure verbatim.
  - When verifying CLI `--dry-run` on `market_data.summary.runner`, observe that no Parquet files were created on disk and remember `--dry-run` still reads Postgres `bar_index`/`market_calendar`.

## Cleanup

Always run cleanup after both passing and failing runs:

```bash
"$ORCA_BIN" browser tab close --page "$PAGE_ID" --json || true
.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py cleanup --run-dir "$RUN_DIR"
```

What `cleanup` does:
- Sends `SIGTERM` (then `SIGKILL` after 5s) **only** to the exact `pid` recorded in `$RUN_DIR/instance.json` (never kills by process name).
- Deletes disposable seeded fixtures (`$RUN_DIR/data`) and `instance.json`.
- **Preserves `$RUN_DIR/evidence/`** and prints the list of surviving proof files. Verify those files remain on disk after cleanup completes.

## Helpers

| Helper | Invocation | Purpose |
|---|---|---|
| `scripts/verify_env.py` | `.venv/bin/python .claude/skills/verify-backtesting/scripts/verify_env.py {seed,launch,doctor,cleanup} ...` | Deterministic fixture seeding, isolated server launch with readiness polling, read-only doctor check, and PID-exact cleanup preserving evidence |

## Feature Map

Read [features/README.md](features/README.md) for the index of mapped user journeys:
- [Candle & Volume Viewer (`/` )](features/candle-viewer.md)
- [Run Events Dashboard (`/events`)](features/events-dashboard.md)
- [Summary Coverage & Universe Screener (`/summary`)](features/summary-coverage-and-screener.md)
- [Summary Symbol Inspector (`/summary`)](features/summary-symbol-inspector.md)
