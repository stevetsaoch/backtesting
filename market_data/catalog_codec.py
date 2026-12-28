from __future__ import annotations

import re
from datetime import datetime, timezone

import numpy as np
import pyarrow as pa

FIXED_POINT_SCALE = 1e16
TWO_POW_64 = 18446744073709551616.0  # 2**64

_INTERVAL_RE = re.compile(
    r"^(?P<s_dt>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(?P<s_ns>\d{9})Z_"
    r"(?P<e_dt>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-(?P<e_ns>\d{9})Z\.parquet$"
)


def parse_iso_ns(dt_part: str, ns_part: str) -> int:
    dt = datetime.strptime(dt_part, "%Y-%m-%dT%H-%M-%S").replace(tzinfo=timezone.utc)
    return int(dt.timestamp()) * 1_000_000_000 + int(ns_part)


def parse_interval_filename(filename: str) -> tuple[int, int] | None:
    """Extract ``(start_ns, end_ns)`` UTC from a Nautilus catalog Parquet filename."""
    match = _INTERVAL_RE.match(filename)
    if not match:
        return None
    return (
        parse_iso_ns(match.group("s_dt"), match.group("s_ns")),
        parse_iso_ns(match.group("e_dt"), match.group("e_ns")),
    )


def decode_fixed128_column(
    col: pa.Array | pa.ChunkedArray, *, signed: bool
) -> np.ndarray:
    """Vectorized decode of Nautilus ``fixed_size_binary[16]`` little-endian values.

    Respects Arrow array offsets and null validity bitmaps.
    """
    arr = col.combine_chunks() if isinstance(col, pa.ChunkedArray) else col
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    if not (pa.types.is_fixed_size_binary(arr.type) and arr.type.byte_width == 16):
        raise TypeError(
            f"Expected fixed_size_binary[16] column, got {arr.type}"
        )

    buf = arr.buffers()[1]
    if buf is None:
        return np.full(n, np.nan, dtype=np.float64)

    raw_u64 = np.frombuffer(
        buf, dtype=np.uint64, offset=arr.offset * 16, count=n * 2
    ).reshape(n, 2)
    low = raw_u64[:, 0].astype(np.float64)
    high_dtype = np.int64 if signed else np.uint64
    high = raw_u64[:, 1].view(high_dtype).astype(np.float64)
    result = np.ascontiguousarray(
        (low + high * TWO_POW_64) / FIXED_POINT_SCALE, dtype=np.float64
    )
    result.setflags(write=True)

    if arr.null_count > 0:
        null_mask = arr.is_null().to_numpy(zero_copy_only=False)
        result[null_mask] = np.nan

    return result
