- **`klt erc` reports a `bbox` on every `gates[]` row** (issue #11326;
  additive -- **no** `schema_version` bump). A violating gate net had no
  location: `gate_id` is assigned within one run and `net` is the extracted
  label string or `null`, so an unlabelled violation could not be found in
  the layout or cross-checked against a foundry deck. Each row now carries
  `bbox: {left, bottom, right, top}` in raw database units, the
  `erc_findings[].bbox` convention, bounding all of that net's gate-role
  geometry in the analyzed top cell -- the same box its
  `erc.floating_gate` finding reports. The box is the gate, not the route:
  it is not narrowed to `poly ∩ diff` when `stackup[0].active_layer` is set
  (that smaller area stays `gate_area_um2`), and it excludes the
  `stackup[1:]` conductor however far it runs. It is present on labelled and
  unlabelled, violating and passing rows alike, including under
  `--findings-only`, and a graded `--omit-antenna-tables` projection keeps
  it verbatim on every retained row. Gate ids, net labels, areas, ratios,
  verdicts, remedies and exit codes are unchanged. See `docs/cli/erc.md`,
  `gates[].bbox` in the JSON field table.
