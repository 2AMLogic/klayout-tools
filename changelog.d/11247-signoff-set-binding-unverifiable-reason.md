- **`klt signoff --manifest` states the cause on every `unverifiable` member
  of a set binding** (#11247): an item-1 `--attest` envelope binds its whole
  input set through `provenance.input.paths`, and a member the grading
  context could not re-hash -- an inventory nobody `git add`ed, for one,
  although `--attest` itself passed, since attest reads the file and the
  grade reads the index -- rendered `status: "unverifiable"` with no
  `reason` and no `detail.hint`, where the single-path binding of #9471
  named both. Each `unverifiable` working-tree member now carries its own
  `reason` from the same vocabulary (`untracked`, `not_found`, `unreadable`,
  `unresolvable_scope`, `no_recorded_hash`), so with mixed causes none is
  hidden, and the unmet item carries `detail.hint` with the first one's
  remedy (`git add` and commit, for `untracked`). The attested-checks
  re-hash of `present` checks reports an `unverifiable` listed file the same
  way, with the same hint unless a glob refusal (#10732) already named its
  own. `verified` and `stale` members, `met` citations, the verdict,
  `citation: null` and the exit code are unchanged; a Git member's row
  carries no `reason`. Text output lists
  `member <path>: unverifiable (<reason>)`. Additive JSON fields only; no
  `schema_version` bump. Documented in [`docs/cli/signoff.md`](docs/cli/signoff.md)
  under `unverifiable_provenance` and in
  [`docs/json-contract.md`](docs/json-contract.md).
