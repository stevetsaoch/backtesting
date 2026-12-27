from __future__ import annotations

import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger
from nautilus_trader.model import Bar, BarType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from market_data.provider.universe import VALID_CATALOG_STATUSES, iter_year_months
from market_data.schemas import NautilusBarIndexRecord
from market_data.transformer.transformer import (
    dt_to_epoch_ns,
    parse_catalog_interval_ns,
)

_FIXED_POINT_SCALE = 1e16
_TWO_POW_64 = 18446744073709551616.0  # 2**64
_READ_COLS = ["ts_event", "ts_init", "open", "high", "low", "close", "volume"]


class NautilusIndexChecker(Protocol):
    def get_by_symbols(
        self,
        symbols: Sequence[str],
        bar_type_suffix: str | None = None,
    ) -> dict[tuple[str, str, int, int], NautilusBarIndexRecord]: ...


class CatalogCoverageError(RuntimeError):
    """Raised when strict coverage verification detects missing or failed catalog months."""


@dataclass(frozen=True)
class CatalogLoadResult:
    catalog: ParquetDataCatalog
    instruments: list[Instrument]
    bars: list[Bar]
    missing_months: list[tuple[str, str, int, int]]


def _decode_fixed128_column(col: pa.Array | pa.ChunkedArray, *, signed: bool) -> np.ndarray:
    """Vectorized decode of Nautilus fixed_size_binary[16] little-endian fixed-point values."""
    arr = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    buf = arr.buffers()[1]
    if buf is None:
        return np.full(n, np.nan, dtype=np.float64)

    raw_u64 = np.frombuffer(
        buf, dtype=np.uint64, offset=arr.offset * 16, count=n * 2
    ).reshape(n, 2)
    low = raw_u64[:, 0].astype(np.float64)
    high_dtype = np.int64 if signed else np.uint64
    high = raw_u64[:, 1].view(high_dtype).astype(np.float64)
    result = (low + high * _TWO_POW_64) / _FIXED_POINT_SCALE
    result = np.ascontiguousarray(result, dtype=np.float64)
    result.setflags(write=True)
    return result


class CatalogBarLoader:
    """Fast Nautilus Parquet catalog loader with optional Postgres coverage checks.

    Uses filename interval pruning and vectorized 128-bit fixed-point decoding
    (matching ``gui/bar_loader.py``) to avoid slow full-directory scans inside
    ``ParquetDataCatalog.bars()``.
    """

    def __init__(
        self,
        catalog_path: Path | str,
        *,
        nautilus_index_repo: NautilusIndexChecker | None = None,
        strict_coverage: bool = False,
    ) -> None:
        self._catalog_path = Path(catalog_path)
        self._catalog = ParquetDataCatalog(path=self._catalog_path)
        self._nautilus_index_repo = nautilus_index_repo
        self._strict_coverage = strict_coverage

    @property
    def catalog_path(self) -> Path:
        return self._catalog_path

    @property
    def catalog(self) -> ParquetDataCatalog:
        return self._catalog

    def verify_coverage(
        self,
        bar_types: Sequence[BarType],
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> list[tuple[str, str, int, int]]:
        """Check ``nautilus_bar_index`` for missing/failed months.

        Returns list of ``(symbol, bar_type_str, year, month)`` gaps.
        Raises ``CatalogCoverageError`` if ``strict_coverage=True`` and gaps exist.
        """
        if self._nautilus_index_repo is None or not bar_types:
            return []

        months = iter_year_months(start, end)
        if not months:
            return []

        symbols = sorted({str(bt.instrument_id.symbol) for bt in bar_types})
        index_map = self._nautilus_index_repo.get_by_symbols(symbols)

        missing: list[tuple[str, str, int, int]] = []
        for bt in bar_types:
            sym = str(bt.instrument_id.symbol)
            bt_str = str(bt)
            for y, m in months:
                rec = index_map.get((sym, bt_str, y, m))
                if rec is None or rec.status not in VALID_CATALOG_STATUSES:
                    missing.append((sym, bt_str, y, m))

        if missing:
            preview = ", ".join(f"{s} {y:04d}-{m:02d}" for s, _, y, m in missing[:5])
            msg = (
                f"Catalog coverage missing/invalid for {len(missing)} month(s) "
                f"(e.g. {preview})"
            )
            if self._strict_coverage:
                raise CatalogCoverageError(msg)
            logger.warning(msg)

        return missing

    def load_bars_for_type(
        self,
        bar_type: BarType,
        instrument: Instrument,
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> list[Bar]:
        """Load Nautilus ``Bar`` objects for one ``bar_type`` inside ``[start, end]`` (UTC)."""
        bar_dir = self._catalog_path / "data" / "bar" / str(bar_type)
        if not bar_dir.is_dir():
            return []

        start_ns = dt_to_epoch_ns(start)
        end_ns = dt_to_epoch_ns(end)

        matching_files: list[Path] = []
        for path in sorted(bar_dir.glob("*.parquet")):
            interval = parse_catalog_interval_ns(path.name)
            if interval is not None:
                f_start, f_end = interval
                if f_end < start_ns or f_start > end_ns:
                    continue
            matching_files.append(path)

        if not matching_files:
            return []

        tables = [pq.read_table(p, columns=_READ_COLS) for p in matching_files]
        table = pa.concat_tables(tables) if len(tables) > 1 else tables[0]
        if table.num_rows == 0:
            return []

        ts_events = table["ts_event"].to_numpy(zero_copy_only=False)
        mask = (ts_events >= start_ns) & (ts_events <= end_ns)
        if not np.any(mask):
            return []
        if not np.all(mask):
            table = table.filter(pa.array(mask))
            ts_events = ts_events[mask]

        ts_inits = table["ts_init"].to_numpy(zero_copy_only=False)
        opens = _decode_fixed128_column(table["open"], signed=True)
        highs = _decode_fixed128_column(table["high"], signed=True)
        lows = _decode_fixed128_column(table["low"], signed=True)
        closes = _decode_fixed128_column(table["close"], signed=True)
        volumes = _decode_fixed128_column(table["volume"], signed=False)

        order = np.argsort(ts_events, kind="mergesort")
        if not np.all(order == np.arange(len(ts_events))):
            ts_events = ts_events[order]
            ts_inits = ts_inits[order]
            opens = opens[order]
            highs = highs[order]
            lows = lows[order]
            closes = closes[order]
            volumes = volumes[order]

        ts_events_u64 = np.ascontiguousarray(ts_events.astype(np.uint64, copy=True))
        ts_events_u64.setflags(write=True)
        ts_inits_u64 = np.ascontiguousarray(ts_inits.astype(np.uint64, copy=True))
        ts_inits_u64.setflags(write=True)

        return Bar.from_raw_arrays_to_list(
            bar_type=bar_type,
            price_prec=instrument.price_precision,
            size_prec=instrument.size_precision,
            opens=opens,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            ts_events=ts_events_u64,
            ts_inits=ts_inits_u64,
        )

    def load(
        self,
        *,
        instrument_ids: Sequence[str],
        bar_types_by_instrument: dict[InstrumentId, list[BarType]],
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> CatalogLoadResult:
        """Load instruments and sorted bars for all requested instrument/bar_type pairs."""
        instruments = list(
            self._catalog.instruments(instrument_ids=list(instrument_ids))
        )
        instrument_map: dict[InstrumentId, Instrument] = {
            ins.id: ins for ins in instruments
        }

        all_bar_types: list[BarType] = []
        for iid, bts in bar_types_by_instrument.items():
            if iid in instrument_map:
                all_bar_types.extend(bts)

        missing = self.verify_coverage(all_bar_types, start, end)

        all_bars: list[Bar] = []
        for iid, bts in bar_types_by_instrument.items():
            ins = instrument_map.get(iid)
            if ins is None:
                logger.warning("Instrument {} not found in catalog {}", iid, self._catalog_path)
                continue
            for bt in bts:
                all_bars.extend(self.load_bars_for_type(bt, ins, start, end))

        all_bars.sort(key=lambda b: b.ts_init)
        return CatalogLoadResult(
            catalog=self._catalog,
            instruments=instruments,
            bars=all_bars,
            missing_months=missing,
        )
