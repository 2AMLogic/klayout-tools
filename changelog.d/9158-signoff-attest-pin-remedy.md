- **`klt signoff --attest` says when a pinned `klt` cannot be installed and
  prints the bump-and-re-mint path** (issue #9158, additive: no JSON shape
  change, exit codes unchanged): the item-9 `tool_version` check only ever
  said that `pins.tools.klt` differs from the running build, which left a
  reader to guess between installing the pinned build and bumping the pin.
  On a failed check, `--attest` now asks PyPI whether
  `klayout-tools==<pinned>` exists and reports the answer beside the failing
  check. Not installable (`404`, which is always the answer for a `+local`
  or `.devN+...` build): the text output names every git-tracked inventory
  in the scan directory (`--repo-root`, defaulting to the checkout root)
  that pins the same version, plus the failing inventory. It prints
  `klt signoff --attest 9 --inventory <INV> --update-tool-pin -o
  <ENVELOPE>` for literal pins. For a reference it names the owner file and
  key to update, then prints the re-mint command without `--update-tool-pin`.
  Run these commands from the checkout root using the current fleet klt.
  Inconclusive (timeout after five seconds, no route, any other
  status): today's output plus one line saying so; the lookup never changes
  the exit code and never fails the run. Installable: the output is exactly
  what it was. The answer is also an additive top-level `pin_remedy` object
  (`tool`, `pinned`, `running`, `installable`, `checked`, `inventories`,
  `commands`, and `pin_owners` for references) on a failing `--attest 9`
  result and on a `--check` response
  whose re-attestation failed the pin check; it never enters the hashed
  `attestation.checks[]` or the `--output` envelope. The new `--offline`
  flag skips the lookup only (the inventories and commands still print, and
  the output says installability was not checked); without `--attest` it
  exits `2`, and `--record-run` refuses it. `docs/cli/signoff.md` also
  records the operator rule for attestation pins: pins follow the current
  fleet toolchain, a pin that cannot be installed is bumped in the same PR
  with every envelope sharing it re-minted, and hashes are never
  hand-edited.
