- **`klt erc` discloses the drawn wells no `ties[]` selection claims, and
  rejects a non-string `ties[].net`** (issue #9357, 2026-12-07; additive —
  **no** `schema_version` bump): a `ties[]` entry grades only the merged
  shapes of its `well_layer` that its `well_requires`/`well_excludes`,
  `well_requires_boxes`/`well_excludes_boxes` or
  `well_requires_cells`/`well_excludes_cells` selection keeps, and
  `degenerate_well_selection` is measured per entry — did *this* selection
  keep every shape or none — never on the union. So a well shape that no
  entry selects (a sub-block added after the boxes were written, a placement
  that moved out of its box, a stale coordinate) was graded by nobody: an
  untied well there never reached `erc_findings` and the report read
  `erc_status: "clean"` with every declared entry in `checked`. On the
  issue's stream — two Nwells tied to `VA` and `VB` through two
  `well_requires_boxes` entries, plus a third Nwell with no tap — the run
  was `clean` and said nothing about the third well. `erc_coverage` now
  carries `well_selection_coverage`, one entry per drawn `well_layer` that at
  least one entry selects on, sorted by `(layer, datatype)`:
  `well_layer`, `drawn_area_um2`, `uncovered_area_um2`,
  `uncovered_shape_count` (area and merged-polygon count outside the union of
  every entry's selected region on that layer, selected or not, graded or
  skipped) and `uncovered_fraction` (`null` when the layer draws nothing).
  That stream now reports `uncovered_area_um2: 16.0`,
  `uncovered_shape_count: 1`, `uncovered_fraction: 0.333333` beside an
  unchanged `erc_status: "clean"`; with the third well inside a selecting box
  it reports zero. It is reporting only, like #2427's
  `well_assertion_coverage`: no threshold, no skip, no finding, and no effect
  on `erc_status`/`status`; a spec with no selecting tie emits `[]` and every
  other field is byte-identical. Independently, `ties[].net` given as
  anything but a string — the natural "any of these nets" spelling
  `"net": ["VA", "VB"]`, as well as a number, `null` or an object — is now a
  spec error naming `ties[i].net`, for `--validate-spec` and for a run alike;
  before, it validated, was stringified, and the run searched for a label
  literally named `"['VA', 'VB']"` and reported `erc.missing_tie` on every
  well. String nets are unchanged. A set-valued `net` (each well reaching any
  of several nets) remains unimplemented and is a separate issue. See
  `docs/cli/erc.md`, "Well/tap connectivity" and "Checked-work coverage".
