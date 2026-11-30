- `klt pex --dry-run --extract-only --reference-netlist <schematic.spice>` now
  resolves the explicit reference the way the real run does instead of
  discarding it: a missing file, or one that declares no circuit, is exit 1
  with the real run's own message before anything would be extracted, and a
  valid one is reported in the dry run's `reference_netlist` field (no longer
  `{path: null, scope: "absent"}`). A bare `--extract-only` is unchanged. Both
  PEX entry points now select the reference through the one shared resolver
  (#8156).
