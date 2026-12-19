- **`klt economy --content-layers` names the layers its top-level density
  and whitespace figures are computed on** (#9940, additive — no
  `schema_version` bump). `drawn_area_um2`, `utilization`, `tight_bbox_um`,
  `bbox_tightness`, `dead_margins_um`, `whitespace_area_um2`,
  `whitespace_fraction`, `whitespace_grid`, `largest_empty_regions` and
  `empty_region_count` describe the union of every non-annotation layer
  under the top cell, so a macro carrying a boundary or `areaid` rectangle
  over its whole bounding box, or a blanket well/implant layer, reported
  `utilization` `1.0`, no empty region and a passing set of AREA-EFF bounds
  however it was drawn. `--content-layers L/D[,L/D...]` takes that union over
  the named layer/datatype pairs instead, and the `area_eff` checks judge the
  same filtered figures. The measurement frame does not change: the full
  top-cell bbox stays the footprint, so a boundary left out of the content
  still defines it. Every report gains a `content_layers` block — `source`
  (`default` or `explicit`), the normalized sorted `layers`, the selected
  layers the stream does not define under `missing` (not an error), and a
  `sha256:` `digest` of the normalized set that equivalent spellings share
  and a different selection changes; `provenance.input.content_hash` stays
  the source stream's own hash. A malformed entry, a reserved 990-999
  annotation layer or an empty list is a usage error (exit `2`); the flag
  omitted leaves every metric value and the `cells` block as before. See
  `docs/cli/economy.md`.
