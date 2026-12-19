- **`klt lvs --check` now catches an edit inside a reference netlist's `.include`d files** (#9551).
  `environment.reference_sha256` pinned only the top-level file `reference.netlist`
  named, while KLayout's reader reads every file its `.include`/`.inc` lines reach. A
  device size edited in an included file flipped the verdict while the saved report kept
  checking `match` — the reference-side twin of the layout gap #8424 closed. A
  `reference.netlist` report now records `environment.reference_netlist_closure`, the
  resolved include closure with one SHA-256 per file (entry 0 the top-level reference, whose
  digest equals `reference_sha256`; the files as they sit on disk, never a converted scratch
  copy a `subckt-call` reference reads back), or
  `environment.reference_netlist_closure_error` saying why it could not be recorded —
  the same entries, resolver and limits as `layout_netlist_closure`. `--check` re-hashes
  each include and names any that moved (`drifted`, exit 3); a missing include, or one
  recorded `scope: "external"`, is `unverifiable` (exit 4); an unhashed
  `$VAR`/`$PDK_ROOT` include or a recorded error is listed under `skipped`.
  `--reference <ref>` re-walks the reference's includes from the given file, as
  `--layout <B>` does for the layout's. Both engines record it, `klayout-runset` included.
  A `gate-level-verilog` reference records neither key, so those reports are unchanged.
  Recording the closure never changes the compare, `.lib` sections are still not followed,
  and `reference_sha256` and `provenance.input.content_hash` are unchanged. A report written
  before this change checks exactly as before (an include edit stays invisible to it), and
  `--rerun` does not count a fresh report's added closure as drift against it.
