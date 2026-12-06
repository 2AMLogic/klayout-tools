- **`klt economy --leases` selects a perimeter ring's inner edge**
  (#8992, additive — `schema_version` and the `leases` block shape are
  unchanged): #8991's selectors reached child-instance and top-bbox edges
  only, so a lease could not hold the clearance between a child and the
  *inside* of a top-level ring. A selector may now be
  `ring:<layer>/<datatype>.inner.<edge>` (`<edge>` one of
  `left|right|bottom|top`): the edge of the bounding box of the hole in the
  top cell's own merged geometry on that layer, which must be exactly one
  polygon with exactly one hole — so a ring drawn as four abutting boxes and
  one drawn as a single polygon read the same. It is read from the layout
  directly, without `--attribute` or `--flatten-wrappers`, and is echoed as
  written in the report's `between`. A layer the layout does not have, a
  layer with no top-level shapes, or geometry that is not one polygon with
  one hole is an error naming the lease and selector, never a pass; a
  mistyped ring selector fails through the unchanged instance grammar, with
  a pointer to the ring form. Instance and `bbox` selectors are unchanged.
  See `docs/cli/economy.md`.
