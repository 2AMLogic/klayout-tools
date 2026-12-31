- **A timed-out native DRC run now says how long each section took, how much
  memory KLayout used and which mode ran** (#12373). The `klt drc --engine
  klayout` timeout error adds `error.progress` (each `klt-drc-progress:` line
  the deck printed, with `elapsed_s` since launch) and, on Linux,
  `error.peak_rss_bytes`. The packaged ASAP7 deck now also announces that the
  input is loaded and which execution mode it runs, so its timeout carries
  `error.deck_execution` in flat and hierarchical runs alike. `last_progress`
  and successful reports are unchanged. The deck's content hash changes.
