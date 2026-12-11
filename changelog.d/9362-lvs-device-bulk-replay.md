- **`klt lvs --check --rerun` replays `reference.device_bulk`, so a report that reconciled a reference device class no longer drifts on rerun** (#9362).
  The report did not echo the map anywhere, so the rerun rebuilt the request
  without it: the reference class was left one terminal short, nothing paired,
  and the rerun reported its own `device.bulk_reconciled` entry and the
  resulting `device.unmatched` cascade as `status: "drifted"` (exit 3) against
  a report whose inputs had not changed. The map is now echoed as given under
  `reference_conversion.device_bulk` — on any reference form — and
  reconstructed by `--check --rerun`. A `plain-element` reference carries the
  `reference_conversion` block only for a `reference.source_cards` policy or
  for this map, as before. Like `source_cards`, the key is absent when the
  request set neither, so every earlier report stays byte-identical. A report
  committed before the echo existed — it carries a `device.bulk_reconciled`
  count but no `reference_conversion.device_bulk` — cannot be rebuilt
  faithfully, so `--check --rerun` now exits `1` naming the missing field
  instead of silently comparing without the reconciliation; cheap `--check`
  still verifies it. Additive: `schema_version` is unchanged.
