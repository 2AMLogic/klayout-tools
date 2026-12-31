- **`klt pex` compares sky130 fixed-width poly resistors on their merits**
  (#12224). When the schematic calls a width-specific wrapper such as
  `sky130_fd_pr__res_xhigh_po_1p41` and the extracted resistor has exactly that
  width, the extracted card now calls the same wrapper, so a passing run is no
  longer `not_checked` over a `model_set` mismatch. The report discloses the
  rewrite in `model_selections`.
