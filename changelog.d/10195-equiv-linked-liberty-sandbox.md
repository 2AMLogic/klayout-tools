- **`klt equiv` reads a liberty reached through a symbolic link under a
  sandboxed yosys** (issue #10195). A WASI-sandboxed build (e.g.
  `yowasp-yosys`) does not follow a symbolic link whose target is an
  absolute path, so a `liberty`, `liberty_fallback` or `blackbox_liberty`
  given as such a link passed request validation and then failed inside
  the engine as `File '<path>' not found or is a directory`, while the same
  request passed under a native build. The generated script now names
  `os.path.realpath` of each liberty input when it can be represented safely
  in the script. A link whose target contains a double quote, line break,
  wildcard character or backslash keeps its supplied path to preserve
  literal file selection. A target name that cannot be encoded as UTF-8
  also uses the supplied link path. The report's
  `gold` / `gate` path fields still echo the path as given. Verilog inputs
  (`sources`, `blackbox_verilog`) are deliberately left as given, because
  an `` `include `` lookup follows the file as named; when one of them
  fails that way under a sandboxed build, the error now appends a hint
  naming the path and the two remedies: replace the link with a copy of the
  file, or point `request.yosys_binary` / `$KLT_YOSYS_BINARY` at a native
  build. A link with a relative target is followed only while its target
  stays inside the same top-level directory.
