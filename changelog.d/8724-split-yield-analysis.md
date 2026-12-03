- refactor(yield): split `yield_analysis.py` (1,232 lines) into sibling
  modules inside the `yield` group — a leaf `yield_base.py` (`YieldError`,
  `SAMPLE_SET_SCHEMA_VERSION`, `_SIM_INCONCLUSIVE_STATUS`),
  `yield_readers.py` (the sim-report / sample-set measurement readers),
  `yield_samples.py` (`klt yield-samples`' `derive_sample_set`) and the
  `klt yield-csv` core (`derive_sample_set_from_csv`) beside
  `derive_csv_samples` in `yield_csv_control.py` — and delete the
  `_yield_error` lazy-import cycle shim. Every moved name is re-exported
  from `klayout_tools.yield_analysis`, so the JSON contracts, CLI and
  import paths are unchanged; retires `yield_analysis.py`'s file-size entry
  and all three `groups.yield` complexity baseline entries (#8724).
