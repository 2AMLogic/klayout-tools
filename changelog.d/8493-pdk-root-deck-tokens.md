- **`klt drc`/`klt lvs`: PDK deck paths are recorded as `$PDK_ROOT/<relative>`,
  not the host's mount point** (#8493): `klt drc --engine klayout` now writes
  `deck` and `native_deck.deck_file`, and `klt lvs --engine klayout-runset`
  `deck_file` and `provenance.runset.deck_file`, as the same
  `"$PDK_ROOT/<relative>"` token `provenance.pin_order_sources[].path` already
  used (#5812) whenever the deck sits inside the resolved PDK root -- whether
  that root came from `--pdk-root`, from `$PDK_ROOT`, or was the install the
  deck was found in -- so a committed report no longer changes with where the
  PDK is mounted. A deck outside the root, and a relative `--deck-file` echo
  (#5795), stay as before. `--check`/`--check --rerun` (and `klt signoff`'s
  runset re-hash) place the token again on the verifying host -- its
  `--pdk-root` first, then the recorded variant's install, then `$PDK_ROOT` --
  so a report verifies from a relocated PDK mount; a token no root can place
  is the existing deck-not-found diagnostic, and the deck hash check gains an
  additive `resolved` key naming the file it hashed. `klt drc --check --rerun`
  now also replays a GF180 family-script run's whole `native_deck` block when
  it loaded no 3LM macro (it used to drop the block and report six leaves of
  drift on a report that reproduced exactly). Reports written before this
  change carry absolute paths and keep verifying. Same field types, no
  `schema_version` bump. See `docs/cli/drc.md` "--check" and `docs/cli/lvs.md`
  "klayout-runset".
