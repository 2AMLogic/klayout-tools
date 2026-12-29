- **A merged runset PEX leg describes unresolved declared pins** (#11827).
  On planar decks, when no net carries a `--pins` name, the error
  lists the label layers read by role (with any `--label-layer` override
  applied), says where the layout draws that text, and names
  `--label-layer <role>=<layer>/<datatype>` as the way to read another layer.
  For FinFET decks, it reports that the label positions needed to bind the
  port are unavailable. Both cases use `merged_pin_unresolved`.
