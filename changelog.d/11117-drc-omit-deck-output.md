- **`klt drc --omit-deck-output` leaves the deck log out of native reports**
  (#11117). KLayout deck logs carry elapsed-time and memory values, so two
  runs with the same layout, deck and options wrote reports that differed in
  `deck_output` alone, which got in the way of committing a report as evidence
  and comparing a regeneration against it. The new flag (request field
  `omit_deck_output`) drops that field for `--engine klayout`, and from
  `reports.native` for `--engine both`; verdict, exit code and the fields read
  from the log are unchanged, and `--check --rerun` still reports `match`. It
  is refused with `--engine curated` and with `--check`. Default output is
  unchanged.
