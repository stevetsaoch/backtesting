"""Catalog bar-type discovery and symbol filtering with in-memory caching."""

import re
from pathlib import Path

from gui.models import BarTypeRef

BAR_TYPE_PATTERN = re.compile(
    r"^(?P<instrument_id>.+)-(?P<step>\d+)-(?P<unit>MINUTE|HOUR|DAY)-LAST-EXTERNAL$"
)

_UNIT_ORDER = {"MINUTE": 0, "HOUR": 1, "DAY": 2}
_BAR_TYPES_CACHE: dict[Path, list[BarTypeRef]] = {}


def clear_bar_types_cache() -> None:
    """Clear the cached catalog bar-type index."""
    _BAR_TYPES_CACHE.clear()


def parse_instrument_symbol(instrument_id: str) -> tuple[str, str]:
    """Split an instrument ID on the LAST dot (e.g. 'AAC.U.SIM' -> ('AAC.U', 'SIM'))."""
    if "." not in instrument_id:
        return instrument_id, ""
    symbol, venue = instrument_id.rsplit(".", 1)
    return symbol, venue


def list_bar_types(
    catalog_path: str | Path,
    force_refresh: bool = False,
) -> list[BarTypeRef]:
    """Scan `<catalog_path>/data/bar/` and return parsed BarTypeRef entries (cached)."""
    resolved = Path(catalog_path).expanduser().resolve()
    if not force_refresh and resolved in _BAR_TYPES_CACHE:
        return _BAR_TYPES_CACHE[resolved]

    bar_dir = resolved / "data" / "bar"
    if not bar_dir.is_dir():
        return []

    refs: list[BarTypeRef] = []
    for entry in bar_dir.iterdir():
        if not entry.is_dir():
            continue
        match = BAR_TYPE_PATTERN.match(entry.name)
        if not match:
            continue
        instrument_id = match.group("instrument_id")
        step = int(match.group("step"))
        unit = match.group("unit")
        symbol, venue = parse_instrument_symbol(instrument_id)
        refs.append(
            BarTypeRef(
                bar_type_str=entry.name,
                instrument_id=instrument_id,
                symbol=symbol,
                venue=venue,
                step=step,
                unit=unit,
            )
        )

    refs.sort(
        key=lambda r: (
            r.symbol,
            r.venue,
            _UNIT_ORDER.get(r.unit, 99),
            r.step,
        )
    )
    _BAR_TYPES_CACHE[resolved] = refs
    return refs


def filter_symbols(bar_types: list[BarTypeRef], query: str = "") -> list[str]:
    """Return sorted unique instrument_ids matching the case-insensitive query."""
    q = query.strip().lower()
    seen: set[str] = set()
    for ref in bar_types:
        if not q or q in ref.instrument_id.lower() or q in ref.symbol.lower():
            seen.add(ref.instrument_id)
    return sorted(seen)
