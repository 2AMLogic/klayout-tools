- refactor(drc): split the `klayout` engine into leaf modules, retiring all
  three of `drc_klayout_engine.py`'s ratchet entries: RDB report parsing into
  a new `drc_klayout_rdb.py` (`_parse_klayout_rdb_report`, decomposed into
  `_parse_rdb_categories`/`_parse_rdb_item` so no function exceeds cyclomatic
  complexity 10 and the one mypy `[assignment]` diagnostic is gone), deck
  host-command/`-rd` global preflight and deck-tree identity into a new
  `drc_klayout_preflight.py`, and the `coverage` block with the packaged
  ASAP7 gap tables into a new `drc_klayout_coverage.py`; the completion
  judgement (`_check_klayout_run`, `_klayout_deck_output`) moves to
  `drc_klayout_launch.py` and the assertion validation, manifest loader and
  `--rerun` deserialiser to `drc_klayout_assertion.py`. `drc_klayout_engine.py`
  drops from 1,485 to 485 lines and keeps every name callers and tests import
  or monkeypatch through it (`X as X` re-exports), so `klt drc` output, JSON
  envelopes, error messages and exit codes are identical (#8696).
