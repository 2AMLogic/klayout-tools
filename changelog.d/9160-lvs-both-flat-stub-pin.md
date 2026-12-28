- **`klt lvs`: an abstracted cell's missing reference stub pin is still a mismatch when both netlists are flattened** (#9160, additive -- no `schema_version` bump, no new option, and no new `mismatches[].category` or field; the entry is the `pin.unmatched` one issue #9149 introduced).
  Issue #9149 reads the reference-stub pin an abstracted cell lacks off
  the circuits the compare saw. With `options.flatten_layout: true` and
  `options.flatten_reference: true` the stub was flattened away on both
  sides, leaving nothing to read, so that check was silent while the
  compare -- both sides now flat -- passed: `status: "match"` and no
  finding for a stub pin the layout cell does not declare. Each stage now
  notes the pins every `layout.abstract_cells` cell declares before its own
  flatten, and a cell both flattens removed is checked from those notes. The
  request reports the same `severity: "error"` `pin.unmatched` entry the
  unflattened one does, and `status` is `"mismatch"` (exit 3). A request
  flattening one side alone already mismatched on the hierarchy difference
  and keeps the comparer's own findings; a stub and a layout cell whose
  pins agree still match, and a request that abstracts no cell is
  unchanged. A compare that used to pass on such an input now fails. See
  `docs/cli/lvs.md`, "Mixed-level LVS".
