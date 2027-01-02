"""TOML serialization, loading, and integrity validation for v2 ``PresetSpec``."""

from __future__ import annotations

import datetime
import enum
import json
import math
import os
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import indicator.builtins  # noqa: F401 - register Nautilus built-in plugins
from indicator.contract import IndicatorPlugin
from indicator.plugins.registry import get_indicator_plugin
from indicator.runtime import IndicatorRuntimeHub
from preset.schemas import PresetSpec
from trading_signal.contract import SignalPlugin
from trading_signal.plugins.registry import get_signal_plugin
from watchlist.plugins import WatchlistFilterPlugin, get_watchlist_hook

DEFAULT_PRESETS_DIR = Path(__file__).resolve().parent / "presets"


def _to_toml_native(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        fval = float(value)
        return int(fval) if value == value.to_integral_value() else fval
    if isinstance(value, enum.Enum):
        return _to_toml_native(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value
    if isinstance(value, (int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [
            converted
            for item in value
            if (converted := _to_toml_native(item)) is not None
        ]
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for k, v in value.items():
            converted = _to_toml_native(v)
            if converted is not None:
                out[str(k)] = converted
        return out
    return str(value)


def _format_toml_key(key: str) -> str:
    if key and all(ch.isalnum() or ch in "_-" for ch in key):
        return key
    return json.dumps(key)


def _format_toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, datetime.time):
        return value.isoformat()
    if isinstance(value, list):
        inner = ", ".join(_format_toml_value(item) for item in value)
        return f"[{inner}]"
    if isinstance(value, dict):
        pairs = ", ".join(
            f"{_format_toml_key(str(k))} = {_format_toml_value(v)}"
            for k, v in value.items()
        )
        return f"{{ {pairs} }}"
    return json.dumps(str(value))


def _dump_toml_stdlib(data: Mapping[str, object]) -> str:
    lines: list[str] = []

    def _emit_table(prefix: list[str], table: Mapping[str, object]) -> None:
        scalars: list[tuple[str, object]] = []
        subtables: list[tuple[str, Mapping[str, object]]] = []
        table_arrays: list[tuple[str, list[Mapping[str, object]]]] = []

        for k, v in table.items():
            if isinstance(v, Mapping):
                subtables.append((k, v))
            elif (
                isinstance(v, list)
                and v
                and all(isinstance(item, Mapping) for item in v)
            ):
                table_arrays.append((k, [item for item in v if isinstance(item, Mapping)]))
            else:
                scalars.append((k, v))

        if prefix:
            header = ".".join(_format_toml_key(p) for p in prefix)
            lines.append(f"[{header}]")
        for k, v in scalars:
            lines.append(f"{_format_toml_key(k)} = {_format_toml_value(v)}")
        if scalars or prefix:
            lines.append("")

        for k, sub in subtables:
            _emit_table([*prefix, k], sub)
        for k, arr in table_arrays:
            header = ".".join(_format_toml_key(p) for p in [*prefix, k])
            for item in arr:
                lines.append(f"[[{header}]]")
                for ik, iv in item.items():
                    if isinstance(iv, Mapping):
                        lines.append(
                            f"{_format_toml_key(ik)} = {_format_toml_value(iv)}"
                        )
                    else:
                        lines.append(
                            f"{_format_toml_key(ik)} = {_format_toml_value(iv)}"
                        )
                lines.append("")

    _emit_table([], data)
    return "\n".join(lines).rstrip() + "\n"


def dump_preset_toml(spec: PresetSpec) -> str:
    """Serialize a v2 ``PresetSpec`` to TOML with native unquoted numbers."""
    raw = spec.model_dump(mode="python")
    native = _to_toml_native(raw)
    assert isinstance(native, dict)
    try:
        import tomli_w  # type: ignore[import-not-found]

        return str(tomli_w.dumps(native))
    except ImportError:
        return _dump_toml_stdlib(native)


def save_preset_spec(spec: PresetSpec, target_path: Path) -> Path:
    """Atomically write ``spec`` as TOML to ``target_path``."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    content = dump_preset_toml(spec)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
        os.replace(tmp_path, target_path)
        tmp_path = None
    except OSError:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


def _resolve_spec_path(name_or_path: str | Path, presets_dir: Path) -> Path:
    candidate = Path(name_or_path)
    if candidate.is_file():
        return candidate
    stem = candidate.stem if candidate.suffix == ".toml" else str(name_or_path)
    in_dir = presets_dir / f"{stem}.toml"
    if in_dir.is_file():
        return in_dir
    raise FileNotFoundError(f"PresetSpec '{name_or_path}' not found at '{in_dir}'.")


def load_preset_spec(
    name_or_path: str | Path,
    *,
    presets_dir: Path | None = None,
) -> PresetSpec:
    """Load and strictly validate a v2 TOML ``PresetSpec``."""
    resolved = _resolve_spec_path(name_or_path, presets_dir or DEFAULT_PRESETS_DIR)
    raw: dict[str, Any] = tomllib.loads(resolved.read_text(encoding="utf-8"))
    return PresetSpec.model_validate(raw)


def validate_preset_integrity(
    spec: PresetSpec,
    *,
    indicator_lookup: Callable[[str], IndicatorPlugin[Any]] | None = None,
    signal_lookup: Callable[[str], SignalPlugin[Any]] | None = None,
    hook_lookup: Callable[[str], WatchlistFilterPlugin] | None = None,
) -> None:
    """Fail fast on broken plugin references, slots, watchlist columns, or scoring keys."""
    ind_lookup = indicator_lookup or get_indicator_plugin
    sig_lookup = signal_lookup or get_signal_plugin
    wl_hook_lookup = hook_lookup or get_watchlist_hook

    errors: list[str] = []
    output_keys: set[str] = set()
    try:
        hub = IndicatorRuntimeHub(
            spec.indicators,
            market_tz=ZoneInfo(spec.market_timezone),
            plugin_lookup=ind_lookup,
        )
        output_keys = set(hub.output_keys)
    except Exception as exc:  # noqa: BLE001 - aggregate all integrity diagnostics
        errors.append(f"indicators: {exc}")

    for rule in spec.watchlist.rules:
        if rule.column not in output_keys:
            errors.append(
                f"watchlist rule references unknown indicator output {rule.column!r} "
                f"(available: {sorted(output_keys)})."
            )
    if spec.watchlist.custom_hook is not None:
        try:
            wl_hook_lookup(spec.watchlist.custom_hook)
        except KeyError as exc:
            errors.append(
                f"watchlist custom_hook {spec.watchlist.custom_hook!r} not found: {exc}"
            )

    valid_factors: set[str] = set()
    has_entry_signal = False
    for binding in spec.signals:
        try:
            plugin = sig_lookup(binding.plugin_name)
        except KeyError:
            errors.append(
                f"signal {binding.id!r} references unknown plugin {binding.plugin_name!r}."
            )
            continue
        try:
            plugin.params_model.model_validate(binding.params)
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"signal {binding.id!r} ({binding.plugin_name!r}) invalid params: {exc}"
            )
        effective_role = binding.role_override or plugin.role
        if effective_role in {"entry", "both"}:
            has_entry_signal = True
        for factor_name in plugin.factor_names:
            valid_factors.add(f"{binding.id}.{factor_name}")

    if not has_entry_signal:
        errors.append("signals: at least one entry (or both) signal is required.")

    for wkey in spec.scoring.weights:
        if wkey not in valid_factors:
            errors.append(
                f"scoring.weights references unknown factor {wkey!r} "
                f"(available: {sorted(valid_factors)})."
            )
    for skey in spec.scoring.weight_sweeps:
        if skey not in valid_factors:
            errors.append(
                f"scoring.weight_sweeps references unknown factor {skey!r} "
                f"(available: {sorted(valid_factors)})."
            )

    if errors:
        raise ValueError(
            "PresetSpec integrity validation failed:\n  - " + "\n  - ".join(errors)
        )


__all__ = [
    "DEFAULT_PRESETS_DIR",
    "dump_preset_toml",
    "load_preset_spec",
    "save_preset_spec",
    "validate_preset_integrity",
]
