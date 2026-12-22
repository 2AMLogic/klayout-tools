- **`klt erc --pdk … --omit-antenna-tables` now emits a committable graded
  report** (#10216). The flag was refused on a `--pdk` run, so the only
  antenna-graded report was the full per-gate `gates[]` table (about 3 kB per
  gate, nearly all `pass` rows; roughly 5.9 MB at 1.8k gates). A `--pdk` run
  now projects after every verdict and the coverage roll-up: `gates[]` keeps
  every `violate`, `unchecked` and exempt gate verbatim, the `pass` and
  `pass_partial` gates are dropped, and a new `antenna_summary` object
  carries gate-wide counts per verdict (`pass`, `pass_partial`, `violate`,
  `unchecked`, `exempt`, summing to `gate_count`) plus, per non-gate stackup
  level, the `pass`/`violate`/`unchecked` counts, how many gates have
  conductor there and the worst graded `antenna_ratio` with its `gate_id`.
  `status`, `erc_findings`, `coverage`, the exit code and `gate_count` equal
  the unflagged run's, and `--check --rerun` replays the flag from the
  `antenna_tables_omitted` echo. The ungraded forms (`--findings-only`, or
  no `--pdk` with nothing graded) are byte-identical to before, and a spec
  `antenna_limits` entry grading a level without `--pdk` still exits 1.
  Additive: no `schema_version` bump.
