"""Canonical IANA timezone <-> human-readable folder slug normalization."""

from __future__ import annotations

from dataclasses import dataclass
import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

DEFAULT_MARKET_TIMEZONE = "America/New_York"
DEFAULT_TIMEZONE_SLUG = "new_york"


@dataclass(frozen=True)
class MarketTimezoneInfo:
    """Resolved canonical IANA timezone metadata and filesystem-safe folder slug."""

    iana_name: str
    slug: str
    display_label: str


CURATED_TIMEZONES: tuple[MarketTimezoneInfo, ...] = (
    MarketTimezoneInfo(
        iana_name="America/New_York",
        slug="new_york",
        display_label="New York (America/New_York)",
    ),
    MarketTimezoneInfo(
        iana_name="Asia/Tokyo",
        slug="tokyo",
        display_label="Tokyo (Asia/Tokyo)",
    ),
    MarketTimezoneInfo(
        iana_name="Asia/Taipei",
        slug="taipei",
        display_label="Taipei (Asia/Taipei)",
    ),
    MarketTimezoneInfo(
        iana_name="Asia/Hong_Kong",
        slug="hong_kong",
        display_label="Hong Kong (Asia/Hong_Kong)",
    ),
    MarketTimezoneInfo(
        iana_name="Europe/London",
        slug="london",
        display_label="London (Europe/London)",
    ),
    MarketTimezoneInfo(
        iana_name="UTC",
        slug="utc",
        display_label="UTC",
    ),
)

_CURATED_BY_IANA: dict[str, MarketTimezoneInfo] = {
    info.iana_name: info for info in CURATED_TIMEZONES
}
_CURATED_BY_SLUG: dict[str, MarketTimezoneInfo] = {
    info.slug: info for info in CURATED_TIMEZONES
}

_TIMEZONE_ALIASES: dict[str, str] = {
    # New York / US Eastern
    "new_york": "America/New_York",
    "et": "America/New_York",
    "us_eastern": "America/New_York",
    "ny": "America/New_York",
    "america/new_york": "America/New_York",
    # Tokyo / Japan
    "tokyo": "Asia/Tokyo",
    "jst": "Asia/Tokyo",
    "jp": "Asia/Tokyo",
    "asia/tokyo": "Asia/Tokyo",
    # Taipei / Taiwan
    "taipei": "Asia/Taipei",
    "tpe": "Asia/Taipei",
    "tw": "Asia/Taipei",
    "asia/taipei": "Asia/Taipei",
    # Hong Kong
    "hong_kong": "Asia/Hong_Kong",
    "hkt": "Asia/Hong_Kong",
    "hk": "Asia/Hong_Kong",
    "asia/hong_kong": "Asia/Hong_Kong",
    # London / UK
    "london": "Europe/London",
    "uk": "Europe/London",
    "lon": "Europe/London",
    "europe/london": "Europe/London",
    # UTC
    "utc": "UTC",
    "gmt": "UTC",
    "z": "UTC",
    "etc/utc": "UTC",
}


@lru_cache(maxsize=1)
def _iana_lower_lookup() -> dict[str, str]:
    lookup = {tz.lower(): tz for tz in available_timezones()}
    lookup["utc"] = "UTC"
    return lookup


def _validate_zoneinfo(iana_name: str) -> str:
    try:
        ZoneInfo(iana_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        curated_str = ", ".join(info.slug for info in CURATED_TIMEZONES)
        raise ValueError(
            f"Invalid market timezone {iana_name!r}. Provide a valid IANA timezone "
            f"(e.g. 'America/New_York', 'Asia/Tokyo') or curated slug ({curated_str})."
        ) from exc
    return iana_name


def _derive_fallback_slug(iana_name: str) -> str:
    slug = iana_name.replace("/", "__").lower()
    if not slug or ".." in slug or "/" in slug or "\\" in slug or any(ch.isspace() for ch in slug):
        raise ValueError(f"Cannot derive safe folder slug for timezone {iana_name!r}.")
    return slug


def _derive_fallback_display_label(iana_name: str) -> str:
    city = iana_name.rsplit("/", 1)[-1].replace("_", " ")
    if city == iana_name:
        return iana_name
    return f"{city} ({iana_name})"


def normalize_market_timezone(value: str) -> str:
    """Normalize a curated slug, alias, or valid IANA name to a canonical IANA timezone."""
    if not isinstance(value, str):
        raise ValueError(
            f"Expected string for market timezone, got {type(value).__name__}."
        )
    cleaned = value.strip()
    if not cleaned:
        curated_str = ", ".join(info.slug for info in CURATED_TIMEZONES)
        raise ValueError(
            f"Market timezone must not be empty. Provide a valid IANA timezone or curated slug ({curated_str})."
        )

    lower = cleaned.lower()
    aliased = _TIMEZONE_ALIASES.get(lower)
    if aliased is not None:
        return _validate_zoneinfo(aliased)

    canonical_iana = _iana_lower_lookup().get(lower)
    if canonical_iana is not None:
        return _validate_zoneinfo(canonical_iana)

    # Support reversible fallback slugs (e.g. 'america__chicago' -> 'America/Chicago')
    if "__" in lower and "/" not in lower:
        reconstructed = lower.replace("__", "/")
        aliased_reconstructed = _TIMEZONE_ALIASES.get(reconstructed)
        if aliased_reconstructed is not None:
            return _validate_zoneinfo(aliased_reconstructed)
        canonical_reconstructed = _iana_lower_lookup().get(reconstructed)
        if canonical_reconstructed is not None:
            return _validate_zoneinfo(canonical_reconstructed)

    return _validate_zoneinfo(cleaned)


def timezone_to_slug(tz: str) -> str:
    """Convert an IANA timezone or alias to its canonical filesystem-safe folder slug."""
    canonical = normalize_market_timezone(tz)
    curated = _CURATED_BY_IANA.get(canonical)
    if curated is not None:
        return curated.slug
    return _derive_fallback_slug(canonical)


def slug_to_timezone(slug: str) -> str:
    """Convert a folder slug (curated or derived) back to its canonical IANA timezone."""
    if not isinstance(slug, str):
        raise ValueError(
            f"Expected string for timezone slug, got {type(slug).__name__}."
        )
    cleaned = slug.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        curated_str = ", ".join(info.slug for info in CURATED_TIMEZONES)
        raise ValueError(
            f"Invalid timezone slug {slug!r}. Expected a curated slug ({curated_str}) "
            "or a derived slug like 'america__chicago'."
        )

    lower = cleaned.lower()
    curated = _CURATED_BY_SLUG.get(lower)
    if curated is not None:
        return curated.iana_name

    reconstructed = lower.replace("__", "/")
    aliased = _TIMEZONE_ALIASES.get(reconstructed)
    if aliased is not None:
        return _validate_zoneinfo(aliased)

    canonical_iana = _iana_lower_lookup().get(reconstructed)
    if canonical_iana is not None:
        return _validate_zoneinfo(canonical_iana)

    curated_str = ", ".join(info.slug for info in CURATED_TIMEZONES)
    raise ValueError(
        f"Unknown timezone slug {slug!r}. Expected a curated slug ({curated_str}) "
        "or a derived IANA slug like 'america__chicago'."
    )


def timezone_display_label(tz: str) -> str:
    """Return a human-readable display label for an IANA timezone or alias."""
    return resolve_market_timezone(tz).display_label


def resolve_market_timezone(value: str) -> MarketTimezoneInfo:
    """Resolve any curated slug, alias, or IANA timezone to ``MarketTimezoneInfo``."""
    canonical = normalize_market_timezone(value)
    curated = _CURATED_BY_IANA.get(canonical)
    if curated is not None:
        return curated
    return MarketTimezoneInfo(
        iana_name=canonical,
        slug=_derive_fallback_slug(canonical),
        display_label=_derive_fallback_display_label(canonical),
    )


def local_datetime_to_naive_utc(
    d: datetime.date,
    t: datetime.time,
    timezone: str = DEFAULT_MARKET_TIMEZONE,
) -> datetime.datetime:
    """Convert a market-local wall-clock ``(date, time)`` in ``timezone`` to naive UTC (DST-aware)."""
    tz = ZoneInfo(normalize_market_timezone(timezone))
    local_dt = datetime.datetime.combine(d, t, tzinfo=tz)
    return local_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
