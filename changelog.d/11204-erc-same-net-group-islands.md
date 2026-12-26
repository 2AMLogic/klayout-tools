- **`klt erc` reports the islands of a `same_net_as` group** (#11204). When
  the conductor joining several `nets[]` names tied with `same_net_as` is
  broken, each name still reports `matched_islands: 1` and only
  `erc.expected_short_missing` findings remain, one per declared pair -- so
  a two-island group and a three-island group read alike, and a group can
  be `clean` while split, since a pair is satisfied by sharing any one
  island. A new always-present top-level `same_net_groups` list carries one
  entry per declared group, finding or not: its `members`, the
  `island_count` (distinct labelled islands across them) and the members on
  each island, matched on the exact label text rather than the extractor's
  comma-joined net name. "These N labels are one net" is now
  `island_count: 1` with every member on that island.
  The count is over drawn conductor alone, so a pair joined only through the
  substrate stays two islands beside `provenance.substrate_declared_joins`.
  Reporting only: `erc_findings`, `erc_status`, `status` and coverage are
  unchanged. `--format text` shows each group's island count, and
  `--check --rerun` of a report written before the field existed still
  matches. Additive: no `schema_version` bump.
