- **`klt route` routes nets of three or more pins and accepts endpoints by
  position** (#8241). `request.nets[].pins` now takes two or more entries, each
  either a label pin (`label`/`layers`, as before) or a position pin
  (`{"cell", "x_um", "y_um"}` in the child cell's own frame, with an optional
  deck-metal `layer`); a net is routed as one spanning tree on
  `routing.layer_role` and reported as one `routes[]` row. Two-pin rows are
  unchanged; a row for a larger net carries `legs[]` (one entry per drawn leg)
  and all of the net's `endpoints` instead of a top-level `points_um`, with
  `endpoints[].label` `null` for position pins. Unknown (`unknown_pin`) and
  ambiguous (`ambiguous_pin`) positions are request errors. Additive;
  `schema_version` stays `1`. `direction_deg` (default 0) is read in the pin's
  own cell frame and carried through the instance's orientation, as
  `gen-compose` does for a block's ports -- identical on an unoriented
  instance, mirrored or rotated for a mirror-x, mirror-y or rotate-180 one
  (this now also holds for label pins, which previously took it as a
  top-cell direction).
