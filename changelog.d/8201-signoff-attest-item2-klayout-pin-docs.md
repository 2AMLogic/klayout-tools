- **`klt signoff --attest 2` docs say which interpreter a declared check gets
  and how to pin `klayout` for it** (#8201, 2026-11-30): `docs/cli/signoff.md`'s
  "Item 2 declared checks" section now states that the tool venv's `bin` is
  stripped from `PATH` whenever klt runs in any virtualenv — including the
  repository's own `.venv` under `uv run`, where a bare `python3` falls
  through to the system interpreter — qualifies the absolute-interpreter-path
  advice (`checks[].argv` is recorded verbatim, so a committed absolute path
  fails `klt env-provenance lint-envelope` — and `scan` when under a home
  directory — and breaks `--attest 2 --check` elsewhere with `launch_failed`), and documents three
  portable recipes for pinning the engine a regeneration check runs under (a
  pinned project venv beside a separate tool env, a non-venv CI Python, or the
  exec-wrapper). `docs/json-contract.md` no longer claims
  `provenance.klayout_version` is the engine a declared command ran against.
  Docs only; no runtime, CLI flag, inventory-schema, envelope-field or
  `schema_version` change.
