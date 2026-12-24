- **`klt lvs --engine klayout-runset` accepts `layout.label_scope: "top"`** (#10608, 2026-12-23).
  A foundry runset names nets from every text in the stream, so an instanced
  sub-cell's port label joined the top-level net name (`A,IN`) and IHP's
  strict-port check failed an otherwise fully paired compare. Under the scope the
  runset reads a scratch copy with sub-cell text erased on the layers its deck
  uses only to name nets. Text a derivation also reads, such as the `LA`/`LB`
  that locate an `inductor2`'s ports, is kept. A missing or wrong top-level label
  still fails. The report echoes the scope, names both sets of layers in
  `warnings[]`, and `--check --rerun` replays it. Because the comparison is
  modified, `klt signoff` refuses the report for T1 items 4 and 11 with the new
  reason `runset_label_scoped`, even at `status: "match"`. Requests without the
  field are unchanged. See `docs/cli/lvs.md`, "Top-cell label scope under a
  runset".
