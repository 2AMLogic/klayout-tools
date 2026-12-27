- **`klt extract --deck-file <deck.py>` and `klt lvs --deck-file <deck.py>`
  run a user-supplied deck on the pip engine** (#11060). Under
  `--engine klayout` the file is a deck module: a Python file defining
  `EXTRACTION_DECK`, an `ExtractionDeck` or a `FinFETExtractionDeck` built as
  the built-in decks build theirs. It is imported and registered under its
  file stem for the run, so a private or unlisted process gets the built-in
  engine's report, `M` cards with the device parameters (`NFIN`, `L`, …) and
  the whole `klt lvs` option set (pin anchoring, every hint) without the
  standalone `klayout` binary. `--deck`/`layout.deck` and the file are
  mutually exclusive; `--parasitics`, `--pdk`/`--pdk-root`, `--device-model`
  and `--backend batch` are refused by name for a deck module. The report's
  `deck` is the stem, `provenance.deck.content_hash` the SHA-256 of the file
  with `released: false`, and the additive `deck_file` its `{path, scope}`.
  `--check` hashes the module without importing it; `--check --rerun` never
  imports an edited module and reports the drift with a `not_rerun` reason.
  Loading a deck module runs its Python code; under `--format json` what the
  import writes to stdout or stderr is discarded. `klt lvs` under
  `engine: netgen` now refuses a request `deck_file` instead of ignoring it.
  Built-in decks and the `klayout-runset` engine are unchanged.
