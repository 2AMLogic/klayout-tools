- **`klt lvs` now reports `device.unmerged_fingers` against a reference whose device class name differs from the layout's only by case** (#8970).
  The extractor writes a deck's class name as the deck declares it (`nfet`), while
  `NetlistSpiceReader` upper-cases a SPICE-read one (`NFET`), and the unmerged-finger
  grouping compared the two exactly. A folded layout compared with `options.combine_devices`
  unset therefore reported three `device.unmatched` entries and nothing that named the
  fingers or the `options.combine_devices: true` remedy. The class names are now compared
  case-insensitively, as every other class-name lookup in `klt lvs` already did. On the
  two-finger reproduction, `category_counts["device.unmatched"]` goes `3` -> `0` and
  `category_counts["device.unmerged_fingers"]` `0` -> `1`, so `mismatch_count` and
  `error_count` drop by 2; `status` is unchanged, and the `net.unmatched` / `topology`
  entries the unmerged group drags in are still reported.
