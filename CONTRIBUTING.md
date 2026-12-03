# Contributing

Bug reports, fixes, documentation improvements, and new features are welcome. Please open an [issue](https://github.com/crug80/idealclima-ha/issues/new/choose) first to discuss anything larger than a small fix.

## Repository Scope & Architecture

- The Home Assistant integration lives in `custom_components/idealclima/` and its test suite in `tests/`.
- Low-level Modbus protocol and register mapping are handled by the [`idealclima-modbus`](https://github.com/crug80/idealclima-modbus) library, using Home Assistant's shared [`modbus-connection`](https://github.com/home-assistant-libs/modbus-connection) infrastructure (`homeassistant.components.modbus.async_get_unit` / `async_get_temporary_unit`).
  - Register-level fixes or support for new Ideal Clima models should be implemented in `idealclima-modbus` first and documented in [`docs/modbus/`](docs/modbus/) ([Comfosplit IKARO HW](docs/modbus/ikaro-hw.md), [Radiantore SKUDO DC Inverter](docs/modbus/skudo-dc-inverter.md)).
  - Do not open raw TCP sockets or direct `pymodbus`/`tmodbus` clients in this integration.
- Additional domain invariants and guidelines (including for AI coding agents) are documented in [`AGENTS.md`](AGENTS.md).

## Development Setup

You need **Python 3.14+** and [`uv`](https://docs.astral.sh/uv/). Install the locked development environment with:

```bash
uv sync --locked
```

## Tests, Linting & Type Checking

Run the full verification suite before opening a pull request:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy custom_components tests
```

All contributions must satisfy:

- **100% test coverage** of `custom_components/idealclima` (enforced via `--cov-fail-under=100` in `pyproject.toml`).
- **Strict typing** (`mypy` `strict = true`, `@override` on overridden methods).
- **Clean Ruff lint and formatting** (`E`, `F`, `I`, `UP`, `B`, `SIM`, `ASYNC`, `RUF`).

## Translations & Manifest Rules

- Keep `custom_components/idealclima/strings.json`, `custom_components/idealclima/translations/en.json`, and `custom_components/idealclima/translations/it.json` synchronized whenever adding, renaming, or removing keys.
- In `translations/*.json`, always write every string in full (expand `[%key:...%]` references), because Home Assistant custom integrations do not expand key references at runtime.
- In `custom_components/idealclima/manifest.json`, keep keys sorted alphabetically after `domain` and `name`, and do **not** add a `quality_scale` key (reserved for `home-assistant/core`).

## Pull Requests

- Work on a feature branch and keep one logical change per pull request (put dependency updates in their own PR).
- CI runs `CI` (Ruff lint/format, Mypy strict, Pytest with 100% coverage) and `Validate` (`Hassfest validation` and `HACS validation`). All checks must pass before merging to `main`.
- Label pull requests appropriately so GitHub's auto-generated release notes (`.github/release.yml`) group changes cleanly:
  - `enhancement` for features and improvements;
  - `bug` for fixes;
  - `documentation` for documentation-only changes;
  - `dependencies` for dependency bumps;
  - `security` for security fixes.

## Release Process

Release tags use semantic versioning `X.Y.Z` without a `v` prefix (for example `1.0.0`).

1. Open a pull request updating `version` in `custom_components/idealclima/manifest.json` and `pyproject.toml` (plus `uv.lock` if dependencies changed), and merge it once CI passes.
2. On GitHub, draft a new **Release** targeting `main` and create tag `X.Y.Z`.
3. Click **Generate release notes** and review/edit the summary if needed.
4. Publish the release (a bare Git tag is not enough for Home Assistant Marketplace / HACS).

Publishing a release automatically triggers `.github/workflows/release.yaml`, which packages `custom_components/idealclima/` into `idealclima.zip` and uploads it as a release asset.

## License

By contributing to this repository, you agree that your contributions will be licensed under the [MIT License](LICENSE).
