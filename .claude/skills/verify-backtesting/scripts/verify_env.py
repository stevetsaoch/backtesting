#!/usr/bin/env python3
"""Isolated seed, launch, doctor, and cleanup helper for verify-backtesting."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from event.schemas import (  # noqa: E402
    EntrySignalTriggeredPayload,
    EventEnvelope,
    EventRecordLevel,
    EventType,
    MissionEndedPayload,
    MissionStartedPayload,
    OpportunityDropStage,
    OpportunityDroppedPayload,
    OrderAcceptedPayload,
    OrderCreatedPayload,
    OrderFilledPayload,
    OrderSubmittedPayload,
    PositionClosedPayload,
    PositionOpenedPayload,
    PreOrderValidatedPayload,
    WatchlistCreatedPayload,
)
from event.store import ParquetEventStore  # noqa: E402
from market_data.summary.protocol import BAR_SUMMARY_ARROW_SCHEMA  # noqa: E402


def _encode_fixed128(values: list[float], *, signed: bool) -> pa.Array:
    raw = [
        int(round(v * 1e16)).to_bytes(16, byteorder="little", signed=signed)
        for v in values
    ]
    return pa.array(raw, type=pa.binary(16))


def _seed_catalog(catalog_dir: Path) -> None:
    """Create a minimal Nautilus ParquetDataCatalog for AAPL.SIM 1-MINUTE bars."""
    bar_dir = catalog_dir / "data" / "bar" / "AAPL.SIM-1-MINUTE-LAST-EXTERNAL"
    bar_dir.mkdir(parents=True, exist_ok=True)

    # March 28, 2024 (EDT, UTC-4): Pre-market (08:00 ET = 12:00 UTC) + RTH (09:30..10:00 ET)
    ts_utc: list[datetime.datetime] = [
        datetime.datetime(2024, 3, 28, 12, 0, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 13, 30, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 13, 31, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 13, 32, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 13, 33, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 13, 34, tzinfo=datetime.timezone.utc),
        datetime.datetime(2024, 3, 28, 20, 5, tzinfo=datetime.timezone.utc),
    ]
    opens = [171.0, 171.5, 172.0, 172.4, 172.2, 172.8, 173.1]
    highs = [171.4, 172.2, 172.6, 172.8, 172.9, 173.3, 173.4]
    lows = [170.8, 171.3, 171.8, 172.0, 172.1, 172.6, 172.9]
    closes = [171.2, 172.0, 172.4, 172.2, 172.8, 173.1, 173.2]
    volumes = [1200.0, 45000.0, 38000.0, 31000.0, 42000.0, 51000.0, 2100.0]

    ts_ns = [int(dt.timestamp() * 1_000_000_000) for dt in ts_utc]
    table = pa.table(
        {
            "open": _encode_fixed128(opens, signed=True),
            "high": _encode_fixed128(highs, signed=True),
            "low": _encode_fixed128(lows, signed=True),
            "close": _encode_fixed128(closes, signed=True),
            "volume": _encode_fixed128(volumes, signed=False),
            "ts_event": pa.array(ts_ns, type=pa.uint64()),
            "ts_init": pa.array(ts_ns, type=pa.uint64()),
        }
    )
    fname = (
        "2024-03-28T12-00-00-000000000Z_"
        "2024-03-28T20-05-00-000000000Z.parquet"
    )
    pq.write_table(table, bar_dir / fname)


def _seed_events(events_dir: Path) -> None:
    """Create a deterministic event run with funnel, order, and position lifecycles."""
    preset_root = events_dir / "demo_preset"
    store = ParquetEventStore(preset_root)
    t0 = datetime.datetime(2024, 3, 28, 13, 30, 0, tzinfo=datetime.timezone.utc)
    t1 = datetime.datetime(2024, 3, 28, 13, 35, 0, tzinfo=datetime.timezone.utc)
    t2 = datetime.datetime(2024, 3, 28, 13, 36, 0, tzinfo=datetime.timezone.utc)
    t3 = datetime.datetime(2024, 3, 28, 15, 0, 0, tzinfo=datetime.timezone.utc)
    envelopes = [
        EventEnvelope(
            seq=0,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.MISSION_STARTED,
            timestamp_utc=t0,
            payload=MissionStartedPayload(
                preset_name="demo_preset",
                universe_size=50,
                starting_balance=Decimal("100000"),
                record_level=EventRecordLevel.STANDARD,
            ),
        ),
        EventEnvelope(
            seq=1,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.WATCHLIST_CREATED,
            timestamp_utc=t0,
            payload=WatchlistCreatedPayload(universe_size=50, passed_count=12),
        ),
        EventEnvelope(
            seq=2,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
            timestamp_utc=t1,
            bar_timestamp_utc=t1,
            symbol="PENNY",
            trade_id="trd_drop",
            payload=EntrySignalTriggeredPayload(signal_name="orb_breakout"),
        ),
        EventEnvelope(
            seq=3,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.PRE_ORDER_VALIDATED,
            timestamp_utc=t1,
            symbol="PENNY",
            trade_id="trd_drop",
            payload=PreOrderValidatedPayload(
                passed=False, failed_rules=["min_price"]
            ),
        ),
        EventEnvelope(
            seq=4,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.OPPORTUNITY_DROPPED,
            timestamp_utc=t1,
            symbol="PENNY",
            trade_id="trd_drop",
            payload=OpportunityDroppedPayload(
                stage=OpportunityDropStage.PRE_VALIDATION,
                reasons=["min_price"],
            ),
        ),
        EventEnvelope(
            seq=5,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ENTRY_SIGNAL_TRIGGERED,
            timestamp_utc=t1,
            bar_timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            payload=EntrySignalTriggeredPayload(signal_name="orb_breakout"),
        ),
        EventEnvelope(
            seq=6,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ORDER_CREATED,
            timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            payload=OrderCreatedPayload(
                order_role="entry",
                order_side="BUY",
                order_type="MARKET",
                quantity=Decimal("100"),
            ),
        ),
        EventEnvelope(
            seq=7,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ORDER_SUBMITTED,
            timestamp_utc=t1,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            payload=OrderSubmittedPayload(),
        ),
        EventEnvelope(
            seq=8,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ORDER_ACCEPTED,
            timestamp_utc=t2,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            payload=OrderAcceptedPayload(venue_order_id="v_1001"),
        ),
        EventEnvelope(
            seq=9,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.ORDER_FILLED,
            timestamp_utc=t2,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            payload=OrderFilledPayload(
                last_px=Decimal("172.00"), last_qty=Decimal("100")
            ),
        ),
        EventEnvelope(
            seq=10,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.POSITION_OPENED,
            timestamp_utc=t2,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            position_id="pos_aapl_1",
            payload=PositionOpenedPayload(
                opening_order_id="ord_aapl_1",
                side="BUY",
                entry_px=Decimal("172.00"),
                quantity=Decimal("100"),
            ),
        ),
        EventEnvelope(
            seq=11,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.POSITION_CLOSED,
            timestamp_utc=t3,
            symbol="AAPL",
            trade_id="trd_aapl",
            client_order_id="ord_aapl_1",
            position_id="pos_aapl_1",
            payload=PositionClosedPayload(
                opening_order_id="ord_aapl_1",
                exit_px=Decimal("173.50"),
                realized_pnl=Decimal("150.00"),
                exit_reason="take_profit",
            ),
        ),
        EventEnvelope(
            seq=12,
            run_id="run_verify_001",
            mission_id="m_001",
            event_type=EventType.MISSION_ENDED,
            timestamp_utc=t3,
            payload=MissionEndedPayload(status="completed", total_trades=1),
        ),
    ]
    store.append_events("run_verify_001", "m_001", envelopes)


def _summary_row(
    *,
    symbol: str,
    day: datetime.date,
    session: str,
    start_h: int,
    start_m: int,
    end_h: int,
    end_m: int,
    o: float,
    h: float,
    l: float,
    c: float,
    vol: float,
    trades: int,
    bars: int,
    start_s: int = 0,
    end_s: int = 0,
    utc_offset_hours: int | None = None,
) -> dict[str, object]:
    start_local = datetime.datetime(
        day.year, day.month, day.day, start_h, start_m, start_s
    )
    end_local = datetime.datetime(day.year, day.month, day.day, end_h, end_m, end_s)
    if utc_offset_hours is None:
        offset = datetime.timedelta(hours=4 if day.month == 3 and day.day >= 10 else 5)
    else:
        offset = datetime.timedelta(hours=-utc_offset_hours)
    vwap = round((o + h + l + c) / 4.0, 4)
    return {
        "symbol": symbol,
        "date": day,
        "started_at_local": start_local,
        "ended_at_local": end_local,
        "started_at_utc": start_local + offset,
        "ended_at_utc": end_local + offset,
        "session": session,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": vol,
        "vwap": vwap,
        "dollar_volume": round(vwap * vol, 2),
        "trade_count": trades,
        "bar_count": bars,
    }


def _trading_days(year: int, month: int) -> list[datetime.date]:
    days: list[datetime.date] = []
    cur = datetime.date(year, month, 1)
    while cur.month == month:
        if cur.weekday() < 5:
            days.append(cur)
        cur += datetime.timedelta(days=1)
    return days


def _seed_summary(summary_dir: Path) -> None:
    """Create multi-timezone (new_york, tokyo) and multi-timeframe summary Parquets."""
    months = [(2016, 3), (2024, 2), (2024, 3)]
    for yr, mo in months:
        days = _trading_days(yr, mo)
        day_rows: list[dict[str, object]] = []
        hour_rows: list[dict[str, object]] = []
        min5_rows: list[dict[str, object]] = []
        sec5_rows: list[dict[str, object]] = []
        week_rows: list[dict[str, object]] = []
        month_rows: list[dict[str, object]] = []
        tokyo_day_rows: list[dict[str, object]] = []
        tokyo_hour_rows: list[dict[str, object]] = []

        for idx, d in enumerate(days):
            base_aapl = 40.0 + idx * 0.1 if yr == 2016 else 170.0 + (mo - 2) * 2.0 + idx * 0.25
            day_rows.append(
                _summary_row(
                    symbol="AAPL", day=d, session="pre",
                    start_h=4, start_m=0, end_h=9, end_m=30,
                    o=base_aapl - 0.3, h=base_aapl + 0.4, l=base_aapl - 0.5, c=base_aapl,
                    vol=15_000.0, trades=120, bars=35,
                )
            )
            day_rows.append(
                _summary_row(
                    symbol="AAPL", day=d, session="rth",
                    start_h=9, start_m=30, end_h=16, end_m=0,
                    o=base_aapl, h=base_aapl + 2.2, l=base_aapl - 1.1, c=base_aapl + 1.2,
                    vol=300_000.0, trades=4200, bars=390,
                )
            )
            day_rows.append(
                _summary_row(
                    symbol="PENNY", day=d, session="rth",
                    start_h=9, start_m=30, end_h=16, end_m=0,
                    o=2.0, h=2.15, l=1.92, c=2.05,
                    vol=8_000.0, trades=35, bars=40,
                )
            )
            for hr in (9, 10, 11, 14, 15):
                sm = 30 if hr == 9 else 0
                hour_rows.append(
                    _summary_row(
                        symbol="AAPL", day=d, session="rth",
                        start_h=hr, start_m=sm, end_h=hr + 1, end_m=0,
                        o=base_aapl, h=base_aapl + 1.0, l=base_aapl - 0.6, c=base_aapl + 0.5,
                        vol=60_000.0, trades=800, bars=60 if hr > 9 else 30,
                    )
                )
                hour_rows.append(
                    _summary_row(
                        symbol="PENNY", day=d, session="rth",
                        start_h=hr, start_m=sm, end_h=hr + 1, end_m=0,
                        o=2.0, h=2.08, l=1.96, c=2.02,
                        vol=1_600.0, trades=7, bars=8,
                    )
                )
            if yr == 2024:
                for m_idx, sm in enumerate((30, 35, 40, 45)):
                    min5_rows.append(
                        _summary_row(
                            symbol="AAPL", day=d, session="rth",
                            start_h=9, start_m=sm, end_h=9, end_m=sm + 5,
                            o=base_aapl + m_idx * 0.1, h=base_aapl + 0.6, l=base_aapl - 0.2,
                            c=base_aapl + 0.3 + m_idx * 0.1,
                            vol=12_000.0, trades=150, bars=5,
                        )
                    )
                if idx < 3:
                    for s_idx, ss in enumerate((0, 5, 10, 15, 20)):
                        sec5_rows.append(
                            _summary_row(
                                symbol="AAPL", day=d, session="rth",
                                start_h=9, start_m=30, start_s=ss,
                                end_h=9, end_m=30, end_s=ss + 5,
                                o=base_aapl + s_idx * 0.02, h=base_aapl + 0.15, l=base_aapl - 0.05,
                                c=base_aapl + 0.04 + s_idx * 0.02,
                                vol=1_200.0, trades=15, bars=5,
                            )
                        )
                base_7203 = 3100.0 + (mo - 2) * 50.0 + idx * 5.0
                tokyo_day_rows.append(
                    _summary_row(
                        symbol="7203", day=d, session="rth",
                        start_h=9, start_m=0, end_h=15, end_m=0,
                        o=base_7203, h=base_7203 + 35.0, l=base_7203 - 15.0, c=base_7203 + 20.0,
                        vol=450_000.0, trades=5200, bars=300,
                        utc_offset_hours=9,
                    )
                )
                tokyo_day_rows.append(
                    _summary_row(
                        symbol="6758", day=d, session="rth",
                        start_h=9, start_m=0, end_h=15, end_m=0,
                        o=12800.0 + idx * 10.0, h=12900.0 + idx * 10.0, l=12750.0 + idx * 10.0,
                        c=12850.0 + idx * 10.0,
                        vol=180_000.0, trades=2400, bars=300,
                        utc_offset_hours=9,
                    )
                )
                for hr in (9, 10, 13, 14):
                    tokyo_hour_rows.append(
                        _summary_row(
                            symbol="7203", day=d, session="rth",
                            start_h=hr, start_m=0, end_h=hr + 1, end_m=0,
                            o=base_7203, h=base_7203 + 15.0, l=base_7203 - 10.0, c=base_7203 + 8.0,
                            vol=90_000.0, trades=1100, bars=60,
                            utc_offset_hours=9,
                        )
                    )

        # Weekly & monthly rollups for new_york
        if yr == 2024 and days:
            by_week: dict[tuple[int, int], list[datetime.date]] = {}
            for d in days:
                iso = d.isocalendar()
                by_week.setdefault((int(iso.year), int(iso.week)), []).append(d)
            for w_idx, w_days in enumerate(by_week.values()):
                w_end = w_days[-1]
                base_w = 170.0 + (mo - 2) * 2.0 + w_idx * 1.0
                for sess, sh, sm, eh, em, vol_w in (
                    ("pre", 4, 0, 9, 30, 75_000.0),
                    ("rth", 9, 30, 16, 0, 1_500_000.0),
                ):
                    week_rows.append(
                        _summary_row(
                            symbol="AAPL", day=w_end, session=sess,
                            start_h=sh, start_m=sm, end_h=eh, end_m=em,
                            o=base_w, h=base_w + 3.0, l=base_w - 1.5, c=base_w + 1.8,
                            vol=vol_w, trades=18_000, bars=390 * len(w_days),
                        )
                    )
            month_rows.append(
                _summary_row(
                    symbol="AAPL", day=days[-1], session="rth",
                    start_h=9, start_m=30, end_h=16, end_m=0,
                    o=170.0 + (mo - 2) * 2.0, h=178.0, l=168.5, c=175.0 + (mo - 2) * 2.0,
                    vol=6_000_000.0, trades=85_000, bars=390 * len(days),
                )
            )

        key = f"{yr:04d}-{mo:02d}.parquet"
        ny_batches: list[tuple[str, list[dict[str, object]]]] = [
            ("1Day", day_rows),
            ("1Hour", hour_rows),
        ]
        if min5_rows:
            ny_batches.append(("5Min", min5_rows))
        if sec5_rows:
            ny_batches.append(("5Sec", sec5_rows))
        if week_rows:
            ny_batches.append(("1Week", week_rows))
        if month_rows:
            ny_batches.append(("1Month", month_rows))

        for tf, rows in ny_batches:
            out_path = summary_dir / "new_york" / tf / key
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA),
                out_path,
            )

        if tokyo_day_rows:
            for tf, rows in (("1Day", tokyo_day_rows), ("1Hour", tokyo_hour_rows)):
                out_path = summary_dir / "tokyo" / tf / key
                out_path.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(
                    pa.Table.from_pylist(rows, schema=BAR_SUMMARY_ARROW_SCHEMA),
                    out_path,
                )


def cmd_seed(data_dir: Path) -> dict[str, str]:
    catalog_dir = data_dir / "catalog"
    events_dir = data_dir / "events"
    summary_dir = data_dir / "summary"
    _seed_catalog(catalog_dir)
    _seed_events(events_dir)
    _seed_summary(summary_dir)
    return {
        "data_dir": str(data_dir),
        "catalog_dir": str(catalog_dir),
        "events_dir": str(events_dir),
        "summary_dir": str(summary_dir),
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _git_rev() -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _check_http_routes(base_url: str, timeout_s: float = 2.0) -> tuple[bool, str]:
    for route in (
        "/",
        "/summary",
        "/studio/indicators",
        "/studio/signals",
        "/studio/presets",
        "/runs",
        "/results",
        "/parquet",
    ):
        url = f"{base_url}{route}"
        try:
            with urllib.request.urlopen(url, timeout=timeout_s) as resp:
                status = getattr(resp, "status", 0)
                body = resp.read().decode("utf-8", errors="replace")
                if status != 200 or "nicegui" not in body.lower():
                    return False, f"{route} returned status={status} without NiceGUI shell"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return False, f"{route} unreachable: {exc}"
    return True, "ok"


def _pid_is_launch_gui(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "command="],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return "launch_gui.py" in out or "cli.main" in out
    except (OSError, subprocess.SubprocessError):
        return False


def cmd_launch(
    run_dir: Path,
    port: int | None,
    data_dir: Path | None,
    wait_seconds: float,
) -> dict[str, object]:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "evidence").mkdir(parents=True, exist_ok=True)

    seeded_owned = data_dir is None
    if data_dir is None:
        data_dir = run_dir / "data"
        paths = cmd_seed(data_dir)
        catalog_dir = Path(paths["catalog_dir"])
        events_dir = Path(paths["events_dir"])
        summary_dir = Path(paths["summary_dir"])
    else:
        catalog_dir = data_dir / "catalog"
        events_dir = data_dir / "events"
        summary_dir = data_dir / "summary"

    chosen_port = port if port is not None else _find_free_port()
    base_url = f"http://127.0.0.1:{chosen_port}"
    log_path = run_dir / "server.log"

    venv_python = REPO_ROOT / ".venv" / "bin" / "python"
    python_bin = venv_python if venv_python.is_file() else Path(sys.executable)
    cmd = [
        str(python_bin),
        "-m",
        "cli.main",
        "gui",
        "--catalog",
        str(catalog_dir),
        "--events-dir",
        str(events_dir),
        "--summary-dir",
        str(summary_dir),
        "--host",
        "127.0.0.1",
        "--port",
        str(chosen_port),
    ]
    with log_path.open("wb") as log_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=str(REPO_ROOT),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    deadline = time.monotonic() + wait_seconds
    ready = False
    last_reason = "timed out waiting for HTTP 200"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            last_reason = f"server exited early with code {proc.returncode}"
            break
        ok, reason = _check_http_routes(base_url, timeout_s=1.5)
        if ok:
            ready = True
            break
        last_reason = reason
        time.sleep(0.3)

    if not ready:
        try:
            os.kill(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        raise RuntimeError(f"GUI failed to become ready at {base_url}: {last_reason}")

    info: dict[str, object] = {
        "pid": proc.pid,
        "port": chosen_port,
        "url": base_url,
        "git_rev": _git_rev(),
        "data_dir": str(data_dir),
        "seeded_owned": seeded_owned,
        "catalog_dir": str(catalog_dir),
        "events_dir": str(events_dir),
        "summary_dir": str(summary_dir),
        "evidence_dir": str(run_dir / "evidence"),
        "log_path": str(log_path),
    }
    (run_dir / "instance.json").write_text(json.dumps(info, indent=2) + "\n")
    return info


def cmd_doctor(run_dir: Path) -> tuple[bool, dict[str, object]]:
    inst_file = run_dir / "instance.json"
    if not inst_file.is_file():
        return False, {"ok": False, "error": f"Missing {inst_file}"}
    info = json.loads(inst_file.read_text())
    pid = int(info["pid"])
    base_url = str(info["url"])
    expected_rev = _git_rev()

    checks: dict[str, object] = {
        "pid_alive_and_owned": _pid_is_launch_gui(pid),
        "git_rev_match": info.get("git_rev") == expected_rev,
        "expected_git_rev": expected_rev,
        "instance_git_rev": info.get("git_rev"),
        "catalog_exists": Path(str(info["catalog_dir"])).is_dir(),
        "events_exists": Path(str(info["events_dir"])).is_dir(),
        "summary_exists": Path(str(info["summary_dir"])).is_dir(),
    }
    routes_ok, routes_msg = _check_http_routes(base_url)
    checks["routes_ready"] = routes_ok
    checks["routes_detail"] = routes_msg
    all_ok = bool(
        checks["pid_alive_and_owned"]
        and checks["git_rev_match"]
        and checks["catalog_exists"]
        and checks["events_exists"]
        and checks["summary_exists"]
        and routes_ok
    )
    return all_ok, {"ok": all_ok, "url": base_url, "pid": pid, "checks": checks}


def cmd_cleanup(run_dir: Path) -> dict[str, object]:
    inst_file = run_dir / "instance.json"
    stopped_pid: int | None = None
    removed_data = False
    if inst_file.is_file():
        info = json.loads(inst_file.read_text())
        pid = int(info["pid"])
        if _pid_is_launch_gui(pid):
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and _pid_is_launch_gui(pid):
                time.sleep(0.1)
            if _pid_is_launch_gui(pid):
                os.kill(pid, signal.SIGKILL)
            stopped_pid = pid
        if info.get("seeded_owned"):
            data_path = Path(str(info["data_dir"]))
            if data_path.is_dir():
                shutil.rmtree(data_path)
                removed_data = True
        inst_file.unlink(missing_ok=True)
    evidence_dir = run_dir / "evidence"
    evidence_files = (
        sorted(p.name for p in evidence_dir.iterdir() if p.is_file())
        if evidence_dir.is_dir()
        else []
    )
    return {
        "stopped_pid": stopped_pid,
        "removed_scratch_data": removed_data,
        "evidence_dir": str(evidence_dir),
        "preserved_evidence_files": evidence_files,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Isolated verification harness for backtesting NiceGUI viewer."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seed = sub.add_parser("seed", help="Create deterministic fixture data.")
    p_seed.add_argument("--data-dir", type=Path, required=True)

    p_launch = sub.add_parser("launch", help="Seed (optional) and launch GUI server.")
    p_launch.add_argument("--run-dir", type=Path, required=True)
    p_launch.add_argument("--port", type=int, default=None)
    p_launch.add_argument("--data-dir", type=Path, default=None)
    p_launch.add_argument("--wait-seconds", type=float, default=20.0)

    p_doc = sub.add_parser("doctor", help="Read-only health check for a running instance.")
    p_doc.add_argument("--run-dir", type=Path, required=True)

    p_clean = sub.add_parser("cleanup", help="Stop PID and remove scratch data (keeps evidence).")
    p_clean.add_argument("--run-dir", type=Path, required=True)

    args = parser.parse_args()
    if args.cmd == "seed":
        print(json.dumps(cmd_seed(args.data_dir), indent=2))
        return 0
    if args.cmd == "launch":
        print(
            json.dumps(
                cmd_launch(args.run_dir, args.port, args.data_dir, args.wait_seconds),
                indent=2,
            )
        )
        return 0
    if args.cmd == "doctor":
        ok, payload = cmd_doctor(args.run_dir)
        print(json.dumps(payload, indent=2))
        return 0 if ok else 1
    if args.cmd == "cleanup":
        print(json.dumps(cmd_cleanup(args.run_dir), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
