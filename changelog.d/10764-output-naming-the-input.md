- **`klt cut` and `klt fill` no longer replace their input when `-o` names it
  under another spelling** (#10764). Their guard compared the two resolved
  paths as text, so `-o IN.GDS` on a file system that ignores letter case (the
  macOS default), a quoted `-o '~/in.gds'` and `-o file:in.gds` each replaced
  the input and exited `0`. The output name is now followed to the file it
  denotes and compared with the input as a file, as `klt rescale` does, so
  each of these exits `1` with the usual `--output must differ from the input`
  error and the input keeps its bytes. A hard link to the input is refused
  too; it used to be replaced while the input kept its bytes. A separate
  output is unaffected.
