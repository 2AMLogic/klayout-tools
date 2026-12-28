- **`klt signoff --attest` refuses to write a classic envelope over one in
  record format without `--records`** (#11724): the pre-#5945 refresh
  command, `--attest ITEM --inventory FILE -o ENVELOPE`, run over an
  existing `generic-records` envelope, used to exit `0` and rewrite the
  judgment envelope as a classic one -- inline pins, no `record_format` --
  leaving the records file on disk orphaned, with nothing on stdout or
  stderr saying the format had changed. Both kinds grade `met` and both
  pass `--check`, so a repository that adopted the format for mergeability
  lost it with no red signal. That path is now refused like the two the
  docs already named (`--skip-local-only` without `--records`, and
  `--update-tool-pin --output`): exit `1`, nothing written, the envelope
  named, and `--records <file>` named as what renews the pair. The refusal
  is judged before any inventory command runs. `--attest 2` takes no
  `--records`, so over a record-format envelope it is refused the same way
  and told to name another `--output`. To mint a classic envelope where one
  in record format stands, remove the old envelope and its records file
  first. An `-o` that names a new path, a classic envelope or nothing
  parseable is written as ever; a re-attest with `--records` and `--check`
  are unchanged. No `schema_version` bump. Documented in
  `docs/cli/signoff.md` ("Record format") and `docs/json-contract.md`.
