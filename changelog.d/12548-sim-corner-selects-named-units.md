- **`klt sim --corner ID` runs only the named units of a plain sweep**
  (#12548). A plain `klt sim` used to accept `--corner` and then run the
  whole grid -- the flag reached only `--regrade` and `--compare-decks` --
  so probing one or two units of a large grid meant a derived request with
  tightened axes, `corners.units` or an `exclude`, which is a different
  request: Monte Carlo seeds are derived from the expansion, so the
  surviving samples re-seeded, relative paths could break once the copy
  moved, and `--resume` fingerprints stopped matching. `--corner` is now
  repeatable on a plain run and takes exact `units[].corner_id` values from
  `--dry-run` on the same request file. The selection is applied after the
  request's own expansion, so each selected row is the unrestricted sweep's
  own row (`corner_id`, `params`, sample index and every seed, the
  measurements); a selected dry run lists just those units. An id the
  expansion does not have -- a typo, or a unit `exclude` removed -- is
  refused with exit 1 naming it before any unit runs, even beside a valid
  one, as are a repeated id and an empty selection; `--batch-set`,
  `--op-lint`, `--check`, `--check-models`, `--job-status`, `--cancel`,
  `--list-jobs` and `--find-completed` refuse the flag (exit 2), and so does
  a `decks`/`commands` request (exit 1). The report says what ran:
  `environment.unit_selection` (`unit_selection` in a dry run) carries
  `selected_corner_ids` and the unrestricted `expanded_unit_count`;
  `corner_count`, `coverage.corners_simulated`, the measurement summaries and
  the verdict cover the selected units alone, and the text output prints
  `selected: 2 of 8 unit(s) by --corner: ...`. One selected unit under the
  `$KLT_SIM_BACKEND=batch` host default resolves to `local` like any
  single-unit probe; an explicit `--backend` is honoured, `batch`/`remote`
  workers apply the identical filter through the `_regrade` runner gate, and
  `--regrade`/`--compare-decks` keep their own reading of `--corner`.
  Unrestricted sweeps are unchanged. Two best-effort file readers moved from
  `sim.py` to `sim_text_read.py` (file-size ratchet; `sim._read_log_file`
  and `sim._netlist_mentions_trnoise` keep their names).
