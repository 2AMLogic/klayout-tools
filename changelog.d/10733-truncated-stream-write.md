- **`klt` no longer reports success for a layout it could not write whole**
  (#10733). When the operating system cut a stream short, KLayout raised
  nothing for the last block of a `.gds` or `.oas` write, or for any block of
  a `.gds.gz` or `.oas.gz` one. The command then exited 0 with an empty stderr
  and left a truncated, unreadable file where a good one had been. Before the
  staged stream is moved into place it is now read back: a GDS2 stream is
  walked to its ENDLIB record, an OASIS stream to its END record, and a gzip
  stream, recognised by its first two bytes, is decompressed to its end. A cut
  write exits 1 with one JSON error naming the output; an existing destination
  stays byte-identical and a new one stays absent. The check adds under 0.1 s
  to writing a 38 MB GDS2 file and holds under 2 MiB.
