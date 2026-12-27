- **`klt extract`, `klt pex` and `klt lvs` show the control characters of an
  unknown `--label-layer` role as visible escapes in a `--format text` error**
  (#10875): `ExtractionDeck.with_label_layers` composed its message with the
  role as given, and each site that re-raised it carried the deck name alone,
  so an ESC in a role drove the terminal and a line break in it split the line
  into one that read like a `klt extract: ...` line of klt's own -- with and
  without `--pdk`, on every `klt pex` path, on a `--check --rerun` replay of a
  saved report, and on `klt lvs`, whose `layout.label_layers` reaches the
  same refusal. The deck registry's two refusals, a rejected `--deck-option`
  entry and an unknown label-layer role, now share one base that retains the
  caller's fields positionally; text escapes the deck name and each unknown
  role where the message inserts them, so several roles stay on one line and
  the available-role list reads as before. In `klt lvs`, Netgen keeps the
  error's cause chain and the KLayout worker sends the refusal on `LvsError`
  because pickle drops the chain. A role with nothing to escape keeps its
  spelling. The JSON envelope's `error.message`, the exit status and `str()`
  of the raised errors are unchanged.
