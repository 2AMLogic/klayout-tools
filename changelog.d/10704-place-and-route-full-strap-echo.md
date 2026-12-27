- **`klt place-and-route` echoes every validated strap field in
  `power.straps[]`** (#10704, additive — `schema_version` unchanged). Each
  entry carried only `layer` and `spacing_um`, so a `"power": {"preset": …}`
  request left the response with no record of the strap widths and pitches
  it applied; the same preset resolving to different geometry in a later
  release would have produced an identical `power` block. Each entry is now
  the whole validated strap, in request or resolved-preset order: `layer`,
  `width_um`, `pitch_um`, `offset_um` (`0.0` by default), `spacing_um` (the
  applied value, `null` when not given), `followpins` and
  `extend_to_boundary` (`false` unless applied). The two existing keys are
  unchanged and the new ones are additive. The generated floorplan Tcl is
  no longer the only place to read a preset's geometry from.
