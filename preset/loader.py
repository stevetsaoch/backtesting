from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from market_data.summary.screener_models import ScreenerFilterSpec
from market_data.summary.screeners.registry import get_screener
from preset.schemas import Preset, UniversePreFilterConfig
from schemas import NautilusConfig, VenueEnvConfig

_SCREENER_SPEC_FIELDS: frozenset[str] = frozenset(ScreenerFilterSpec.model_fields.keys())
_PREFILTER_META_FIELDS: frozenset[str] = frozenset(
    UniversePreFilterConfig.model_fields.keys()
)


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


def load_prefilter_spec_json(
    json_path: str | Path,
    *,
    relative_to: Path | None = None,
) -> tuple[Path, ScreenerFilterSpec]:
    """Load and validate an exported ``/summary`` Screener JSON spec file."""
    raw_path = Path(json_path)
    candidates: list[Path] = []
    if raw_path.is_absolute():
        candidates.append(raw_path)
    else:
        if relative_to is not None:
            candidates.append(relative_to / raw_path)
        candidates.append(Path.cwd() / raw_path)
        candidates.append(Path(__file__).resolve().parent.parent / raw_path)

    resolved: Path | None = None
    for cand in candidates:
        if cand.is_file():
            resolved = cand.resolve()
            break

    if resolved is None:
        searched = ", ".join(str(c) for c in candidates)
        raise FileNotFoundError(
            f"Pre-filter spec JSON '{json_path}' not found (searched: {searched})."
        )

    spec = ScreenerFilterSpec.model_validate_json(resolved.read_text(encoding="utf-8"))
    return resolved, spec


def validate_prefilter_screener_name(screener_name: str | None) -> None:
    """Fail fast when a configured custom screener name is not registered."""
    if screener_name is None:
        return
    try:
        get_screener(screener_name)
    except KeyError as exc:
        raise ValueError(str(exc)) from exc


def _resolve_default_summary_dir(explicit_default: Path | None) -> Path | None:
    if explicit_default is not None:
        return explicit_default
    try:
        from config import MARKET_DATA_CONFIG

        return MARKET_DATA_CONFIG.resolved_summary_directory
    except (FileNotFoundError, OSError, KeyError, ValueError):
        return None


def _normalize_universe_section(
    raw_universe: Any,
    *,
    preset_path: Path,
    summary_dir_default: Path | None,
) -> Any:
    if not isinstance(raw_universe, dict):
        return raw_universe
    raw_pf = raw_universe.get("prefilter")
    if not isinstance(raw_pf, dict):
        return raw_universe

    pf_in: dict[str, Any] = dict(raw_pf)
    base_spec_data: dict[str, Any] = {}
    resolved_json_path: Path | None = None

    raw_json_path = pf_in.pop("spec_json_path", None)
    if raw_json_path is not None:
        resolved_json_path, loaded_spec = load_prefilter_spec_json(
            raw_json_path,
            relative_to=preset_path.parent,
        )
        base_spec_data = loaded_spec.model_dump()

    nested_spec = pf_in.pop("spec", None)
    if isinstance(nested_spec, dict):
        base_spec_data.update(nested_spec)

    # Allow inline ScreenerFilterSpec fields directly under [universe.prefilter]
    inline_spec_overrides: dict[str, Any] = {}
    for key in list(pf_in.keys()):
        if key in _SCREENER_SPEC_FIELDS and key not in _PREFILTER_META_FIELDS:
            inline_spec_overrides[key] = pf_in.pop(key)

    base_spec_data.update(inline_spec_overrides)

    inline_screener = pf_in.get("screener")
    inline_params = pf_in.get("screener_params")
    if inline_screener is not None:
        base_spec_data["screener_name"] = inline_screener
    elif "screener_name" in base_spec_data:
        pf_in["screener"] = base_spec_data["screener_name"]

    merged_params: dict[str, Any] = {}
    if isinstance(base_spec_data.get("screener_params"), dict):
        merged_params.update(base_spec_data["screener_params"])
    if isinstance(inline_params, dict):
        merged_params.update(inline_params)
    base_spec_data["screener_params"] = merged_params
    pf_in["screener_params"] = merged_params

    spec = ScreenerFilterSpec.model_validate(base_spec_data)
    pf_in["spec"] = spec
    if resolved_json_path is not None:
        pf_in["spec_json_path"] = resolved_json_path

    if pf_in.get("summary_dir") is None:
        default_dir = _resolve_default_summary_dir(summary_dir_default)
        if default_dir is not None:
            pf_in["summary_dir"] = default_dir

    validated_pf = UniversePreFilterConfig.model_validate(pf_in)
    if validated_pf.enabled:
        validate_prefilter_screener_name(validated_pf.screener)

    return {**raw_universe, "prefilter": validated_pf}


def _apply_env_defaults(
    raw: dict[str, Any],
    *,
    venue_defaults: VenueEnvConfig | None,
    nautilus_defaults: NautilusConfig | None,
    preset_path: Path | None = None,
    summary_dir_default: Path | None = None,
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

    if "universe" in merged and preset_path is not None:
        merged["universe"] = _normalize_universe_section(
            merged["universe"],
            preset_path=preset_path,
            summary_dir_default=summary_dir_default,
        )

    return merged


def load_preset(
    name_or_path: str | Path,
    *,
    presets_dir: Path,
    venue_defaults: VenueEnvConfig | None = None,
    nautilus_defaults: NautilusConfig | None = None,
    summary_dir_default: Path | None = None,
) -> Preset:
    """Load and validate a single TOML preset on demand."""
    preset_path = resolve_preset_path(name_or_path, presets_dir)
    raw = tomllib.loads(preset_path.read_text(encoding="utf-8"))
    merged = _apply_env_defaults(
        raw,
        venue_defaults=venue_defaults,
        nautilus_defaults=nautilus_defaults,
        preset_path=preset_path,
        summary_dir_default=summary_dir_default,
    )
    return Preset.model_validate(merged)


# V2 PresetSpec compatibility shims (canonical API lives in preset/io.py)
from preset.io import (  # noqa: E402
    DEFAULT_PRESETS_DIR,
    dump_preset_toml,
    load_preset_spec,
    save_preset_spec,
    validate_preset_integrity,
)

__all__ = [
    "DEFAULT_PRESETS_DIR",
    "dump_preset_toml",
    "list_preset_names",
    "load_prefilter_spec_json",
    "load_preset",
    "load_preset_spec",
    "resolve_preset_path",
    "save_preset_spec",
    "validate_prefilter_screener_name",
    "validate_preset_integrity",
]
