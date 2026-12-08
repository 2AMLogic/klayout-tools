- **`klt lvs`: `net_correspondence[]` rows carry `layout_structural_id` / `reference_structural_id`, and `klt extract --net-names-from-lvs` resolves same-named sibling nets by them** (#9342).
  A display name is not a net identity: every sibling copy of an instanced
  sub-circuit's output pin extracts under the same name (`q|y`), and the
  per-report `layout_id` is keyed on that name, so six such nets collapsed onto
  one id and `klt extract --net-names-from-lvs` refused the whole report with
  `lvs_report_net_ambiguous` rather than guess. Each row now also carries each
  side's attachment-list identity — its own device terminals as a sorted
  `<device>.<terminal>` list, read off the net object, so it survives anonymous
  `$N` renumbering — and the rename pass, finding several nets under one
  `layout` name, renames the one whose attachment list is the row's identity.
  The same two keys appear on `mismatches[].net` (null for a net with no device
  terminal, `hints.rejected` and `device.combine_incomplete`, which have no net
  object to read; absent, like `layout_id`, from the `klayout-runset` engine).
  The pairing is still never guessed: a report written before this change, an
  identity none of the same-named nets has, siblings wired identically, and
  nets with no device terminal are refused with `lvs_report_net_ambiguous`.
  Additive keys on existing objects: no `schema_version` bump (`klt lvs` stays
  at 3). The identity is unique within one circuit of one side and is not a
  cross-extraction identity (#5735).
