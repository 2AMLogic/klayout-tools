- **`klt drc` files a marker only under a placed instance that drew part of it** (#9548).
  Bounding-box containment filed every non-`ongrid` marker under the innermost instance
  whose bbox held it. A marker on a derived polygon can leave the bbox of the cell that
  drew it — sky130's `poly.endcap.diff.1` probe zones reach 0.13 um past the diffusion —
  so a macro's endcap marker hung outside the macro and inside whatever larger instance
  covered that spot, such as the guard-ring container around the core; on a composed
  stream that container took every marker in the core that no deeper instance held.
  `--waivers` matches `source_cell`, so accepting the macro's own marker meant a waiver
  keyed on the container, which would equally have hidden the parent's own future markers
  on that rule. The curated engine now names the innermost containing instance that owns
  a source shape of the marker (a drawn shape on a layer the rule measures, touching the
  marker), else the one placed instance under which all of its source shapes lie, else
  `null`; an instance that owns all of them is preferred over a containing ancestor. A
  marker formerly filed under an instance that drew none of it moves to the owning
  instance or to `null`, `source_cell_rollup` follows, and a waiver keyed on the former
  cell no longer waives it (`status` can go from `clean` to `violations` on unchanged
  inputs). Detection is unchanged, `--engine klayout` keeps the containment rule, and no
  field was added or retyped, so there is no `schema_version` bump.
