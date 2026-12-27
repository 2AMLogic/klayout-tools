- **`klt clip` no longer overwrites its input when `-o` names it** (#10882).
  `klt clip in.gds --region '[0, 0, 1, 1]' -o in.gds` wrote the clipped
  stream over `in.gds`, exited `0` and said nothing, so the original layout
  was gone; `--cell` behaved the same. `klt clip` now makes the check `klt
  cut` and `klt fill` already make (#10764): an output that is the input file
  is refused before the input is read, by the input's own path, another
  spelling of it, a symbolic or hard link to it, a `~/` path, a `file:`
  name, or a name in other letter case on a file system that ignores case.
  Each exits `1` with `--output must differ from the input: klt clip writes
  a new stream, it never edits the input in place`, writes nothing, and the
  input keeps its bytes. A separate output is unaffected.
