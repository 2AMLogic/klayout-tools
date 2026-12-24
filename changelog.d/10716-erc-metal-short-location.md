- **`klt erc` says where a metal `erc.supply_short` is** (#10716). A metal
  `erc.supply_short` carried `layer`, `bbox` and `islands` as `null`: on a
  routed block the merged net spans the whole die, so finding the bridge
  meant bisecting the layout by hand. The finding now carries `bbox` and
  `layer` (the merged island's extent and dominant `stackup` role, the
  `erc.unconnected_net` island convention), `labels` and `label_count` (the
  label positions of each declared name on the island), and `path`,
  `path_shape_count` and `path_bbox`: the role and box of each drawn shape
  on *a* shortest conductor path between the closest pair of a `net` label
  and an `other_net` label -- the path crossing the fewest shapes, including
  the via shape where it crosses layers and never crossing a body removed by
  `devices[]`. It narrows the search: it does not say which shape on it is
  the mistake, and a layout with several bridges still gets one path.
  `labels` lists at most 16 labels per name and `path` at most 256 shapes (a
  longer path keeps its first and last half); the count fields carry the
  true totals. The text output prints the location too. Additive except for
  `bbox` and `layer`: no finding is added or regraded,
  `erc.multiply_driven_net` keeps its `null` location, a layout with no
  metal short is byte-identical and runs no path search, and there is no
  `schema_version` bump. A committed report that carries a metal short reads
  `drifted` under `klt erc --check --rerun` after this change, because
  `erc_findings[<n>].bbox` goes from `null` to a box. See `docs/cli/erc.md`,
  "Locating a metal `erc.supply_short`".
