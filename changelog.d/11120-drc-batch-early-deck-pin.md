- **`klt drc --backend batch --expect-deck-hash` now fails before DRC runs on
  the runner** (#11120). With the curated engine, the job command compares the
  runner's `klt deck hash` with the pin first, so a runner carrying other deck
  bytes stops the job without running any rule, with a `deck-hash assertion
  failed` error naming the deck and both hashes. The post-run assertion is
  unchanged.
