- `klt signoff --attest 1 --check` reports the recorded producer version and
  the running checker version in `shape_mismatch`. JSON and text explain how
  to pin the producer or regenerate the envelope and update the manifest pin.
  An envelope without a recorded producer gets regeneration guidance (#5730, #5767).
