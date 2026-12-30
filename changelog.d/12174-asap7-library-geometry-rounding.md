- **`place-and-route` no longer silently rounds library geometry finer than the
  tech LEF's grid** (#12174). On asap7 (0.00025 um cells under a 0.001 um LEF),
  `output_dbu_um: 0.00025` now writes the standard-cell and macro polygons at
  their source positions. Where the written dbu cannot hold them, including the
  LEF's own 0.001 um, the run still succeeds and reports the affected view and
  cells in the new `gds_view_rounding` field and in `warnings`.
