- **`klt sim` selects and reports a MOS width bin-range culprit on one shared
  threshold** (#8864): the 100 µm that picks the instance named in a
  `model_bin_range_preflight` warning or a `model_bin_range` diagnostic is now
  the single `klayout_tools.sim_bin_range.MODEL_WIDTH_CEILING_UM`, read by the
  culprit search and by both messages. The warning builders used to take the
  threshold as a separate argument, so a caller could select a width with one
  value and print another. `klt sim` output is unchanged: the production caller
  always passed 100 µm. The Python functions `preflight_with_bins`,
  `preflight_diagnostic` and `message` no longer accept `ceiling_um`.
