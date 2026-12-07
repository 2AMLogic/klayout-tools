- **`klt signoff --attest 2` refuses a bare stream `--regenerated-hash` when
  the inventory declares `inputs`** (#9285): the grader compares a `bytes`
  regeneration claim against the input set digest
  (`provenance.input.content_hash`), so a bare stream hash — the value you have
  right after regenerating the stream and comparing it byte-for-byte — was
  accepted by `--attest`, reported `match` by `--check`, and then graded
  `unmet` / `stale_artifact`, a reason that reads as the opposite of the
  situation. The attestation now exits `1` and writes nothing, naming both the
  supplied hash and the expected set digest; the mirror of the existing
  `--hash-kind geometry` refusal (#6382). `--check` fails the same way, both
  for an explicit hash that differs from the current set digest and for a
  stored claim that differs from the recorded set digest. If a stored claim
  was valid, later input changes produce a drift report and exit `3` as usual.
  A bare stream hash is still accepted without an inventory or with an
  inventory declaring only `checks`. No grader or
  schema change. Docs: `docs/cli/signoff.md`, "Pinning the generator's inputs".
