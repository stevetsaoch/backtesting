# Repository Guidelines (`backtesting`)

Follow these rules across the entire repository. Directory-specific `AGENTS.md` files under `market_data/` and `gui/` add scoped guidance for those subsystems.

## 1. Environment & Tooling
- Use Python **3.13+** with the project virtual environment (`.venv`) managed by `uv`.
- Activate `.venv` or invoke tools through `.venv/bin/...` / `uv run ...` rather than system Python.
- Unified CLI entry point: `backtest` (`cli/main.py`) with subcommands `gui`, `run --preset <name> --mode quick|full|optimize (--new-run | --resume <id>) [--validate-only]`, and `data <startup|audit|transform|summary|repair>`.
- Self-contained v2 presets live under `preset/presets/*.toml` (`schema_version = 2`).
- Respect `pyrightconfig.json` (`venvPath: "."`, `venv: ".venv"`, `extraPaths: ["./sources/IBJts/source/pythonclient"]`).
- Use the configured `loguru` logger (`log_config.py`) instead of ad-hoc `print()` statements in application code.

## 2. Type Safety (`pyright`)
- Annotate all function/method parameters and return types explicitly across new and modified code.
- Avoid implicit `Any`; prefer `object`, generics, `Literal`, `TypedDict`, or `typing.Protocol` for structural interfaces instead of loose dicts.
- Narrow `Optional` / union values explicitly with guard clauses rather than unverified casts or `# type: ignore`.
- Keep changes clean under `pyright` for every touched file (`uv run pyright <paths>`).

## 3. Defensive Programming & Error Handling
- **No bare `except:`** — always catch specific exception types (e.g., `except (OSError, ValueError):`).
- **Never silently swallow errors** with empty `except` / `pass` blocks unless there is a clear, documented reason (e.g., optional config fallback). Log unexpected failures with context.
- **Fail fast at boundaries**: validate inputs, configs, and external payloads early before running core logic.
- **Resource management**: always use context managers (`with` / `async with`) for files, sockets, database connections, and cursors.
- **No mutable default arguments**: never use `[]`, `{}`, or mutable objects as default parameter values; use `None` or `Field(default_factory=...)`.
- Keep functions focused and cohesive; prefer small typed DTOs/config models over long parameter lists.

## 4. Pydantic V2 Conventions
- Define schemas, DTOs, and config models with `pydantic.BaseModel` (see `schemas.py`, `market_data/schemas.py`, `gui/models.py`, `gui/settings.py`).
- Use **V2 APIs only**: `model_validate()` / `model_validate_json()` and `model_dump()` / `model_dump_json()` (never legacy V1 `.parse_obj()`, `.dict()`, `.json()`).
- Use `Field(...)` for defaults, factories, descriptions, and numeric/string bounds.
- Use `@field_validator` for single-field normalization and `@model_validator(mode="after")` for cross-field invariants.
- Prefer `ConfigDict(frozen=True, extra="forbid")` on new value objects and strict external boundary schemas unless existing callers require `extra="ignore"` or mutability.

## 5. Testing & Verification (`unittest`)
- Test suites live under `tests/` and use Python's standard `unittest` framework.
- Run targeted tests for the area you changed (and expand if shared modules are affected):
  ```bash
  source .venv/bin/activate
  python -m unittest tests/backtesting/test_session_alignment.py tests/backtesting/test_mission_refactor.py tests/market_data/test_provider.py tests/market_data/test_startup.py tests/market_data/test_data_auditor.py tests/market_data/test_calendar_and_corporate_actions.py tests/market_data/test_asset_sync.py tests/market_data/test_catalog_transformer.py tests/gui/test_gui_core.py -v
  ```
- **For bug fixes**: add or update a regression test that reproduces the failure, confirm it fails before the fix (or without it), then verify it passes after the fix.
- **For new behavior**: cover happy paths, boundary conditions, and error paths with deterministic tests (avoid flaky sleeps or unmocked network/DB dependencies in unit tests).
- **Before finishing**: actually run the relevant tests and `pyright` on touched files, and report exact commands/results (including any checks you could not run). Never skip or weaken checks to make a run look green.

## 6. Debugging & Change Discipline
- Form a single clear hypothesis before editing when debugging; compare against working code paths and fix the root cause instead of patching symptoms.
- Keep edits minimal and scoped to the request; remove unused imports/variables introduced by your changes.
- Preserve existing public interfaces and repository conventions unless a change is explicitly requested.
