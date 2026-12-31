- **`klt lvs` reads a gzipped gate-level Verilog reference and gzipped
  pin-order files** (#12282). A `.v.gz` netlist no longer has to be unpacked
  before a run or a `--check`. Gzip is detected by content, digests stay over
  the bytes as stored (so `--check` and `klt signoff` verify the committed
  file), and a truncated or corrupt stream is a named error. Netgen cannot read
  gzip, so it is handed decompressed temporary copies, and an `.include` of a
  gzipped file on that route is refused.
