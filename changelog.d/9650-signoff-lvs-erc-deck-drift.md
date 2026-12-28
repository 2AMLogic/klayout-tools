- **`klt signoff --manifest` now reports deck drift for LVS and ERC
  citations** (#9650). JSON includes `deck_drift` for each citation and
  power-delivery part, and text names each stale report. The comparison
  uses the cited verb's deck hash. Missing hashes, unresolved decks, and
  LVS runset evidence report `unverifiable`. The field is excluded from
  grading and from `signoff --check` comparisons.
