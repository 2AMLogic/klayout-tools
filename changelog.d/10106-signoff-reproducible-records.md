- **`klt signoff --reproducible` renders a host-independent record** (#10106):
  a met citation of a PDK-runset LVS report recorded `runset_rehash_status:
  "unverifiable"` where the grading host could not read the runset file and
  omitted the field where it could, so a record committed on a provisioned
  workstation re-graded as `drifted` in PDK-free CI with no verdict having
  moved. Under the new flag the citation records `"not_recorded"` either
  way — on item 4 and item 11's LVS half alike — so the same manifest and
  evidence render byte-identically on both hosts, and `--check
  --reproducible` verifies the committed record. Grading is unchanged: the
  runset is still hashed when it is readable, so a drifted one still yields
  `runset_hash_mismatch` and an unpinned one `runset_not_pinned`. Refused
  without `--manifest`/`--fleet`. **Additive — `schema_version`
  unchanged.** Documented in [`docs/cli/signoff.md`](docs/cli/signoff.md)'s
  "Reproducible records: `--reproducible`" section.
