- **`klt signoff --attest` docs no longer say a bare `python3` resolves to
  "the repo's interpreter"** (#8214, 2026-11-30): `docs/json-contract.md`'s
  "Declared commands see the caller's `PATH`" bullet now says the stripped venv
  `bin` leaves a bare `python3` as whatever comes first on the remaining
  `PATH` — never klt's own interpreter, and the system one when klt sits in
  the repository's own `.venv` — and points at `docs/cli/signoff.md` instead of
  restating it. The `provenance.klayout_version` sentences in
  `docs/json-contract.md` and `docs/cli/signoff.md` no longer treat an
  unchanged or non-venv `PATH` as making the declared `python3` klt's
  interpreter or the recorded engine the one that wrote the bytes. Docs only;
  no runtime, CLI flag, inventory-schema, envelope-field or `schema_version`
  change.
