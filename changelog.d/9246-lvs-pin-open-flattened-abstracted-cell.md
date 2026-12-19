- **`klt lvs` no longer reports `pin.open` for a top-level pin that `options.flatten_layout` bared by inlining an abstracted cell** (#9246, 2026-12-07).
  The #9194 check reads the compared circuits after the compare, and a layout
  flatten takes every subcircuit pin off the top's nets. With the reference
  keeping that cell (`flatten_reference` keep list), a pin wired only through
  the pin-only stub read as a cut wire: #9149's four-leaf array with
  `{"flatten_layout": true, "flatten_reference": ["LEAF"]}` reported
  `{"pin.open": 1, "topology": 2}` where the flatten, not the layout, was the
  cause. `klt lvs` now records which top-level pins have a subcircuit pin on
  their layout net before the flatten and leaves those alone where the
  reference pin is wired the same way; the same request reports
  `{"topology": 2}`. A cut wire is still reported with or without the
  flatten, and a reference pin that reaches a device terminal holds the
  layout pin to that, so a layout flattened against a flat reference is
  reported as before. A request without `flatten_layout` is unchanged. See
  `docs/cli/lvs.md`, "`pin.open`".
