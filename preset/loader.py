from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from preset.schemas import Preset
from schemas import NautilusConfig, VenueEnvConfig


def list_preset_names(presets_dir: Path) -> list[str]:
    """List available ``.toml`` preset names in ``presets_dir`` without reading them."""
    if not presets_dir.exists():
        return []
    return sorted(
        p.stem for p in presets_dir.glob("*.toml") if not p.name.startswith("_")
    )


def resolve_preset_path(name_or_path: str | Path, presets_dir: Path) -> Path:
    """Resolve a preset name or direct ``.toml`` file path."""
    candidate = Path(name_or_path)
    if candidate.is_file():
        return candidate

    stem = candidate.stem if candidate.suffix == ".toml" else str(name_or_path)
    in_dir = presets_dir / f"{stem}.toml"
    if in_dir.is_file():
        return in_dir

    available = list_preset_names(presets_dir)
    raise FileNotFoundError(
        f"Preset '{name_or_path}' not found at '{in_dir}'. "
        f"Available presets in '{presets_dir}': {available}"
    )


def _apply_env_defaults(
    raw: dict[str, Any],
    *,
    venue_defaults: VenueEnvConfig | None,
    nautilus_defaults: NautilusConfig | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(raw)

    if venue_defaults is not None:
        venue_base = venue_defaults.model_dump()
        venue_override = merged.get("venue_preset")
        if venue_override is None:
            merged["venue_preset"] = venue_base
        elif isinstance(venue_override, dict):
            merged["venue_preset"] = {**venue_base, **venue_override}

        trading_rule = merged.get("trading_rule_preset")
        if isinstance(trading_rule, dict):
            tr_copy = dict(trading_rule)
            tr_copy.setdefault("venue", venue_defaults.name)
            tr_copy.setdefault("currency", venue_defaults.base_currency)
            tr_copy.setdefault("balance", str(venue_defaults.starting_balances))
            merged["trading_rule_preset"] = tr_copy

    if nautilus_defaults is not None:
        catalog = merged.get("catalog_preset")
        if isinstance(catalog, dict):
            cat_copy = dict(catalog)
            cat_copy.setdefault("catalog_path", nautilus_defaults.catalog_path)
            merged["catalog_preset"] = cat_copy

    return merged


def load_preset(
    name_or_path: str | Path,
    *,
    presets_dir: Path,
    venue_defaults: VenueEnvConfig | None = None,
    nautilus_defaults: NautilusConfig | None = None,
) -> Preset:
    """Load and validate a single TOML preset on demand."""
    preset_path = resolve_preset_path(name_or_path, presets_dir)
    raw = tomllib.loads(preset_path.read_text(encoding="utf-8"))
    merged = _apply_env_defaults(
        raw,
        venue_defaults=venue_defaults,
        nautilus_defaults=nautilus_defaults,
    )
    return Preset.model_validate(merged)
