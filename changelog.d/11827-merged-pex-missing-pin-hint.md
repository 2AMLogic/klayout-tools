- **A merged runset PEX leg says why a declared pin was not found** (#11827).
  When no net carries a `--pins` name, the `merged_pin_unresolved` error now
  lists the label layers read by role (with any `--label-layer` override
  applied), says where the layout draws that text, and names
  `--label-layer <role>=<layer>/<datatype>` as the way to read another layer.
  The error code and the other causes of that code are unchanged.
