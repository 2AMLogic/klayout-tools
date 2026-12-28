- **`klt signoff --attest --records --resolve` regenerates a record-format
  attestation after a merge conflict** (#5946): it re-derives the pair from the
  resolved tree and reconciles it with both branches and their merge base,
  refusing what needs a human decision (`--accept-member PATH` accepts a member
  both branches changed, or one the resolution drops or re-rules).
