- `klt signoff --manifest --check` now detects changes to a block's
  `content_hash` pin even when the stored evidence file is unavailable.
  The report records the pin as unverifiable and the item remains unmet.
  Item 11 records which part owns each pin in `detail.unverifiable_pins`,
  so moving a pin between parts of the same file also triggers drift.
  Older reports with a pinned unavailable file now drift (exit 3) until
  you render them again (#12460).
