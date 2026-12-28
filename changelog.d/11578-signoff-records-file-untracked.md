- **`klt signoff` names a records file the git index does not track, on
  both gates** (#11578): in record format (`--records`, #5945) the
  committed evidence is a pair, and `--records` writes both files without
  staging them. `klt signoff --manifest` drops an untracked candidate before
  opening it (#5857), so right after a regeneration the item graded
  `unmet` / `unverifiable_provenance` with the member
  `reason: "records_unreadable"` -- the reason a missing or malformed file
  also carries -- and no `detail.hint`, while `klt signoff --attest --check`
  read the working tree and said `match` (exit 0). Now `--check` reports
  `status: "drifted"` (exit 3) with a first `drift[]` entry of
  `{field: "records.<records file>", committed: "untracked", fresh: "tracked
  by the git index"}`, naming the file, whatever its lines say; the grader
  gives that member `reason: "records_untracked"` with a `detail.hint` to
  `git add` the records file (only it needs staging), and keeps
  `records_unreadable` for a tracked file that is missing, empty or
  malformed; `--format text` prints an unmet item's `detail.hint` as a
  `hint:` line under its `reason:` and members, where before the remedy was
  JSON-only; and the `--records` text output's `records:` line says to
  `git add` the file before `--check` or `--manifest`. The docs' regeneration
  example stages the pair, the "git index, not the working tree" wording
  reads as the membership filter it is, and what `--records` will overwrite
  now matches the code: a records file is recognised by its owner line
  alone, so conflict markers below it are regenerated (exit 0) and markers
  above it are refused (exit 1). A tree with no git index is unchanged.
  Additive JSON fields and one new `drift[].committed` word; no
  `schema_version` bump. Documented in `docs/cli/signoff.md` ("Record
  format") and `docs/json-contract.md`.
