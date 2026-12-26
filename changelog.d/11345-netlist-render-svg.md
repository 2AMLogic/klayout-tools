- **`klt netlist --render <image.svg>` draws an xschem schematic to an SVG
  image with no display** (issue #11345). A third destination of the verb
  (`-o` | `--output-dir` | `--render`), under the same owned xschem
  invocation as the export: forced `-x -q -r`, the stock `devices/`
  library on the search path, `--rcfile` passed through verbatim (a relative
  path means the same as for `-o`), `--symbol-path`, the PDK environment, and
  the same `--timeout-s` SIGTERM→SIGKILL escalation on the renderer's whole
  process group. Success is a fresh image that parses as XML with an `<svg>`
  root in the SVG namespace and no DTD, moved over the destination in one step — never the exit
  status (xschem exits `0` and draws an empty sheet for a missing schematic)
  and never a file already at the destination. A run that hangs, draws
  nothing, draws something broken, reports that it could not read all of the
  schematic or a symbol, or could not execute an rc file, exits `1` and leaves
  the destination untouched. The whole sheet is framed, standalone texts
  included. A
  replaced image keeps its access bits. SVG is the only format: xschem's PNG export needs X11, so a
  destination without a `.svg` suffix is refused before the launch. An
  instance whose symbol xschem cannot load is drawn as its
  `---MISSING SYMBOL---` box, as in the editor, and reported as a
  `missing_symbols` warning taken from xschem's symbol lookup, hidden
  instances included; the netlist export still fails on the same
  schematic. The flags that only shape the SPICE export are usage errors
  (exit `2`) under `--render`, and `--backend batch` is refused. The render
  payload keeps `schema_version: 1` and reports `mode: "render"`,
  `status: "rendered"` and an additive `image` object (`path`, `format`,
  `bytes`, `content_hash`, `width`, `height`). The timeout escalation now
  judges the whole process group, for the netlist export too: a helper that
  ignores SIGTERM after xschem has exited is SIGKILLed.
