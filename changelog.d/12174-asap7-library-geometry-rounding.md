- **`place-and-route` no longer silently rounds library geometry finer than the
  tech LEF's grid** (#12174). On asap7 (0.00025 um cells under a 0.001 um LEF),
  `output_dbu_um: 0.00025` now writes the standard-cell and macro polygons at
  their source positions, and the pin-marker and repair passes judge that
  written geometry. The new `gds_view_rounding` field and `warnings`
  identify shapes rounded on the written grid. A view coordinate past the
  32-bit range at the written dbu, a cell that loses all its drawn area on
  that grid or an off-grid standard-cell definition that collides with DEF
  geometry produces a merge error naming the affected view and cell.
