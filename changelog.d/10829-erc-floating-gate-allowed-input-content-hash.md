- **`klt erc` lets a `floating_gate_allowed` entry pin the layout it was
  derived on** (issue #10829): the carve-out matched a floating gate's bbox
  against the declared `box` and nothing else, so on a later layout where a
  *different* floating gate landed inside an old box the entry read
  `matched_gates: 1`, moved that gate to `erc_coverage.inapplicable` as
  `floating_gate_disclosed`, and nothing in the report said the `reason` no
  longer described the gate it excused. An entry now accepts an optional
  `input_content_hash` string in the `sha256:<64 hex>` form of
  `provenance.input.content_hash` (`null`, a non-string, an empty or
  malformed digest is a spec error naming the entry). A pin that differs from
  the run's `provenance.input.content_hash` is kept out of the matching and
  the run is not refused: a floating gate in its box raises
  `erc.floating_gate` and stays in `erc_coverage.checked`, and a later entry
  whose box also contains the gate may still excuse it. The
  `provenance.floating_gate_allowed` echo of a pinned entry carries
  `input_content_hash`, and a mismatched one is marked
  `status: "layout_mismatch"` with `matched_gates: 0` and `gates: []`. The
  pin is over the layout file bytes, so a rewritten file goes stale even when
  its geometry is unchanged (a GDS that differs only in its timestamp
  records included). **`schema_version` unchanged:** entries without the key
  produce the same report as before.
