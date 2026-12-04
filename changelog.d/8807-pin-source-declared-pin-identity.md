- **`klt extract` / `klt lvs` with `pin_source_cells` no longer report a false `declared_pin_short` or duplicate-name warning from internal child-cell labels** (#8807, 2026-12-03).
  With `--pin-source-cells`, the labels drawn in the named cells now decide which declared
  name each surviving pin carries, for `--rename-declared-pins`, the `declared_pin_short`
  finding (`pin.declared_short` in `klt lvs`) and the "matched 2+ physically disconnected
  nets" warning. Two separate conductors that both carry an internal `VDD` label, one of
  them also labelled `VDD_SUB_B` in the pin-source cell, now extract as pins `VDD` and
  `VDD_SUB_B` instead of `VDD` and `VDD|VDD_SUB_B`. Two different declared labels from the
  named cells on one conductor still report a short. The duplicate-name warning is now
  emitted after the `--pin-source-cells` demotion, so a net that pass demotes is not
  counted. Runs without `--pin-source-cells` are unchanged.
