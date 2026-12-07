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
  for a mismatched hash passed explicitly and for one adopted from a committed
  envelope by a flag-less `--check` — an envelope attested before this change
  must be re-attested with the set digest. No `inputs` (no inventory, or one
  declaring only `checks`): a bare stream hash is still accepted. No grader or
  schema change. Docs: `docs/cli/signoff.md`, "Pinning the generator's inputs".
