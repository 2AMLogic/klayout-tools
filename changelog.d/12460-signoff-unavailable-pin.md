- `klt signoff --check` now detects changes to a block's `content_hash` pin
  even when the stored evidence file is unavailable. The report records the
  pin as unverifiable and the item remains unmet. An item 11 compound
  citation records every such part in `detail.unverifiable_pins`. A saved
  report with a pinned unavailable file now drifts (exit 3) until you render
  it again (#12460).
