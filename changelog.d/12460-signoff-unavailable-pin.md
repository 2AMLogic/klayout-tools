- `klt signoff --check` now detects changes to a block's `content_hash` pin
  even when the stored evidence file is unavailable. The report records the
  pin as unverifiable and the item remains unmet (#12460).
