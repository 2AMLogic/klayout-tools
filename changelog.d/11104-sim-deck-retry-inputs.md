- `klt sim --submit-only` now checks every shard's inputs before reusing a
  split deck-list submission. If a deck, input or staged include changed, or
  the map lacks an input digest, the command refuses the retry and leaves the
  original jobs and map intact. Use a distinct `-o` for the new run (#11104).
