- **`klt sim` reports the path when it cannot create a deck-list unit directory**
  (#10266). Creation can fail if `--outdir` is unwritable, the filesystem is
  read-only, the unit path is too long, or a regular file or dangling symlink
  occupies `<outdir>/<unit-id>`. The command exits 1 with empty stdout.
  On stderr, `--format json` emits the existing `sim` error envelope and
  text mode prints a `klt sim:` line. Both name the unit path without a
  traceback. The JSON fields are unchanged.
