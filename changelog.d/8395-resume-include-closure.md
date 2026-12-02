- **`klt sim --resume`/`--attach` no longer reuse partial results after a
  transitive `.include` edit** (issue #8395, 2026-11-30, `klt sim`
  `schema_version` unchanged, no field added or removed): the shared resume
  fingerprint hashed only the top deck, so changing a second-level include
  left a partial `checkpoint.json` or a blocking shard map valid and fed the
  old samples into the report (a fresh run failing with exit 3 resumed to a
  pass). The fingerprint now keys the resolved include closure: included
  file bytes (on the local backends a `models.pdk_root` / `$PDK_ROOT`
  include is expanded as the deck writer does and its file and transitive
  closure hashed, so editing or deleting it invalidates the key; off-host its
  bytes cannot be verified, so an unverified target never matches a saved
  checkpoint or shard map), and an unresolvable closure as never matching
  anything, itself included. The closure is walked
  with local semantics, so the off-host staging refusals (more than 64
  include files or 32 MiB, an absolute `.lib` outside `$PDK_ROOT`) do not
  stop it and a nested edit is still seen on such decks. Decks without includes keep
  their fingerprint. Checkpoints and shard maps written earlier for decks
  with includes no longer match: the checkpoint is ignored and the shard map
  is refused with `resume_fingerprint_mismatch`.
