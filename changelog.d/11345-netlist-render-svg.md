- **`klt netlist --render <image.svg>` draws an xschem schematic to an SVG
  image with no display** (issue #11345). A third destination of the verb
  (`-o` | `--output-dir` | `--render`), under the same owned xschem
  invocation as the export: forced `-x -q -r --svg`, the stock `devices/`
  library on the search path, `--rcfile` passed through verbatim (a relative
  path means the same as for `-o`), `--symbol-path`, the PDK environment, and
  the same `--timeout-s` SIGTERM→SIGKILL escalation on the renderer's whole
  process group. Success is a fresh image that parses as XML with an `<svg>`
  root and no DTD, moved over the destination in one step — never the exit
  status (xschem exits `0` and draws an empty sheet for a missing schematic)
  and never a file already at the destination. A run that hangs, draws
  nothing or draws something broken exits `1` and leaves the destination
  untouched. SVG is the only format: xschem's PNG export needs X11, so a
  destination without a `.svg` suffix is refused before the launch. An
  instance whose symbol xschem cannot load is drawn as its
  `---MISSING SYMBOL---` box, as in the editor, and reported as a
  `missing_symbols` warning; the netlist export still fails on the same
  schematic. The flags that only shape the SPICE export are usage errors
  (exit `2`) under `--render`, and `--backend batch` is refused. The render
  payload keeps `schema_version: 1` and reports `mode: "render"`,
  `status: "rendered"` and an additive `image` object (`path`, `format`,
  `bytes`, `content_hash`, `width`, `height`).
