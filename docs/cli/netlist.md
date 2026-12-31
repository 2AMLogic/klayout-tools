# `klt netlist`

Export an **xschem schematic to a SPICE netlist, headlessly**, with a real
exit status — and verify that a committed netlist is still what the schematics
produce. This is the step immediately upstream of everything else `klt` does
on the SPICE side: it produces the netlist `klt sim` simulates and (eventually)
`klt lvs` compares a layout against. With `--render` the same verb instead
draws the schematic to an SVG image, also with no display
([Draw the schematic to an image](#draw-the-schematic-to-an-image---render)).
To check the exported netlist's device sizes against PDK per-device limits
before layout, run [`klt device-limits`](device-limits.md) on it.

```
klt netlist <schematic> (-o <netlist> | --output-dir <dir> | --render <image.svg>) [--check] [--block] [--black-box <name>]... [--subckt <name>] [--timeout-s <s>] [--rcfile <path>] [--symbol-path <dir>]... [--pdk <variant>] [--pdk-root <path>] [--xschem-binary <path>] [--backend local|batch] [--batch-root <dir>] [--batch-include <glob>]... [--batch-exclude <glob>]... [--format text|json]
```

- `<schematic>` — path to the xschem schematic to netlist (`.sch`). Checked
  for existence/readability **before** any subprocess is launched.
- `-o`, `--output` — write the top-level SPICE netlist to this file. Under `--check` this file is *read and compared*, never
  written. Parent directories are created as needed.
- `--output-dir DIR` — publish the original bytes of the top-level netlist and
  any fresh per-symbol `.spice` files under their xschem basenames. Choose one
  destination. Directory export requires local generation and accepts
  `--no-provenance-header`. It rejects `--check`, `--block`,
  `--black-box`, `--relative-paths`, and `--canonical-wrap`.
- `--render PATH` — draw the schematic to `PATH` as an SVG image instead of
  netlisting it, with no display. The same xschem, `--rcfile`, `--symbol-path`
  and PDK resolution as the export; the same `--timeout-s` escalation. Success
  is a fresh, well-formed image, never xschem's exit status or a file already
  at `PATH`. Must end in `.svg` (xschem's PNG export needs X11). Local backend
  only. See [Draw the schematic to an image](#draw-the-schematic-to-an-image---render).
- `--check` — do not write anything. Regenerate into a temp directory and
  diff against the committed file at `--output`, reporting `status: "match"`
  (exit `0`) or `"drifted"` (exit `3`). See
  [`--check`: the staleness gate](#--check-the-staleness-gate).
- `--block` — emit this schematic as an includable block rather than a
  testbench deck: uncomment xschem's commented top-level `**.subckt`/
  `**.ends` pair and drop the trailing `.end` it always appends. Off by
  default. See [Block mode](#block-mode-an-includable-subckt).
- `--black-box NAME` — keep the X calls to an externally supplied subcircuit
  and omit its deck-level definition. Repeat for each child. Each name must
  match a subcircuit called in the exported deck, case-insensitively. Use the
  same flags to generate and check a local single-file export. See
  [Missing child schematics](#a-symbol-that-loads-empty-or-a-missing-child-schematic-is-a-failure).
- `--subckt <name>` — with `--block --check`: compare only the top-level
  `.subckt <name>` definition of the committed deck at `--output` against the
  regenerated block, for a deck that concatenates several exported cells.
  Nothing else in the deck is compared. Local backend only. See
  [One cell of a multi-cell deck](#one-cell-of-a-multi-cell-deck---subckt).
- `--timeout-s` — wall-clock bound on the xschem run, in seconds (default
  `120`). Exceeding it is an error (exit `1`), never a silent empty result.
  See [Timeout and SIGKILL escalation](#timeout-and-sigkill-escalation).
- `--rcfile` — project-local `xschemrc` to load (symbol search path, PDK
  root), passed through to xschem as `--rcfile` verbatim (never generated).
  With `--pdk`/`--pdk-root` (or `$PDK`/`$PDK_ROOT`), the PDK root the
  `xschemrc` declares is cross-checked against the resolved PDK — see
  [PDK-root consistency](#pdk-root-consistency).
- `--symbol-path` — extra xschem symbol directory, repeatable. Each `DIR`
  (absolute-resolved) is on xschem's search path with or without an rc file,
  so a project's sibling `.sym` files resolve without an exported variable or
  an `--rcfile` edit. A directory an rc file already places, under any
  spelling, keeps that position and is not repeated; the others are appended,
  in the order given, after every entry the rc files set, so an rc entry
  holding a symbol of the same name wins (issue #11138). klt also exports the
  directories as `XSCHEM_USER_LIBRARY_PATH` (`DIR[:DIR…]`, ahead of any value
  already in the environment), for an rc file that places them itself; klt
  does not append values inherited in that variable. A missing or
  non-directory `DIR`, or one whose resolved name contains the path separator
  (`:`; `;` on Windows), is exit `1`. Under `--backend batch` see
  [Batch backend](#batch-backend): each `DIR` must be under the batch root.
  Recorded as `xschem.symbol_path`.
- `--pdk`, `--pdk-root` — resolve a PDK the same way `klt sim` does, to
  cross-check against `--rcfile`'s declared PDK root. See
  [PDK-root consistency](#pdk-root-consistency).
- `--xschem-binary` — the xschem executable to run (default: `xschem`,
  resolved on `PATH`), for a pinned install or a container wrapper. It never
  changes the forced flag set below.
- `--backend` — where xschem runs: `local` (this host) or `batch` (the
  batch runner). Default: `$KLT_NETLIST_BACKEND`, else `local`. See
  [Batch backend](#batch-backend).
- `--batch-root` — `--backend batch` only: the directory whose git-tracked
  files are uploaded (default: the schematic's git checkout).
- `--batch-include <glob>` / `--batch-exclude <glob>` — `--backend batch`
  only, repeatable: narrow the uploaded set to the files a schematic needs
  while keeping a repo-level root (see "What is uploaded").
- `--format` — `text` (default, a human-readable summary) or `json`.

### Export a split hierarchy

For a project rcfile with `set split_files 1`, use the directory destination
to keep the subcircuit definitions alongside the top-level deck.

```bash
klt netlist driver.sch --rcfile project.xschemrc --backend local \
  --output-dir build/netlists --format json
```

A run that generates `driver.spice`, `a.spice`, and `b.spice` reports
`"produced_files": ["a.spice", "b.spice", "driver.spice"]`. The `output` and
`netlist.path` fields name `build/netlists/driver.spice`. Its size and hash
describe xschem's original bytes. No provenance header or port rewrite is
applied. Other files already in the destination stay in place.

Directory export checks every delivered deck for unresolved symbols,
unevaluated `expr(...)`, and the [temporary netlist directory's
path](#a-deck-that-names-netlist_dir-is-a-failure-not-a-netlist) before
replacing any destination file. A child error identifies its filename and
line. With `--allow-unevaluated-expr`, the warning for a child includes its
basename in `file` and its bytes are preserved. Unresolved symbols still
prevent publication. xschem's stderr report of a missing symbol is read
after those deck checks, so a deck with an `IS MISSING` marker is reported
by name. A run with no marker in any deck fails on the stderr report and
replaces nothing.

With `--output FILE`, local generation still post-processes the top-level
netlist. If xschem also writes split siblings, the `split_netlists_omitted`
warning lists their basenames in `files` and echoes them to stderr.

## Why this verb exists

Every block repo on the open flow (xschem + ngspice) was hand-rolling the same
wrapper and rediscovering the same tool behaviours, one of which is silent
(issue #55). Three of those behaviours are absorbed here, once:

| Behaviour | What a hand-rolled wrapper does wrong | What `klt netlist` does |
| --- | --- | --- |
| Omitting `-x` **hangs** instead of failing | A command line without `-x` starts the GUI, writes a plausible-looking netlist, then never exits | The flag set is not caller-supplied — `-n -s -q -x -r` is always passed |
| Batch netlisting **exits non-zero on success** | `set -e` kills the script, or the script swallows `$?` and then has no error signal at all | A fresh output file can pass with a non-zero exit. A disk-undo failure rejects the export. |
| A committed netlist **drifts silently** | Nothing asks whether the committed netlist still matches the schematics | `--check` regenerates and diffs, exit `3` on drift |

### The forced flag set

`klt netlist` owns the xschem command line; there is no flag that lets a
caller supply their own. The invocation is always:

```
<xschem> -n -s -q -x -r [--rcfile <path>] --preinit <symbol probe> --tcl <forced Tcl> --command <layer report> -o <private temp dir> <schematic>
```

| Flag | Why it is forced |
| --- | --- |
| `-n` | Netlist the given schematic — the reason we are running at all. |
| `-s` | SPICE netlist format (this slice exports SPICE only). |
| `-q` | Quit once the command line has been processed. |
| `-x` | Do **not** use X. The load-bearing one — see below. |
| `-r` | Do not use readline, so a batch run can never block on an interactive Tcl prompt. |
| `--preinit` | Installs the probe that inspects loaded symbols before export. See [Empty symbols and missing child schematics](#a-symbol-that-loads-empty-or-a-missing-child-schematic-is-a-failure). |
| `--tcl` | Adds the `--symbol-path` directories and xschem's stock `devices/` library to the search path and reports the path it leaves. See [Stock `devices/` symbols](#stock-devices-symbols) and [The search path in the error](#the-search-path-in-the-error). |
| `--command` | Records the configured drawing layer count after the schematic loads. See [Short drawing and text records](#a-drawing-or-text-record-short-of-its-numbers-takes-the-next-line-with-it). |

`--tcl` is forced like the five flags, and like them it is not a caller-supplied option: its value is always the same one-line Tcl command, shown in [`xschem.argv`](#json-output) and in [Stock `devices/` symbols](#stock-devices-symbols).

**`-x` is forced because omitting it does not fail — it hangs, after
appearing to succeed.** Without `-x`, xschem initialises its full Tk GUI
*despite* the other batch flags. The netlist is written fine, and then the
process never exits: it sits in the Tk event loop, and a signal arriving
during teardown re-enters xschem's own non-async-signal-safe `sig_handler`,
which wedges permanently and **ignores SIGTERM** (so cleanup needs `kill -9`).
Nothing is printed — in a batch context stdout/stderr are usually redirected
away anyway — so the caller sees an idle process, a plausible netlist on disk,
and no error. This was hit twice in production repos: gf180-bandgap
(2026-07-31, wedged in `sig_handler`, orphaned for over an hour) and sg13g2-vco
(2026-10-01, `design/netlist.sh` calling `xschem -n -q -r`). With `-x` the
identical netlist completes in ~0.1 s.

Because the flag cannot be dropped from a copy-pasted command line here, that
failure mode is not expressible through this verb.

### `-o` always points at a private temp directory

The export is judged — and, under `--check`, diffed — *before* anything is
written where a consumer could read it. A hung or half-written run therefore
cannot leave a plausible-looking artifact behind at `--output`, which is
precisely how the gf180-bandgap netlist went silently stale (missing an entire
subcircuit) while a wedged xschem was still "running". The temp directory is
removed before the command returns. A symbol that names that directory
through `$netlist_dir` is therefore refused rather than exported with a path
that does not exist, as the next section describes.

## A deck that names `$netlist_dir` is a failure, not a netlist

A symbol's `spice_sym_def` may include a file through `$netlist_dir`, the
directory xschem writes into (`tcleval(.include $netlist_dir/amp.txt)`).
xschem's own `test_ne555.sch` does this through `ne555.sym`. Here that is
[the private temp directory](#-o-always-points-at-a-private-temp-directory),
removed before the command returns, so the deck would name a directory that
no longer exists, on a path that is new on every run. Measured on xschem
3.4.7 before this check: `-o` reported `generated` with no `warnings` while
the deck held `.include <temp dir>/amp.txt`, `--check` straight after
reported `drifted` (only the directory name differed), and `--output-dir`
delivered the same path.

The path cannot be rewritten in the finished deck, because the deck may
already be wrong. While netlisting, xschem opens that include to take the
symbol's pin order from its `.subckt` line, and the temp directory is empty,
so the order comes from the symbol. Measured on xschem 3.4.7 with a symbol
`amp2` whose pins are `A` then `B`, on nets `NA` and `NB`, and an include
that declares `.subckt amp2 B A`:

| Where xschem looks for the include | Instance line |
| --- | --- |
| `klt netlist`: the empty temp directory | `x1 NA NB amp2`, the symbol's order. |
| Plain `xschem -o DIR`, file absent from `DIR` | `x1 NA NB amp2`, the same. |
| Plain `xschem -o DIR`, file present in `DIR` | `x1 NB NA amp2`, following the file. |

The export is therefore refused: exit `1` with
`error.code: "netlist_dir_leak"`, and nothing is written, in every mode.

- Every delivered deck is read for the directory's path, as `-o` gave it to
  xschem and in its resolved form, with or without a file name after it (`cd
  $netlist_dir` leaks the same path as an include does). With `--output-dir`
  that is the top deck and each split sibling, and the error names the file
  and line.
- xschem's stdout is read for its report that it could not open such an
  include (`has_included_subcircuit: error opening file <temp dir>/...`).
  With `-o`, a [split sibling](#export-a-split-hierarchy) the delivery omits
  can be the only deck that holds the path; this report is what still fails
  the run.
- `--check` fails with this cause instead of reporting `drifted`.

There is no flag to accept it. Refer to the file by a path that depends
neither on the netlist directory nor on where `klt` was started:

- an absolute path; or
- `tcleval(.include [abs_sym_path amp.txt])`, with the file's directory on
  `XSCHEM_LIBRARY_PATH` (for example `append XSCHEM_LIBRARY_PATH :<dir>` in
  the `--rcfile`).

Do not use `[pwd]`: it is the directory `klt` was started in, not the
schematic's. `abs_sym_path` falls back to that same directory when the file is
not on `XSCHEM_LIBRARY_PATH`. Measured on xschem 3.4.7 with the symbol above
and the file beside the schematic, from the schematic's directory and from
another one:

| Form | Started in the schematic's directory | Started elsewhere |
| --- | --- | --- |
| `[pwd]/amp2.txt` | `x1 NB NA amp2` | `x1 NA NB amp2`, file missing. |
| `[abs_sym_path amp2.txt]`, directory on the path | `x1 NB NA amp2` | `x1 NB NA amp2` |
| `[abs_sym_path amp2.txt]`, directory not on the path | `x1 NB NA amp2` | `x1 NA NB amp2`, file missing. |

A wrong row raises no error: the status is `generated`, `warnings` is empty,
and `--check` from the same directory reports `match`. The deck holds the
file's absolute path, so a checkout at another location writes a different
include line. Under `--backend batch` the runner's `klt` applies the same
check, and `netlist_dir_leak` is the `error.code` the client reports.

## Timeout and SIGKILL escalation

Every run is bounded by `--timeout-s`. xschem is launched in its **own
session** (and therefore its own process group), and on timeout:

1. SIGTERM is sent to the whole process group;
2. if anything in the group is still alive after a short grace window, even
   when xschem itself has already exited, **SIGKILL** is sent to the whole
   process group.

Neither half is boilerplate. SIGTERM alone is not sufficient — a wedged xschem
routes SIGTERM straight back into the re-entered handler it is stuck in and
effectively ignores it. And the *group*, not just the process, because
signalling only the parent orphans whatever xschem spawned (issue #55 observed
an xschem orphaned to `launchd` for over an hour after its parent exited).

A timeout is reported as a clean application error (exit `1`) whose message
names the bound, which signal actually stopped it, that the whole group was
signalled, the known cause, and that **no netlist was written**:

```
klt netlist: xschem did not complete within 120.0s and was stopped (SIGTERM was
ignored, so it was SIGKILLed); its whole process group was signalled, so nothing
was left running. A batch netlist normally takes well under a second, so this is
a hang rather than slow work: ...
```

## Draw the schematic to an image: `--render`

`klt netlist <schematic> --render <image.svg>` draws the schematic instead of
netlisting it, with no display: the picture an agent needs to check a drawing
— overlapping labels, stacked symbols — without opening the editor (issue
#11345). It is a mode of this verb because the picture must show what the
export sees: the same xschem, the same `--rcfile` passed through verbatim (a
relative path is relative to the working directory, for the image exactly as
for the netlist), the same `--symbol-path` and PDK environment, and the same
stock `devices/` library on the search path
([Stock `devices/` symbols](#stock-devices-symbols)). Its `--tcl` command
makes the same two appends as the export's, so `--symbol-path` works with or
without an rc file; it only leaves out the search-path report.

```bash
env -u DISPLAY -u WAYLAND_DISPLAY \
    klt netlist tests/data/netlist/shorted_pins.sch --render shorted_pins.svg
```

Parent directories are created as needed. A symlink destination is written
through to its target; an existing image must be writable and keeps its access
bits; a new one gets the caller's umask.

**SVG is the format, and the only one.** The destination must end in `.svg`
(case-insensitive) or the command exits `1` before xschem is launched. xschem
draws an SVG with no X server, through a `--command` script klt supplies
(`xschem print svg`). Its PNG export needs X11 — measured on 3.4.7 with
`DISPLAY` and `WAYLAND_DISPLAY` unset, a PNG request writes nothing and says so
— and the SVG export asked to write `out.png` writes SVG bytes under that name,
which klt refuses to pass on. Rasterize the SVG elsewhere if a consumer needs
pixels.

**What is in the picture.** What xschem draws for the sheet: wires, each
instance's symbol graphics, and the texts it shows for them — pin labels,
`lab_pin` / `lab_wire` labels, instance names and values. A wire's own `lab=`
attribute is not drawn as text by the plot export (measured on 3.4.7), so a
net name reaches the picture through a `lab_wire` or `lab_pin` symbol, as in
the editor. The canvas is `1000x700`, reported as `image.width` /
`image.height`; the drawing is vector, so it stays sharp at any zoom.

**The whole sheet is framed.** Without an X server xschem's own framing covers
wires, shapes and symbols but not the sheet's standalone texts (measured on
3.4.7), so a note beside the circuit would be cut off. klt adds those texts to
the initial plot area. It then checks the positions, font sizes and expanded
text in the SVG itself and enlarges the view box when a label extends beyond
the plot. The canvas stays at 1000 by 700 pixels. To enlarge it, klt edits
xschem's file in place rather than serializing it again: it adds `viewBox` to
the root and moves the background rectangle to match. Element names, namespace
declarations and every other byte are as xschem wrote them. `image.bytes` and
`image.content_hash` describe the published file, edits included.

**Success is a fresh, well-formed image — never the exit status, and never a
file already at the destination.** As for a netlist, xschem's exit status is
recorded and not trusted: for a schematic that does not exist it exits `0` and
draws an empty sheet (which is why the schematic is checked before the
launch). xschem draws into a private temp directory, removed before the
command returns. klt reads the image there, requires it to be well-formed XML
with an `<svg>` root in the SVG namespace and no document type declaration,
and reads the completed symbol report before replacing the destination **in
one step**. A run that hangs,
draws nothing or draws something broken exits `1`, puts nothing on stdout under `--format json`, and
leaves whatever was already at the destination untouched: a file from an
earlier run is never mistaken for this one's output, and no partial image is
ever published.

**An rc file xschem cannot execute is a failure.** xschem 3.4.7 reports
`Tcl_AppInit() error: can not execute …`, carries on with whatever libraries it
has left, and exits `0`, so it can draw stock symbols where the project's own
were meant. The run exits `1`, quotes the report and leaves the destination
untouched.

**A file xschem could not read in full is a failure.** Given a truncated or
damaged schematic or symbol, xschem 3.4.7 exits `0` and draws the records it
did read. When it reports that (`EOF reached, malformed {...} string input`,
`missing fields`, `premature end of ascii block` or `SKIP RECORD`), the run
exits `1`, quotes those lines and leaves the destination untouched. This is
stricter than the export: `klt netlist -o` fails on a dropped instance or wire
record, but still writes a netlist when the damaged record only affects the
drawing (a short `L` line record, measured on 3.4.7). A valid
empty schematic still renders. The input must be a regular file, which may
be reached through a symlink. A top-sheet instance with an empty symbol
reference also fails the render with `empty_symbol_reference`; the diagnostic
identifies the source line and record.

The run is bounded by `--timeout-s` with the same
[escalation as a netlist](#timeout-and-sigkill-escalation), on the renderer's
whole process group: a stuck renderer, and anything it spawned, is gone
within the bound plus a bounded cleanup, and the message ends `No image was
written to <destination>: a file already there is untouched.` Under
`--render`, `--timeout-s` must be positive, finite and at most `2000000`; any
other value exits `1` before xschem is launched.

**A symbol xschem cannot load is drawn as a box, and reported.** The instance
appears as a `---MISSING SYMBOL---` placeholder, exactly as in the editor, so
the picture is still published (`status: "rendered"`, exit `0`) — never
silently: `warnings` carries a `missing_symbols` entry (`count` unresolved
instances of the sheet, `symbols` their references), echoed to stderr. Both
come from xschem's symbol lookup, not from the picture: an instance with
`hide=true` counts although its box shows no text, and a label spelling the
placeholder's words does not. `klt netlist` without `--render` still fails on
the same schematic (see
[An unresolved symbol is a failure](#an-unresolved-symbol-is-a-failure-not-a-netlist)).

`--render` is local-only: `--backend batch`, or an exported
`$KLT_NETLIST_BACKEND=batch`, is refused with the way out (`--backend
local`). The flags that only shape the SPICE export — `--check`, `--block`,
`--subckt`, `--ignore-comments`, `--relative-paths`,
`--no-provenance-header`, `--canonical-wrap`, `--allow-unevaluated-expr`,
`--erc` — do not apply: each is a usage error (exit `2`) naming the flag,
never something silently ignored.

A render's payload (the `xschem` and `diagnostics` blocks are the netlist's,
abridged here):

```json
{
  "schema_version": 1,
  "schematic": "tests/data/netlist/shorted_pins.sch",
  "mode": "render",
  "status": "rendered",
  "image": {
    "path": "shorted_pins.svg",
    "format": "svg",
    "bytes": 3986,
    "content_hash": "sha256:bc63610e54e7a68959a09d9619e04de468cc78c4e0f6176060078fbf356c45d4",
    "width": 1000,
    "height": 700
  },
  "xschem": {
    "binary": "xschem",
    "version": "3.4.7",
    "forced_flags": ["-x", "-q", "-r"],
    "exit_status": 0,
    "exit_status_trusted": false
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `image.path` | string | The `--render` destination exactly as given. |
| `image.format` | string | Always `"svg"`. |
| `image.bytes` | integer | Size of the published image. |
| `image.content_hash` | string | `sha256:<hex>` of the published image's bytes. |
| `image.width`, `image.height` | integer \| null | The `<svg>` element's `width` / `height` when each is a plain pixel count; `null` otherwise. |
| `xschem` | object | The same block as a netlist's, with `forced_flags` `["-x", "-q", "-r"]` and the `--command` drawing script in `argv`. |
| `pdk` | object | Only when a PDK resolved, as for a netlist. |
| `warnings` | array\<object\> | Only when something was reported: `missing_symbols`, or `pdk_variant_unestablished`. Each entry carries a `message`. |

`output`, `netlist`, `instances`, `block` and `drift` are absent in a render.

Verification status: pinned by `tests/test_netlist_render.py`,
`tests/test_netlist_render_publish.py` and
`tests/test_netlist_render_cli.py` against a stub `xschem` (the forced flags,
the private directory, a renderer that draws nothing, one that hangs after a
partial write while ignoring SIGTERM, a destination holding known bytes, the
usage errors) and by `tests/test_netlist_render_real_xschem.py` against real
xschem with no display (both fixtures, and the project rc file given by a
relative path to `--render` and to `-o` alike; a text outside the circuit, an
rc file that fails, and hidden unresolved instances). The framing of standalone
texts is pinned by `tests/test_netlist_render_sheet.py`.

## Unevaluated `expr()` is a failure, not a netlist

Older xschem releases do not evaluate a symbol's `expr(...)` attributes, so
they write a perfectly "fresh" `.spice` that still contains the literal
`expr(...)` — which ngspice cannot load. After the export (and after `--block`
post-processing) the netlist is scanned, outside `*` comment lines, for an
`expr` token followed by `(` (whitespace allowed; longer identifiers such as
`myexpr(` do not match). A hit is an error (exit `1`) with
`error.code: "unevaluated_expr"`; the message names the first offending line,
the detected `xschem.version` (or `unknown`), and the minimum release reported
to evaluate `expr()` (3.4.5 — taken from issue #3482, not verified against
xschem's release notes). It applies to `--check` too, which fails with this
cause instead of reporting `drifted`, and nothing is written. Under
`--backend batch` the same code is returned.

### `--allow-unevaluated-expr`

For a caller that evaluates `expr()` itself downstream, `--allow-unevaluated-expr`
downgrades this one gate to a warning: the netlist is written (or, with
`--check`, compared) as xschem produced it and the run exits `0`/`3` as usual.
The condition is never silent: a `klt netlist: warning:` line goes to stderr
and `--format json` gains an additive `warnings` array (present only when
non-empty; entries are discriminated by their `code`, see the next section)
with an entry
`{"code": "unevaluated_expr", "line": N, "snippet": "...", "xschem_version": "..."}`
for the first offending line. A netlist with no `expr(` is unchanged. It works
with `--block`, does **not** relax the `unresolved_symbol` gate, and combined
with `--backend batch` is a usage error (exit `1`) — the runner applies the
gate itself.

### `pdk_variant_unestablished` — a defaulted PDK variant is a warning, not a fact

When no PDK variant was selected (`--pdk` and `$PDK` both unset) and the
resolved root holds more than one variant, the variant `klt netlist` resolves
is a sorted first-match default — a guess, not something the run can stand
behind (issue #5639). A provenance record asserting the guess would be worse
than none, so the netlist is still written, the exit code is unchanged, but
the run never asserts it as fact:

- the `** klt-netlist-inputs:` record line carries `"pdk_variant": null`
  (the other fields are unaffected);
- the additive `warnings` array gains an entry
  `{"code": "pdk_variant_unestablished", "variant": "<default taken>", "alternative_variants": ["..."], "root": "<abs root>", "message": "..."}`
  naming the default and the alternatives;
- a `klt netlist: warning:` line goes to stderr, in both output formats.

Passing `--pdk <variant>` — as `--backend batch` already requires — or
exporting `$PDK` records that variant and silences the warning. A
single-variant root, and a run with no PDK in play (`pdk_variant` was already
`null` there), behave exactly as before. This is never a gate: `--check`'s
`status` is unchanged, and on a committed netlist written before this
behaviour only `drift.inputs.changed` gains `pdk_variant`.

## An unresolved symbol is a failure, not a netlist

When xschem cannot find an instance's symbol, it usually writes a SPICE comment
such as `*  E1 -  no_such_device  IS MISSING !!!!`. If the instance has its own
`format`, xschem can emit a device card with no terminal nodes. It still reports
`l_s_d(): Symbol not found: <symbol>` on stderr. When a schematic serves as
a symbol, xschem builds its terminal list from the pin symbols inside it.
A missing pin can silently drop a terminal from the device card. In that case
xschem reports `l_s_d(): unable to open file to read schematic: <path>`.

`klt netlist` checks the exported SPICE for `IS MISSING` and xschem's full
stderr for either lookup diagnostic, even after other text on the same line.
A marker or diagnostic triggers exit `1` with
`error.code: "unresolved_symbol"` before writing output or comparing a
committed netlist with `--check`. The message gives the first marked SPICE line
and its number when present, or the symbol name from stderr when xschem printed
one, along with the rc file, the PDK environment and the symbol search path
([next section](#the-search-path-in-the-error)). This check is always active,
including on a batch runner. The batch client also checks the collected SPICE
for the marker.
For xschem's stock `devices/` symbols, see
[Stock `devices/` symbols](#stock-devices-symbols).

### The search path in the error

The local backend lists the entries of `XSCHEM_LIBRARY_PATH` in search order
after all rc files have run. The list appears in both forms of
`unresolved_symbol`, whether klt found an `IS MISSING` marker or a lookup
failure on stderr (issue #10845).

```
klt netlist: the netlist has an unresolved symbol at line 6: '*  R2 -  nothere  IS MISSING !!!!'. xschem could not netlist the instance correctly, so nothing was written. xschem ran with --rcfile design/xschemrc and PDK_ROOT=/pdks PDK=sky130A (exported by klt). Symbol search path (xschem's XSCHEM_LIBRARY_PATH, in search order): 1. '/pdks/sky130A/libs.tech/xschem' (xschem default or rc file); 2. '/project/design/syms' (klt: --symbol-path); 3. '.' (klt: working directory); 4. '/share/xschem/xschem_library' (klt: stock devices library). Fix the symbol path or library.
```

The text message quotes each path and escapes control characters. The JSON
`path` field preserves the original value. Each entry identifies its source.

- `klt: --symbol-path`: a directory given with `--symbol-path`, whether an rc
  file placed it (listed in that position, as the rc file spelled it) or the
  forced `--tcl` command appended it. Every such directory is listed.
- `klt: working directory` (the entry `.`) and `klt: stock devices library`:
  appended by the forced `--tcl` command
  ([Stock `devices/` symbols](#stock-devices-symbols)).
- `xschem default or rc file`: every other entry. klt does not guess which rc
  line added one, and `--pdk` is never the source of an entry: it adds none;
  an rc file adds the PDK's directory through `PDK_ROOT`/`PDK`.

An entry that does not exist on disk is listed as it was given. xschem 3.4.7
looks only in entries that exist, so such an entry contributes nothing to the
search. A path with no entry at all is reported as `empty, so xschem searched
only its working directory`.

Under `--format json` the same list is `error.symbol_search_path`, an array of
`{"path": "<entry>", "source": "<label>"}` objects in search order, with
`source` one of `xschem_default_or_rc_file`, `klt_symbol_path`,
`klt_working_directory` and `klt_stock_library`. Additive.

Where the path cannot be read, the run still fails with `unresolved_symbol`
and the message says `The symbol search path is unavailable: klt could not
read it.` The `error.symbol_search_path` field is then absent. This can happen
when an `--xschem-binary` wrapper omits the report, or when the batch client
checks the collected SPICE without a local xschem run.

### Reading stderr lookup failures

**An instance left out of the netlist counts too.** The stderr report fails
the run even when the only instance that uses the missing symbol has
`spice_ignore` set, with or without `--check`. There is no flag to accept it:
make the symbol resolvable or remove the instance. xschem prints the report
while it loads the schematic, before it decides which instances to netlist, so
the report is the same for an ignored instance and for one that is netlisted,
and it does not name the instance. Measured on xschem 3.4.7 with three
resistors in series, the middle one ignored:

| Middle instance | Netlist when its symbol is missing |
| --- | --- |
| `spice_ignore=true` or `open` | Identical to the netlist with the symbol loaded. |
| `spice_ignore=short` | Wrong. The outer resistors are no longer connected: a symbol that did not load has no pins to short together. No `IS MISSING` marker is written. |

A missing instance used only for drawing inside a `.sym` file can produce the
same file-read diagnostic as a missing pin. The export fails in both cases,
even when the drawing has no effect on the netlist.

**The stderr report can carry no symbol name.** xschem prints the reference
after expanding the `@` tokens in it. That, or a line break at the start of
the reference, can leave nothing after `Symbol not found:` on the report's
line. Measured on xschem 3.4.7, with a custom `format` on the instance so that
no `IS MISSING` marker is written:

| Symbol reference | Name in xschem's report |
| --- | --- |
| `@lib/nfet_03v3.sym`, with or without `lib` set on the instance | None. |
| `@model.sym` with `model` set on the instance, and `@sym` | None. |
| A reference that starts with a line break | None on that line. The reference follows on the next line. |
| `no_such_lib/@model` with `model=nfet_03v3` | `no_such_lib/nfet_03v3` |

A run fails on a report without a name as it does on one with a name. The
message then says that xschem printed no name, and gives `@lib/nfet.sym`,
`@model.sym` and a leading line break as forms to look for. When xschem names
one missing symbol and not another, the message gives the first name.

## A record without `{...}` is a failure, not a netlist

Most records in an xschem schematic end in a `{...}` property string, which
may be empty: a wire is `N x1 y1 x2 y2 {}`. xschem looks for that string by
skipping to the next `{`, line breaks included. In

```
N 0 30 100 30
C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}
C {devices/res.sym} 100 0 0 0 {name=R2 value=2k m=1}
```

the wire takes `{devices/res.sym}` from the next line, xschem discards the
rest of that line, and `R1` is absent from the netlist. The only trace is a
`SKIPPING |...|` line on stderr with the discarded text, which xschem also
prints for spaces after a complete record. xschem itself writes the braces, so
this affects hand-written and generated schematics.

An intervening comment can hide the same loss. With `# bias {` between the
bare wire and `R1`, xschem opens the wire's property string inside the comment
and closes it at the end of `{devices/res.sym}`. The error identifies the wire
and the `R1` line. Giving the wire its own `{}` keeps both resistors.

`klt netlist` reads the schematic records itself. A record whose string lies
past text on a later line is an error (exit `1`) with
`error.code: "record_without_braces"`, and nothing is written. It applies to
`--check` too, which fails with this cause and leaves the committed netlist as
it was, and to `--output-dir`, which publishes no file. It is on by default;
there is no flag. To fix it, give the record its own `{...}`, or remove it.

`error.records_without_braces` lists the first 20 records, and
`error.record_without_braces_count` is how many were found:

| Field | Type | Description |
| --- | --- | --- |
| `schematic` | string | The schematic file: the path given on the command line, or the path the export names for a subcircuit. |
| `line` | integer | The line the record starts on. |
| `record` | string | The record, with each run of white space as one space, cut to 200 characters. |
| `consumed_line` | integer | The line on which the text it consumed starts. |
| `consumed` | string | That text, in the same form. |

### Which schematics are read

Several checks on this page read the schematics instead of the export,
because the export carries no trace of what they look for. They all read the
same files the same way (issue #10588): the top schematic, then each
subcircuit schematic the export names in a `** sch_path:` comment, each file
once, and the records in it as xschem's own reader does, so each check names
the same record for the same bytes.

Not read: a file that cannot be read on this host, and a generator program,
whose output is not on disk. A named file is a generator program when the
deck says xschem ran it (`* expanding symbol: gen.py(1) # of pins=2` above the
`** sym_path:` and `** sch_path:` lines), when it starts with `#!`, or when it
is executable and does not start with a `v {...}` record, which every
schematic xschem saves does. The top schematic is read whatever its
permissions. A record without braces in a generator's output is therefore
not detected.

**Measured (xschem 3.4.7, local backend):**

- A wire, line, box, arc, polygon, text or `G` record without its string loses
  the instance on the next line, in the top sheet. The wire was also measured
  in a subcircuit's schematic.
- The run fails whether or not the consumed record would have reached the
  netlist.
- These still generate: `{}` on a line of its own after the record, comment
  lines between the two, coordinates split over two lines, and spaces after a
  complete record. So does a schematic whose last record has no string,
  because xschem keeps that record.
- A record's own string that is opened and never closed is not detected. Its
  text can span lines, so it reads as one long property string. A `{` in a
  comment after a bare record is detected whether or not it is ever closed.
- A drawing or text record with missing numeric fields can also consume an
  instance. See [Short drawing and text records](#a-drawing-or-text-record-short-of-its-numbers-takes-the-next-line-with-it).
- A lone `C` before a complete instance can trigger this check even when
  xschem keeps the instance. The same can happen with a bare drawing on an
  out-of-range layer if the exporter omits its configured layer count.

`--backend batch` runs `klt netlist` on the runner, so it returns this code
when the runner's `klt` has this check. That was not measured.

## An empty symbol reference is a failure, not a netlist

An instance record whose symbol reference is empty, such as
`C {} 0 0 0 0 {name=M1 model=nfet_03v3}`, names no symbol to netlist. xschem
drops the record while it loads the schematic and reports nothing about the
instance: the `.spice` it writes has no card and no comment for `M1`. A
hand-written or generated schematic can hold such a record.

`klt netlist` reads the schematic records itself. A hit is an error (exit `1`)
with `error.code: "empty_symbol_reference"`, and nothing is written.
`error.empty_symbol_references` lists up to 20 records, and
`error.empty_symbol_reference_count` is how many were found:

| Field | Type | Description |
| --- | --- | --- |
| `schematic` | string | The schematic file: the path given on the command line, or the path the export names for a subcircuit. |
| `line` | integer | The line of the record's `C` tag. |
| `record` | string | The record, with each run of white space as one space, cut to 200 characters. |

It applies to `--check` too, which fails with this cause instead of reporting
`match` or `drifted`, and leaves the committed netlist as it was. This is on
by default; there is no flag.

The top schematic is read, and so is each subcircuit schematic the export
names in a `** sch_path:` comment, as every check on this page that reads the
schematics reads them (see [Which schematics are read](#which-schematics-are-read)).
A named file that cannot be read on this host is skipped. For a generated
subcircuit, xschem records the path to the generator program. Its emitted
schematic exists only during export, so an empty reference in that output can
still produce a `generated` or `match` result.

A reference that holds only spaces (`C { }`) is not empty:
xschem looks for a symbol of that name, so the instance is an
[unresolved symbol](#an-unresolved-symbol-is-a-failure-not-a-netlist) and
this check does not report it.

xschem's stderr does not identify the instance. For the record above it prints
`SKIPPING | 0 0 0 0 {name=M1 model=nfet_03v3}|`, which is its report of any
text left on a record's line. A valid instance followed by two spaces prints
`SKIPPING |  |` and netlists correctly, and a dropped record whose placement
fields are on the next line prints no `SKIPPING` line.

**Verified (xschem 3.4.7, local backend):** the record is dropped, and the run
now fails, when it stands alone, beside a valid instance, without placement
fields, with its fields or its `{}` on the next line, and in a subcircuit's
schematic. A valid instance followed by two spaces, or by text shaped like
the tail of an instance record, still generates the same netlist (#10545).

## A symbol that loads empty, or a missing child schematic, is a failure

xschem 3.4.7 can produce a fresh SPICE file even when a device or a block's
contents are missing. The local backend checks for two failures before it
writes or compares the export.

- **`empty_symbol`**. An instance on the top sheet loaded without symbol
  properties, pins or visible geometry. A zero-byte `.sym` or a generator
  that produces no symbol can cause this. For example, a MOS instance with
  an explicit `format` may keep its model and parameters but lose all four
  terminals. Without a `format`, the entire device can disappear.
  `error.instance` and `error.symbol` identify it. The check inspects
  xschem's loaded instances, including embedded and generated symbols.
  Working labels, logos and code blocks can have no device card. Instances
  that xschem ignores or shorts for SPICE are skipped.
- **`missing_schematic`**. xschem reports a schematic it could not open
  and an instance in the export calls the empty `.subckt` produced for
  that file. `error.schematic` gives the path from xschem's diagnostic.
  This also covers nested children and split-file exports. A valid
  `schematic=` redirect can leave an unused empty definition under the
  default name. That export still succeeds. A missing child called with
  `spice_stop=true` still fails. To declare a black box in xschem, set
  `type=primitive` or `spice_sym_def` on the **symbol**. Setting these
  attributes on the instance does not declare the child external.

Both errors exit `1`. Under `--check` the committed file stays intact.
Under `--output-dir` the error occurs before publication. The client of
`--backend batch` relies on the runner's local export checks.

When the symbol belongs to another project and a pinned SPICE file supplies
the child, pass its exported subcircuit name to both commands.

```bash
klt netlist top.sch --symbol-path ../symbols --block --black-box child -o top.spice
klt netlist top.sch --symbol-path ../symbols --block --black-box child -o top.spice --check
```

For example, both commands keep `x1 na nb child` and omit the exported
`.subckt child` body, including the empty placeholder xschem emits for a
missing schematic. Include the pinned child netlist alongside `top.spice`.
The call follows the symbol's pin order. The caller must verify that the
external definition declares its ports in that order.

Repeat `--black-box` for multiple children. An unmatched name fails before
writing. An undeclared missing child that the deck still calls raises
`missing_schematic`. The option requires `-o` and the local backend.

## An include xschem could not open is a warning, not a failure

A symbol's `spice_sym_def` may `.include` a file whose `.subckt` line gives
the pin order, so that an instance line follows the file and not the symbol.
When xschem cannot open the file it keeps the symbol's own pin order and
reports that on stdout:

```
has_included_subcircuit: error opening file <name>: couldn't open "<name>": no such file or directory
```

Nothing in the netlist says which of the two orders was written. `klt netlist`
reads xschem's whole stdout for that report, whatever path it names, and adds
a `warnings` entry; `status`, the exit code and the netlist bytes are
unchanged:

```json
{"code": "include_not_opened", "file": "<name>", "message": "..."}
```

It warns instead of failing because some decks name an include that exists
only where the simulation runs. An include that should exist here gives a
wrong pin order, so fix its path rather than the warning.

- `file` is the name as xschem printed it. One entry is added per name, in
  the order reported: measured on xschem 3.4.7, xschem prints the report once
  per instance, and two instances of the symbol give one entry.
- The name can span lines. Measured on xschem 3.4.7, a `spice_sym_def` whose
  `.include /abs/amp2.txt` is followed by a second line, `.param extra=1`,
  makes xschem take the whole rest of the attribute as the file name, so the
  report starts `error opening file /abs/amp2.txt` and the name continues on
  the next line. The file exists in that case and is still not opened.
- The report describes the xschem run and not one deck, so the entry is added
  in every mode: with `-o`, with `--output-dir`, and with `--check`, whose
  `status` is unchanged. With `-o` it is added when the deck that carries the
  include is a [split sibling](#export-a-split-hierarchy) the delivery omits.
- The report is read from the whole stdout, so it counts when it has already
  left the capped `diagnostics.stdout` tail.
- A `klt netlist: warning:` line carrying the entry's `message` goes to
  stderr in both output formats.
- A failing gate still fails the run: `unresolved_symbol` and the other
  checks above run first, and nothing is written.

Measured on xschem 3.4.7 with a symbol `amp2` whose pins are `A` then `B`, an
instance on nets `NA` and `NB`, and
`spice_sym_def="tcleval(.include [pwd]/amp2.txt)"`, where `amp2.txt` beside
the schematic holds `.subckt amp2 B A`:

| `klt netlist` started in | Instance line | Status | `warnings` | `--check` |
| --- | --- | --- | --- | --- |
| the file's directory | `x1 NB NA amp2` | `generated` | none | `match` |
| any other directory | `x1 NA NB amp2` | `generated` | `include_not_opened` | `match`, with the same entry |

`tcleval(.include [abs_sym_path amp2.txt])` behaves the same when the file's
directory is not on `XSCHEM_LIBRARY_PATH`: the entry names the directory
xschem fell back to. `klt netlist` does not change how xschem resolves an
include, and does not recover an order from the file.

If xschem opens the file and finds no `.subckt` matching the symbol's name,
it prints `has_included_subcircuit: <symbol>: no matching .subckt found in
spice_sym_def. Ignore` and keeps the symbol's pin order. This case produces
no `include_not_opened` warning.

Under `--backend batch`, the client forwards the runner's `warnings` unchanged
in generate and `--check` modes. If the runner reports `include_not_opened`,
the client prints its message on stderr. Its `file` field names the path xschem
tried to open on the runner.

## `diagnostics` and `--erc`

Every local-backend payload carries `diagnostics`: `stdout` / `stderr` from
xschem (each capped to the last 4096 bytes, with `stdout_truncated` /
`stderr_truncated` flags). Additive; nothing else changes.

xschem 3.4.7 has no `-erc` flag, but its netlister prints findings such as
`Error: undriven node: #net1` during a normal run. `--erc` fails the run
(exit `1`, `error.code: "erc_findings"`, `error.findings` /
`error.finding_count`) when any `Error:` line appears on stdout/stderr, and
nothing is written. Without `--erc` behaviour and netlist bytes are unchanged.
Local backend only: `--backend batch` rejects `--erc`.

**Verified (xschem 3.4.7):** a dangling wire (undriven node) is caught, and so
are shorted pins: two differently-named `ipin`s wired to one net make xschem
print `Error: Net shorted: A - B`, so `--erc` exits `1` with
`error.code: "erc_findings"` and `error.findings: ["Error: Net shorted: A - B"]`
(fixture `tests/data/netlist/shorted_pins.sch`, #4962).

## An instance record with missing placement fields is a failure, not a netlist

An instance record is `C {symbol} x y rotation flip {attributes}`. xschem
reads the four placement fields after the symbol reference. When fewer than
four convert, it prints
`WARNING: missing fields for INSTANCE object, ignoring.` on stderr and drops
the record. The instance is never created, so its device is absent from the
netlist, and the netlist carries no trace of it. A record such as
`C {devices/code_shown.sym} 0 0 {name=CODE value=".param gain=7"}` used to
report `status: "generated"` with no `.param gain=7` line, and `--check` then
reported `match` against that incomplete netlist (#10552).

That warning is now an error (exit `1`) with
`error.code: "incomplete_instance_record"`, and nothing is written. It
applies to `--check` too, which fails with this cause and leaves the committed
file as it was, and to `--output-dir`, which publishes no file. It is on by
default; there is no flag. The error carries:

| Field | Description |
| --- | --- |
| `error.incomplete_instance_records` | The first 20 records klt located. Each has `schematic` (the file), `line` (of the record's `C` tag) and `record` (the record on one line, cut to 200 characters). |
| `error.incomplete_instance_record_count` | How many records klt located. |
| `error.xschem_warning_count` | How many times xschem printed the warning. |

The warning decides the failure, and it does not say which record xschem
dropped. So klt then reads the schematic, and each subcircuit schematic that
the exported netlist names in a `** sch_path:` comment, and reports the
instance records there that lack their fields. If a subcircuit comes from a
generator such as `schematic=gen.py(1)`, xschem names the program in the deck.
The generated schematic has no source line on disk. If warnings remain after
scanning the sheets, the message lists the generators whose output to inspect,
and says that a record there is fixed in the generator.
The warning still fails the run when klt cannot locate a record.

**Measured (xschem 3.4.7, local backend):**

- xschem prints one warning for each dropped record, on the top sheet and in
  a subcircuit's schematic. A subcircuit used twice warns once.
- xschem does not start a new line for the warning. Text that an rc file or
  a generator left on stderr without a newline comes first on the same line:
  `generating...WARNING: missing fields for INSTANCE object, ignoring.`
  klt looks for the warning at the end of a line, so that run fails too.
- The fields can continue on the next line: `C {sym} 0 0`, then
  `0 0 {...}`, is a complete record.
- A coordinate with an incomplete exponent, such as `1e` or `1e+`, depends on
  the C library linked to xschem. glibc accepts it and macOS rejects it. klt
  follows xschem's warning in either case. The line lookup assumes that klt
  and xschem use the same C library. Write `1` or `1e0` for portable input.
- Rotation and flip are integers: `C {sym} 0 0 0.5 0 {...}` is dropped.
- The run fails whether or not the dropped instance would have reached the
  netlist. A `devices/title.sym` record and one with `spice_ignore=true` are
  dropped with the same warning, and both fail the run.
- xschem's other `missing fields` reports do not fail this check: the ones for
  a text or a graphic object, and the `COMPONENT` and `INST` ones it prints
  while loading a symbol. The wire report has
  [its own check](#a-wire-record-with-missing-coordinates-is-a-failure-not-a-netlist).

## A wire record with missing coordinates is a failure, not a netlist

A wire record is `N x1 y1 x2 y2 {attributes}`. When fewer than four
coordinates convert, xschem prints
`WARNING:  missing fields for WIRE object, ignoring` on stderr and drops the
record. The pins the wire joined are then on separate nets, and the netlist
carries no trace of it. A schematic with `N 0 30 100 {lab=MID}` between two
resistors used to report `status: "generated"` with no node in common between
them, and `--check` then reported `match` against that netlist (#10559).

That warning is now an error (exit `1`) with
`error.code: "incomplete_wire_record"`, and nothing is written. It applies to
`--check` too, which fails with this cause and leaves the committed file as it
was, and to `--output-dir`, which publishes no file. It is on by default;
there is no flag. The error carries:

| Field | Description |
| --- | --- |
| `error.incomplete_wire_records` | The first 20 records klt located. Each has `schematic` (the file), `line` (of the record's `N` tag) and `record` (the text xschem discarded, on one line, cut to 200 characters). |
| `error.incomplete_wire_record_count` | How many records klt located. |
| `error.xschem_warning_count` | How many times xschem printed the warning. |

The warning decides the failure, and it does not say which record xschem
dropped. So klt then reads the schematic, and each subcircuit schematic that
the exported netlist names in a `** sch_path:` comment, to name the record.
The run still fails when klt cannot locate it, for example when a generator
script printed the subcircuit's schematic.

**Measured (xschem 3.4.7, local backend):**

- xschem prints one warning for each dropped wire, on the top sheet and in a
  subcircuit's schematic. A subcircuit used twice warns once.
- The coordinates can continue on the next line: `N 0 30 100`, then
  `30 {lab=MID}`, is a complete record.
- When the next line does not start with a number, xschem discards that line
  too. After `N 0 30 100` with no attributes, an instance on the next line is
  missing from the netlist as well. `record` then shows both lines.

## A drawing or text record short of its numbers takes the next line with it

A line, box, arc, polygon or text record carries a fixed number of numbers
after its tag: a line is `L layer x1 y1 x2 y2 {attributes}`. xschem skips
white space to find each one, line breaks included, so a record with fewer
numbers makes it read on into the following lines. When a coordinate fails
to convert, xschem prints a warning such as
`WARNING:  missing fields for LINE object, ignoring` and discards the rest of
the line where the conversion stopped. With

```
L 4 0 0 10
C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}
C {devices/res.sym} 100 0 0 0 {name=R2 value=2k m=1}
```

the line has three of its four coordinates, xschem looks for the fourth on the
next line, and `R1` is discarded with it. The run used to report
`status: "generated"` with a deck that has `R2` only, and `--check` then
reported `match` against that deck (#10586).

That is now an error (exit `1`) with `error.code: "short_drawing_record"`,
and nothing is written. It applies to `--check` too, which fails with this
cause and leaves the committed netlist as it was, and to `--output-dir`,
which publishes no file. It is on by default; there is no flag.
`error.short_drawing_records` lists the first 20 records, and
`error.short_drawing_record_count` is how many were found:

| Field | Type | Description |
| --- | --- | --- |
| `schematic` | string | The schematic file: the path given on the command line, or the path the export names for a subcircuit. Present for a record in a schematic; `symbol` is then absent. |
| `symbol` | string | The absolute path of the symbol file xschem loaded. Present for a record in a symbol file. |
| `line` | integer | The line the record starts on. |
| `record` | string | The record up to its last number, with each run of white space as one space, cut to 200 characters. |
| `discarded_line` | integer | The line xschem stopped on. |
| `discarded` | string | What it discarded there, in the same form. |

A symbol file (`.sym`) is read by the same loader as an embedded definition
(#10619). A short drawing or text record on the line before a pin discards
the pin with it, so the port is missing from the `.subckt` line and from every
instance of the symbol together, and the deck is consistent with one
connection missing. A probe in the exporting xschem process records the
resolved symbol files loaded with each sheet, including primitives in
subsheets and the symbol xschem loads for the top-level port list.
This follows explicit paths, Tcl-evaluated references and legacy schematic
references through xschem's resolver. The finding's `symbol` is that file,
and `discarded` is the pin. Embedded definitions are checked as part of the
sheet. External file checks require the xschem probe started by `--preinit`
and readable symbol files. Generator output has no symbol file to check.

Schematics come first in the list, then symbol files in path order.

A symbol embedded in a sheet (`[` ... `]`) is followed as xschem reads it.
The first time xschem meets the symbol it reads the definition record by
record: a `]` inside a string does not close it, and a short record there is
reported like any other. That includes a wire or an instance, which no other
check sees there. If the short record discards the `]`, the sheet's later
instances are read as part of the symbol and are missing from the netlist.
When the symbol is already loaded, xschem skips the definition a line at a
time, to the first line that starts with `]`, and reads none of its records.

The warning decides whether a record was dropped, and it cannot say which
record, nor whether a line went with it: `T {note} 0 0 0 0 0.4 {}` prints the
same warning, but xschem stops on the record's own line and the instance
after it is netlisted. So klt names a record only when xschem printed the
warning **and** klt's own reading of the schematic, following xschem's reader,
finds that record's numbers running out past a line break. The run passes
when xschem printed no such warning. The reader uses the exporter's native
layer count (`xschem get cadlayers`). For an out-of-range layer, xschem skips
the rest of the line before attempting coordinates. A polygon reads both
its layer and point count before checking the layer. If a wrapper omits the
layer-count report, klt can still follow a rejected layer when accepting
it would have produced a warning absent from stderr. If both interpretations
are possible and lead to different record boundaries, the run fails with
`error.code: "xschem_layer_count_unavailable"`. The wrapper must run the
supplied `--command` and allow xschem to write in its private output directory.

The schematics are read as [every check reads them](#which-schematics-are-read);
a short record in a generator's output is therefore not detected.

**Measured (xschem 3.4.7, local backend):**

- `L 4 0 0 10`, `B 5 0 0 10`, `A 4 0 0 5 0`, `P 4 2 0 0 10` and
  `T {note} 0 0 0 0 0.4`, each on the line before an instance, discard that
  instance. The error names the record and the discarded line. So does a
  bare `L`, `B` or `A`, or a `P` without its point count: those report the
  missing layer or count instead, and are named the same way.
- `T {note} 0 0 0 0 0.4 {}` before an instance still generates both
  resistors. The run passes with the same warning on stderr.
- A number may continue on the next line: `L 4 0` then `0 10 20 {}` is a
  complete record, and so is `T {note} 0 0 0 0` then `0.4 0.4 {}`.
- A record that runs out at the end of the file, or whose next line is a
  comment, discards nothing xschem would have kept, and passes.
- glibc keeps the characters it read while looking for a number. After a
  sign or a dot it puts the next character back. When a word such as `inf` or
  `nan` stops short, it keeps the character that did not continue the word
  too. So `L 4 0 0 10 N` or `L 4 0 0 10 +N` on its line, then an instance on
  the next, loses that instance as well, and the error names the instance's
  line as discarded. A line that is only `-`, `.`, `inx` or `NN` has nothing
  left to discard, and passes.
- A conversion can also succeed on characters that are not all part of the
  value. glibc converts `0x.` whole, so `L 4 0 0 0x.` is still short of its
  fourth coordinate. It takes `nan` without the `(...)`, so
  `L 4 0 0 nan(0)` stops at `(0)` on its own line: the run passes with both
  resistors.
- The three items above are what glibc does. A C library that puts more back
  keeps lines that glibc discards. With `L 4 0 0 10 N`, klt on macOS still
  fails the run on the short record and names a line that xschem kept as
  discarded.
- Two short records in a row: the first discards the second. One record is
  reported, and `discarded` is the second.
- `L 9999 0 0`, whose layer xschem rejects: xschem stops at the layer and
  the instance after it is netlisted. The run passes.
- With `L 9999` on a rejected layer followed by `B 5 0 0 10` and an
  instance, the error names the box and the instance it discarded.
- A brace in a comment (`# label {`) or floater (`F label {`) belongs to
  that line. A short record on the following line is still checked.
- Hexadecimal coordinates can contain fractional digits, so
  `L 4 0 0 0x1.ap0` before an instance is still missing its fourth coordinate.
- A wire or an instance with missing fields is read only so that klt stays
  where xschem is; it is not reported here.
- In a symbol file, `L 4 0 0 10`, `B 4 0 0 10`, `A 4 0 0 5 0`,
  `P 4 2 0 0 10` and `T {note} 0 0 0 0 0.4`, each on the line before a pin,
  discard that pin. The error names the file and the pin. A box there
  reports a LINE object and a text a Text object, as the symbol loader words
  them. `L 4 0 0 10 10 {}`, `L 4 0 0 10 {}` and `T {note} 0 0 0 0 0.4 {}`
  before the pin keep both pins, and the run passes.
- A short record in a primitive's symbol (`type=resistor`) fails the run the
  same way, although the deck has no `** sym_path:` comment for it. So does
  one in a symbol that only a subcircuit's sheet places, which the deck does
  not name either. An export of `foo.sch` itself also fails if the `foo.sym`
  xschem uses for its top-level port list drops a pin. Unused symbol files
  beside the sheet do not affect a valid export.
- A layer the symbol loader rejects (`L 9999 0 0 10`) stops the record on its
  own line, as in a schematic: the pin after it survives and the run passes.

`--backend batch` runs `klt netlist` on the runner, so it returns this code
when the runner's `klt` has this check. That was not measured.

## Success is the output file, not the exit status

`xschem -n -s -q -x` can return a **non-zero** status after a successful batch
netlist. The export requires a file in the private output directory with an
mtime at or after launch. This keeps `--check` from comparing against a stale
file from an earlier run. A one-second tolerance accommodates filesystems with
whole-second mtime granularity.

xschem uses undo snapshots while walking a hierarchy. If it reports a snapshot
write or restore failure, a fresh deck can still contain the top-level instance
and `.end` while omitting the child definition. `klt netlist` exits 1, quotes
the diagnostic (for example, `gzip: stdout: No space left on device`), and
leaves the destination untouched. Subcircuits supplied by an external
`.include` remain valid.

xschem's exit status is still reported, in `xschem.exit_status`, alongside
`xschem.exit_status_trusted: false` — so a consumer reading the payload is
told in the payload itself that the number is a record, not a verdict. The
`--format text` rendering prints the same qualification inline rather than
showing a bare `exit_status=1` next to `status: generated`.

xschem names a SPICE export after the schematic (`block.sch` → `block.spice`).
That name is preferred; a *single* fresh file under any other name is accepted
too (and reported via `netlist.path`), so a future xschem naming change
surfaces as a different filename rather than a spurious "produced nothing".
Two or more unexpected files is an error rather than a guess.

## `--check`: the staleness gate

The netlist is a generated artifact repos want to commit, so simulation runs
and CI need no schematic-capture tool installed. The risk is that it drifts:
**a committed netlist that no longer matches its schematics attributes
simulation results to a schematic that no longer exists.**

`klt netlist <schematic> -o <committed netlist> --check` regenerates into a
temp directory and compares against the committed file, after the
normalizations described below (checkout paths, `+` layout):

| Outcome | `status` | Exit | Notes |
| --- | --- | --- | --- |
| Committed netlist is identical | `"match"` | `0` | |
| Committed netlist differs | `"drifted"` | `3` | `drift.diff` carries a unified diff, capped at 200 lines (`drift.diff_truncated`) |
| No committed netlist at `--output` | `"drifted"` | `3` | "never committed" and "committed but stale" get the same non-zero exit, so a CI gate need not distinguish them |

`--check` never writes `--output`. Re-run without `--check` to refresh it.

**The comparison is independent of the checkout path** (issue #3010). xschem
writes the absolute path of every schematic and symbol it expands into the
netlist as a comment (`** sch_path: /abs/path/x.sch`, `** sym_path: ...`), so
the same schematic netlisted in two checkouts differs on those lines alone.
`--check` compares with each such comment reduced to its file name: a netlist
committed from one checkout (a developer's home directory, a CI workspace, a
worktree, the batch runner) still reports `"match"` from any other, while a
change to any other line, or a subcircuit taken from a different file, still
reports `"drifted"`. When the two files differ *only* in those comment
directories, `drift.path_comments_differ` is `true`. By default generation is
unchanged: the written netlist carries xschem's paths as xschem wrote them.

**`--relative-paths` (issue #5046)** makes the *written* netlist
checkout-independent too. Each `** sch_path:` / `** sym_path:` comment is
rewritten relative to the schematic's git toplevel (fallback: the schematic's
parent directory); paths outside that root, such as PDK symbols, are reduced to
their basename. Regenerating the same sources from two checkouts or worktrees
is then byte-identical, so a one-device edit shows up as a one-device diff.
It works with `--block` and `--backend batch` (applied after the runner's paths
are mapped back to the local checkout), and `--check` reports `match` against a
committed netlist written either way. `netlist.content_hash` / `netlist.bytes`
describe the rewritten text; no JSON field is added or changed.

**`--check` text output labels its hashes** (issue #5743). The `netlist:` line becomes `netlist (generated, not compared): …` (it describes the raw generated bytes), and is followed by `committed:` (`drift.committed_content_hash`, equal to `sha256sum` of the `-o` file) and `compared:` (`drift.compared_content_hash`, `-` when drifted or absent). Generate-mode output is unchanged. Under `--subckt` a `selection:` line states the scope, and the `compared:` label names the definition it hashed.

**The comparison is also independent of `+` continuation layout** (issue
#3324). Before comparing, each `+` continuation line is joined onto its
predecessor and whitespace runs are collapsed (comment lines are left as
lines; CRLF and trailing whitespace are ignored), so a netlist whose long
cards a project post-processor re-wrapped still reports `"match"`. Only
layout is normalized, never a token: a changed device card, parameter value,
node or pin order still reports `"drifted"`. The one exception is the port
order of xschem's informational `**.subckt <name> <ports...>` comment line,
which differs between xschem versions and is compared order-insensitively
(issue #3743); the electrical `.subckt` card's port order is still strict, and
a permutation-only change is diagnosed in `drift.subckt_port_order` (issue #4524).
When the files match only because of this, `drift.layout_differs` is `true`. This does not hide the
`.subckt`/`.ends` wrapper difference — for a committed netlist wrapped as a
real `.subckt`, pass `--block`, which `--check` applies before comparing
([Block mode](#block-mode-an-includable-subckt)).

**`--canonical-wrap` (issue #5715)** makes the *written* netlist
layout-independent too: every `+` continuation line is folded onto the card it
continues and whitespace runs inside non-comment lines are collapsed to single
spaces — exactly the layout `--check` compares — so two hosts whose xschem
builds wrap long cards differently write byte-identical files from the same
schematic. Comment lines are left byte-intact: the informational
`**.subckt <name> <ports...>` port order is not rewritten and a `+` line is
never joined onto a comment. Non-comment lines are preserved token for token,
with whitespace runs collapsed to single spaces — including runs inside a
quoted expression, so `ad='int((nf+1)/2)  *  w/nf * 0.29'` is written back
as `ad='int((nf+1)/2) * w/nf * 0.29'` (issue #6099). The fold is idempotent,
so canonical output is a fixed point of the comparison: a netlist written with
the flag still checks `match` (with or without the flag on the checking run).
It is honoured under `--backend batch` too, applied client-side after the
runner's paths are mapped back. Default off, like the other write-side flags:
without it no written byte changes. In generate mode the payload reports
`canonical_wrap` (`false` by default), and `netlist.content_hash` /
`netlist.bytes` describe the folded bytes.

Three parts of a written netlist are a property of the **host or the
checkout** rather than of the circuit, and `--check` forgives all three. Each
has its own opt-in write-side flag:

| Host/checkout-dependent surface | Written without a flag | Write-side flag |
| --- | --- | --- |
| `+` continuation wrapping | the host xschem's wrap column | `--canonical-wrap` (issue #5715) |
| `** sch_path:` / `** sym_path:` absolute paths | this checkout's absolute paths | `--relative-paths` (issue #5046) |
| `** klt-netlist-inputs:` line (embeds `xschem_version`) | this xschem build's version | `--no-provenance-header` (issue #5085) |

So `klt netlist <sch> -o out.spice --canonical-wrap --relative-paths
--no-provenance-header` is the form whose regenerations are byte-identical
across hosts and checkouts. The combination is required: the provenance
header embeds `xschem_version`, so with the header enabled two hosts running
different xschem builds differ on that line whatever the wrapping. Without
the flags the written netlist keeps the generating host's form, and
`--check` still forgives all three surfaces when comparing.

**Single-file generation records its inputs** (issue #4945). Pass `--no-provenance-header` (issue #5085) to omit the header. Single-file generation still rewrites comma-joined bus ports. Use `--output-dir` for exact xschem bytes. The payload reports `provenance_header` (`true` by default), and `netlist.content_hash` and `netlist.bytes` describe the bytes actually written. `--check` is unaffected, and a headerless committed netlist still checks cleanly. Not supported with `--backend batch`. A written netlist starts with
one comment line, `** klt-netlist-inputs: {"pdk_variant": ..., "rcfile": ...,
"xschem_version": ...}`: the xschem version, the `--rcfile` *basename* (its
directory is checkout-specific) and the PDK variant that produced it —
recorded as `null` when the variant was defaulted, not selected (no
`--pdk`/`$PDK` with more than one variant under the resolved root; see the
[`pdk_variant_unestablished`](#pdk_variant_unestablished--a-defaulted-pdk-variant-is-a-warning-not-a-fact)
warning). xschem's
own output carries no such record, so klt writes it. `--check` excludes that
line from the comparison and from `drift.diff`, and compares it with the
current inputs in `drift.inputs`; `drift.reason` then says whether the inputs
changed (tool environment) or are unchanged (the schematic or a symbol it uses
changed). A committed netlist written before this record existed has none:
`drift.inputs.committed` is `null` and the reason says the two causes cannot be
told apart until it is regenerated. Nothing is normalized on device cards:
`pd=`/`ps=` or any other token difference is still drift. Being a `**` comment,
the line is ignorable with `--ignore-comments`. Because the line is part of the
written file, `netlist.content_hash` / `netlist.bytes` / `netlist.lines`
include it, in `check` mode too (what a generation would write).

**Post-processed committed netlists: `--ignore-comments`** (issue #4525).
When a project lightly post-processes the export (an added header comment, a
rewritten `** sch_path:` line), pass `--ignore-comments` with `--check`: every
SPICE comment line (first non-blank character `*`) and blank line is ignored
on both sides, so the files compare equal if only comments differ. Any
change to a non-comment line (device card, parameter, node or pin order) still
reports `"drifted"`; without the flag a comment-only difference still does.
When the match relied on this, `drift.comments_differ` is `true`
(`drift.comments_differ` is `false` otherwise). The flag only affects the
comparison, so it is a usage error (exit `2`) without `--check`; it works
under `--backend batch` too. Note a `*` line inside a `.control` block counts
as a comment, as in SPICE.

```bash
klt netlist design/block.sch -o design/netlist/block.spice \
    --block --check --ignore-comments
```

The `0`/`3` split is deliberately the same one `klt drc --check` and `klt lvs
--check` use for `"match"`/`"drifted"`, so a CI gate treats a stale committed
netlist exactly as it already treats a stale committed report. One
difference worth stating: those verbs' `--check` takes a committed
`--format json` *report path* as the flag's value, whereas the artifact being
re-verified here is the netlist itself, which `--output` already names — so
here `--check` is a boolean switch.

### One cell of a multi-cell deck: `--subckt`

A project often commits **one deck that concatenates several independently
exported `--block` cells**: a `library.spice` holding `.subckt amp … .ends`,
`.subckt bias … .ends`, each generated from its own schematic. The whole-file
check cannot verify that deck — checked against any one of those schematics
it reports `"drifted"`, because the file holds the other cells too. `--subckt`
narrows a `--block --check` run to the one definition the schematic stands
for (issue #10851):

```bash
klt netlist design/cell.sch --block --check --subckt cell \
    -o design/netlist/library.spice
```

`klt netlist` regenerates `cell.sch` as a block, finds the **top-level
`.subckt cell` definition** in the committed `--output` deck and in the
regenerated block, and compares those two definitions alone, through every
normalization above (checkout paths, `+` layout, `--ignore-comments`, the
`.subckt` port-order diagnosis). The verdict keeps the `match` / `drifted`
(exit `3`) contract.

**What is selected.** The name is matched as whole SPICE tokens,
case-insensitively (`.SUBCKT CELL` is `--subckt cell`; `.subckt cellx` is
not). Cards are read as ngspice reads them, so a second definition it would
use is counted:

- comments are dropped first: a line opening with `*`, `;`, `$`, `#` or `//`,
  and the rest of a card from `;`, `//` or a `$` that begins a token. A `$`
  inside a token is part of the name (`cell$1`);
- `+` continuation lines belong to the card above them, across comment and
  blank lines;
- `.macro` … `.eom` is a definition of its name, like `.subckt` … `.ends`;
- nesting is followed: a definition nested inside another belongs to its
  parent's body and is never selected on its own.

`.include` and `.lib` files are not followed, so a definition of the same name
in one of them is not seen. A name that is not valid UTF-8 is refused (exit
`1`) before xschem runs. `drift.selection` in JSON, and the text `selection:`
line, say exactly what was compared:

| Field | Type | Description |
| --- | --- | --- |
| `subckt` | string | The name given to `--subckt`, as given. |
| `scope` | `"subckt"` | Constant: one definition was compared, never the file. |
| `committed` | object | `{"lines": [first, last], "problem": null}` — the definition's 1-based inclusive line span in the committed `-o` file; `lines` is `null` when `problem` is set. |
| `regenerated` | object | The same for the regenerated block export, which is not retained. |
| `…​.problem` | string \| null | `null`, or why that side yielded no single closed definition: `missing_file`, `not_found`, `duplicate`, `unterminated` (no `.ends` closes it; `.eom` for a `.macro`), `malformed` (an unclosed `.control` block inside it hides its closing card). |

**Nothing else in the deck is compared.** Other blocks, deck-level cards
(`.include`, `.param`, `.global`, a device outside every block) and every
comment outside the selected definition — the deck's own
`** klt-netlist-inputs:` lines included — are outside the verdict, however
they differ. That is deliberate, and it is the caller's half of the contract:
**run one `--subckt` check per cell** the project cares about, and keep the
deck complete by other means — the selector never reports a stray card or a
block nobody checked. Accordingly `drift.inputs.committed` is the inputs
record of the comment run directly above the selected definition (the one klt
wrote for that cell), not the deck's first record.

**Hashes under `--subckt`.** `drift.committed_bytes` and
`drift.committed_content_hash` keep their meaning — the whole `-o` file, so
the text `committed:` line still reconciles with `sha256sum library.spice`.
Only `drift.compared_content_hash` narrows with the verdict: it is the hash of
the **normalized selected definition**, so two decks that agree on `cell`
report the same value whatever else they hold.

**A definition that cannot be located cannot match.** Each side must hold
exactly one closed definition. A committed file that lacks `cell`, defines it
twice or never closes it is `"drifted"` (exit `3`), with `reason` naming the
committed deck and the problem; a regenerated export with the same defect is
`"drifted"` naming the regenerated export — a schematic that no longer
produces `.subckt cell` has, by definition, drifted from a deck that still
holds one. An absent `--output` file keeps the existing missing-file contract
above. `drift.diff` is `[]` in every one of these cases, and when both sides
fail the committed side is reported. Nothing is ever written: `--subckt` is a
`--check` mode, so the committed deck is only read.

**Where it applies.** Local backend only, with `--block --check`: `--subckt`
without both is a usage error (exit `2`), and `--backend batch` (or
`KLT_NETLIST_BACKEND=batch`) refuses it (exit `1`) rather than silently
running a whole-file check on the runner. `--ignore-comments` keeps its
meaning for the comments *inside* the selected definition.

## Batch backend

`--backend batch` runs the export on the batch runner instead of this host,
through the same S3 job contract and transport `klt sim --backend batch`
uses (see [`klt sim`'s "Batch backend"](sim.md)): the same
`KLT_BATCH_PROVISION_SCRIPT`, `KLT_BATCH_JOB_BUCKET`, `KLT_BATCH_REGION`,
`KLT_BATCH_PROFILE` and `batch-fleet.env` resolution, the same submit /
launch / poll / collect steps, and the same runner-version preflight, which
refuses a runner whose `klt --version` differs from this client's.

```bash
klt netlist design/block.sch -o design/netlist/block.spice --backend batch \
    --pdk sky130A --rcfile design/xschemrc
```

**Host default — `$KLT_NETLIST_BACKEND`.** Precedence is `--backend` >
`$KLT_NETLIST_BACKEND` > `local`. A host that must not run xschem sets
`KLT_NETLIST_BACKEND=batch` in its environment. Unlike
`$KLT_SIM_BACKEND`, this is a hard routing choice, **not** a preference: a
netlist export is always a single unit, so `klt sim`'s "step a single unit
back to local" rule would make the setting a no-op. Nothing steps an
env-sourced `batch` back to `local`; pass `--backend local` to run on the host
on purpose.

**No local fallback.** Every batch failure is an error (exit `1`), never a
silent local run: unresolvable batch configuration, a failed upload or
launch, a capacity refusal, the poll budget elapsing, a job that ends
`failed` or `timeout`, a runner-version rejection, and a missing or invalid
report. The message names the job id (when one was allocated); the error
envelope's `error.code` classifies it:

| `error.code` | Meaning |
| --- | --- |
| `batch_no_capacity` | The launch was refused for lack of Spot capacity (retryable). |
| `batch_concurrency_cap` | The launch was refused because the shared fleet is at `BATCH_MAX_CONCURRENT_INSTANCES` (retryable; waited out under `batch.capacity_wait_s`). |
| `batch_runner_version_mismatch` / `batch_runner_version_unknown` | The runner's `klt` differs from this client's, or could not be read; nothing ran. A mismatch that the AMI manifest already publishes is refused before upload, with no job launched ([sim.md](sim.md), "Pre-launch check from the AMI manifest"). |
| `batch_poll_timeout` | The job did not finish within the poll budget. It may still finish on the runner; nothing was collected. |
| `batch_job_interrupted` | The job stayed `interrupted` (Spot-reclaimed, no re-launch seen) for longer than the default 1800 s grace ([#2992](https://github.com/2AMLogic/klayout-tools/issues/2992)), so polling stopped before the poll budget. It may still be recoverable on the fleet; the client does not re-launch it. `klt netlist` has no request to carry `batch.interrupted_grace_s`, and prints no progress lines (its stderr carries the error envelope). |
| `batch_job_timeout` | The harness stopped the job at its `timeout_seconds`. |
| `batch_job_failed` | The job failed, or left no usable report or netlist. When the runner's own `klt netlist` reported an error, its message is quoted (and its `error.code` used, when it has one). |
| `unevaluated_expr` | The netlist still contains a literal `expr(...)` (see above). Also returned by the local backend. |
| `unresolved_symbol` | xschem reported a missing symbol on stderr, or the netlist contains an `IS MISSING` marker. The stderr report counts even when only a `spice_ignore` instance uses the symbol (see above). Also returned by the local backend, whose error additionally lists the symbol search path ([above](#the-search-path-in-the-error)). |
| `empty_symbol` | Local backend only. A top-sheet instance's symbol loaded with no content: a failed generator or an empty `.sym`, netlisted without terminals or dropped (see above). `error.instance` / `error.symbol` name it. |
| `missing_schematic` | Local backend only. An instance calls the empty `.subckt` xschem emitted for a schematic it could not open (see above). `error.schematic` names the file. |
| `netlist_dir_leak` | A deck names the temporary netlist directory, or xschem reported an include it could not open there (see above). Raised by the runner's `klt`; also returned by the local backend. |
| `batch_input_too_large` | The input tree is above the size cap (below). Raised before any upload. |

**What is uploaded.** The job instance holds no forge credential and cannot
clone the repository, so the client ships one `tree.tar.gz` of the
**git-tracked** files under a root: the schematic's git checkout by default,
or `--batch-root`. Untracked files are never included, and the schematic and
a project `--rcfile` must be tracked files under the root (exit `1`
otherwise, naming the file). The uncompressed total is capped at **64 MiB**
(`netlist_batch.MAX_BATCH_TREE_BYTES`) and checked before the archive is
built; above it, pass a narrower `--batch-root` (the directory holding the
schematics, symbols and `xschemrc`) or select just what the schematic needs.

**Selecting files.** `--batch-include <glob>` keeps only the tracked files
matching a root-relative glob (repeatable; none given means every tracked
file); `--batch-exclude <glob>` then drops matches. Matching is `fnmatch`
over the POSIX path, so `*` also crosses `/`; a pattern without glob
characters names a file or a directory (`design` selects everything under
it). The schematic and a project `--rcfile` must stay in the selected set
(exit `1` naming the file otherwise). The 64 MiB cap and
`environment.remote.input_files` / `input_bytes` describe the *selected*
set. Keep a repo-level root when the `xschemrc` uses root-relative paths:

```bash
klt netlist design/block.sch -o design/netlist/block.spice --backend batch \
  --batch-include design --batch-include pdk-symbols --batch-exclude 'design/layout/*'
```

Member owner names are cleared.

**Failure diagnostics.** When a job fails and the runner's `stderr.log` holds
no klt error envelope (the job died in `tar`, the shell wrapper, or an xschem
crash), the error carries the last 2 KiB of that file, sanitized (invalid
UTF-8 replaced, ANSI escapes and control characters other than newline/tab
dropped), in `error.remote_stderr_tail`, plus `error.remote_exit_code`,
`error.remote_state` and `error.harness_log` (the `s3://` URI of the full
`harness.log`). These fields are absent when the runner's own envelope was
recovered. The tail is raw runner output and may contain paths from the
runner; it is netlist-only (`klt sim` still never surfaces raw stderr).

**`--symbol-path`.** Each `DIR` must exist, lie under the batch root and hold
at least one tracked file in the selected set (exit `1` before any archive or
S3 write otherwise). It is forwarded to the runner as a quoted root-relative
`--symbol-path` argument; with the flag absent the job command is unchanged.
The runner's `klt` must know `--symbol-path` (added with issue #4952); an older
runner rejects the unknown flag, so use a runner image with a matching `klt`.
A runner whose `klt` predates issue #11138 only exports the directories, so
there an rc file still has to place them.

**PDK-relative `--rcfile`.** An `xschemrc` that ships with the PDK is given in
its PDK-relative form, quoted so the shell does not expand it:

```bash
klt netlist design/block.sch -o design/netlist/block.spice --backend batch \
    --pdk sky130A --rcfile '$PDK_ROOT/$PDK/libs.tech/xschem/xschemrc'
```

It is not uploaded. `$PDK` is replaced with `--pdk` and the result is
resolved on the runner against the runner's own `$PDK_ROOT`. No path from
this host's PDK install is ever sent.

**Flags on batch.**

- `--pdk` is **required**: it selects the runner image and is sent as
  `job.json`'s `pdk_variant`. A missing or unsupported value is exit `1`
  before any upload.
- `--xschem-binary` names an executable on this host, so a non-default value
  is refused (exit `1`).
- `--pdk-root` names a path on this host. It is not forwarded and
  `job.json` never carries a `pdk_root`. A warning goes to stderr.
- `--timeout-s` is forwarded to the runner's `klt netlist`, and `job.json`'s
  `timeout_seconds` is `--timeout-s` plus a fixed overhead (120 s). That way
  the runner's own timeout, with its hang message, always fires before the
  harness's outer bound.
- `--block` is applied on the runner, by the same code as a local run. The
  client does not apply it again.
- `--subckt` is refused (exit `1`): the selector is local-only, and a batch
  run must not fall back to the whole-file check the caller opted out of.

**What runs.** The job command is the runner-version preflight, then: extract
the tree into a fresh directory, `cd` into it, and run
`klt netlist <schematic> -o "$EDA_OUTPUT_DIR/netlist.spice" ... --backend local
--format json > "$EDA_OUTPUT_DIR/report.json"`. `--backend local` is
explicit, so a runner environment that sets `KLT_NETLIST_BACKEND` cannot
recurse, and the forced xschem flags and process-group kill apply on the
runner as they do on a workstation.

**What comes back.** The collected netlist is checked against the
`content_hash` the runner reported. xschem's `** sch_path:` / `** sym_path:`
comments that point into the runner's scratch directory are rewritten to this
checkout's root, so the file reads as a local export from here would. Paths
outside the tree, such as PDK symbols, are left as the runner wrote them.
Then it is written to `-o`, or under `--check` compared **on this host** with
the committed file, path-independently as described in
[`--check`](#--check-the-staleness-gate). The payload is the same
`schema_version: 1` shape as a local run. `xschem`, `block`, `pdk` and
`warnings` are the runner's own, and there is one additional
`environment.remote` object (below).

## Not in this slice

Both of issue #55's originally-deferred sharp edges are now addressed: block
export (see [Block mode](#block-mode-an-includable-subckt)) and PDK-root
unification (see [PDK-root consistency](#pdk-root-consistency), a consistency
check — it does not generate an `xschemrc`; the project still maintains its
own).

`klt netlist` exports SPICE only — no VHDL/Verilog/tEDAx netlist types.

`--render` writes SVG only: xschem's PNG export needs X11, which a headless
run does not have ([Draw the schematic to an image](#draw-the-schematic-to-an-image---render)).

## Block mode: an includable `.subckt`

xschem comments out the top sheet's own `.subckt`/`.ends` pair when it is
netlisted as a testbench (`**.subckt ...` / `**.ends`) and always appends a
trailing `.end` — correct for a testbench top sheet, wrong when the top sheet
is a reusable block meant to be `.include`d elsewhere: the including deck
already has its own `.end`, so a second one would terminate it early.

`--block` post-processes the export: the first commented `.subckt`/`.ends`
pair is uncommented, and the trailing `.end` is dropped. When xschem wrapped a
long port list onto commented continuation lines (`*+ ...`) directly after the
header, those lines are rewritten to real `+` continuations so the `.subckt`
card carries the whole port list. The cell's **subcircuit parameters are
restored** onto that header (see below). The result carries a
`block` object in the JSON payload:

| Field | Type | Description |
| --- | --- | --- |
| `requested` | boolean | Always `true` when `block` is present (only added when `--block` was passed). |
| `subckt_uncommented` | boolean | Whether a commented `**.subckt` header was found and uncommented. |
| `ends_uncommented` | boolean | Whether a commented `**.ends` was found and uncommented. |
| `trailing_end_removed` | boolean | Whether a trailing `.end` line was found and dropped. |
| `warning` | string \| null | Set when any of the above was *not* found — the export may not have been shaped like a testbench netlist — when the cell's symbol attributes could not be read for its subcircuit parameters, or when the emitted port order is not the schematic's (see [Where the port order comes from](#where-the-port-order-comes-from)). The netlist is still written as xschem produced it; this is a warning, not an error. |
| `port_order` | object \| null | `null` when the emitted ports are the ones the schematic declares, in that order, and when the two cannot be compared (see below). Otherwise `{"schematic": [...], "emitted": [...], "symbol": "<path>" \| null}` — the pin names in schematic file order, the ports on the emitted card, and the sibling `.sym` the order came from. Additive (issue #5473); `schema_version` stays `1`. |

`--block` adds no xschem flags: it does not change the xschem invocation.
Under `--check`, the whole transform runs before the comparison, so a
committed block artifact is diffed against the transformed (not the raw
testbench-shaped) regeneration. A committed block netlist whose header lacks
the subcircuit parameters therefore reports `"drifted"` — regenerate it. That
is the same rule as the [port-list rewrite](#port-list-form-and-symbol-references).

### Where the port order comes from

A `.subckt` card's port order is the positional contract of every
`subckt-call` instantiation and every LVS reference of the block: permute it
and each positional caller is mis-wired until something electrical catches
it, several steps downstream. It is worth knowing exactly what sets it.
Measured against xschem 3.4.7:

- **A sibling `<stem>.sym` decides it.** When the schematic has one, the top
  sheet's ports are *that symbol's* pins, in the symbol's pin order — not the
  schematic's. To change the order, reorder the symbol's pins.
- **Without a sibling symbol, the pin instances decide it**, in the order
  they are stored in the `.sch` *file* — not canvas position, not `name=pN`
  numbering. Reordering them in the file reorders the card.
- **`sim_pinnumber` overrides the file order** when every pin carries it —
  but only in the no-symbol case: with a sibling symbol the symbol's order
  wins and `sim_pinnumber` on the schematic pins is ignored.
- **A schematic pin the sibling symbol does not declare is dropped** from the
  `.subckt` card entirely, and the run still succeeds.

A comment next to the pin declarations asserting that *their* order sets the
terminal order is therefore false for any block that has a symbol — which is
every block a parent sheet instantiates.

`klt netlist --block` does not rewrite the header to the schematic's order:
the emitted card has to stay the card xschem writes for the same cell when a
parent instantiates it, or the block would disagree with its own callers. It
**reports** the difference instead, in `block.port_order` and
`block.warning`:

```
block: WARNING: --block emitted a '.subckt' port order that is not the pin
order declared by cell.sch: the schematic declares 'vdda vssa inp outp bias'
and the header carries 'vdda vssa inp bias outp'. The top sheet's ports come
from the pin order of the sibling symbol cell.sym, ...
```

Generation still exits `0` in every case above — this is a warning, not a
failure. When the ports *are* the schematic's, in that order, nothing is
printed and `port_order` is `null`.

Four cases are reported as **not comparable** (`port_order: null`, no
warning) rather than risking a false alarm on a contract this important: a
pin label that is not a plain scalar name (a bus `a[3:0]` or a comma list,
which xschem expands onto the header in a form this comparison does not
model); a sheet whose ports come from custom pin symbols rather than
xschem's `ipin`/`opin`/`iopin` devices, which reads as having no pins at
all; an emitted port the schematic never declared, which means a pin was not
read far more often than it means the symbol grew one; and an export that
was not shaped like a testbench netlist, where the file's first `.subckt` is
some nested cell's rather than the top sheet's.

### Subcircuit parameters on the restored header

A cell declares its subcircuit parameters in the `template` attribute of its
*symbol* attributes — the top-level `K {...}` element of its `.sym`, or of the
`.sch` itself (or, for a `.sym` written without a `K` element at all, its
`G {...}` element). When a parent sheet instantiates the cell, xschem writes
those parameters onto the child's `.subckt` card. The top sheet gets none:
xschem comments its wrapper out (a top sheet is a deck, and a deck declares no
parameters), and xschem's own netlist post-processing skips every commented
line, so the `**.subckt` header never reaches the step that would add them.

Under `--block` the premise is inverted — the sheet *is* a cell, one a
testbench instantiates and overrides parameters on — so `klt netlist` restores
them. Without them the export is silently unusable: the instance lines inside
the block still reference the parameter names, so `.include`-ing it fails at
parse time with `unknown parameter`, and a caller overriding one at the call
site has nothing to override.

```
.subckt stage1 A B wstv=0.42 lstv=2 cld=0.5f
```

The goal is parity: **for a template whose every value is a single token —
which is what real symbol templates carry — the restored card is the card
xschem itself writes for that cell when a parent instantiates it**, verified
against xschem 3.4.7 rather than derived from its rules. Parity stops where
xschem's own card is not loadable — the unusable-value limit below. The rules
follow xschem's, so:

- **Source precedence** is what a parent would use — the sibling `<stem>.sym`
  next to the schematic when it exists, otherwise the schematic's own `K {}`
  block. A sibling symbol whose `template` holds no parameters means *no*
  parameters, even when the `.sch` has some: the symbol is what a parent reads.
- **A sibling `.sym` with no `K` element is read from its `G {...}` element**,
  which is where a symbol written before xschem split the two apart keeps its
  attributes. A `.sym` that *has* a `K` element is read from it whatever is in
  `G {}` — including an empty `K {}`, which means no parameters, and in either
  order — and `file_version` does not enter into it: a `file_version=1.2`
  `.sym` carrying its attributes in `G {}` has its `template` read exactly
  like a 1.1 one. The schematic itself is never read from `G {}`. All of this
  is xschem 3.4.7's own behavior, measured rather than inferred.
- **Parameters land after the pin list**, in `template` order, and after the
  *last* `+` continuation line's ports when the header was wrapped — never in
  the middle of the port list.
- **`name=` and `spiceprefix=` are dropped**, as is any token named by the
  symbol's own `extra=` attribute, and the first ` m=<digits>` (xschem treats
  `m` as a multiplier, not a parameter).
- **Nothing is doubled.** A header that already carries a `key=value` token is
  left exactly as xschem wrote it.
- **A cell with no `template`** (or one holding only `name=`) produces the same
  bytes it did before this existed.
- **Reading the symbol never fails the run.** An unreadable or unparsable
  `.sym` leaves the header as xschem produced it and says so in
  `block.warning`.

Four limits are worth stating.

- Bare `key=value` text in a `G {...}` element is **not** a parameter source,
  in a `.sch` or a `.sym`: only a `template` attribute is, so reading a
  `K`-less `.sym` from `G {}` picks up its `template` and nothing else.
  xschem ignores bare assignments for every cell, so a block built from them
  would disagree with the same cell netlisted as a child — move such
  parameters into the symbol `template`, which is also what makes them work
  from a parent sheet.
- A parameter *value* containing a **comma** (`f=max(1,2)`) is left intact,
  deliberately unlike xschem, which spaces commas across the whole `.subckt`
  card and would corrupt the expression.
- A parameter whose value is one **SPICE cannot spell as a parameter
  default** is **left off the card**, and `block.warning` names it. Such a
  value only arises from a quoted or backslash-escaped `template` value, as in
  `template="name=x1 note=\"a b\" w=2"`. The unusable shapes, each measured
  against ngspice, are: whitespace or a second `=` **outside** braces
  (`note=a b`, `a=b=c` — the tail lands as a stray token and `.include`-ing
  the block fails with `Formula() error`), an empty value (`note=`), and an
  unbalanced brace (`Missing }`). Inside braces both are fine, so an
  expression default is restored untouched — `f={a + b}`, `f={a==b}` and
  `f={a>1?2:3}` all survive and evaluate.

  This is the one place parity is deliberately dropped, because xschem's own
  card is unusable too: it truncates the parameter list at the whitespace,
  losing both that value's tail *and* every parameter after it (`note=a`, no
  `w=2`). Every other parameter is still restored, so the header stays
  loadable; a device referencing the omitted name still fails on `unknown
  parameter`, but loudly, with the warning naming it.
- A **multi-line** `template` is restored onto one line. xschem instead
  continues the tail onto a bare second line with no `+`, which SPICE does not
  read as a continuation; klt's single-line form is the valid one. The
  parameters and their order are identical.

Under [`--backend batch`](#batch-backend) this runs on the runner through the
same code path, with no batch-specific behaviour — but the sibling `.sym` is
only found if it was uploaded, so keep it inside `--batch-root` (and inside
any `--batch-include` globs you narrow with).

### What `--block` does and does not restore

| Restored | Left as xschem wrote it |
| --- | --- |
| The first commented `**.subckt` / `**.ends` pair, uncommented | Anything in the sheet's `G {}`, `V {}`, `S {}` or `E {}` elements |
| Commented `*+` continuation lines of that header, as real `+` continuations | `.GLOBAL` lines and other deck-level content |
| The cell's `template` subcircuit parameters, each value a single token | `*.ipin` / `*.opin` comment lines |
| Removal of the trailing `.end` | Nested sub-block `.subckt` cards (xschem already writes their parameters) |
| — | A `template` parameter whose value contains whitespace: omitted from the card and named in `block.warning` |
| — | The **port order**, which stays xschem's: reported in `block.port_order` and `block.warning`, never rewritten ([above](#where-the-port-order-comes-from)) |

## Port-list form and symbol references

xschem writes a bus port as a comma-joined group (`a[1],a[0]`). ngspice
silently mis-maps the ports of a subcircuit with two or more such groups (the
trailing nodes are left unconnected, so the failure shows up only as a
singular matrix or wrong results). `klt netlist` therefore rewrites every
`.subckt` header — the `--block` top sheet and nested sub-block headers,
including their `+` continuation lines — to a space-separated port list
(`a[1] a[0]`). Text from `params:` onward, comments and device cards are not
touched, and a bus-free netlist is unchanged. The rewrite runs before the
write and before the `--check` comparison, so a committed netlist that still
has comma-joined ports reports `"drifted"`: regenerate it.

A symbol reference relative to the schematic (`../x/y.sym`) resolves only when
that schematic is the netlisting top, because xschem resolves it against the
working directory. Nested blocks need a library-path reference.

## PDK-root consistency

`--pdk` / `--pdk-root` mirror [`klt sim`](sim.md)'s flags and resolve through
the same discovery path as [`klt pdk`](pdk.md). When a PDK resolves, the PDK
root the `--rcfile` statically declares (`set PDK_ROOT <path>` or
`set env(PDK_ROOT) <path>`; computed values containing `$` or `[` are not
evaluated) is compared with it. A declared root matches if it equals the
resolved install root, or equals/sits under the resolved variant directory
(so both `$PDK_ROOT` and `$PDK_ROOT/sky130A` are accepted) — a declared root
naming a *different* variant under the same install root, or merely sitting
above the install root, is a mismatch. A mismatch is a **warning**, not an
error: the netlist is still produced and the exit code is unchanged.

When a PDK resolves, `klt netlist` also **exports it to xschem**: the xschem
process is launched with `PDK_ROOT` set to the resolved install root and `PDK`
to the resolved variant, overriding any inherited values, so an `xschemrc`
that reads `$env(PDK_ROOT)`/`$env(PDK)` agrees with `--pdk`/`--pdk-root`. With
no PDK in play, xschem inherits klt's environment unchanged. The
`unresolved_symbol` error names the `--rcfile` used, the `PDK_ROOT`/`PDK`
xschem was given (or "inherited / not set") and the
[symbol search path](#the-search-path-in-the-error). The `--backend batch`
runner resolves its own `$PDK_ROOT`.

- `--pdk`/`--pdk-root` given: strict — an unresolvable PDK is an error (exit `1`).
- Neither given, `--rcfile` given, and `$PDK`/`$PDK_ROOT` set: best effort — an
  unresolvable PDK is silently skipped.
- No PDK in play: no `pdk` field, exactly as before.

With no `--pdk`/`$PDK` and more than one variant under the resolved root, the
resolved variant is a first-match default, and the run says so rather than
recording it as provenance: `pdk.variant_established` is `false`, the
generation-inputs record says `"pdk_variant": null`, and a
`pdk_variant_unestablished` entry is appended to `payload.warnings` with a
matching `klt netlist: warning:` line on stderr (issue #5639; details above).
This warning is independent of #2680's declared-root mismatch warning — an
rcfile declaring the other variant's directory fires both.

**`HOME` fallback (issue #9734).** xschem creates `$HOME/.xschem` before it
reads any rc file and exits when it cannot, so an unset, missing or unwritable
`HOME` used to end the export with `xschem produced no fresh netlist file`.
When `$HOME` is not a writable directory, `klt netlist` launches xschem with
`HOME` set to the run's
[private temp directory](#-o-always-points-at-a-private-temp-directory), which
is removed with the run, on success or failure. A writable `HOME` is passed
through unchanged, so `~/.xschem/xschemrc` is still read, and klt's own
environment is never modified. Under the fallback that file is not read, so
give the project's rc file with `--rcfile`.

### Version floors for PDK symbol resolution

Whether a PDK's symbols resolve depends on the klt version, not only on the
schematic, `--pdk` and `--rcfile`, and a repository that pins klt for CI and
signoff needs to pin above both floors to regenerate and `--check` its
netlists with that pin. In every version `--pdk` itself adds no entry to
xschem's search path: an rc file adds the PDK's symbol directory, through
`PDK_ROOT`/`PDK`, or `--symbol-path` names it. `--symbol-path` works without
an rc file only from the release that carries issue #11138; before it, the
flag had no effect unless an rc file read `XSCHEM_USER_LIBRARY_PATH`.

| Floor | What it fixes |
| --- | --- |
| `>= 0.9.0` | A resolved PDK reaches the rc file. `klt netlist` exports `PDK_ROOT` and `PDK` to the xschem process (#4186, first in `v0.9.0`). |
| `>= 0.10.8` | xschem's stock `devices/` symbols resolve under an rc file that resets `XSCHEM_LIBRARY_PATH` (#10029, first in `v0.10.8`). See [Stock `devices/` symbols](#stock-devices-symbols). |

**On 0.8.0**, `--pdk` resolved and reported the PDK and cross-checked the rc
file, but the xschem process did not receive `PDK_ROOT`/`PDK`. An rc file that
adds the PDK's symbol directory through `$env(PDK_ROOT)`/`$env(PDK)`, the
usual sky130 `xschemrc`, then had no PDK directory to add unless the calling
shell had exported both. The same schematic, `--pdk` and `--rcfile` that
resolve on 0.9.0 and later came out `unresolved_symbol`, and no netlist was
written.
That was a gap in 0.8.0, fixed in 0.9.0; it is not a behaviour change in the
later releases. **Workaround on a 0.8.0 pin:** export the install root and
the variant before running `klt netlist`:

```bash
PDK_ROOT=/path/to/pdks PDK=sky130A klt netlist design/block.sch -o design/block.spice \
    --block --check --pdk sky130A --rcfile design/xschemrc
```

## Stock `devices/` symbols

xschem's stock symbols — `devices/ipin.sym`, `devices/opin.sym`,
`devices/lab_pin.sym` and the rest of its `xschem_library/devices/` — are
referenced with their directory part, and xschem looks a reference up as
`<search path entry>/devices/<name>.sym`. The stock library's *parent*,
`<share dir>/xschem_library`, therefore has to be on `XSCHEM_LIBRARY_PATH`.
xschem's built-in default names its compile-time prefix instead (its
`.../xschem_library/devices` entry does not match a reference that carries
`devices/` itself), so the stock pins came out `unresolved_symbol` on an
install that moved — an `XSCHEM_SHAREDIR` wrapper, an unpack away from its
build prefix — and under any rc file that starts with
`set XSCHEM_LIBRARY_PATH {}`, the usual shape of a PDK rc (issue #10029).

`klt netlist` passes a single `--tcl` command, which xschem evaluates
after every rc file. It first appends each `--symbol-path` directory that the
search path does not already hold. klt hands those to the command in its own
environment variable, `KLT_XSCHEM_SYMBOL_PATH`, so the command does not
change with the flag. Its stock-library append, which comes next, is shown
here.

```tcl
if {[file isdir "$XSCHEM_SHAREDIR/xschem_library/devices"]} {
    append XSCHEM_LIBRARY_PATH $tcl_platform(pathSeparator) . $tcl_platform(pathSeparator) "$XSCHEM_SHAREDIR/xschem_library"
}
```

`XSCHEM_SHAREDIR` is the *running* xschem's own Tcl variable — the environment
override, its source tree or its compile-time prefix, in xschem's order — so
the directory added is the one that xschem loads its own files from, never a
path klt guessed. The `if` appends two entries using Tcl's path separator
(`;` on Windows and `:` on Unix). xschem searches the configured paths first,
then its working directory (`.`), then the added stock library.
`--symbol-path` directories count as configured paths. A project-local
`devices/res.sym` therefore keeps its pin connections and SPICE parameters
while missing port symbols can resolve from stock. klt still passes
`XSCHEM_USER_LIBRARY_PATH`, `PDK_ROOT` and `PDK` to xschem as before.
Where the stock library is not
installed under the share directory the `if` does nothing. It has to be
Tcl, not an exported variable: xschem ignores an `XSCHEM_LIBRARY_PATH` set in
its environment.

The same command records `XSCHEM_LIBRARY_PATH` immediately before and after
these appends. Each snapshot is written as hex-encoded UTF-8 to a private file
under the run's scratch directory. This lets the
[unresolved-symbol diagnostic](#the-search-path-in-the-error) identify the
appended entries and preserves xschem's stdout and stderr, including output
before a timeout. An unset path is recorded as empty. If recording fails,
xschem can still append the stock library and netlist the schematic.

## JSON output

```json
{
  "schema_version": 1,
  "schematic": "design/block.sch",
  "output": "design/netlist/block.spice",
  "mode": "generate",
  "xschem": {
    "binary": "xschem",
    "argv": ["xschem", "-n", "-s", "-q", "-x", "-r", "--rcfile", "design/xschemrc", "--preinit", "source /path/to/klayout_tools/netlist_symbol_content.tcl; trace add variable ::netlist_dir read [list klt_check_loaded_symbols /tmp/klt-netlist-ab12cd34/.klt/empty-symbol]", "--tcl", "catch {apply {{mode path} {set report $::env(KLT_XSCHEM_PATH_REPORT); file mkdir [file dirname $report]; set channel [open $report $mode]; try {chan puts $channel [binary encode hex [encoding convertto utf-8 $path]]} finally {close $channel}}} wb [expr {[info exists XSCHEM_LIBRARY_PATH] ? $XSCHEM_LIBRARY_PATH : {}}]}; catch {apply {{} {global XSCHEM_LIBRARY_PATH env tcl_platform; set sep $tcl_platform(pathSeparator); set canon {path {file dirname [file normalize [file join $path _]]}}; set seen {}; if {[info exists XSCHEM_LIBRARY_PATH]} {foreach entry [split $XSCHEM_LIBRARY_PATH $sep] {if {$entry ne {}} {catch {lappend seen [apply $canon $entry]}}}}; foreach dir [split $env(KLT_XSCHEM_SYMBOL_PATH) $sep] {set key [apply $canon $dir]; if {$key ni $seen} {append XSCHEM_LIBRARY_PATH $sep $dir; lappend seen $key}}}}}; if {[file isdir \"$XSCHEM_SHAREDIR/xschem_library/devices\"]} {append XSCHEM_LIBRARY_PATH $tcl_platform(pathSeparator) . $tcl_platform(pathSeparator) \"$XSCHEM_SHAREDIR/xschem_library\"}; catch {apply {{mode path} {set report $::env(KLT_XSCHEM_PATH_REPORT); file mkdir [file dirname $report]; set channel [open $report $mode]; try {chan puts $channel [binary encode hex [encoding convertto utf-8 $path]]} finally {close $channel}}} ab [expr {[info exists XSCHEM_LIBRARY_PATH] ? $XSCHEM_LIBRARY_PATH : {}}]}", "--command", "catch {apply {{path} {file mkdir [file dirname $path]; set channel [open $path w]; try {chan puts $channel [xschem get cadlayers]} finally {close $channel}}} [file join [file dirname $::env(KLT_XSCHEM_PATH_REPORT)] cadlayers]}", "-o", "/tmp/klt-netlist-ab12cd34", "design/block.sch"],
    "forced_flags": ["-n", "-s", "-q", "-x", "-r"],
    "exit_status": 1,
    "exit_status_trusted": false,
    "timeout_s": 120.0,
    "duration_s": 0.113
  },
  "status": "generated",
  "netlist": {
    "path": "design/netlist/block.spice",
    "bytes": 1842,
    "lines": 61,
    "content_hash": "sha256:5f1c..."
  }
}
```

### Top-level fields

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `schematic` | string | The input schematic path exactly as provided on the command line. |
| `output` | string | The supplied `--output` path, or the top-level netlist path in `--output-dir`. Absent under `--render`. |
| `produced_files` | array of strings | Directory generation only. Sorted basenames of the netlists delivered by this run. |
| `mode` | `"generate"` \| `"check"` \| `"render"` | Which mode ran (`"check"` iff `--check` was passed, `"render"` iff `--render` was). |
| `status` | `"generated"` \| `"match"` \| `"drifted"` \| `"rendered"` | `"generated"` in `generate` mode; `"match"`/`"drifted"` in `check` mode; `"rendered"` in `render` mode. Additive (issue #11345). |
| `image` | object | **`render` mode only**: identity and size of the published image — see [Draw the schematic to an image](#draw-the-schematic-to-an-image---render). Absent otherwise. Additive (issue #11345). |
| `canonical_wrap` | boolean | **`generate` mode only**: whether `--canonical-wrap` folded the written netlist onto the layout `--check` compares (issue #5715). Absent in `check` mode. |
| `xschem` | object | How xschem was invoked and what it returned — see below. |
| `netlist` | object | Identity of the netlist this run produced — see below. Absent under `--render`. |
| `instances` | array\<object\> | One entry per device instance in the netlist this run produced, in file order — see below and [The device multiplier](#the-device-multiplier-two-forms-both-load-bearing). Additive (issue #5687). |
| `instances_truncated` | boolean | Whether `instances` was cut off at its cap. |
| `pdk` | object | **Only when a PDK resolved** (see [PDK-root consistency](#pdk-root-consistency)); absent otherwise. Additive. |
| `block` | object | **Only when `--block` was passed** (see [Block mode](#block-mode-an-includable-subckt)); absent otherwise. Additive. |
| `drift` | object | **`check` mode only** (absent in `generate` mode) — see below. |
| `environment` | object | **`--backend batch` only**: `environment.remote` describes the job. Additive. |

### `xschem`

| Field | Type | Description |
| --- | --- | --- |
| `binary` | string | The executable that was run (`--xschem-binary`). |
| `version` | string \| null | xschem's version (e.g. `"3.4.7"`), from a bounded `<binary> --version` probe run after the export. `null` — never an error — when the probe fails, times out, or prints nothing parseable. Always `null` for a `--backend batch` runner whose `klt` predates this field. |
| `argv` | array\<string\> | The complete command line, including `-x`, the `--preinit` symbol probe, the `--tcl` search-path setup and report ([Stock `devices/` symbols](#stock-devices-symbols)), and the `--command` layer-count report. |
| `forced_flags` | array\<string\> | The flags this verb always passes, in a fixed order. |
| `exit_status` | integer | xschem's own exit status. **Not the verdict** — non-zero on success. |
| `exit_status_trusted` | boolean | Always `false`, stated in the payload so a consumer is not left to infer it. |
| `timeout_s` | number | The bound that was in force (`--timeout-s`). |
| `symbol_path` | array\<string\> | The `--symbol-path` directories (absolute for a local run, batch-root-relative under `--backend batch`); `[]` when the flag is unused. Additive. |
| `duration_s` | number | Wall-clock seconds the xschem run took, rounded to milliseconds. |

### `netlist`

| Field | Type | Description |
| --- | --- | --- |
| `path` | string \| null | Where the netlist is. `null` in `check` mode: the regenerated copy lives in a temp directory removed before returning, so naming it would hand the caller a path that no longer exists — `content_hash` is the durable identity in that mode. |
| `bytes` | integer | Size of the produced netlist. |
| `lines` | integer | Newline count. |
| `content_hash` | string | `sha256:<hex>` of the produced netlist's bytes. In `check` mode these are the raw bytes just generated (provenance header and `** klt-netlist-inputs:` record included), which are never written and are **not** what the verdict compared: it is not a verification handle and it varies with the generation directory and generator version. `bytes` / `lines` describe the same generated bytes. To reconcile with a file or pin across checkouts use `drift.committed_content_hash` (the `-o` file on disk) or `drift.compared_content_hash` (the normalized body both sides matched on). Issue #5743. |

### `instances`

One entry per device instance in the netlist this run produced, in file order
— in **both** modes: `generate`, and `--check` (where it is derived from the
**regenerated** side, the one `--check` actually compared, never from the
committed file) — and under **both** backends: local, and `--backend batch`
(where the collected netlist the runner produced is the regenerated side).
`+` continuation lines are folded onto their card first (the
same shared primitive `--check`'s layout normalization uses), so a parameter
xschem wrapped onto a continuation line is present here — the whole point of
the block, since `grep '^XM2'` on the written netlist shows neither form of
the multiplier (see [The device multiplier](#the-device-multiplier-two-forms-both-load-bearing)).
Comments, `.`-directives and `.control` … `.endc` blocks are not instances: a
code symbol's ngspice commands (`run`, `write out.raw`, `let vgs = 0.5`) are
skipped as a block, so they never inflate `instances` or appear as a device
(`.control` / `.endc` match case-insensitively; a `.control` with no `.endc`
skips through the end of the deck).

| Field | Type | Description |
| --- | --- | --- |
| `name` | string | The instance's first token (`XM2`). |
| `card` | string | The instance's logical card with `+` continuations folded onto one line. |
| `model` | string \| null | The token immediately before the first `key=value` parameter (SPICE's positional prefix — nodes — ends where named parameters begin, which is how xschem's `format=` output shapes every device card); `null` for a card with no named parameters (a bare `R1 a b 1k`). |
| `params` | object | Every `key=value` on the folded card, values verbatim as written; the last one wins on a duplicate key. |
| `multiplier` | object | The two device-multiplier forms resolved, tri-state: `{"m": <value or null>, "mult": <value or null>, "agree": <bool or null>}`. `agree` is `true` when both forms are present and numerically equal, `false` when both are present and differ, `null` when fewer than two are present **or** a value is not numeric (an `expr(...)` or a SPICE-suffixed literal like `6u`, say — a suffix is a scale factor, `6u` is `6e-6`, so a suffixed form is never called equal to an unsuffixed one) — so a consumer can tell "disagree" from "not applicable" without re-parsing, and a non-numeric value can never crash the block. |

The array is capped at `INSTANCES_CAP` (1000) entries; a deck above the cap
truncates the array and sets the sibling `instances_truncated` flag (the
`diagnostics.*_truncated` convention), so a large deck cannot balloon the
payload unboundedly. A deck with no device instances carries `instances: []`,
never an absent key, in either backend.

### `pdk`

| Field | Type | Description |
| --- | --- | --- |
| `variant` | string | Resolved PDK variant. |
| `version` | string \| null | Resolved version, when known. |
| `resolved_via` | string | How the install was found (search-order label). |
| `root` | string | Absolute resolved install root. |
| `rcfile_pdk_root` | string \| null | PDK root the `--rcfile` statically declares; `null` if none/computed/no rcfile. |
| `consistent` | boolean \| null | Whether `rcfile_pdk_root` matches `root`; `null` when there is nothing to compare. |
| `warning` | string \| null | Mismatch explanation when `consistent` is `false`. |
| `ambiguity_warning` | string \| null | `klt pdk`'s multiple-installs warning, when applicable. Paths it names under the user's home directory use the `~` form (`~/.volare`), not the expanded path — unlike `root` above, which stays absolute (issue #8975). |
| `variant_established` | boolean | `false` when the variant was defaulted, not selected (no `--pdk`/`$PDK` and the root holds more than one) — the record's `pdk_variant` is then `null`. Additive (issue #5639). |
| `unestablished_warning` | object \| null | The `pdk_variant_unestablished` entry also carried in `payload.warnings`; `null` when the variant was established. Additive (issue #5639). |

### `drift` (`--check` only)

| Field | Type | Description |
| --- | --- | --- |
| `committed_present` | boolean | Whether a file existed at `--output`. `false` reports `status: "drifted"`. |
| `committed_bytes` | integer \| null | Size of the committed netlist, or `null` when absent. Under `--subckt` still the whole `-o` file. |
| `committed_content_hash` | string \| null | `sha256:<hex>` of the committed netlist, or `null` when absent. Under `--subckt` still the whole `-o` file. |
| `compared_content_hash` | string \| null | `sha256:<hex>` of the normalized body that both sides reduced to when the verdict is `"match"` (path-comment directories reduced to basenames, `+` continuations joined, whitespace runs collapsed, the inputs record excluded), so two checkouts that agree report the same value whatever their header or path comments say. With `--ignore-comments` and a match that relied on it (`comments_differ` is `true`), it is the hash of the comment-stripped body instead; under `--subckt` (issue #10851) it is the normalized **selected definition** alone. `null` on `"drifted"` and when no committed file exists. Additive (issue #5743); no `schema_version` bump. |
| `path_comments_differ` | boolean | `true` when the files differ only in the directories of xschem's `** sch_path:` / `** sym_path:` comments, which `--check` ignores (status is then `"match"`). Additive (issue #3010). |
| `layout_differs` | boolean | `true` when the files match only after `--check` ignored `+` continuation layout, whitespace runs, or the port order of the `**.subckt` comment line (issue #3743). Additive (issue #3324). |
| `subckt_port_order` | array\<object\> | One `{subckt, committed, regenerated}` entry per `.subckt` card whose port set is unchanged but whose port order differs, when that is the *only* drift. Status stays `"drifted"` (port order is the positional contract of `subckt-call` and LVS), and `reason` names the local xschem version, says where the order comes from — the sibling `.sym`'s pin order for a `--block` top sheet that has one, otherwise the cell's symbol or its schematic's pins, with a different xschem build as a further possible cause (issue #5473) — and warns to recheck positional callers. `[]` otherwise, including a missing file or any other drift. Additive (issue #4524). |
| `inputs` | object | `{committed, fresh, changed}` (issue #4945). `fresh` is the current `{xschem_version, rcfile, pdk_variant}`; `committed` is the record parsed from the committed netlist's `** klt-netlist-inputs:` line, or `null` for a legacy netlist or a missing file; `changed` lists the keys whose values differ (`[]` = none, `null` = no committed record to compare). `reason` quotes the changes. Additive; no `schema_version` bump. |
| `diff` | array\<string\> | Unified diff lines, committed → regenerated. `[]` on `"match"`. Capped at 200 lines. |
| `diff_truncated` | boolean | Whether `diff` was cut off at the cap. |
| `reason` | string \| null | Human-readable explanation of the verdict; `null` on `"match"`. Under `--subckt`, a definition that could not be selected on one side is explained here, naming the side. |
| `selection` | object | **`--subckt` only** (absent otherwise): `{subckt, scope, committed, regenerated}` — the name as given, the constant `"subckt"`, and per side `{"lines": [first, last], "problem": null}` or `{"lines": null, "problem": <why>}`. Additive (issue #10851); no `schema_version` bump. See [One cell of a multi-cell deck](#one-cell-of-a-multi-cell-deck---subckt). |

### `environment.remote` (`--backend batch` only)

The fields `klt sim` reports for a batch job (`provider`, `job_id`,
`region`, `instance_type`, `lifecycle`, `spot`, `state`, `exit_code`,
`concurrency`, `physical_cores`, `elapsed_seconds`, `runner_klt_version`,
`client_klt_version`, `runner_compatibility`; never the instance's cloud
identity — `instance_id`, `availability_zone`, `ami_id` — nor the bucket,
see [sim.md](sim.md)), plus:

| Field | Type | Description |
| --- | --- | --- |
| `batch_root` | string | The root whose git-tracked files were uploaded. |
| `input_files` | integer | How many files the uploaded tree held. |
| `input_bytes` | integer | Their uncompressed total. |

## The device multiplier: two forms, both load-bearing

A wide sky130 device instance is emitted with its parameters wrapped onto `+`
continuation lines and its multiplier emitted **twice**:

```
XM2 n1 n2 n3 n4 sky130_fd_pr__nfet_01v8 L=1 W=2 ... sd=0
+ mult=6 m=6
```

Both the wrapping and the `mult=`/`m=` pairing are the **PDK symbol's own
`format=` attribute** (`sky130A/libs.tech/xschem/sky130_fd_pr/nfet_01v8.sym`
embeds the literal `+` breaks and the pair) — not a choice `klt netlist`
makes. `klt` does not reflow xschem's bytes: `--check`'s byte comparison and
`--no-provenance-header`'s byte-identity both depend on the export being
exactly what xschem wrote.

The two forms are not redundant, and neither is safe to drop:

- **`m=` is the one that drives.** It is SPICE's own subcircuit-instance
  multiplier. sky130's device subcircuits declare `mult` and **do not forward
  it** to the inner primitive (`m = {mult}` appears on no primitive line in
  `models_fet.spice`), so a netlist carrying only `mult=N` would simulate a
  **1×** device with no diagnostic from anyone.
- **`mult=` is the one that de-rates mismatch.** It is consumed inside the
  subcircuit, in the mismatch sigma denominator
  (`AGAUSS(0,1.0,1)/sqrt(l*w*mult)`, feeding `delvto`), gated on
  `MC_MM_SWITCH` (default `0`): inert in a nominal run, **live in a mismatch
  Monte Carlo run**. Dropping it overstates mismatch by `sqrt(N)`.

`mult=N m=N` — what the symbols emit when a multiplier is set — is a correct,
non-redundant pair: `m` supplies the drive, `mult` supplies the mismatch
de-rating, and the two should agree. (Checking that the pair agrees is issue
#5779's lint; it must never suggest a form is removable.)

**Reviewing a multiplier?** Don't grep the netlist — `grep '^XM2'` shows
neither form (they sit one line down), `git diff | grep '^[+-]XM2'` shows no
change when only the multiplier changed, and `grep -lE '<model>.* m='` over a
tree matches nothing, because `m=` is never on the same line as the model
name. Read the structured view instead:

```console
$ klt netlist <sch> -o <spice> --block --format json \
    | jq '.instances[] | select(.name=="XM2") | .multiplier'
{
  "m": "6",
  "mult": "6",
  "agree": true
}
```

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The netlist was exported (`status: "generated"`), `--check` found the committed netlist still matches (`"match"`), or `--render` drew the image (`"rendered"`). |
| `1` | Failed to run — unreadable schematic, missing `--rcfile`, xschem not found or unlaunchable, xschem hung (timeout, after SIGTERM→SIGKILL escalation), disk-undo failure, no fresh output file, or an unwritable `--output`. Under `--backend batch`, also every batch failure (see [Batch backend](#batch-backend)), with `error.code` set, and `--subckt` under `--backend batch`. Under `--render`: a destination that is not `.svg`, a `--timeout-s` that is not positive, finite and at most `2000000`, no fresh or no well-formed image, a schematic or symbol xschem could not read in full, an rc file it could not execute, an unwritable destination, or `--backend batch`. |
| `2` | Usage error (missing destination, bad `--format` value) — from argparse. `--ignore-comments` without `--check`, `--subckt` without `--block --check`, and a flag that shapes the export given with `--render`, are reported through the [error envelope](../json-contract.md#exit-codes) instead. |
| `3` | `--check` found the committed netlist drifted (or is absent). |

**Gate on `status`, not the exit code.** These codes are additive — a future
release may add a new one above `3` — and the exit code is only a shortcut
derived from the payload's own `status` field, which is authoritative. See
[`docs/json-contract.md`](../json-contract.md#exit-codes)'s "Exit codes"
section.

On error (exit `1`), a concise message is written to **stderr** and nothing is
written to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt netlist:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "netlist", "message": "schematic not found: design/block.sch" } }
  ```

## Examples

Export a block's netlist, committing the result:

```bash
klt netlist design/block.sch -o design/netlist/block.spice --rcfile design/xschemrc
```

Export a reusable block as an includable `.subckt` (no trailing `.end`):

```bash
klt netlist design/block.sch -o design/netlist/block.spice --block \
    --rcfile design/xschemrc
```

Gate CI on the committed netlist still being current:

```bash
klt netlist design/block.sch -o design/netlist/block.spice \
    --rcfile design/xschemrc --check --format json
# exit 0 -> still current; exit 3 -> regenerate and commit the result
```

Check one cell of a committed deck that concatenates several exported cells
([One cell of a multi-cell deck](#one-cell-of-a-multi-cell-deck---subckt)):

```bash
klt netlist design/cell.sch --block --check --subckt cell \
    -o design/netlist/library.spice --format json
# exit 0 -> library.spice's .subckt cell is what cell.sch produces now
# exit 3 -> it drifted, or the deck (or the export) has no single .subckt cell
```

Every other block, deck-level card and comment in `library.spice` is outside
that verdict, so a project checks each cell it commits with its own
invocation:

```bash
set -u
rc=0
for pair in design/amp.sch:amp design/bias.sch:bias; do
  klt netlist "${pair%%:*}" --block --check --subckt "${pair##*:}" \
      -o design/netlist/library.spice --rcfile design/xschemrc --format json \
      > "${pair##*:}.check.json"
  code=$?
  [ "$code" -gt "$rc" ] && rc=$code
done
exit "$rc"
```

Verification status: the `--subckt` verdicts are pinned by
`tests/test_netlist_check_subckt.py` against a stub `xschem` (a two-cell
committed deck: match, drift, each selection failure, the exit codes); this
loop was not run against a real `xschem`.

Look at a schematic where there is no display — an SVG of the sheet, drawn
with the rc file and symbol resolution the export uses:

```bash
env -u DISPLAY -u WAYLAND_DISPLAY \
    klt netlist design/block.sch --render build/block.svg --rcfile design/xschemrc
```

Bound a suspect schematic more tightly while debugging a hang:

```bash
klt netlist design/block.sch -o /tmp/block.spice --timeout-s 10
```

Netlist several entry points. `klt netlist` takes exactly one schematic and one
`-o`, so a build script with several entry points loops over `<schematic>:<output>`
pairs. The loop keeps going past a failure, remembers the worst exit code, and
exits with it:

```bash
set -u
rc=0
for pair in \
    design/amp.sch:design/netlist/amp.spice \
    design/bias.sch:design/netlist/bias.spice; do
  sch=${pair%%:*}
  out=${pair##*:}
  klt netlist "$sch" -o "$out" --rcfile design/xschemrc --format json \
      > "${out%.spice}.report.json"
  code=$?
  [ "$code" -gt "$rc" ] && rc=$code
done
exit "$rc"
```

The `--check` variant is the same loop with `--check` added. Exit `3` (drifted)
and `1` (failed to run) stay distinguishable, because the loop exits with the
numerically highest code seen: **a failure (`1`) takes precedence over drift
(`3`) only if you want it to**, and the snippet above does *not* — `3 > 1`, so
a drifted entry masks a failed one. To make failure win, track the two
separately:

```bash
set -u
failed=0 drifted=0
for pair in design/amp.sch:design/netlist/amp.spice \
            design/bias.sch:design/netlist/bias.spice; do
  klt netlist "${pair%%:*}" -o "${pair##*:}" --rcfile design/xschemrc \
      --check --format json > "${pair##*:}.check.json"
  case $? in
    0) ;;
    3) drifted=1 ;;
    *) failed=1 ;;
  esac
done
[ "$failed" -eq 1 ] && exit 1   # failed to run wins over drift
[ "$drifted" -eq 1 ] && exit 3  # at least one committed netlist is stale
exit 0
```

Notes on the loop:

- Each invocation is independent: its own xschem run, its own `--timeout-s`,
  and its own JSON report. With `--format json` each report is a separate
  document on stdout, so redirect one file per entry (as above) rather than
  concatenating them.
- Under `--backend batch`, each call is a separate batch job.
- The loop body is `klt netlist`, nothing else. Do not call raw `xschem` in the
  loop on hosts that forbid it; `klt netlist` forces the headless flags and
  kills a hung run.

Verification status: the first loop was run against two entries whose
schematics could not be netlisted (one missing, one with unresolved symbols, as
no self-contained xschem fixture exists in CI); it visited both entries, wrote a
report per entry, and exited `1`. The success path and the `--check` variant
are **not run** here.
