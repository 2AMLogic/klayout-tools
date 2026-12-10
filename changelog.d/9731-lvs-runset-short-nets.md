- **`klt lvs` on `klayout-runset` joins reference nets with `hints.short_nets.nets`** (#9731).
  On `"engine": "klayout-runset"` a request can now state that nets of the
  reference are one net: `hints: {"short_nets": {"nets": [["RAIL", "body"]]}}`.
  Each group is `[canonical, net2, ...]`, and a node naming `net2..` is
  rewritten to `canonical` in every `.subckt` and at top level of the
  reference *text* before the runset reads it, where `reference.source_cards:
  "open"` already acts. `R`/`C`/`L` cards are read as IHP's own reader reads
  them, including a poly resistor whose substrate rides a `SUB=` parameter,
  and a parameter written with spaces (`w={ 1u + 2u }`, `w = 1u`) is one
  token that never moves where a card's nodes end. `reference` and `environment.reference_sha256` keep
  naming the schematic flow's own file; until now the only route was a
  hand-derived copy, whose report then bound the copy with no record of the
  source or the edit. The request's groups are echoed verbatim as a new
  top-level `hints` field and replayed by `--check --rerun`; the renames
  applied are evidence under `reference_conversion.net_ties`, which the rerun
  recomputes and compares. A replaced net that a `.subckt` declares as a
  port, a net naming no node of the reference, a malformed group and a net
  repeated across groups are each an application error (exit 1) raised before
  the runset is launched, never a silent no-op. `hints.same_nets`,
  `hints.short_nets.devices` and every other `hints` entry stay refused on
  that engine with the existing message. A request without the hint produces
  a byte-identical report. No `schema_version` bump.
