# Repository instructions

Follow [_agent/rules/repository-relative-paths.mdc](_agent/rules/repository-relative-paths.mdc)
when editing any code, configuration, notebook, or documentation in this repository.

- Use repository-relative paths; state when commands start in a repository subdirectory.
- Never embed a developer's drive, username, checkout directory, or WSL mount in source or examples.
- Resolve paths from the relevant source-file location at runtime when independence from the
  working directory is required. Do not replace runtime discovery with hardcoded absolute paths.
- Keep unavoidable container-internal paths, API routes, and URLs distinct from checkout paths.
- Clear saved notebook outputs before publishing; they can expose local paths or private data.
- Keep workshop documentation in `docs/<workshop-id>/`, with one folder per workshop.
  Keep runtime input Markdown (policies and persona profiles) with
  the workshop code or data that consumes it.

## Shared packages

- `packages/` holds shared libraries that any workshop may use, for example
  `packages/synthdata` (PII detection, placeholders, fake values, leakage gates).
- Packages are domain-free and offline by default. They hold no dataset or workshop knowledge:
  callers pass dictionaries and options. Optional dependencies are extras, imported lazily;
  model files download at setup only, never at runtime.
- Workshops consume a package as an optional path dependency, for example
  `privacy = ["synthdata[fake,presidio]"]` plus
  `[tool.uv.sources] synthdata = { path = "../../packages/synthdata", editable = true }`.
  The workshop's base install must keep working without the extra.
- Each package has its own `pyproject.toml`, `uv.lock`, README, and tests, run from its folder
  (for example `uv run --extra fake --extra presidio pytest -q` in `packages/synthdata`).
