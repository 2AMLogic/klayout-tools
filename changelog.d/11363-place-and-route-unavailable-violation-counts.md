- **`klt place-and-route` no longer reports `0` violations for a report the
  engine capture lost** (#11363). `setup_violation_count` and
  `hold_violation_count` on every `place`/`cts`/`route` stage entry, their
  top-level restatement, and the optional `spef_sta` block's own pair were
  scraped with a fallback of `0` whenever the marker-delimited violator
  report was absent, one-sided or reversed in the captured OpenROAD stdout,
  so a truncated capture read as a timing-clean design. They now use the
  sweep's max-transition/max-capacitance scraper (issue #11291): a missing
  report is `null` at top level and in `spef_sta`, and absent from the
  `stages[]` entry, while every other count keeps its measured value. A
  complete clean report still reports `0`. `klt sta` is unchanged.
