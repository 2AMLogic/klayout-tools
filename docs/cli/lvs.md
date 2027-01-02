# `klt lvs`

Compare a layout-derived netlist against a reference (schematic/golden) SPICE
netlist and report structured, categorised mismatches — the LVS half of
Epic #153, following the layout-vs-schematic pattern
[`klt extract`](extract.md) established for extraction.

```
klt lvs <request> [--expect-deck-hash <hash>] [-o <report.json[.gz]>] [--markers <markers.lyrdb>] [--backend local|batch] [--batch-timeout-s <s>] [--wait-for-capacity <s>] [--batch-root <dir>] [--batch-include <glob>] [--batch-exclude <glob>] [--format text|json]
klt lvs --check <report.json> [--layout <path>] [--reference <path>] [--pin-order-file <INDEX=PATH>] [--skip-external-pin-order] [--rerun] [--format text|json]
```

This is phase 3 of Epic #153 (`klt lvs`/`klt extract`), the build carried by
the accepted spike,
[`docs/design/lvs-extraction-spike.md`](../design/lvs-extraction-spike.md)
(section 2b) — read it first for the engine survey and the reasoning behind
the contract shape below. This document is the shipped contract; where the
two disagree, this document (and the code) win.

The success payload has a machine-readable JSON Schema:
[`lvs-response.schema.json`](../schemas/lvs-response.schema.json).

Unlike `klt extract`/`klt drc`, `klt lvs` takes a **request document** (like
`klt sim`/`klt gen`), not positional netlist file args — it binds two
netlist inputs plus optional matching hints, richer than a flag line carries
cleanly.

- `<request>` — a request document (see "Request" below), in any of three
  forms, mirroring `klt gen --params`'s path-or-inline convention:
  - a **path** to a request JSON file, e.g. `klt lvs request.json`.
  - `-` to read the request JSON document from **stdin**, e.g.
    `cat request.json | klt lvs -`.
  - an **inline JSON object** string, e.g.
    `klt lvs '{"layout": {...}, "reference": {...}}'`. An existing file
    always wins first — a value that both names a readable file *and*
    happens to parse as JSON is read as that file, not decoded inline.
  - **Relative paths inside the request** (`layout.file`, `reference.netlist`,
    etc.) resolve against the **request file's own directory** for the path
    form, but against the **current working directory** for the stdin and
    inline-JSON forms — there is no request file to anchor them to in that
    case. Prefer absolute paths (or paths relative to your invocation's
    `cwd`) when using `-` or inline JSON.
- `--check` — verify a previously committed `--format json` report instead
  of running a fresh compare (issue #1106). Mutually exclusive with
  `<request>` (inputs are read from the report itself) — see "`--check` /
  `--rerun`" below.
- `--rerun` — full mode for `--check`: best-effort re-run of the compare the
  report describes, instead of only re-hashing its inputs. Requires
  `--check`.
- `--deck NAME` — command-line spelling of the request's `layout.deck`
  field (issue #5733): the curated extraction deck for inline layout
  extraction, the same knob `klt extract --deck` sets. A clean error
  (exit 1) when the request document already sets `layout.deck` — a flag
  never silently overrides a request document. Never sets
  `reference.deck` (the reference-netlist rewriting deck — a different
  knob). Refused with `--check`.
- `--deck-file PATH` — a deck file, read per `request.engine`. Under
  `"klayout"` (the default) it is a **deck module** (issue #11060): a Python
  file defining `EXTRACTION_DECK` in the built-in decks' own form, imported
  on the pip engine as the layout-side deck in `layout.deck`'s place — see
  "Deck modules" under "Engine". Under `"klayout-runset"` it is the PDK's
  own KLayout LVS runset (issue #3206). Either way it fills the request's
  `deck_file`, and a flag together with that field, or with `--check`, is a
  clean error (exit 1). Loading a deck module runs its Python code.
- `--expect-deck-hash HASH` — opt-in deck-pin assertion (issue #5806): vouch
  for the deck bytes this run uses by passing the exact
  `provenance.deck.content_hash` value to expect (`sha256:<64 hex>`; take it
  from an earlier report). Compared against the run's own recorded hash after
  the compare: a mismatch — or a run whose `provenance.deck` records no hash,
  as a pre-extracted `layout.netlist` request given without `layout.deck`
  does — fails with the error envelope (exit `1`) naming the deck and both
  hashes. A matching run is unchanged. Rejected with `--check`. The flag
  asserts `provenance.deck` only; the extraction deck a pre-extracted request
  inherits through `layout.extract_report` (issue #11045) is recorded under
  `provenance.extraction_deck` and compared by `--check`, not by this flag.
  See "Deck-pin assertion" below.
- `--omit-mismatches` — blank the response's `mismatches[]` array so a
  failing compare's report stays small enough to commit verbatim (issue
  #5610, mirroring `klt erc --omit-antenna-tables`; the request-document
  equivalent is the top-level boolean `omit_mismatches`). `mismatches` is
  emitted as `[]` (the key stays present) beside a `mismatches_omitted:
  true` echo, while `status`, `mismatch_count`, `error_count`,
  `category_counts` and `category_error_counts` keep their full-run values —
  the compare still runs in full and the per-category tally still runs over
  the full list; only the per-entry echo is dropped. The flag wins over the
  request field when both name it. A non-boolean `omit_mismatches` request
  value is an application error (exit 1). Rejected with `--check` (which
  reads the committed report as-is, and whose `--rerun` replays the
  omission from the report's own echo) — see "`--check` / `--rerun`" below
  and the `mismatches_omitted` response field.
- `--omit-net-correspondence` — blank the response's `net_correspondence[]`
  array so a *matching* compare's report stays small enough to commit
  verbatim (issue #11147 — the passing case's counterpart of
  `--omit-mismatches`; on a routed standard-cell block the list is nearly
  the whole report; the request-document equivalent is the top-level
  boolean `omit_net_correspondence`). `net_correspondence` is emitted as
  `[]` (the key stays present) beside `net_correspondence_omitted: true`
  and `net_correspondence_count`, the number of rows dropped, while
  `status`, `counts`, `mismatches` and `power_connectivity` — the FinFET
  gate-level derivation included, which is computed from the full list —
  keep their full-run values; only the per-row echo is dropped. `mismatches[]`
  is untouched (`--omit-mismatches` blanks that one). The flag wins over the
  request field when both name it. A non-boolean `omit_net_correspondence`
  request value, `null` included, is an application error (exit 1). Rejected with `--check`
  (which reads the committed report as-is, and whose `--rerun` replays the
  omission from the report's own echo). Two readers of a saved report refuse
  it by that echo rather than read `[]` as a genuinely empty pairing: `klt
  extract --net-names-from-lvs` ([`extract.md`](extract.md)) and the analog
  branch of `klt signoff`'s T1 item 11 ([`signoff.md`](signoff.md), reason
  `lvs_net_correspondence_omitted`). For `"engine": "netgen"`, which records
  no correspondence (`net_correspondence` is always `[]`), the flag changes
  nothing but the echo: `net_correspondence_omitted` is `true` because it
  was given, and `net_correspondence_count` is `0`, the number of rows
  dropped. See the `net_correspondence_omitted` / `net_correspondence_count`
  response fields.
- `--markers PATH` — also write the layout locations of every `net.merged`
  / `net.split` entry to `PATH` as a KLayout report database (`.lyrdb`) that
  opens on the layout (issue #9502): one item per located entry, in the
  report's top cell, carrying each location's bbox and the located layout
  net's name. Read off the report's own `layout_locations`, so the file is
  still written but empty for a clean compare or a pre-extracted
  `layout.netlist` compare. An unwritable `PATH` is a clean error (exit 1).
  Rejected with `--check`. Off by default — see "`net.merged` / `net.split`:
  layout locations and `--markers`" below.
- `--backend` — `local` (default) or `batch` (issue #10076): send a fresh
  `layout.file` compare to the batch runner instead of extracting here, for
  the inline extraction that outlives a session. With `--batch-timeout-s`,
  `--wait-for-capacity`, `--batch-root`, `--batch-include` and
  `--batch-exclude`, and refused with `--check`. The collected report binds
  `provenance.input.content_hash` to the original stream, so
  `klt lvs --check` and `klt signoff` verify it with no intermediate SPICE
  to commit — see "Batch backend" below. `--submit-only` launches and
  returns the job id; `--attach JOB_ID` collects that job later, from any
  process — see "Submit now, collect later" below.
- `--format` — `text` (default, a human-readable summary) or `json`.

## Engine

`request.engine` is a data field, not a code path (spike section 2b) — it
selects one of two independent comparator implementations behind the same
request/response contract. An unsupported value is an application error
(exit 1).

### Minimum `klayout` module version (issue #10822)

`klt lvs` needs the `klayout` Python module at `0.30` or later — the floor
`pyproject.toml` declares as `klayout>=0.30`. A resolver never pairs this
package with an older module, but an install made with `--no-deps` beside one
does. On `klayout==0.28.17.post1`, `klt lvs` died mid-run with
`AttributeError: 'Netlist' object has no attribute 'top_circuits'` — for a
layout input, during extraction, and for a netlist-only request with no `top`,
where the sole top circuit is selected. Every engine now checks the imported
module's version before it runs, and a below-floor version is an application
error (exit 1):

```text
klt lvs: the imported klayout module is version 0.28.17-1, but klayout-tools requires klayout>=0.30: this module predates API that this command is built on. Install a supported module, e.g. pip install 'klayout>=0.30' (an install that holds klayout back with --no-deps is unsupported) -- see docs/design/klayout-engine-version-pin.md, 'Engine version compatibility'
```

Under `--format json` the same message is the `error.message` of the
[error envelope](../json-contract.md#error-shape) on stderr, with empty
stdout. `--check <report> --rerun` re-runs the compare and reports the same
error. `0.30` and every later release run as before, an unresolvable or
unparseable version never blocks, and `--check` without `--rerun` runs no
engine. `klt extract` has the same check; see
[`extract.md`](extract.md) → "Minimum `klayout` module version".

### `"klayout"` (default)

Runs fully headless via the pip `klayout` package's native
`klayout.db.NetlistComparer` (graph-isomorphism netlist comparison, net/
device/pin matching with hint support) and `klayout.db.NetlistSpiceReader`
(parsing the reference netlist) — the same wrapped dependency `klt extract`,
`klt drc`, and `klt render` already use. There is no dependency on the
standalone `klayout` application binary, netgen, or magic — only `pip install
klayout` (already this repo's sole runtime dependency).

Comparison is **in-process**, not a subprocess — unlike `klt sim`'s
per-corner `ngspice` fan-out, `NetlistComparer` is a deterministic graph
operation on in-memory data structures with no external process to time out
or kill (spike section 1, "Invocation strategy").

### Deck modules (issue #11060)

Under this engine a request `deck_file` (or `klt lvs --deck-file PATH`) is a
**deck module**: a Python file defining `EXTRACTION_DECK`, an
`ExtractionDeck` or a `FinFETExtractionDeck` built exactly as
`klayout_tools.decks.sky130`/`asap7` build theirs — the file contract, the
importable classes, the file-stem naming rule and the code-execution warning
are [`extract.md`](extract.md), "Deck modules". It is imported and
registered under its file stem for the run and becomes the **layout-side
deck**: inline extraction (`layout.file`) runs it like a built-in deck, and
the pre-extracted `layout.netlist` shape honours it the way it honours
`layout.deck`. So a private or unlisted process gets the same `klt lvs` as a
built-in one — `M` cards with device parameters (`nfin` compared exactly on
a FinFET deck), `options.anchor_top_level_pins`, and every `hints` entry the
runset engine refuses.

```json
{
  "schema": "klt.lvs.request/1",
  "engine": "klayout",
  "deck_file": "decks/invfin.py",
  "layout": { "file": "inv.gds", "top": "INV" },
  "reference": { "netlist": "inv.cdl", "top": "INV" },
  "options": { "anchor_top_level_pins": true }
}
```

- `deck_file` under `engine: netgen` is refused (exit 1), as a flag or as the
  request field.
- `deck_file` and `layout.deck` (or `--deck`) are mutually exclusive: the
  module supplies the deck. `deck_vars` is the runset's knob and is refused.
  Either is a clean error (exit 1), as are a missing file, a module that
  raises on import, one with no `EXTRACTION_DECK`, and one whose
  `EXTRACTION_DECK` has the wrong type.
- `layout.deck_options`/`label_layers` apply to the module as to a built-in
  deck. A relative request `deck_file` resolves against the request file's
  directory like every request path; a relative `--deck-file` against the
  current directory. Otherwise both name a file the same way as
  `klt extract` does (see [`extract.md`](extract.md), "Deck modules").
- **Report:** `provenance.deck.name` is the stem, `content_hash` the
  SHA-256 of the file as imported, `released` is `false`, and the additive
  top-level `deck_file` is the committable `{path, scope}` of the module.
  For a symlink the report keeps the link's stem and the resolved target's
  path. The worker verifies and compiles the same source bytes on replay.
  `--check` re-hashes that file against `provenance.deck.content_hash`
  without importing it (an edited module is `drifted`, exit 3), and
  `--check --rerun` replays the module from `deck_file` only once it hashes
  to the recorded value — an edited module is never imported, and the
  response is `status: "drifted"` on `provenance.deck.content_hash` with an
  additive `not_rerun` reason and no `fresh` report.
- `--backend batch` is refused for a deck module (the file would have to be
  imported on the executing host).
- A `klt extract` report made with a deck module cannot be named as
  `layout.extract_report`: `--check` verifies an inherited deck by a name
  `klt` ships.

### `"netgen"` (issue #343 — independent open-flow cross-check)

Wraps the ecosystem-standard open-flow LVS comparator,
[`RTimothyEdwards/netgen`](https://github.com/RTimothyEdwards/netgen), as a
subprocess (`netgen -batch lvs`), the same "wrap a proven engine" pattern
`klt sim` uses for `ngspice`. Requires a netgen binary on `$PATH` — not
bundled or pip-installable; a missing binary is a clear, actionable error
(exit 1), never a traceback.

**Which binary is run (issue #2373).** The executable is resolved, not
hardcoded — first runnable candidate wins:

1. `options.netgen_binary`, when given (see the options list below);
2. `$KLT_NETGEN_BINARY`, when set;
3. `netgen` on `$PATH` — upstream's own name, what a from-source build
   installs;
4. `netgen-lvs` on `$PATH` — the binary name Debian's and Ubuntu's
   `netgen-lvs` package installs (`/usr/bin/netgen-lvs`), because on those
   distributions the name `netgen` belongs to an unrelated FEM mesh
   generator. `apt-get install netgen-lvs` is therefore enough; no `PATH`
   shim is needed.

When none resolves, the error names both built-in candidates rather than
only `netgen` — the host class most likely to hit it is exactly the one that
already has netgen installed under the other name.

**Netlist-vs-netlist mode only — no `magic` dependency.** Per the accepted
spike (`docs/design/lvs-extraction-spike.md` section 1, "netgen (contrast
candidate)"), netgen has no layout front-end of its own; the open flow pairs
it with `magic` for extraction. Wiring up `magic` as a second extraction
backend was explicitly ruled out (the "two-backends sprawl" the spike's
`klt sim`-precedent "wrap the proven engine" pattern exists to prevent) — so
this engine feeds netgen the *same* layout/reference SPICE netlists the
`"klayout"` engine path already resolves (from `layout.netlist`, or from
inline extraction via `layout.file` + `layout.deck`), written to temporary
files for the subprocess. This validates **comparator/contract
independence** — does the JSON contract generalise to a second, independent
graph-matching implementation? — not **extraction independence**: a
connectivity bug in `klt extract` itself would still be invisible to this
engine, since both "engines" compare the same layout-side netlist. A true
independent oracle would need `magic`'s own extraction, which is out of
scope here.

`hints` (`same_nets`/`equivalent_pins`/`short_nets`/`constant_nets`/`layout_short_nets`) has no netgen equivalent
in this scope and is an application error (exit 1) when given alongside
`"engine": "netgen"` — silently ignoring a caller's stated hint would mask an
expected-different-result assumption instead of surfacing it. The same applies
to `reference.device_bulk` (issue #506): it is a `klayout.db`-side device-class
normalisation applied to the in-memory reference netlist before
`NetlistComparer` runs, and netgen reads its own SPICE files through its own
device model.

`reference.source_cards` (issue #9183) is refused on this engine too: it
filters the reference text before `klt lvs` reads it, a step this engine's
flow does not share in this scope (the `"klayout"` engine takes it, and
`"klayout-runset"` takes `"open"` only — issue #9316).

`options.parameter_tolerance` (issue #589) draws the same boundary, for a
concrete reason rather than an arbitrary one: netgen's own per-property
tolerances are declared in its setup file as **absolute, per-device-class**
values (`property {-circuit1 <class>} tolerance <name> <value>`), so a single
engine-neutral *relative* tolerance has no faithful translation into one —
deriving per-class absolute values would mean this command inventing a
device-by-device conversion the caller never asked for. Callers on this engine
express a tolerance in netgen's own vocabulary through `options.netgen_setup`,
which is strictly more expressive here. Passing `options.parameter_tolerance`
with `"engine": "netgen"` is an application error (exit 1) rather than a
silent no-op — an opted-in tolerance the caller believes is in force but is
not would be worse than not supporting it at all. So does
`options.device_class_pairs` (issue #9361): `NetlistComparer.same_device_classes`
is a `klayout.db` hook, and netgen compares SPICE files through its own device
model, which has no class-pairing equivalent; a request carrying it on this
engine is an application error (exit 1), never a silently-ignored option.

**Top-cell pin promotion for inline extraction (issue #9875).** Inline
extraction flattens the layout, so without restriction every pin label inside
instanced sub-cells (`A`, `Y`, `DIODE`, …) would be promoted to a top-level
pin — which the `klayout` engine tolerates by default, while `netgen` rejects
as `pin.unmatched: netgen: top-level cell failed pin matching`. For
`"engine": "netgen"` with `layout.file` (when `layout.top_cell_pins` is
omitted and none of `declared_pins`, `pin_source_cells`, `def_pins`, or
`label_scope` is set), `layout.top_cell_pins` therefore defaults to `true`:
only nets carrying a label drawn directly in the top cell become top-level
pins (serialized under their single top-cell port name when unambiguous),
while lower-cell labels still name internal nets. Pass
`layout.top_cell_pins: false` to opt out explicitly.

For the same inline block with `"engine": "klayout"` and a `subckt-call`
reference, use `layout.label_scope: "top"` to read only top-cell labels.
Set `options.anchor_top_level_pins: true` to catch swapped ports and
`options.strict_top_level_pin_count: true` to catch missing ports. Keep
`options.flatten_reference: true` when the reference is hierarchical.

**Placeholder-value parity (issue #2673).** For a `reference.form:
"subckt-call"` reference this engine excludes a converted resistor/capacitor
class's placeholder `0` value exactly as the `klayout` engine does, via a
generated setup composed after `options.netgen_setup`, and discloses it as the
same `device.placeholder_value` warning — see "`device.placeholder_value`"
below.

Three additional `options` apply only to this engine:

- `options.netgen_setup` — an explicit path to a netgen LVS setup `.tcl`
  file (e.g. the PDK's own, resolvable via `klayout_tools.pdk.netgen_setup_file`
  — see `docs/cli/pdk.md`). This engine does not resolve a PDK on its own to
  find that file (`provenance.pdk` stays `null` unless `reference.form` is
  `"gate-level-verilog"` — see the `provenance` row further down), so
  this is not looked up automatically — pass it explicitly when a PDK-native
  setup (device-class merging, per-parameter tolerances) matters. Omitted →
  netgen's own documented "trivial default setup" (still compares device/net
  topology correctly for the built-in MOSFET/resistor/etc. device types; no
  PDK-specific tolerances apply). A path that does not exist is an
  application error (exit 1), not a silent fallback.
- `options.netgen_timeout_s` — wall-clock budget for the `netgen` subprocess
  (default `300`). A timeout is an application error (exit 1) — mirrors
  `klt sim`'s `options.timeout_s`.
- `options.netgen_binary` (issue #2373) — the netgen executable to run,
  overriding both `$KLT_NETGEN_BINARY` and the `netgen`/`netgen-lvs` `$PATH`
  search above. Either a bare name to look up on `$PATH`
  (`"netgen-lvs"`) or a path; a path is resolved against the request file's
  directory, exactly like `options.netgen_setup`. Use it for a from-source
  build in an unusual location, or to pin a specific build when several are
  installed. A value that is not a runnable executable is an application
  error (exit 1) naming the option — never a silent fallback to the `$PATH`
  search, for the same reason `options.parameter_tolerance` is rejected
  rather than ignored here: an override the caller believes is in force but
  is not is worse than not supporting one.

`environment.engine_version` for this engine is netgen's own reported
version (parsed from its startup banner, `"Netgen <version> compiled on
..."`, verified against a from-source build for this issue — see the dated
addendum in `docs/design/lvs-extraction-spike.md`), never a hardcoded
string — the same convention `klt sim`'s `_ENGINE_VERSION_RE` uses for
`ngspice`. `environment.netgen_binary` (issue #2373) records the absolute
path of the executable that produced the verdict beside it, so a committed
report distinguishes a from-source `netgen` from a packaged `netgen-lvs`
(or from an explicitly-named build) rather than leaving it to be inferred
from the version string. It is `null` for `"engine": "klayout"`, which
launches no subprocess.

**Known limitation — `counts.*.matched`/`net_correspondence` are not
reconstructed for this engine.** netgen's own text report does not expose a
stable, structured per-net/per-device correspondence the way the `"klayout"`
engine's `NetlistComparer` callbacks do, and reconstructing one by parsing
netgen's fixed-width side-by-side tables would require trusting column
alignment that is not a documented, versioned part of netgen's report
format. So for `"engine": "netgen"`: `counts.nets/devices/pins.matched`
equals the (real, always-accurate) `layout`/`reference` counts on a
`"match"` verdict (exact by construction — a unique match requires equal
cardinality on both sides) and is `0` on a `"mismatch"` verdict (the
conservative floor, never a fabricated estimate); `net_correspondence` is
always `[]` for this engine, which keeps the documented
`len(net_correspondence) <= counts.nets.matched` bound intact (both
sides are `0` together on a mismatch). Consult `status`,
`mismatches[]`, and `category_counts` for the actual defect detail on a
netgen-engine mismatch, not `counts`/`net_correspondence`.

**This engine does not have the `"klayout"` engine's `counts` scope
mismatch (issue #1887).** For `"engine": "klayout"`, `counts.nets/pins`'
`layout`/`reference` are top-circuit-only while `matched` is hierarchy-wide,
so `matched` can exceed both (see the `counts` field description in
"Top-level fields" below). Here, by contrast, `layout`, `reference`, and
`matched` are all top-circuit-scoped by construction (`matched` is derived
from the exact-match/no-match verdict above, never a hierarchy-wide tally),
so that exceedance cannot occur for `"engine": "netgen"` — do not assume
the scope split documented for `"klayout"` also applies here.

**netgen report parsing never silently defaults to a match.** If netgen's
log has no recognisable `"Final result:"` verdict text at all — a changed
report format, a crash before completing the compare — `klt lvs` raises an
application error (exit 1) rather than guessing; this is the exact failure
mode ("a bad report parse could silently produce a false match") this
engine exists to catch, so it is designed to fail loud instead.

### `"klayout-runset"` (issue #2849 — the PDK's own LVS runset)

The LVS-side sibling of `klt drc --engine klayout`. Runs a PDK's **own**
KLayout LVS runset (e.g. IHP's `libs.tech/klayout/tech/lvs/sg13g2.lvs`) with
the standalone `klayout` application, so device families the curated
extraction deck does not declare (HBT, varactor, inductor, ...) are still
recognized and compared:

```
klayout -b -r <deck_file> -rd input=<gds> -rd schematic=<spice> \
        -rd report=<tmp>.lvsdb [-rd top=<top> -rd topcell=<top>] [-rd k=v ...]
```

Request fields (in addition to `layout.file` [+ `layout.top`] and
`reference.netlist` [+ `reference.top`]):

| Field | Meaning |
|---|---|
| `deck_file` | Required. Path to the runset script (resolved like other request paths). Echoed as given (issue #5795); a relative `--deck-file` keeps the caller's string in both `deck_file` echoes. An absolute deck inside a PDK install is echoed as the `"$PDK_ROOT/<relative>"` token in both echoes (issue #8493; see "klayout-runset"). |
| `deck_vars` | Optional `{name: value}` appended as `-rd name=value`. `input`, `schematic`, `report`, `top`, `topcell` are set by the engine and may not be overridden. |
| `layout.label_scope` | Optional, issue #10608. `"top"` hands the runset a copy of the stream without the sub-cell text that only names nets. The report is diagnostic. See [Top-cell label scope under a runset](#top-cell-label-scope-under-a-runset-layoutlabel_scope-issue-10608). |
| `options.runset_timeout_s` | Wall-clock budget (default 600). |
| `options.klayout_binary` | Binary override; else `$KLT_KLAYOUT_BINARY`, else `klayout` on `PATH`. A missing binary is an actionable error (exit 1); the default engine stays pip-only. |
| `options.abstract_cell_name_binding` | Opt-in, issue #8560. `true` runs the foundry runset behind klt's name-binding wrapper for `layout.abstract_cells` (below). Must be `true` or `false`, and requires a non-empty `layout.abstract_cells`. Default `false`: the unmodified-runset verdict. Echoed in `options` and replayed by `--check --rerun`. |
| `options.power_connectivity` | Issues #9021, #9022. `false`, `true`, `{"expected_nets": {"<PIN>": "<NET>", ...}}` or `{"domains": [...]}` — the same shapes, parser and error messages as the `klayout` engine's `options.power_connectivity` (in the request table below), graded on the runset's own extracted netlist (see `power_connectivity` below). `domains` (issue #8996) declares each further supply domain per instance, with the entry shape and the precedence against `expected_nets` of "Several power domains" below: an entry's net grades the instances it claims, the rest are graded as before, a finding about a declared domain carries its `domain_index`, and the block adds `unmatched_domains`. Default: omitted, the cross-instance consistency check. A wrong-shaped value is an application error (exit 1) before the runset is launched. Echoed verbatim in `options` (absent when omitted) and replayed by `--check --rerun`. |
| `options.keep_extracted` | Issue #11103. `true` retains the layout-side netlist the runset left in its `.lvsdb` at `<request-dir>/.klt/lvs/<top>.spice` (the `klayout` engine's own location; `<top>` is the report's `top`, with `/`, `\` and `%` percent-encoded; `top.spice` when the database names none) and echoes its path in `environment.extracted_netlist`, on a `match` and on a `mismatch` alike. Must be `true` or `false`. Default `false`: nothing is written and `extracted_netlist` is `null`. Not echoed in `options`, so `--check --rerun` never replays it. See [Retaining the layout-side netlist](#retaining-the-layout-side-netlist-optionskeep_extracted-issue-11103). |
| `options.anchor_top_level_pins` | Issue #11984. `true` runs the foundry compare behind klt's comparison wrapper with every top-level pin name declared on both sides bound to its name (`same_nets!`), so a swap of two topologically interchangeable pins reads `mismatch` instead of `match`. Must be `true` or `false`; default `false` (the foundry compare alone). Echoed verbatim in `options` when given and replayed by `--check --rerun`. See [Top-level pin anchoring under a runset](#top-level-pin-anchoring-under-a-runset-optionsanchor_top_level_pins-issue-11984). |

`options.runset_timeout_s`, `options.klayout_binary` and
`options.abstract_cell_name_binding` are read only by this engine (issue #9697).
Under `engine: "klayout"` (explicit or the default) or `"netgen"` a request that
carries any of them is an application error (exit 1), `options.<key> is not
supported by engine '<engine>' (it only applies to engine 'klayout-runset')`,
raised before any extraction, compare or tool launch rather than ignored. Key
presence decides, so a neutral value such as
`abstract_cell_name_binding: false` is refused too. `options.power_connectivity`
and `options.keep_extracted` are shared with the `klayout` engine and are not
affected.

For `gf180mcu.lvs`, `layout.abstract_cells` accepts one case-sensitive cell-name
glob or an array of globs. The layout top stays visible. Each matched pad is
replaced in temporary layout and reference inputs by one GF180 NMOS anchor
per named CDL port. That temporary layout is GDS2: a database unit GDS2
cannot carry stops the request with exit `1` before any pad is replaced,
naming the unit (issue #10527). The stock runset compares the parent wiring
and the pad boundary. For `gf180mcu_fd_io__asig_5p0` that boundary has six ports
(`ASIG5V`, `DVDD`, `DVSS`, `VDD`, `VSS`, and the runset's substrate `SUB`).
The report lists the patterns and matched cell types. A missing labelled
reference port produces an error finding naming the cell and port.

Every labelled access for a given port must connect to the same conductor
inside the selected cell. For example, with `["gf180mcu_fd_io__*"]`, the
stock `gf180mcu_fd_io__fill5` abutted to an analog pad passes this check.
Its 36 `DVDD` labels share one conductor. The 36 `DVDD` labels in the
1 µm `gf180mcu_fd_io__fill1` span 12 disconnected conductors. Selecting
that cell stops the comparison with exit 1 and names `fill1.DVDD` in the
error. Narrow the pattern to the cells whose boundaries you intend to abstract.

Pad interiors are unverified. An open pin or a swap between distinguishable
parent nets can fail the comparison. By default a swap between topologically
equivalent parent nets can still match, as disclosed in
`abstract_cell_verification`: the runset's compare binds no net names.

**Opt-in name-binding overlay (issue #8560).** With
`options.abstract_cell_name_binding: true`, klt runs the same runset behind a
generated wrapper instead. The wrapper overrides the engine's `compare`:
immediately before the foundry compare it reads every instance of a selected
cell type off the extracted netlists and binds, with `same_nets!`, each
**labelled parent net** that a CDL port of such an instance connects to -- by
parent circuit and net name, deduplicated across repeated and transformed
instances. A parent label need not match the child port (`N0_VDD` on port
`VDD` binds). The substrate port klt appends is never bound, and neither is a
named net no selected instance reaches. The wrapper then includes the foundry
runset by absolute path: nothing is copied, patched or vendored, and the deck
and every rule deck it pulls in stay byte-identical (regression-tested by
hash). This is the one sanctioned exception to the rule that
`"klayout-runset"` runs the foundry runset unmodified, and it covers only this
include-and-extend wrapper (operator ruling of 2026-12-01 on #8427): a change
that would need a copy or patch of any foundry file goes back to the operator.

The report keeps the two modes apart. `provenance.runset.comparison_mode` is
`"foundry_runset"` or `"foundry_runset_plus_overlay"`, and an overlay run adds
`provenance.runset.abstract_cell_name_binding` with `bound_parent_nets` and
`unbound_parent_nets` (`{circuit, net}` rows; `unbound` rows add a `reason`).
A run that applied `hints.layout_short_nets` ties (issue #11557, "Layout
ties" below) reads `"foundry_runset_plus_overlay"` too -- the same wrapper
shape -- without that block.
`provenance.runset.content_hash` and `provenance.deck.content_hash` always hash
the foundry deck itself, never the wrapper, so both modes identify the same
installed deck. `abstract_cell_verification` gains
`labelled_parent_net_swaps_detected` (`true` when at least one net was bound)
and `unlabelled_equivalent_net_swaps_detected`, always `false`. Binding either swapped net can expose the mismatch. A swap
between two unlabelled equivalent parent nets can still match, so
`equivalent_parent_net_swaps_detected` stays `false` in both modes. Pad
interiors remain outside this verdict. The runset silently ignores a
`same_nets!` it cannot resolve, so the wrapper does not rely on it: a layout
label with no same-named reference net in the parent circuit becomes an
`abstract_cell.parent_net_unbound` error instead, and the status is
`mismatch`. Disconnected layout nets with the same selected label also
produce this error, with reason `ambiguous_layout_net` and side `layout`.
Several selected pins on one physical net share a single binding.
A pattern matching no instance keeps the stock path
(`comparison_mode: "foundry_runset"`).

`parameter_tolerance` and `layout.deck`/`layout.netlist` are refused (the
runset does its own extraction and the reference must be in the runset's SPICE
dialect), and so is every `hints` entry except `hints.short_nets.nets` (issue
#9731, "Reference net ties" below), which is applied to the reference *text*,
and `hints.layout_short_nets` (`nets`, issue #11557, and `taps`, issue #12166;
"Layout ties" below), which is applied to the extracted *layout* netlist before
the runset compares.
`reference.form` accepts `plain-element` (the default), `subckt-call`, which
converts the reference into that dialect first (issue #4805), and
`gate-level-verilog`, converted as the `"klayout"` engine converts it (issue
#11284, next); any other value is refused, and no field is silently ignored.

**Independent source cards: `reference.source_cards` (issue #9316).** Both
SPICE reference forms accept the opt-in with `"open"` only —
`{"I": "open", "V": "open"}` — for a schematic-derived reference that carries
a bias or supply source beside devices only the runset recognises. Each
selected card, continuation lines included, is removed from the reference
*text* before top handling and `subckt-call` conversion, so the staged copy
the runset reads (`reference_converted.sp` in the work dir) keeps every other
card, the subcircuit ports and the device calls, with relative `.include`
paths resolved against the original reference's directory. The file on disk
is never written: `environment.reference_sha256` hashes it as the schematic
flow produced it. One `reference.source_card_applied` warning per removed
card names the instance, element, nodes, circuit, line and treatment with the
original file's coordinates; the warnings count in `mismatch_count` and
`category_counts` and never change `status`, `coverage` or the device census.
The policy is echoed under `reference_conversion.source_cards` and replayed
by `--check --rerun`. `"short"` is refused (exit 1, before the runset is
launched): joining the two nets is done in the netlist `klt` parses itself on
the `"klayout"` engine, and here the PDK's own reader owns that parse. When
the nodes must be joined, add `hints.short_nets.nets` naming the card's two
nets beside the policy (issue #9731, "Reference net ties" next), have the
schematic flow export an LVS reference that represents the joined
connectivity, or use `"engine": "klayout"`. See
"Independent source cards (opt-in): `reference.source_cards`" below. Without
the policy, the runset's own reader rejects the card as before, and the run
ends with the runset's own diagnostic.

**Reference net ties: `hints.short_nets.nets` (issue #9731).** A device body
terminal that the schematic places on a net of its own while the layout draws
it on a labelled rail could not be tied on this engine:
`deck_vars.implicit_nets` joins same-named *layout* nets, the runset's reader
rejects a `V` short card, and the only route left was a hand-derived copy of
the reference — whose report then bound the copy (its path and
`environment.reference_sha256`) with no record of the source or the edit.
`hints: {"short_nets": {"nets": [[...]]}}` now states the tie in the request.
Each group is `[canonical, net2, net3, ...]`: in every `.subckt`, and at top
level, a node of an element card that names `net2..netN` is rewritten to
`canonical`, spelled as the request gives it. The join follows source-card
removal and IHP ideal-passive binding and precedes top handling and
`subckt-call` conversion. The runset reads a joined copy while `reference` and
`environment.reference_sha256` keep naming the schematic flow's own file. A
scope where nothing names the canonical is not an error: the rewritten node
connects to a same-named port there or becomes a local node of that name, and
a scope naming no replaced member is untouched. Matching is case-insensitive.
The rewrite is lexical, like the other reference pre-passes: only the
top-level file's own text is read (never what its `.include` lines pull in),
and only node positions of element cards change — `X` cards: the tokens
between the instance and the subcircuit name; `M`/`Q`: three or four; `D`/
`V`/`I`: two; `R`/`C`/`L`: two, or the three- or four-terminal IHP card
`R<n> A B SUB rppd ...`, read as IHP's own reader reads it (a poly resistor
that carries a value takes its substrate from a `SUB=` parameter, and that
value is its node) — never another parameter, a model name, a `.subckt`
header or a directive. A parameter written with spaces (`w={ 1u + 2u }`,
`w='a * b'`, `w = 1u`, over a continuation line or not) is one token, so it
never shifts where a card's nodes end and a name inside it is not a node; an
IHP native passive model (`rppd`, `cap_cmim`, `inductor`) is looked for from
a card's third token on, the first two being terminals whatever they are
named. Three things are application errors (exit 1) rather
than a silent no-op, each raised before the runset is launched: a replaced
member that a `.subckt` declares as a port (naming net, group and subcircuit
— renaming an interface net would leave that port dangling; write the port
first in its group instead), a member naming no node of the reference (a
card's node position, a `.subckt` port or a `.global`; a name that appears
only as a model or a parameter is unknown), and a malformed group or one that
repeats a net across groups. The request's groups are echoed verbatim as the
report's top-level `hints`, which `--check --rerun` replays; the renames
actually applied are evidence under `reference_conversion.net_ties` and are
recomputed by the rerun, which compares them.

**Layout ties: `hints.layout_short_nets` (issue #11557).** The layout-side
counterpart, for a schematic that ties every body terminal to its rail (HBT
`S`, MOS `B`, a poly resistor's or an inductor's substrate on `vss`/`vdd`, no
tap instances) against a layout drawing the PDK's tap cells between the rail
and the body net. The runset extracts each tap as a real two-terminal device
(IHP's `ptap1`/`ntap1`) and its compare has no tie fold, so the extracted
taps read `device.unmatched` and every body net has no reference
counterpart; the only route to `match` was a hand-derived reference carrying
the tap cards. `hints: {"layout_short_nets": {"nets": [[...]]}}` now states
the tie in the request. Each group is `[rail, body_net, ...]`, read as one
`[rail, body_net]` pair per body net: in every circuit of the extracted
layout netlist where both names resolve to one net each, klt removes every
*tap device* bridging the pair -- a two-terminal resistor-class device,
KLayout's own typing of a well or substrate tap -- joins the body net into
the rail, and restores the rail's net and pin names (the rail is the member
whose name survives: its top-level or subcircuit pin keeps pairing with the
reference's). A rail may lead several groups (`[["vdd", "WELL1"],
["vdd", "WELL2"]]`, or `[["vdd", "WELL1", "WELL2"]]`); a body net is named
once. The mechanism is the include-and-extend wrapper of the name-binding
overlay: the foundry runset is included unmodified behind a generated script
whose `compare` applies the ties and then calls the foundry compare, so
`status` is still that compare's own answer -- `provenance.runset.
comparison_mode` reads `foundry_runset_plus_overlay` -- and the layout-side
netlist in the database, hence `device_census` and `coverage`, is the
post-tie one. The file on disk is never written: `reference` and
`environment.reference_sha256` keep naming the schematic flow's own file.
Each applied pair in a circuit is one `severity: "warning"`, `category:
"hints.layout_short_nets_applied"` entry (see that category below) naming
the circuit, the two nets and the tap classes removed; the warnings count in
`mismatch_count` and `category_counts` and never change `status`. Three
things are application errors (exit 1), raised after the runset ran and
before its database is graded: a net name that resolves in no circuit of the
extracted layout netlist (both nets must carry a name the deck reads -- a
label on a layer it connects; the IHP deck names nwells from `Nwell` text
and the substrate only through a plain p+ tap under labelled metal), a pair
no tap device bridges in any circuit (nothing is joined that a tap does not
already connect, so the request cannot hide a real open or join arbitrary
nets), and a name carried by two nets of a circuit where it would otherwise
apply. A malformed group or a key other than `nets` is refused before the
runset is launched. A tap no asserted pair covers is left for the compare to
report, so an unasserted tie still reads `mismatch`. The request's groups are
echoed verbatim as the report's top-level `hints` beside any `short_nets`
groups, which `--check --rerun` replays, recomputing the warnings.

**Unlabelled body nets: `hints.layout_short_nets.taps` (issue #12166).** A
well or substrate that carries no label has no name a `nets` group can use.
KLayout shows such a net as `$<n>` in the database and the extracted netlist,
but that is not a stored name, so `["vss", "$9"]` reads "names no net". Select
the tie by the tap devices the extraction found instead:

```json
"hints": {
  "layout_short_nets": {
    "taps": [
      {"rail": "vss", "device_class": "ptap1"},
      {"rail": "vdd", "device_class": "ntap1"}
    ]
  }
}
```

- **Shape.** `taps` is a non-empty list of objects with exactly the two
  non-empty strings `rail` and `device_class`. It may stand alone or beside
  `nets`. A repeated selector (compared case-insensitively), a missing or
  extra key, or an empty list is an error before the runset is launched.
- **Resolution.** In every circuit of the extracted layout netlist where
  `rail` names one net (looked up as a `nets` member is), the selector takes
  **every** other net that a two-terminal resistor-class device of class
  `device_class` (matched case-insensitively) connects to that rail. Each is
  one `[rail, body_net]` tie, labelled or not. Only devices of the selected
  class are removed for it; a `nets` group removes tap devices of every class,
  and a tie named both ways is applied once, as the group.
- **Scope.** One selector covers all bodies of its class on its rail; it
  cannot pick one of two unlabelled wells. Label a well and use `nets` for
  that. Name only a tap class: every device of that class on the rail is taken
  for a tie, so naming a real two-terminal resistor class would remove real
  resistors. The warnings disclose each removal.
- **Errors (exit 1).** `rail` names no net of any circuit; no device of
  `device_class` connects it to another net anywhere (a wrong class, or a well
  or substrate with no such tap to that rail -- nothing is joined); or `rail`
  is carried by two nets and the selector applies nowhere else. Ties of one
  circuit that would join a body net into two rails, or make one net both a
  rail and a body, are refused whether they came from `taps`, `nets` or both,
  since the result would depend on their order. All ties are resolved against
  the netlist as extracted, before any join.
- **Body identities.** A selected tie's warning reports the body by its stored
  name, or by `$<n>` when it has none. `$<n>` identifies a net of one
  extraction only: a rerun on unchanged inputs reproduces it, but a change to
  the layout, the runset or the KLayout version can renumber it. The request
  itself carries no such identifier.

The `klayout` engine's hint of the same name refuses `taps`.

#### Top-level pin anchoring under a runset (`options.anchor_top_level_pins`, issue #11984)

The runset's stock `compare` has the gap
["Top-level pin anchoring"](#top-level-pin-anchoring-issue-2692) describes for
the `"klayout"` engine: it pairs nets by topology and never by top-level pin
name, so a circuit with two interchangeable halves -- two identical devices
whose gate labels are exchanged -- reads `status: "match"` with the two pins
crossed in `net_correspondence` (layout `G2` paired with reference `G1`).
`"klayout-runset"` now takes the same `options.anchor_top_level_pins` the
`"klayout"` engine does, through the include-and-extend wrapper above: with
`true`, immediately before the foundry compare the wrapper binds, with
`same_nets!`, the layout net each top-level pin lands on to the reference net
of the same-named pin -- for every pin name declared on both sides, names
folded to upper case, in every same-named pair of top circuits -- records
what it bound, and calls the foundry compare. `status` is therefore still
that compare's own answer, to pins it could not exchange: the swapped layout
reads `mismatch` (here `device.connectivity` errors, since the devices'
wiring no longer agrees under the held pairing) and the intact layout
`match`. `provenance.runset.comparison_mode` reads
`foundry_runset_plus_overlay`, and `provenance.runset.content_hash` still
hashes the foundry deck alone.

The report says what was held: the top-level `top_level_pin_anchoring` block
(`{"enabled": true, "anchored_pin_count": 6}`; present on every runset report
since #11984, `enabled: false` and `anchored_pin_count: 0` without the
option) and one `severity: "warning"` `topology.top_level_pins_anchored`
entry per top circuit whose pins were anchored, the same entry the
`"klayout"` engine emits. A pin name declared on both sides that the wrapper
could not bind -- two pins of one circuit share the folded name, a
repeated-label family (`BASE`, `BASE$1`, ...) whose `$k` numbering follows
extractor order, a pin that resolves to no net -- is one `severity:
"warning"` `topology.top_level_pin_unbound` entry with
`details.{circuit, pin, reason}`, never silently dropped; that pin stayed
free to pair by topology. The `same_nets!` the runset silently ignores when
it cannot resolve a net is why the wrapper resolves and records each pin
itself. A deck that makes no top-level pins (`netlist.make_top_level_pins`
absent) anchors nothing: `enabled: true, anchored_pin_count: 0` says so.
Subcircuit pins are not anchored, as on the `"klayout"` engine. `false` is
accepted and gives the verdict of omitting the option; a non-boolean is an
application error (exit 1) before the runset is launched. The option is
echoed verbatim in `options` and replayed by `--check --rerun`.

Without the option the request is unchanged, but the report still discloses
a crossed pairing the compare accepted: one `severity: "warning"`
`topology.top_level_pins_crossed` entry per top-level pin pair the compare
matched under two different names although **both** names are declared on
both sides (`net: {"layout": "G1", "reference": "G2"}`), counted in
`mismatch_count` and `category_counts`, with `status` exactly as the runset
reported it. An intact layout pairs every pin with its own name and gains no
such entry; a reference that merely spells a port otherwise (`VCC` for
`VDD`, neither name on both sides) is a spelling difference, not an exchanged
pair, and gains none either. `--check --rerun` does not report that
disclosure as drift for a report committed before #11984 (one that carries no
`top_level_pin_anchoring` block) when it is the whole difference.

Whether a stock `compare` false-matches a swap depends on the order of the
nets in the extracted netlist, so a negative control must be shown to
false-match without the option before the anchored verdict proves anything;
the pinned reproducer is `tests/test_lvs_runset_pin_anchors_deck.py`.

The application runs with its working directory set to klt's temporary work
dir, so runset side files (e.g. `<top>_extracted.cir`) never land in the
caller's tree; relative `deck_vars` values resolve against that dir, so pass
absolute paths. On a non-zero exit that yields no usable verdict,
`error.message` leads with the runset's last `ERROR` line, names the `klayout`
application and pip module versions (a mismatch is a common cause), then
carries the full runset log.

**`pnpMPA` on `sg13cmos5l` needs this engine (issue #4927).** The curated
`sg13cmos5l` deck declares no bipolar class, so it extracts **zero** devices
from the PDK's `pnpMPA` testcase. The PDK's own runset recognises the device
(`rule_decks/bjt_extraction.lvs:78-79`, `CustomBJTExtractor.new('pnpMPA',
true)`), so select it with `"engine": "klayout-runset"` and `deck_file`
pointing at the install's `libs.tech/klayout/tech/lvs/sg13cmos5l.lvs`.
Measured against the PDK's `testing/testcases/unit/bjt_devices/` testcase
(`pnpMPA.gds` vs `pnpMPA.cdl`, top `pnpMPA_lvs`): `status: match`, 2 of 2
devices matched (`pnpMPA` plus the testcase's `ptap1` tap resistor). The
reference is the PDK's own CDL, which this engine reads as-is. The same
CDL fed to the curated deck's reader fails to parse (resistor card without a
value). Porting the Ruby `CustomBJTExtractor` into the curated deck is out of
scope (see the sg13g2 HBT note in `decks/sg13g2.py`, issue #1232).
An xschem `X.. c b e pnpMPA a= p= m=` call needs no hand-written `Q` card:
with `reference.form: "subckt-call"` the runset engine writes it (issue
#9437; "IHP bipolar and MOS calls" below).
Regression tests: `tests/test_lvs_runset_pnpmpa_cmos5l.py`
(`test_real_runset_recognises_pnpmpa_on_sg13cmos5l`,
`test_curated_sg13cmos5l_deck_extracts_no_pnpmpa`).

**Unresolved `X` calls are reported, not dropped (issue #4519).** An `X`
card in the reference naming a subcircuit that is neither defined in the
reference file, nor converted into a device by the runset (its `DEVICE_LIST`
under `convert_subckts`), nor a device class of the runset's compare, would
otherwise vanish from the reference and merge its nets (e.g. an xschem
`X... sky130_fd_pr__cap_mim_m3_1` MIM cap). The engine emits the same
`reference.unresolved_subckt_call` error finding as the `"klayout"` engine
(see that category's description) naming the instance and subcircuit, and the
status is `mismatch`.

**Pairing schematic devices with the runset's extracted ones (issue #4805).**
`reference.form: "subckt-call"` (with optional `reference.deck` and
`reference.device_map`, same meaning as for the `"klayout"` engine) converts
the reference into a temporary plain-element netlist before it is passed to
the runset as `schematic`; your file is not modified and no hand-derived copy is
needed. A sky130 schematic MIM cap `XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10u L=5u`
becomes `C1 b a sky130_fd_pr__model__cap_mim A=50P P=30U` (W/L in
micrometres turned into area and perimeter in SI units), and is no longer
reported as an unresolved call. The applied mapping is recorded in the
report's `reference_conversion` block (`form`, `deck`, `device_map`), and
`--check --rerun` replays it. Without `form`, behaviour is unchanged; any other
`reference.*` key (or `deck`/`device_map` without `form: "subckt-call"`) is still
refused. The `"klayout"` engine's positional `0` placeholder is dropped for this engine:
a PDK runset's own SPICE reader takes it literally (as an extra net, losing
`A`/`P`). Live-verified (issue #4817) with klayout 0.28.16 and the open_pdks
`sky130A` `sky130.lvs` (`c6d73a35f524`) on a `klt gen cap_array` 10x5 um MIM
cap with `a`/`b` labels on met3 (70/5) and met4 (71/5): with the `0` the compare
was `mismatch` (`device.property`, net `0` unmatched); without it, `match`.

**Converted resistor cards (issue #12562).** A resistor call is converted too,
and whether its card keeps the positional `0` depends on the runset, because
the runsets' readers treat the token differently:

| Runset | Converted card | Why |
|---|---|---|
| `sky130.lvs` | `R1 a b <class> L= W=`, no value | Its reader appends `R=0` to every `R` card, so the value is already given and a `0` before the class is read as a third net. |
| `gf180mcu.lvs`, and any runset not listed here | `R1 a b <bulk> 0 <class> L= W=`, value kept | gf180mcu's reader tries the standard parse first. Without the value, `R1 a b 0 ppolyf_u` (bulk on node `0`) would be read as a value and no bulk. |
| `sg13g2.lvs`, `sg13cmos5l.lvs` | the runset's native card, unchanged | "IHP `cap_cmim` and poly-resistor calls" below. |

Only a card the conversion writes is changed. A native `R` card already in the
reference is passed through as written, so `R2 c d 0 <class> L= W=` keeps node
`0` as its bulk even beside a converted call of the same class. Before this
change the sky130 card carried the `0`, and a correct design with a
two-terminal `sky130_fd_pr__res_generic_po` reported `mismatch` with an extra
reference net `0`; three-terminal classes such as
`sky130_fd_pr__res_xhigh_po_1p41` were not affected. A worked request is in
[sky130 runset recipe: `subckt-call` for MOS, resistors and MIM capacitors](#sky130-runset-recipe-subckt-call-for-mos-resistors-and-mim-capacitors-issue-12562).

For `sky130.lvs`, `device_census.reference_source` and the unresolved-call scan
read the converted reference with a reader that supplies the value of a
valueless `R`/`C`/`L` card the way the runset's own reader does. The plain
reader raised on the first such card, which left `reference_source` `null` and
hid an unresolved `X` call elsewhere in the file: a reference with a converted
MIM capacitor and a call to a subcircuit nothing defines reported `match`. It
now reports `reference.unresolved_subckt_call` and `mismatch`. Every other
non-IHP runset is still read with the plain reader.
Regression tests: `tests/test_netlist_value_slot.py` and
`tests/test_lvs_runset_value_slots.py` (hermetic), and
`tests/test_lvs_runset_value_slots_pdk.py` (the real `sky130.lvs` and
`gf180mcu.lvs`; skipped where the `klayout` application or the pinned runset
is absent).

**Gate-level Verilog reference (issue #11284).** `reference.form:
"gate-level-verilog"` converts `reference.netlist` -- a `klt place-and-route`
`verilog_path` netlist, or any structural gate-level Verilog -- exactly as the
`"klayout"` engine does ("Digital gate-level LVS" below): every instantiated
library cell becomes a pin-only `.SUBCKT` stub carrying the *signal* pins the
Verilog connects, in the PDK's declared order, and the staged copy the runset
reads (`reference_converted.sp` in the work dir) is plain SPICE. The pin order
resolves through the same inputs as on the `"klayout"` engine:
`reference.library` (the standard-cell library whose `libs.ref/<library>/...`
declaration gives each cell's pin order; `reference.pdk`/`reference.pdk_root`
select the install), `reference.pin_order_files` naming those `.spice`/`.cdl`
files directly, or both. `reference.source_cards`, `reference.ideal_passives`,
`reference.deck`, `reference.device_map` and `hints.short_nets.nets` are
refused with this form (Verilog has no element cards); `hints.layout_short_nets`
(issue #11557) acts on the extracted layout netlist and is taken with it;
any other `reference.*`
key is refused as before. A file the converter rejects fails with the same
`could not convert gate-level-verilog reference netlist ... to plain-element
form` application error (exit 1) before the runset is launched. `reference.top`
names the Verilog module; when `layout.top` differs, the converted top is
renamed to the layout's, as for a SPICE reference. The report records the
resolved pin-order sources in `reference_conversion` (`form`, `library`, `pdk`,
`pdk_root`, `pin_order_files`) and `provenance.pin_order_sources` -- the echo
the `"klayout"` engine writes -- so `--check` re-hashes each source and
`--check --rerun` re-converts the original Verilog, the power option replayed
with it. `environment` records no `reference_netlist_closure` for this form.

**The runset must preserve named cell instances and their supply pins.** The
converted reference has no devices and no power pins: the compare pairs *cell
instances*, and `power_connectivity` walks the instances of the runset's own
extracted netlist. The stream and the runset must therefore present each
library cell as a subcircuit with named pins:

- every instantiated cell is a cell of the stream, kept hierarchical by the
  runset (in a KLayout LVS script, `deep` mode with `align`), and each pin
  access carries its pin name as a text on a layer the runset connects
  (`connect(metal, labels(<pin layer>))`), so the extracted circuit declares a
  named pin for every label that reaches the parent;
- the supply pins carry the names the walk recognizes (`VPWR`, `VGND`, `VDD`,
  `VSS`, ...). A cell whose pins the runset leaves unnamed compares cleanly
  but reports `power_connectivity.status: "unchecked"` with a reason saying so;
- the rails are labelled in the parent (`VPWR`, `VGND`, ...): those names are
  what `options.power_connectivity.expected_nets` grades against.

With that, a matching design reports `status: "match"` and
`power_connectivity.status: "match"`; a changed Verilog signal connection is a
comparison `mismatch`; an instance's supply pin on the wrong rail is a
`power_connectivity` `mismatch` (`power.unexpected_pin_net`, naming the pin,
its instance and cell) while the compare stays `match`, since the reference
carries no supply net to contradict it. The layout-only supply nets and pins
the comparer tolerates are disclosed as `warning` `net.unmatched` and
`pin.unmatched` entries. Neither side has a device, so `coverage.checked`
lists the cell types whose instances were paired (again under
`coverage.compared_cell_types`), `device_census` is empty on both sides, and a
database that paired no cell instance reports `coverage.nothing_checked: true`
with `coverage.no_devices_recognized` (exit 4): an empty compare is not a
verdict. Regression tests: `tests/test_lvs_runset_gate_level.py` (the fake
runset) and `tests/test_lvs_runset_gate_level_runset.py` (a real KLayout LVS
script over a stream of abstract `INV`/`NAND2` cells, run with the standalone
`klayout`).

**IHP SG13G2 RF devices.** With `sg13g2.lvs` and `reference.form: "subckt-call"`,
the native reader receives a three-terminal `L` card for `inductor` and a
four-terminal `C` card for `sg13_hv_svaricap`. Terminal order and device
parameters carry through. Explicit device mappings take precedence, and a
call to a separately defined subcircuit keeps its hierarchy.

**IHP bipolar and MOS calls (issues #7836, #9437).** The `sg13g2.lvs` and
`sg13cmos5l.lvs` readers share one delegate (`rule_decks/custom_reader.lvs`),
which turns only `M`/`C`/`R`/`Q`/`L`/`D` cards into devices, so under
`reference.form: "subckt-call"` these calls are written as the native card, in
the form the PDKs' own xschem symbols emit for LVS (C/B/E/S or D/G/S/B pin
order) -- the NPNs excepted, see below. Either runset name selects the
conversion; before issue #9437 only `sg13g2.lvs` did, so the same reference
under `sg13cmos5l.lvs` still landed under `nfet`/`pfet`, lost its poly
resistors and dropped its `pnpMPA` calls:

| Call | Native card |
| --- | --- |
| `X.. npn13G2v Nx= El= [m=]` | `Q.. npn13G2v le=<El>u we=120n nx=<Nx> m=<m>` |
| `X.. npn13G2l Nx= El= [m=]` | `Q.. npn13G2l le=<El>u we=70n nx=<Nx> m=<m>` |
| `X.. npn13G2 Nx= [m=]` | `Q.. npn13G2 le=900n we=70n nx=<Nx> m=<m>` |
| `X.. c b e pnpMPA a= p= m=` | `Q.. c b e pnpMPA a=<m²> p=<m> m=<m>` |
| `X.. sg13_{lv,hv}_{n,p}mos w= l= ng= m=` | `M.. <same model> w= l= ng= m=` |

`El` is in micrometres (the symbol's `El * 1e-6` is the `u` suffix); `Nx`
and `m` each default to `1`.

**The NPN rows differ from the pinned symbols' `lvs_format`** (issue
#11558). All three `sg13g2_pr/npn13G2*.sym` emit
`Q.. C B E S <model> le= we= m=@Nx`, which disagrees with the runset that
reads it: `rule_decks/custom_bjt_extractor.lvs` sets `Nx` to the number of
emitters in the device marker and `m` to `1`, `CustomBJT4` compares `we`,
`le`, `Nx` and `m`, and `map_bjt_params` in `rule_decks/custom_reader.lvs`
reads `nx` and `m` as two independent parameters, each defaulting to `1`. A
card written the symbol's way reads a multi-emitter device as `Nx=1,
m=<count>` against the layout's `Nx=<count>, m=1` and never pairs, and it
has nowhere to put the call's own `m` (which was dropped: `npn13G2v Nx=1
m=4` read `m=1`). So the call's `Nx` and `m` are written as themselves. A
schematic that uses `Nx=4` to stand for four separate parallel single-emitter
devices paired with the layout's combined `Nx=1, m=4` before and mismatches
now; under the deck's definition of `Nx` that mismatch is correct. A `Q`
card already native in the source is kept as written (issue #8983), so
xschem's own LVS export still reads `m=<Nx>` as `m`, with `Nx=1`. The MOS
card keeps the runset's own class name, so it pairs
with the layout side instead of landing under the generic `nfet`/`pfet`. The
card keeps the call's instance name (`XQ2` becomes `QXQ2`, device name
`XQ2`). The lateral `pnpMPA` is a three-terminal device whose reader takes
`a`/`p`/`m` in metres. Its symbol states the area and perimeter as
`a=[ev7 {w * l}] p=[ev7 {(w + l) * 2}]`, and an xschem simulation export keeps
those expressions in the netlist (`a={ 1u * 2u } p={ ( 1u + 2u ) * 2 } m=1`:
Tcl does not read SPICE suffixes), so they are evaluated -- from the call's
own `a`/`p`, or from its `w`/`l` -- and written as the symbol's `ev7` writes
them (`a=2e-12 p=6e-06 m=1`). A call this conversion cannot write faithfully
(not four terminals, a bipolar without a plain numeric `El`, a MOS without
`w` or `l`, or a `pnpMPA` that is not three terminals or whose area and
perimeter are not both given -- or derivable from `w` and `l` -- as
suffixed or exponent-form numbers: a bare literal is not assumed to be
metres) is not guessed at: it stays an `X` call and is reported as a
`reference.unresolved_subckt_call` error naming the circuit, instance and
model, while its sibling calls still compare. Explicit
`reference.device_map` entries take precedence, a call to a separately named
child circuit keeps its hierarchy, and any other bipolar model is reported
the same way until it is written as a plain `Q` card.
For both runsets the unresolved-call scan no longer exempts a callee just
because a side declares a device class of that name: their reader converts no
`X` card, so a declaration cannot show that a given call survived -- which
is how a dropped `pnpMPA` used to leave nothing but a census gap.
Live-verified with klayout 0.30.12 and the pinned IHP-Open-PDK v0.3.0
(`5cccb161`) `sg13g2.lvs` on the PDK's `bjt_devices/npn13G2v` testcase: all 67
bipolars rewritten as `X.. npn13G2v El= [m=]` calls (the control's `m` as the
call's `m`) compare with the same device tallies and findings as the native
`Q` netlist, and one swapped card keeps the reference count at 67 (it read 66
with no finding before). Also, for issue #11558, on the PDK's
`bjt_devices/npn_adv` testcase, whose layout carries six multi-emitter devices
(`Nx` 2 to 10 over all three NPN models) and two `Nx`/`m` combinations: all
ten cards rewritten as calls compare with the same tallies and findings as
the native netlist (none paired when written the symbol's way), one `Nx=8`
call pairs on its own among native cards, and a wrong `Nx`, the pinned
symbol's own `m=8` card for that device, or a dropped `m=2` leaves exactly
that device unpaired. Also with the pinned `dev@f7bca32` (`0d91cb6e`)
`sg13cmos5l.lvs` on the PDK's `mos_devices/sg13_hv_{n,p}mos`,
`res_devices/rppd` and `bjt_devices/pnpMPA` testcases: every card rewritten as
a call compares with the same device tallies and findings as the native
netlist (84 of 84 `rppd` paired, where none did).
Regression tests: `tests/test_lvs_runset_sg13g2_cards.py` and
`tests/test_lvs_runset_cmos5l_cards.py` (pinned readers),
`tests/test_lvs_runset_reference.py` and `tests/test_lvs_runset_cmos5l.py`
(hermetic), and `tests/test_lvs_runset_sg13g2_npn.py` (the `nx=`/`m=` form
of issue #11558: hermetic cards over all three models, and the pinned
`npn_adv` multi-emitter control).

**IHP `cap_cmim` and poly-resistor calls (issues #7855, #9437).** The same
conversion, under either IHP runset, writes native `C`/`R` cards for the
passives, again in the form of the PDKs' `sg13g2_pr/*.sym` and
`sg13cmos5l_pr/*.sym`:

| Call | Native card |
| --- | --- |
| `X.. a b cap_cmim w= l= m=` | `C.. a b cap_cmim w= l= m=` |
| `X.. a b <body> {rppd,rhigh,rsil} w= l= m= b= ps=` | `R.. a b <body> <same model> w= l= m= [b=] [ps=]` |

`w` and `l` are required and `m` defaults to `1`; `b` and `ps` are carried
only when the call gives them, never defaulted. The generic conversion lost
the geometry this relies on: it wrote `cap_cmim` as `A=`/`P=` with no `w`/`l`
(the deck reads a capacitor's `w` as its value, so `min_caps(1e-18)` purged
every converted capacitor before `compare`) and wrote a resistor with a
positional `0` before the model, dropping `m`/`b`/`ps`, which the deck
compares. A call that cannot be written faithfully (no `w` or `l`, or not two
terminals for `cap_cmim` / three for a resistor) stays an `X` call and is
reported as `reference.unresolved_subckt_call`. `rfcmim` is not converted:
the curated callee is `cap_rfcmim`, a different, three-terminal device.
Live-verified with klayout 0.30.12 and the pinned `sg13g2.lvs` on the PDK's
`cap_devices/cap_cmim` (69 capacitors) and `res_devices/{rppd,rhigh,rsil}`
(84, 90 and 86 devices) testcases: every card rewritten as a call compares with
the same device tallies and findings as the native netlist; one swapped
capacitor used to leave 68 of 69 paired and one swapped `rppd` 2 of 84.

A native card this conversion writes is kept as written whether or not the
request sets `reference.deck` (issue #8981). With `reference.deck:
"sg13g2"` the curated bindings for `cap_cmim`, the poly resistors and the
MOS models used to claim the card right after it was written and rewrite it
to the generic `A=`/`P=` or `nfet`/`pfet` form, which purged the capacitor
again and renamed the MOS class. The worked example below may set the field
or omit it. A `C`/`R`/`M` card that is already in the native form in the
source is kept as written the same way, so calls and native cards alike
survive with or without `reference.deck` (issue #8983). Such a card has its
model last (`cap_cmim`, `rppd`, `rhigh`, `rsil` or a `sg13_{lv,hv}_{n,p}mos`
model); with the field set, the generic conversion used to turn it into
`nfet`/`pfet`, `A=`/`P=` with no `w`/`l` (purged by `min_caps` again) or a
resistor with a positional `0` and no `m`/`b`/`ps`. A grounded-body resistor
card such as `R3 e f 0 rppd` is kept as written too: the runset's own reader
takes the `0` as the body terminal, where the generic conversion read it as
the card's value and wrote `R3 e f 0 0 rppd`. A card whose model an explicit
`reference.device_map` entry names is not kept; it still takes the generic
conversion, as a call does. Live-verified with klayout 0.30.12 and the
pinned `sg13g2.lvs` on the PDK's `cap_devices/cap_cmim` and
`res_devices/{rppd,rhigh,rsil}` testcases: with `reference.deck: "sg13g2"`
every call compares with the same device tallies and findings as the native
netlist, as without the field, and so does `rhigh`'s hand-written
`sg13_lv_nmos` card (90 of 90 devices paired, as without the field).

**Value-only passives on the IHP runsets.** The pinned IHP v0.3.0 `sg13g2.lvs`
reader drops a lone ideal resistor or capacitor from the comparison. With
both `R1 a b 1k` and `C1 a b 100p`, its device-class cache reuses the first
card's class for the second, and the reader aborts on an invalid terminal.
`sg13cmos5l.lvs` reads through the same delegate, and before issue #9779 it
dropped or aborted on the same cards with nothing naming them either
(live-verified on the pinned `dev@f7bca32` deck):
a lone `R1 a b 1k m=1` or `C1 a b 100p m=1` ended `mismatch` with
`device_census.reference_source` counting the card and
`device_census.reference` empty, and `R1 a b 1k m=1` before `C1 a b 100p m=1`
aborted on terminal `mim_top` (on `A` in the other order). On either runset
and either SPICE reference form, klt now stops before launching the runset.
Its JSON error on stderr (exit 1) opens with the runset's file name and the
reference path, then lists each unbound two-node R, C or L card
in the reference file with its original line, circuit, instance, element
letter and the native inputs it needs. This includes scalars such as `4K7`, `4n7` and
`2n2`. Arithmetic values can be quoted, parenthesized or braced
(`R1 a b '1k * 2'`, `R1 a b (1k * 2)`, `R1 a b {1k*2}`), bare (`R1 a b 1k*2`,
`2*1k`, `1k/2`, `1k+2`, `1k-2`, `2**3`) and spaced (`R1 a b 1k * 2`). A model
name never contains `*`, `/`, `+`, `%` or `^`, and a hyphen marks an expression
only beside a numeric literal, so modeled cards such as `C1 a b cap_cmim w=1u
l=1u` or `R1 a b 0 res-hi w=1u l=1u` pass through. A bare parameter name in the
value position (`R1 a b rval`) reads as a model name. Write `{rval}` for the value.
Native CDL cards can carry a value before or after the model separator, as in
`C1 a b 74.620f / cap_cmim` and `Rm1 a b / $[res_metal1] 22m`.

To bind an ideal R, C or L, or to drop a card that has no layout
counterpart, add `ideal_passives` to the request's `reference` object. For
example, this reference maps three cards in `.subckt dut`: a resistor and a
capacitor are bound, and the inductor model's series loss resistor is dropped,
joining its two nets.

```json
{
  "netlist": "dut.spice",
  "ideal_passives": {
    "dut": {
      "R1": {"model": "rppd", "substrate": "GND", "w": "0.5u", "l": "1.675u"},
      "C1": {"model": "cap_cmim", "w": "1u", "l": "1u"},
      "L1": {"model": "inductor", "substrate": "GND", "w": "2u", "s": "2.1u", "d": "25.35u", "nr_r": "1"},
      "Rs": {"drop": "short"}
    }
  }
}
```

Circuit and instance names match case-insensitively in the file named by
`reference.netlist`, before top renaming. Use `.TOP` for cards outside
any `.subckt`. Included files are read by the runset. Supply positive
SPICE dimension strings for `w` and `l`. The model and geometry replace
the ideal value without evaluating its expression. The original nodes retain
their order and the original `m` carries through (default `1`). For example,
`R1 a b 1k m=2` becomes
`R1 a b GND rppd w=0.5u l=1.675u m=2`, and `C1 a b 100p` becomes
`C1 a b cap_cmim w=1u l=1u m=1`. Both runsets extract these devices, so one
binding serves either. Poly resistors support `rppd`, `rhigh`
and `rsil`, each with an explicit third substrate node and optional
nonnegative `b` and `ps` parameter strings. An unmatched
binding, incompatible model or competing `device_map` override for the
same native model is a request error. On the pinned `sg13cmos5l.lvs`, a
bound ideal resistor in place of one card of the PDK's `res_devices/rppd`
control compares with the same device tallies and findings as the native
netlist (84 of 84 paired), and bound `rppd` and `cap_cmim` cards are read as
those classes. Regression tests: `tests/test_lvs_runset_ideal_passives.py`
(hermetic, both runset file names) and `tests/test_lvs_runset_cmos5l_cards.py`
(pinned reader).

**Drawn multiplicity and plate order** (issue #11559). A schematic card
for one large value is often laid out as N parallel PDK units, and the
comparer reads the difference: on the pinned `sg13g2.lvs`, 16 `cap_cmim`
units in parallel extract as one device with `m=16`, which a card carrying
`m=1` fails to pair. An R or C binding states the drawn count with `m`, a
positive integer as a JSON number or a decimal string, which replaces the
card's own `m` on the native card. For example, `C1 a b 100p m=1` with
`"m": 16` becomes `C1 a b cap_cmim w=64.5u l=64.5u m=16`. Without `m`, the
card's own `m` carries through as written, so a binding that states neither
new key writes the same card as before. An `m` that is `0`, negative,
fractional, a boolean or not numeric is a request error naming the line,
circuit and instance.

A schematic `C` is symmetric, so its node order says nothing about which node
is the drawn top plate, and the runset's `mim_top` and `mim_btm` terminals do
not swap: inside a block, a card written the other way round reads
`device.connectivity` against the layout. A `cap_cmim` binding names that
node with `top`, and it is written first on the native card. `C2 b a 1p m=1`
with `"top": "a"` becomes `C2 a b cap_cmim w=64.5u l=64.5u m=1`; a card
already in drawn order is left as is. `top` must name one of the card's two
nodes, exactly as the card spells it, and anything else (another node, a
number or a boolean) is a request error naming the card. A resistor has no
plate order, so `top` is refused for `R`; `m` is supported for both. Both
keys are echoed in `reference_conversion.ideal_passives` and replayed by
`--check REPORT --rerun`. Live-verified with klayout 0.30.12 on the pinned
`sg13g2.lvs`, on a labelled block holding a 16-unit bank and a reversed
single unit. With neither key the block reads `device.unmatched` and
`net.unmatched`; with only `m`, the reversed card reads
`device.connectivity`; with only `top`, the bank's card reads
`device.property`; with both, the block matches and replays without drift
(`tests/test_lvs_runset_ideal_passives_pinned.py`; hermetic coverage in
`tests/test_lvs_runset_ideal_passives_drawn.py`).

**Binding an ideal L** (issue #11087). An ideal `L` card binds the same way,
to `inductor` or `inductor3`, with the geometry the runset's reader takes for
an inductor: positive SPICE dimension strings for `w` (winding width), `s`
(spacing) and `d` (outer diameter), a positive `nr_r` (turn count) and an
explicit `substrate` node. `inductor3` also takes `tap`, the centre tap, which
is written between the card's two nodes, as the symbol numbers its pins;
`inductor` refuses a `tap` and `inductor3` requires one. The card's two nodes
keep their order and its own `m` carries through; an `L` binding takes
neither `m` nor `top` (see below), since the reader ignores `m` for an
inductor and an inductor has no plate order. For example, `L1 a b 1n`
becomes `L1 a b GND inductor w=2u s=2.1u d=25.35u nr_r=1 m=1`, and
`L2 p q l=2n m=3` with a `tap` of `lc` and
`nr_r` of `2` becomes `L2 p lc q GND inductor3 w=2u s=2.1u d=25.35u nr_r=2 m=3`.
The ideal inductance is replaced, not evaluated. A binding is offered only where the
runset extracts the model: the deck and its `# %include` closure are read for
the extraction, and a deck that does not extract `inductor` or `inductor3` --
the inductors sit in an include of their own -- refuses the binding by name
before the launch. Both pinned runsets extract both models. On the PDK's own
`ind_devices/{inductor,inductor3}` layouts every native card rewritten as an
ideal `L` behind a dropped series resistor compares with the same device
tallies and findings as the native netlist, on `sg13g2.lvs` and
`sg13cmos5l.lvs` (live-verified with klayout 0.30.12 on the pinned decks).

**Dropping a card** (issue #11087). A value-only `R`, `C` or `L` with no
layout counterpart is removed by `{"drop": "open"}` or `{"drop": "short"}`,
the `reference.source_cards` vocabulary. The entry is explicit per circuit and
instance, never inferred from a value, and takes no other field. It applies
only to value-only cards, like the bindings: a card carrying a device model
stays refused, so a drop cannot hide a modeled device. `"open"` leaves the
card's two nets distinct. `"short"` joins them in the circuit that owns the
card and nowhere else -- `hints.short_nets.nets` is not a substitute, since it
renames by net name in every circuit. The join is lexical: in that one
circuit, every node token naming the card's second node is rewritten to the
first, on element and `X` cards alike and never in a parameter, a model, a
header or a comment. One rule keeps the cell's interface intact: a port of
that circuit (for a card outside every `.subckt`, a port of the xschem wrapper
top handling promotes) or a `.global` node keeps its name, whichever node it
is on, and joining two such nets is a request error. Joins run after every
binding is written, so a `substrate` or `tap` naming a rewritten node follows
it wherever the bound card sits. Each dropped card is
disclosed as one `severity: "warning"`,
`category: "reference.ideal_passive_dropped"` entry naming the circuit,
instance, element, nodes as the file spells them, line and treatment; it
never changes `status` (see "`reference.ideal_passive_dropped`" below).

The bindings and drops affect only the temporary runset input. The report
hashes the caller's original file and records the entries in
`reference_conversion.ideal_passives` for `--check REPORT --rerun`, which
re-applies them and recomputes each drop's warning.

When the same request supplies `hints.short_nets.nets`, klt writes the native
cards and the drops' joins first and applies the ties to the nodes that
remain, including the resistor substrate. For example, adding `["VSS", "GND"]` to `hints.short_nets.nets`
rewrites the resistor's substrate to `VSS` if `VSS` is a reference node.
The report keeps the original bindings and the applied `net_ties` together
under `reference_conversion`. A rerun rebuilds the native cards from the
bindings and reapplies the ties from the report's top-level `hints`.

For either IHP runset, `device_census.reference_source` and the unresolved-call
scan now read the converted reference with a reader that keeps the valueless
`R`/`C`/`L` cards the runset's own reader keeps (a stand-in value, a varactor
or `inductor3` read as an `M` card, any other card KLayout refuses as a device
of a generic class named by its model) and the native three-terminal `D`
cards (issues #9814, #9821), kept as devices of a generic class with all three
nets. The set is IHP's own rule, not a list of names: a `D` card of exactly
three nets whose model name contains `diodev`, `schottky` or `isolbox`,
matched case-insensitively on the model field alone (a CDL `$[...]` wrapper
and a slash before the model are read through; a net named like a token does
not count). That covers the `diodev*`/`idiodev*` ESD clamps, `schottky_nbl1`
and `isolbox`. The plain reader raised on such a card, which made
`reference_source` `null` (so `klt signoff` failed closed on a matching report)
and hid any unresolved `X` call in the same file. A two-terminal `D` card is
read as before, and a model outside the rule, or a recognised one on another
net count, is still refused. Recognition follows the foundry's substring test,
so it does not prove the pinned reader accepts every name that contains a
token: it only decides what the census can read. A reference that cannot be
read even so is still `null` / unscanned, and every other deck reads as before.

**Metal resistor cards (issue #11513).** The same reader reads the supported
IHP `R` card forms for `res_metal*` and `res_topmetal*` as a two-terminal
resistor between the original nets. The PDK's own
`res_devices/res_metal1` and `res_topmetal1` controls spell one model three
ways, and all three count under the model:

```spice
Rm1 net1 net2 $[res_metal1] 22m l=1u w=5u
Rm2 net3 net4 res_metal1 \ l=1.5u w=5u
Rm3 net5 net6 res_metal1 / length=1u width=6u
```

A `$[model]` wrapper or a bare `$` prefix comes off, and a standalone
backslash or slash is a separator. A numeric value may stand before or
after the model, and `R=` supplies the resistance when present. The reader
carries the model through parsing in an explicit `MODEL=` field, as in
`rewrite_res_from_model_position` of `rule_decks/custom_reader.lvs`. This
keeps the same model and nets when parameters precede the model or the
runset accepts a trailing expression such as `{rv}` with a stand-in value
of `0`. Previously, the first card read as a three-terminal `RES3` (the
wrapped model as a third net) and the second as a class named `\`.
`reference_source` exceeded `reference`, so `klt signoff` refused the `match` as
`runset_unrecognised_device`. The first field that names a resistor model
decides: a poly model (`rsil`, `rppd`, `rhigh`) still takes the three-terminal
reading above. Regression tests:
`tests/test_lvs_runset_sg13g2_resistors.py` (deck-free) and
`tests/test_lvs_runset_parallel_unit_cards.py` (both pinned runsets).

**RF/bipolar subcircuits and differently named tops (issue #5402).** Under
`reference.form: "subckt-call"`, an `X` card whose subcircuit is in the
runset's own `DEVICE_LIST` and is
neither a curated binding nor in `reference.device_map` is left untouched in
the converted reference for the runset's reader to pair, instead of failing
with `could not convert subckt-call reference netlist`. Curated and
`device_map` bindings still convert as before, and a subcircuit in none of the
three still refuses. When `layout.top` and `reference.top` are both given and
differ, the work copy of the reference has its top `.subckt`/`.ends` renamed to
`layout.top` so the runset can pair them (no `same_circuit` is emitted; your
file is never modified). The report still echoes your `reference.top`. With
equal or absent tops the reference passes through byte-for-byte as before.
Live-verified (issues #5405, #7636) with klayout 0.30.12 and the IHP
`sg13g2.lvs` on the PDK's own `inductor` and `sg13_hv_svaricap` testcases:
`X.. inductor` / `X.. sg13_hv_svaricap` references match with same and
differing layout/reference tops, and a one-device-removed reference gives
`mismatch`. The `DEVICE_LIST` pass-through itself is covered only by the
stub-deck unit tests in `tests/test_lvs_runset_reference.py`: the IHP deck,
the only one exercised here, declares no `DEVICE_LIST` (its RF devices go
through the SG13G2 conversion described above).

For a `subckt-call` reference, `reference_conversion.passthrough_callees`
lists the sorted, unique callee names as written, and `passthrough_cards`
counts the calls left for the runset's reader by the `DEVICE_LIST` rule
(issue #5796). `native_cards` (issue #9437) is `true` when the runset is one
of IHP's native decks (`sg13g2.lvs`, `sg13cmos5l.lvs`), whose reader converts
no `X` card and so takes the native-card conversion above, and `false` for
every other runset; before it the block looked the same whether or not that
path ran. All three fields are present even when empty (`[]`, `0`, `false`).
The `form`, `deck`, and `device_map` fields echo the request. These additions
preserve schema version 3 and older reports still replay under `--check --rerun`.

When calls pass through and `coverage.recognized_device_classes.reference`
is empty, the runset compared no reference devices. The report returns
`status: "mismatch"` and one `reference.unresolved_subckt_call` error whose
`details` name the callees and card count. Supply a suitable `reference.deck`
or `reference.device_map`, or write the devices as plain-element cards.
Runset readers can rename device classes, so the report cannot reliably
attribute a recognized device to an individual callee. If any reference
device was recognized, the report records the passthrough without this
aggregate finding. SG13G2 calls preserved for hierarchy or individual
unresolved-call diagnostics do not contribute to the `DEVICE_LIST` count.

**The verdict is taken from the `.lvsdb`, not the process.** The database is
read back with `klayout.db.LayoutVsSchematic.read()` + `xref()`. A PDK driver
may exit `0` on a non-matching pair, and another (sky130's `sky130.lvs`) exits
non-zero itself on one, so the exit status never decides the verdict: a
non-zero exit that left a readable database with a cross-reference is reported
from it (`status: "mismatch"` with the usual `mismatches[]`, `counts`,
`device_census` and `net_correspondence`), and the runset's exit status is
recorded at `provenance.runset.exit_status` (`0` on a clean exit). A runset
that failed to run is an application error (exit 1): no database written, or
a non-zero exit whose database is unreadable or has no cross-reference.
`status` is `match` only when every circuit pair is `Match`/`MatchWithWarning`;
unmatched devices, nets, pins and circuits become `mismatches[]` entries using
categories including `device.unmatched`, `device.property`, `device.connectivity`,
`net.unmatched`, `pin.unmatched` and `topology`. When a paired device mismatch
has identical primary parameter values on both sides, `device.connectivity`
reports the terminal mismatch. Both parameter dictionaries appear in `details`.
A device pair the compare grades `MatchWithWarning` is one that connectivity
pairs, but whose parameters or device classes do not compare equal (issue
#10564). It is a `device.property` error that names both devices, with the
same two dictionaries in `details`, and it is not counted in
`counts.devices.matched`. `details.layout_class` and `details.reference_class`
are added when the two class names differ. The grade is the runset's own, so
a value inside the tolerance the runset declares for the class stays a match
and produces no finding. The database does not record which parameter the
compare rejected: the description lists the primary parameters whose stored
values differ.
With `deck_vars.top_lvl_pins` set to `true` or `"true"`, every pin declared
by the compared reference top needs a successful layout pin pair. Each
missing pin produces a `pin.unmatched` error naming the reference pin and
makes the verdict `mismatch` (exit 3), even when its net and all devices
match. A pinless reference declares no required pins. Child-circuit pins
and pins the deck creates on named internal nets keep their runset grading.
`counts.pins` and `net_correspondence` report what the database contains.

With the setting omitted or false, a one-sided pin pair graded `Match` or
`MatchWithWarning` produces a `pin.unmatched` warning (issue #5664). A pin
pair the comparer grades as mismatched produces an error in either mode.

**The runset's strict top-port findings are first-class (issue #6903).** A
PDK runset may check more than the compare: IHP's `sg13g2.lvs` runs
`compare && flag_missing_ports` unless its `ignore_top_ports_mismatch`
switch is set (klt passes no such `deck_vars` entry, so the runset's own
default — **on** — applies; the answer is recorded at
`provenance.runset.strict_top_port_mode`, `null` when the runset's log
never reached the comparison step), and `flag_missing_ports` (KLayout
0.30.2+) fails the run on top-level port nets whose layout and reference
names disagree, logging `Port mismatch '<layout>' vs. '<reference>'`
entries **into the `.lvsdb` cross-reference's log block** — a compare
whose pairs are all `Match` can therefore be a runset the wrapper just
failed. Those findings are parsed back out of the database (the
`klayout.db` API does not expose them; `provenance.runset.xref_log`
records the log verbatim, warnings included) and listed as
`severity: "error"` `port.name_mismatch` entries in `mismatches[]`, the
finding text verbatim in `description` and the two net names in `net`.
Apostrophes in a net name are preserved. When the runset text leaves the
boundary between names ambiguous, both names are `null` and the error
still counts toward the verdict.
**While any error-severity one stands, `status` is never `match`** —
before #6903 a strict-port failure on an otherwise clean compare read
`status: "match"` beside the runset's own `ERROR : Netlists don't match`
(that line is logger-prefixed, so `provenance.runset.engine_error_lines`
legitimately stays empty). This keeps, and does not compete with, the
#5664 rule above: the #5664 downgrade is about *pin pairs the comparer
itself graded matched*, while these entries are the runset's own error
verdict; the preserved principle in both is that klt never reports
`match` where the wrapped runset, in the mode klt ran it, reports a
failure. Measured on the pinned IHP runset (v0.3.0, `5cccb161`, KLayout
0.30.12); regression tests: `tests/test_lvs_klayout_runset_ports.py`
(hermetic, against the captured database in
`tests/fixtures/runset_inductor/`) and
`tests/test_lvs_runset_inductor.py` (PDK-gated, with both negative
controls).

**Mirrored `inductor2` terminal order is a named, in-band known
limitation (issue #6903).** The same runset finds an `inductor2`'s two
ports by their `LA`/`LB` texts (`ind_derivations.lvs`) but then assigns
`inductor_1`/`inductor_2` by port-polygon x position
(`custom_extractor.lvs`' `sort_polygons`), and `DeviceCustomInd` clears
terminal equivalence — so a **mirrored** spiral extracts with its winding
terminals reversed however it is wired, and its `LA`/`LB` texts (which
`ind_connections.lvs` uses as net names) turn the reversal into
`port.name_mismatch` crossings (or, with surrounding asymmetric context,
into a terminal-reversed device mismatch). When the engine sees that
positive evidence — the layout device's terminal 1 on an `LB`-labelled
net and terminal 2 on an `LA`-labelled one, with the paired reference
keeping `LA` first — it appends one `severity: "warning"`
`topology.known_limitation` entry carrying
`details.limitation: "mirrored-inductor2-terminal-order"` and the three
net names. `status` is left exactly as the runset reported it (this
names a cause; it is not a pass), and `klt signoff` renders the named
refusal reason `runset_inductor_terminal_order` for items 4 and 11
(`docs/cli/signoff.md`) instead of a bare `check_failed`. Negative
controls measured on the pin: a genuinely reversed *reference* (layout
labels natural) and `LA`/`LB` texts moved off the port pins (no inductor
extracted at all) both stay plain failures with no named limit. A
crossed-label layout (each text on the other port's net) is
netlist-indistinguishable from a mirrored spiral — identical terminal
order, names and findings — and necessarily carries the same named limit;
electrically the two are the same report, and the label-ordered
normalisation proposed in #6914 resolves both identically.

**Zero layout pins under a runset: the text layer it reads, named (issue
#9438).** Under this engine the PDK runset does its own extraction, so net
names -- and with them pins -- come from whichever text layers *its deck*
declares (`<name> = labels(<layer>, <datatype>)`, followed through the
deck's `# %include` closure), not from the curated deck's label purpose.
For IHP's runsets that is `Metal1.text` (8/25), while the curated
`sg13cmos5l` deck reads `Metal1.pin` (8/2, `docs/cli/extract.md`). A stream
drawn to the curated convention therefore extracts with **no named net and
no pin**, and because those runsets compare in strict-port mode (above), a
topologically correct layout fails with one `port.name_mismatch` error per
port against an anonymous `$n` layout net -- or, against a reference that
mismatches elsewhere, logs no `port.name_mismatch` at all (the strict-port
check has nothing to say until the compare succeeds) and leaves only the
`pin.unmatched` warnings, which reads as if the pinless layout were a
non-issue. When the compared top's layout side carries **0 pins while its
reference declares some**, `warnings` carries one entry that names the
cause: how many pins each side has, the text layers the runset reads
(`8/25 Metal1.text`, …, named from the deck's own variable or the PDK's
`.lyp`), and the layout's labels that sit outside them (`4 label(s) on 8/2
Metal1.pin ('A', 'VDD', 'VSS', 'Y') -- for layer 8 it reads 8/25
Metal1.text`). The entry is written from evidence, so it also says when the
text layer is *not* the cause: a layout with no text at all, one whose
labels already sit on the runset's own layers, or a deck declaring no
`labels(...)` it could read each gets its own wording, and so does a top left
without a label because `layout.label_scope` ignored the sub-cells' (issue
#10608). The disclosure never
grades: `status`, `mismatches[]`, `mismatch_count` and `category_counts`
are exactly what they were, so a `--check --rerun` of a committed report
does not read it as drift (`warnings` is excluded from that comparison for
a report that predates the field). The text scan runs only on this path --
a report whose layout pins are read pays nothing. `klt pex --engine
klayout-runset` solved the same label-layer mismatch for its merged
netlist with `--pins` (#7787); this engine has no such binding yet, and the
disclosure is not one: relabel on the runset's text layer, or compare with
the curated deck. Measured on the pinned IHP runset (v0.3.0, `5cccb161`,
KLayout 0.30.12) with the PDK's own `sg13g2_inv_1` cell
(`tests/fixtures/runset_pins/`); regression tests:
`tests/test_lvs_runset_pin_disclosure.py` (hermetic, stubbed runset) and
`tests/test_lvs_runset_pin_disclosure_pdk.py` (PDK-gated, with the
control).

**gf180mcu 5LM: a top-metal resistor's connections are not verified (issue
#8371).** On a 5LM `METAL_LEVEL` the pinned open_pdks `f6eeac7` runset
extracts a `tm*` resistor (`tm6k`/`tm9k`/`tm11k`/`tm30k`) with its
terminals on nets that never reach the metal below, so
`"engine": "klayout-runset"` cannot verify a top-metal resistor's **named or
lower-metal connections**. The failure points in opposite directions for the
two layouts measured. For a standalone `tm*` resistor on Metal5, with no
connection down to Metal4, it can still compare the resistor's internal
topology and reject a real internal open. With `deck_vars.top_lvl_pins`
omitted or false, it can return `status: match` (exit 0) with both external
pins unmatched. Enabling the setting makes those missing declared pins fail
the comparison (exit 3). On a bank that also holds `rm4` and reaches the
Metal5 resistor through Via4, the stock runset rejected the intact
three-resistor chain
([reporter's control](https://github.com/2AMLogic/klayout-tools/issues/8371#issuecomment-7296638536)),
so a correct layout on such a bank can fail the compare.
[Measured by the reporter](https://github.com/2AMLogic/klayout-tools/pull/8374#issuecomment-7297377464)
on klt at `6c8e121249b5` (a docs-only head over main `277db2309`) with the
stock runset, for the standalone Metal5-only case (LEFT/RIGHT labels on Metal5
`81/10`, conductor `81/0`, resistor marker `110/15`, no connection down to
Metal4, a reference declaring LEFT and RIGHT). The table records the
results before issue #8903, when both settings gave the same verdict.

| Layout | Stock result | What the report compared |
| --- | --- | --- |
| One intact `tm11k` | match, exit 0 | 1 device, 2 nets matched; zero layout pins vs two reference pins, two `pin.unmatched` warnings |
| Same, RIGHT label deleted | match, exit 0 | Same counts and warnings — the missing port label went undetected |
| Same, marker deleted | mismatch, exit 3 | Missing device, two unmatched nets |
| Two `tm11k` in series on Metal5 | match, exit 0 | Both devices and all three nets matched; 0 of 2 named pins matched |
| Same pair, internal Metal5 wire cut | mismatch, exit 3 | Four layout nets vs three reference nets |

Repairing the extracted connectivity requires a change to the upstream
open_pdks gf180mcu LVS deck. These measurements cover 5LM only.

*The mechanism — read, not executed* — against the pinned install's
`libs.tech/klayout/tech/lvs/rule_decks/` (`~/.ciel/gf180mcuB`, `SOURCES` =
open_pdks `f6eeac7dad08`; its `gf180mcu.lvs` and `general_connections.lvs`
hash to the same `sha256` values the reporter's run recorded, so the lines
below are the files that were measured). `layers_definitions.lvs:570-572`
sets `top_via = via4` and `top_metal = metal5` for 5LM;
`general_derivations.lvs:114` derives
`top_metal_con = metal5_con.not(fusetop)`, a new region object.
`general_connections.lvs:56-57` (the `5LM, 6LM` case) connects
`via4_n_cap` — `via4.not(fusetop)`, `general_derivations.lvs:87`, a
different region object from `top_via` — to `metal4_con` and `metal5_con`,
while `:84` connects only `top_via` to `top_metal_con`. No `connect()` joins
`top_via`/`top_metal_con` to `metal4_con`, and `res_extraction.lvs:362-374`
takes every `tm*` contact from `top_metal_con` (`'C' => top_metal_con`;
`rm4` at `:349` takes its own from `metal4_con`), so each `tm*` terminal
is cut off from the metal below (two `tm*` resistors on Metal5 do reach each
other) — KLayout's connection graph keys on region objects,
which is why the overlapping but distinct `via4` / `via4_n_cap` regions do
not join.
[Measured by the reporter](https://github.com/2AMLogic/klayout-tools/issues/8371#issuecomment-7296484403)
on a two-resistor 5LM/11K cell (a Metal4 `rm4` LEFT–MID and a Metal5
`tm11k` MID–RIGHT, all three ports on Metal4) with the stock runset: `rm4`
extracted normally (LEFT–MID) while the Metal5 resistor came out as
`tm11k` on two anonymous nets. Both measurements are the reporter's
observations, not something CI re-runs.

*The supported route: the curated deck with named pin anchoring (issue
#8462).* A layout mixing `tm*` with `rm4` compares on the default
`"klayout"` engine (`--deck gf180mcu`, plus `layout.deck_options.metal_top`
for a non-default top metal such as `11K`), whose deck binds the `tm*`
flavour set to Metal5/`metal5_res` (`decks/gf180mcu.py`) and, since #8362
(`c417cb7bf`), carries `rm4` beside `rm1`-`rm3`. It is the only engine that
reads both classes in one run: `"klayout-runset"` cannot verify the Metal5
terminals (above), and no klt-side patch of the runset is planned. The
recorded request, measured on `main` at `9554cb80d` and enforced by
`tests/test_lvs_gf180mcu_rm4_tm.py`:

```json
{
  "layout": {"file": "res.gds", "deck": "gf180mcu", "top": "RES",
             "deck_options": {"metal_top": "11K"}},
  "reference": {"netlist": "ref.spice", "top": "RES",
                "form": "subckt-call", "deck": "gf180mcu"},
  "options": {"anchor_top_level_pins": true,
              "compare_parameters": {"rm4": ["L", "W"], "tm11k": ["L", "W"]}}
}
```

Run as `klt lvs REQUEST.json --format json -o report.json`, with `ref.spice`
holding one card per class (`.subckt RES M4LEFT M4RIGHT M5LEFT M5RIGHT`,
`R1 M4LEFT M4RIGHT rm4 l=6u w=1u`, `R2 M5LEFT M5RIGHT tm11k l=6u w=1u`).
The same marked Metal4 strip and marked Metal5 strip, each labelled at both
ends, read `status: match` with 2/2 devices, 4/4 nets and 4/4 named pins. An
alternating Metal4 / Via4 / Metal5 chain of four marked runs joined by single
minimum Via4 cuts (the `vdaisy_v4` shape) matches four series cards
alternating the two classes (4/4 devices, 5/5 nets, 2/2 pins), and so does
the two-resistor series cell whose shared MID net and RIGHT port each cross
one Via4.

The class-swap and resistor-length controls each need one of the two
options to detect the defect.

- **`options.anchor_top_level_pins: true`.** `subckt-call` references
  default it to off ("Top-level pin anchoring" below), and the two
  resistors are topologically interchangeable 2-terminal devices. With it
  off, a reference that swaps the classes (`tm11k` on the Metal4 nets, `rm4`
  on the Metal5 nets) reads `status: match` (exit 0) with every pin paired by
  permutation. Deleting the Via4 under the series cell's RIGHT port leaves
  its labelled Metal4 stub isolated, while the reference wires RIGHT to the
  `tm11k`. With anchoring off, the curated engine reports one layout-side
  `pin.open` for RIGHT and exits 3. Enabling
  `options.strict_top_level_pin_count` gives the same result since both
  interfaces still name three pins. With anchoring on, the rejected RIGHT
  anchor (marked `details.pin_open: true`, issue #9928), the `pin.open` for
  RIGHT, an unmatched device and an unmatched net explain the mismatch.
  The class swap, a deleted via in the chain, an open Metal4 body and a
  missing Metal5 resistor marker also exit 3 with anchoring on.
- **`options.compare_parameters` naming `L` and `W` for the resistor
  classes.** Resistor geometry takes no part in the default compare
  (`device.geometry_not_compared`, below), so a `tm11k` card at `l=12u`
  against a 6 um body read `status: match` without it; with it the same
  card is a `device.property` mismatch on `l_um` (exit 3). Name only classes
  present on at least one side — a class found in neither netlist is a
  request error.

The Metal5 flavour is selected by `metal_top`, never guessed: with
`deck_options` unset the deck default is `9K`, so the same strip extracts as
`tm9k` — a `tm9k` reference matches and a `tm11k` one is a
`device.flavour_mismatch` and a `device.class` mismatch (exit 3) although
both flavours share 0.04 Ω/□. On this path the anchoring option is the
`"klayout"` engine's; the `"klayout-runset"` engine takes the same option
through its own wrapper (issue #11984, "Top-level pin anchoring under a
runset").

*A patched runset copy is an experiment, not a supported fix.* `deck_file`
accepts any runset script, so a caller may point it at a patched copy of
the install. Two cautions. (1) `provenance.runset.content_hash` is the
SHA-256 of the entry script alone, so a change to a `rule_decks/*.lvs`
include leaves it unchanged: stock and patched trees both reported
`sha256:09a4f1f1…` while their `general_connections.lvs` differed. Record
the copy's revision, or the hash of every include you changed, alongside
the report. (2) The reporter's copy, with one additional 5LM connection
(`connect(via4_n_cap, top_metal_con)`), extracted the intact bank
correctly (MID–RIGHT, `tm11k`) but accepted a disconnected terminal at a
top-level port: with the right Via4 deleted it reported 2 of 3 pins matched
and exit 0, even with `deck_vars.top_lvl_pins=true` (before #8903). Only
after a third resistor on RIGHT made that via an internal connection did it reject the
missing via (exit 3, two net and one device error) and match the intact
chain (3 devices, 4 nets, 4 pins) that the stock runset rejects. The
installed runset was untouched. For the two-terminal fault the curated
deck with anchoring is the verified workaround.

**An empty extraction is graded, not an error (issue #4081).** When the runset
extracts zero devices from the layout its compare step never runs, so the
`.lvsdb` has no cross-reference. If the extracted netlist is also device-free,
`klt lvs` reports `status: "mismatch"` (exit 2): `device_census.layout` is
`{}`, `device_census.reference` counts the reference devices, each reference
device is a `device.unmatched` finding (`side: "reference"`), and `coverage`
(including `declared_not_recognized`) is populated for the reference side. The
reference netlist is taken from the db when it carries one, else parsed from
`reference.netlist`. A reference that is also empty stays `inconclusive` with
`coverage.no_devices_recognized`. A db with no cross-reference but *with*
extracted layout devices (the runset genuinely did not compare) is still an
error, as is a crashed runset. Additive; no `schema_version` bump.

**A circuit the runset did not compare is `runset.incomplete`, not a
mismatch.** One `runset.incomplete` entry (`severity: "error"`,
`side: "both"`, `circuit: {layout, reference}`) is emitted for every circuit
pair present on both sides whose cross-reference status is `Skipped` or
`None`. Being an error it is counted in `error_count` and
`category_error_counts` like any other, so a report can carry
`error_count: 1` with `status: "inconclusive"`: the category is excluded
from the error-based verdict, since it records a comparison that did not
happen rather than a difference the runset found. A run that is otherwise
clean therefore reports `status: "inconclusive"` (exit 4), the sibling of
the `coverage.no_devices_recognized` path below — that one fires when the
runset recognizes no device on either side, this one when it compared some
circuits but skipped others. Any other error finding (an unmatched device on
a compared circuit, say) still yields `mismatch`, and a run with a
`runset.incomplete` entry is never `match`.

**Coverage honesty.** Additive fields:

- `device_census` — `{layout: {class: n}, reference: {class: n}}`, plus
  `reference_source` (issue #6902): `{NAME: n}` — instance counts, keyed by
  upper-cased name (a CDL `$[model]` wrapper on supported cards, including
  three-terminal `D` models, counts under the same `MODEL` as the bare
  spelling), over
  the reference *source* netlist re-read with the
  plain SPICE reader (hierarchy intact, no deck delegate; for the IHP
  `sg13g2.lvs` and `sg13cmos5l.lvs` the variant that also keeps their
  valueless `R`/`C`/`L` cards, issues #7855 and #9437, and the three-terminal
  `D` cards whose model name contains `diodev`, `schottky` or `isolbox`,
  issues #9814 and #9821; for `sky130.lvs` the variant that supplies the
  value of a valueless `R`/`C`/`L` card as that runset's reader does, issue
  #12562),
  one count per card per circuit definition. In scope are exactly the cards the runset's
  reader delegate is responsible for keeping: subcircuit calls whose callee
  is in the deck's `DEVICE_LIST` (the ones the delegate converts to devices,
  including the ones it renames), plus every device card the plain reader
  keeps (`M`/`Q`/`D`/`C`/`R`/`L`..., keyed by the model name the plain
  reader gives the class). `null` when the reference cannot be re-read.
  Under the IHP runsets, an `M` card of `sg13_lv_nmos`, `sg13_hv_nmos`,
  `sg13_lv_pmos` or `sg13_hv_pmos`, or of their `rf*` aliases `rfnmos`,
  `rfnmoshv`, `rfpmos` and `rfpmoshv` (all matched case-insensitively), is
  keyed by the device class the pinned reader gives it, not by the model
  as written (issues #11169 and #11213):
  - `sg13cmos5l.lvs` turns the mode into a class. An `rfmode` of 0.5 or
    more gives the RF class; a lower `rfmode` gives the base class, even on
    a card written with an `rf*` name; without `rfmode`, or where its
    expression has no value (an undefined name in `{...}`), an `rf*` name
    stays RF and a base name stays base. A word or a comparison's boolean
    is read as 0.
  - `sg13g2.lvs` gives every such card its base class, whatever its mode:
    `rfnmos`, `rfnmos rfmode=0` and `sg13_lv_nmos rfmode=1` are all
    `SG13_LV_NMOS`. The reader keeps the mode as a parameter and turns it
    on for an `rf*` name that states none.
  In both cases the cards that land in one class also fold together under
  the MOS rule below, whether `rfmode` was written or implied by the name:
  on either deck an `rfnmos` card and a parallel `sg13_lv_nmos rfmode=1`
  card of equal `L` count once.
  For the IHP `sg13g2.lvs` and `sg13cmos5l.lvs`, duplicate parallel cards are
  folded the way the runset folds its reference (issue #9753). When
  simplification is enabled or `deck_vars.combine_devices` is `true`,
  N cards identical in device class, nets and `key=value` parameters count
  once in `reference_source`, including identical parallel ESD clamps and
  `schottky` diodes. The exception is `isolbox`: the pinned deck's isolbox class
  turns parallel combination off, so each of its cards counts whatever these
  options say.
  Two kinds of card also count once at different sizes (issue #11149):
  - **MOS** (`M` cards): same class, gate and bulk nets, source and drain
    nets in either order, equal `L` and equal `rfmode`, whatever `W` is.
    The census reads the mode as the pinned runsets' SPICE reader does. An
    evaluated `rfmode` of `0.5` or more is on and a lower one is off. An
    omitted mode is off, except on the RF model names (`rfnmos`, `rfnmoshv`,
    `rfpmos`, `rfpmoshv`), where it is on. Cards with an unresolved or
    non-finite mode count separately.
  - **Taps** (two-node `R` cards whose model contains `tap`, such as `ptap1`
    and `ntap1`): same model and the same nets *in card order*, whatever
    `w`/`l` or `A`/`P` are. With `deck_vars.no_parallel_res` set to `true`
    the deck keeps taps apart, identical ones included, and so does the count.

  **Poly resistors** answer to the same switch (issue #11167). A three-node
  `R` card whose model is one of the decks' `RES_DEV` models (`rsil`,
  `rppd`, `rhigh`) counts once per identical parallel group while parallel
  reduction is on, and once per card when `deck_vars.no_parallel_res` is
  `true` (read case-insensitively, like the deck's other boolean variables).
  The runset's resistor combiner refuses the parallel merge without
  `PARALLEL_RES`, and its series path needs exactly one shared main
  terminal, so two identical parallel cards stay two devices in the converted
  reference and the source count says so too. Metal resistors (`res_metal*`,
  `res_topmetal*`) keep KLayout's own resistor class, which still combines
  them, so their identical parallel cards count once whatever the option
  says. Each metal resistor card counts under its model however it is
  spelled: the `$[model]` wrapper, a standalone backslash or slash before the
  parameters, and a value before or after the model all read as the
  two-terminal card the runset reads (issue #11513).

  Set `deck_vars.no_simplify` to `true` and leave `deck_vars.combine_devices`
  disabled to count each card separately. Series chains, other cards that
  differ in a parameter (resistors, MIM capacitors, diodes, bipolars),
  generic RF varactors and inductors, and calls the runset cannot convert keep
  their individual counts. Every other deck counts each card separately. A
  per-class count cannot show a card lost from *inside* a folded group; the
  runset's own device parameter comparison is what covers that.
  `reference_source_subcircuits` counts the subset read as in-scope
  subcircuit calls, using the same upper-cased names. This distinguishes a
  model the pinned SKY130 delegate renames on an X card from a primitive
  card carrying the same model name.
  This is the positive reference-side evidence `klt signoff` grades item 4
  on (see `docs/cli/signoff.md`, `runset_unrecognised_device`): a report
  without it fails closed, so re-run `klt lvs` rather than hand-editing.
- `coverage` — the common v1 block (`checked` = classes with instances),
  plus `declared_device_classes`/`recognized_device_classes` (per side) and
  `declared_not_recognized` (declared by the runset, zero instances; also
  listed under `skipped` with reason `declared_not_recognized`). **Disclosure
  only, not graded** (issue #6902): no real block instantiates every class a
  PDK runset declares. Device
  instances whose class has an empty name are excluded from all class lists,
  counted in `unnamed_device_instances`, and reported as one `skipped` entry
  (`id: "<unnamed>"`, reason `unnamed_device_class`).
- A run in which the runset recognizes **no** device on either side reports
  `status: "inconclusive"` (exit 4), `coverage.nothing_checked: true` and a
  `coverage.no_devices_recognized` mismatch — never a clean match.

`power_connectivity` (issue #3206) is computed from the runset's own extracted
netlist (`LayoutVsSchematic.netlist()`) with the same walk the `klayout` engine
uses: every extracted subcircuit instance's power/ground pins must reach one
consistent net, else `status: "mismatch"` with a finding per offending pin
name. It is graded the same way for a `gate-level-verilog` reference (issue
#11284), whose signal-only conversion leaves the supply pins to the runset's
extraction -- the one route to an instance-level verdict on a process with no
curated extraction deck. The runset carries no library pin-order data, so power/ground pins are
recognized **by name** (`power_pins_derivation.rule:
"named-power-ground-pin-of-extracted-subcircuit"`, always `corroborated:
false`). It stays `unchecked`, with a `reason`, when the database holds no
extracted netlist or no subcircuit instance declares a supply-named pin (a flat
transistor-level extraction). `options.power_connectivity` (issue #9021)
accepts the same shapes here as on the `klayout` engine, so the remedies an
`power.inconsistent_pin_net` finding names are honored: `false` reports
`unchecked` with reason `disabled by options.power_connectivity: false` and
emits no `power.*` finding; `{"expected_nets": {...}}` upgrades each named pin
to the absolute `power.unexpected_pin_net` check and is echoed resolved
(upper-cased, key-sorted) in `expected_nets`, with a named pin nothing was
observed on listed in `unchecked_expected_pins`; `true` behaves as if the
option were omitted. `{"domains": [...]}` (issue #9022) grades the
per-instance power domains of "Several power domains" (issue #8996) on the
runset's own extracted netlist, exactly as the `klayout` engine grades them:
an entry's net is what the instances it claims must reach (it wins over
`expected_nets` for them), the instances no entry claims keep the rules above,
a declared domain whose net an outsider also reaches is `power.merged_domains`,
a finding about a declared domain carries its `domain_index`, and the block
adds `unmatched_domains` (present only when `domains` was declared). The
instance globs match the instance names of the runset's extracted netlist. As on the other engines, the block never changes the
report's `status`. Evidence-relevant
fields downstream consumers can key on: `engine`, `provenance.runset`
(`deck_file`, `deck_vars`, `content_hash`, `klayout_application_version`,
`comparison_mode`), `coverage`, `device_census`.

`--check` re-hashes the layout, reference and runset
(`provenance.runset.content_hash`), placing a `$PDK_ROOT/` `deck_file` token
on the verifying host first (issue #8493, below). `--check --rerun` replays the request and
needs the same standalone `klayout`; it never falls back to another engine.
CLI: `klt lvs --deck-file PATH` and repeatable `--deck-var NAME=VALUE`
(issue #3206) fill `deck_file`/`deck_vars`. Following the repo's request-vs-flag
rule (a flag never silently overrides a request document), giving a flag
together with the same request field, a flag with any other engine, a
`--deck-var` without `=` or with a blank name, or either flag with `--check`,
is an application error (exit 1). As with `klt drc` and `klt extract`, only
the first `=` splits a name from its value, surrounding whitespace is
stripped, and the last value for a repeated name wins (#6738).
A relative `--deck-file` resolves against the current
directory and is echoed as the caller wrote it (issue #5795): `deck_file` and
`provenance.runset.deck_file` preserve the caller-given relative string — the
same verbatim form the `layout`/`reference` echoes already keep — while an
absolute `--deck-file`, or a `deck_file` set in the request document, echoes
the resolved path exactly as before, except that a runset inside a PDK
install (the variant tree `klt pdk find` resolves it under) is written as the
`"$PDK_ROOT/<relative>"` token in both echoes, so a committed report does not
move with the PDK's mount point (issue #8493; a runset outside any install,
and a value that is already a token, are echoed unchanged). `--check` and
`--check --rerun` place that token against `$PDK_ROOT`, then the store
install of the variant the token names; `klt signoff`'s runset re-hash does
the same. A token no root can place is the usual `input_not_found` /
`deck_file not found` diagnostic, naming the token. `--check`/`--check --rerun` of a report
whose echoes are relative must run from the same directory those paths
resolve against — the CWD-anchor caveat the relative `layout`/`reference`
echoes already carry. `environment.klayout_binary` records the binary's
basename (e.g. `"klayout"`); the version stays in `environment.engine_version`
and `provenance.runset.klayout_application_version`, and an override remains
visible in the echoed `options`.
`provenance.klayout_version` is that same application version (issue #9670 --
the rule `klt drc --engine klayout` has followed since #5660): it, `provenance.runset.
klayout_application_version` and `environment.engine_version` are one probed value,
and the pip wheel is recorded beside it as `provenance.klayout_module_version`. A
failed `-v` probe leaves all three `null` -- the wheel is never passed off as the
engine -- and the run still completes. **This changes the meaning of
`provenance.klayout_version` for this engine:** a report written before #9670
recorded the wheel there (and carried no `klayout_module_version`); `--check`,
`--check --rerun` and `klt env-provenance check-engine` still read such a report
as wheel-backed, so it neither advises nor drifts spuriously.
This engine's `environment` pins the reference's `.include` closure as well
(`reference_netlist_closure`, issue #9551) -- walked from the file the request
named, not from the prepared copy the runset reads -- and records no
`layout_netlist_closure`, since its layout is always a stream.

The separate `--deck NAME` flag is unrelated to the runset: it is the
command-line spelling of the request's `layout.deck` field (issue #5733,
the inline-extraction deck convenience spelling) and never touches
`deck_file`, `deck_vars` or `reference.deck`.

#### Top-cell label scope under a runset (`layout.label_scope`, issue #10608)

IHP's runset extracts the stream flat and attaches every text on its label
layers to the conductor under it. An instanced sub-cell's port label therefore
joins the name of the top-level net it lands on, and the runset's strict-port
check fails that net even when every device, net and pin pairs: `Port mismatch
'A,IN' vs. 'IN'`. `layout.label_scope: "top"` tells that leak apart from a port
whose own label is missing or wrong:

```json
{
  "engine": "klayout-runset",
  "deck_file": "sg13g2.lvs",
  "layout": { "file": "top.gds", "top": "TOP", "label_scope": "top" },
  "reference": { "netlist": "top.cdl", "top": "TOP" }
}
```

The runset reads a scratch copy of the stream in which the text of every cell
below the top is erased on the scoped layers. The stream on disk is not
modified, and `layout` and `provenance.input` still describe it. Shapes, and
the text drawn directly in the top cell, are untouched.

**Which layers are scoped** is read from the deck and its includes: a text
layer the deck passes to `connect(...)` and uses for nothing else. A layer the
deck also reads for something else keeps its sub-cell text, because devices can
depend on it. The report names both sets.

| Runset | Scoped | Kept |
| --- | --- | --- |
| IHP `sg13g2.lvs` | `nwell_text`, `metal1_text` to `metal5_text`, `topmetal1_text`, `topmetal2_text` | `ind_text` (27/25), `text_drw` (63/0) |
| `gf180mcu.lvs` | `poly2_label`, `metal1_label` to `metal5_label`, `metaltop_label` | `comp_label` (22/10, names no net) |
| `sky130.lvs` | the 14 connected `*_label` layers | `poly_model` (66/83, names no net) |

- **A kept layer can still leak a name.** IHP's `ind_text` both names nets and
  locates an `inductor2`'s ports. Without it no inductor is extracted, so an
  inductor's `LA` and `LB` still join the top-level names under the scope, and
  the strict-port check still fails those nets.
- **The report is diagnostic.** A stream with text erased is a modified
  comparison, which the ruling on #6914 keeps out of the T1 evidence. `klt
  signoff` refuses the report for items 4 and 11 as `runset_label_scoped`
  ([`signoff.md`](signoff.md)), including at `status: "match"`. Cite a run
  without the field.
- **Recorded and replayed.** The report echoes `label_scope: "top"`, and one
  `warnings[]` entry names the scoped and kept layers, counts the sub-cell
  texts ignored (one per placement) and says the comparison is diagnostic.
  `--check --rerun` replays the scope.
- **Refused rather than run unscoped** (exit 1, before the runset is launched):
  any other value; a deck in which klt finds no layer to scope, or that
  connects a `labels(...)` call whose layer is not written as two numbers;
  `layout.abstract_cells` in the same request, which finds each abstracted
  cell's ports by the pin text inside it; and a stream with several top cells
  and no `layout.top`.
- **In a deck run hierarchically** (`run_mode=deep`) the sub-cells' own circuits
  lose their pin names too, since those come from the same text.

Measured on the pinned IHP runset (v0.3.0, `5cccb161`, KLayout 0.30.12) with
one `sg13g2_inv_1` under a top that labels the four nets `IN`, `OUT`, `VPWR`
and `VGND`:

| Case | `status` | Strict-port findings |
| --- | --- | --- |
| as drawn | `mismatch` | `A,IN` vs `IN`, `OUT,Y` vs `OUT`, `VDD,VPWR` vs `VPWR`, `VGND,VSS` vs `VGND` |
| scoped | `match` | none |
| scoped, top `OUT` label missing | `mismatch` | `$3` vs `OUT` |
| scoped, two top labels wrong | `mismatch` | `IN2` vs `OUT`, `OUT` vs `IN` |

Regression tests: `tests/test_lvs_runset_label_scope.py` (hermetic) and
`tests/test_lvs_runset_label_scope_pdk.py` (PDK-gated).

#### Retaining the layout-side netlist (`options.keep_extracted`, issue #11103)

The report carries a device's parameters only when the device fails to pair.
So a change whose purpose is to make the runset's own extractor *read* a
device correctly -- a spiral, a meander resistor, anything it measures from
geometry rather than takes from a PCell parameter -- cannot be checked from
the report: the "after" values are missing exactly when the fix worked.
`options.keep_extracted: true` keeps them: the layout-side netlist is written
to `<request-dir>/.klt/lvs/<top>.spice` (`<request-dir>` as for the
`klayout` engine: the request file's directory, or the working directory for
the `-`/inline-JSON forms) whatever the verdict, and
`environment.extracted_netlist` names it.

The file is the netlist the runset left in its `.lvsdb` -- *after* whatever
simplify or align the runset applied -- not the `klayout` engine's
pre-combine snapshot. Its cards are KLayout's own `NetlistSpiceWriter`
output, which gives a built-in class's card its value and its *primary*
parameters only, as the runset declared them: a resistor class whose one
primary parameter is `R` writes `RR1 a b 10 RES`, with no `L`, `W`, `A` or
`P`, and sky130's `resistor(...)` classes, which make `L` and `W` primary
too, still drop `A` and `P`. So a SPICE comment precedes every device card
with the device's label as the card spells it, its class and *every*
parameter of that class, at full precision, paired or not:

```
* device instance R1 r0 *1 0,0 RES
* klt layout device R1 class RES: R=10.0 L=2.0 W=0.5 A=1.25 P=9.5
RR1 ra rb 10 RES
* device instance L1 r0 *1 0,0 SPIRAL
* klt layout device L1 class SPIRAL: w=5.0 s=2.0 nturns=3.0
XD_L1 la lb SPIRAL PARAMS: w=5 s=2 nturns=3
```

Grep for `klt layout device`. The file is readable as SPICE; no host path is
written into it. Measured on the real `sky130.lvs` (KLayout 0.30.12, one
6 µm × 1 µm `res_generic_po`): the runset's own side file reads `R$1 $4 $3
sky130_fd_pr__res_generic_po R=289.2 L=6 W=1 A=6 P=14`, the retained card
`R$1 \$4 \$3 289.2 sky130_fd_pr__res_generic_po L=6U W=1U`, and the comment
above it `R=289.2 L=6.0 W=1.0 A=6.0 P=14.0`.

- **One file name, inside that directory.** `<top>` is a cell name, not a
  path: `/`, `\`, `%` and NUL are written percent-encoded (cell `RF/BIAS`
  is retained as `RF%2FBIAS.spice`). Other names are used as they are.
- **Never over an input.** If the destination is a file the run read -- the
  layout, the runset, the reference or anything the reference pulls in
  through `.include` or a selected `.lib` section (nested and
  gzip-compressed files too), or a gate-level reference’s pin-order source
  or its recorded includes, by any spelling or link -- the run fails (exit 1)
  and leaves it intact. A filesystem error while checking this fails the run
  the same way. To compare against a retained netlist, copy it elsewhere
  first.
- **Complete or unchanged.** The netlist is written to a temporary sibling
  and then renamed over the destination, so a failed write leaves the
  previous file as it was, or no file.
- **Not echoed, not replayed.** `keep_extracted` is an output-side flag that
  cannot change a verdict, so the report's `options` block leaves it out and
  `klt lvs --check --rerun` never re-asserts it: a rerun writes no file and
  reports no drift from `environment.extracted_netlist`.
- **`portable_paths: true`** reports the path as the usual
  `{"path": ".klt/lvs/<top>.spice", "scope": "repo"}` envelope, like the
  `klayout` engine's.
- **Refused rather than run** (exit 1, before the runset is launched): any
  value other than `true` or `false`. A netlist that cannot be read from the
  database or written to disk is an application error too, never a report
  naming a file that does not exist.
- **Out of scope.** The `.lvsdb` and the runset's other side files are
  still removed, and `--backend batch` still refuses the option.

Regression tests: `tests/test_lvs_runset_keep_extracted.py` and
`tests/test_lvs_runset_keep_extracted_guards.py` (hermetic, on a
real `.lvsdb`).

#### sky130 runset recipe: xschem-exported netlists

A SPICE netlist exported from xschem writes devices as subcircuit calls
(`X<name> ... sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=4 ...`) with lengths in
micrometres and no unit suffix. A sky130 runset that reads the two globals
below needs both set for such a reference; pass them as `deck_vars` (values are
strings):

```json
"deck_vars": {"convert_subckts": "true", "scale": "true"}
```

or the equivalent flags `--deck-var convert_subckts=true --deck-var scale=true`.

- `convert_subckts=true` — turns each `X` device call into a device. Without it
  the reader keeps the line as a call to an undefined subcircuit, so the
  reference circuit has no devices and every net merges into one (a single
  net named like `'AMPOUT,BUF1,DM,DP,...'`).
- `scale=true` — reads the reference's bare `L=0.5` as micrometres. Without it
  the layout side reports `L=0.5` µm while the reference is stored as 0.5 m
  (`L=500000` in database units), so every device is unmatched even though the
  topologies are identical. See the µm-vs-`.option scale` discussion elsewhere
  in this document for the same unit issue on the other engines.

The two failures look alike in the report: every net, pin and device is
unmatched, with no hint of the cause. A total mismatch on a pair you expect to
be topologically identical is the cue to check these two variables first. With
both set, the reporter's pair came back `match` (11/11 devices, 10/10 nets);
this is the reporter's observation, not something CI re-runs (the standalone
`klayout` application and the sky130 runset are not available there).

This recipe leaves the conversion to the runset, which converts only the
subcircuits in its own `DEVICE_LIST`. That covers MOS devices and the poly
resistors, but not an xschem MIM capacitor: `X... sky130_fd_pr__cap_mim_m3_1`
stays an unresolved call, because the runset knows the device only as
`sky130_fd_pr__model__cap_mim`. For a schematic with MIM capacitors use the
next recipe instead.

#### sky130 runset recipe: `subckt-call` for MOS, resistors and MIM capacitors (issue #12562)

With `reference.form: "subckt-call"`, `klt lvs` converts the device calls
itself before the runset reads the file, so a MIM capacitor can be mapped to
the class the runset extracts. Do not set `convert_subckts` or `scale` with
it: the calls are already devices and the sizes already carry their unit.

```json
{
  "engine": "klayout-runset",
  "deck_file": "<pdk-root>/sky130A/libs.tech/klayout/lvs/sky130.lvs",
  "layout": {"file": "block.gds", "top": "block"},
  "reference": {
    "netlist": "block.spice",
    "form": "subckt-call",
    "deck": "sky130",
    "device_map": {
      "sky130_fd_pr__nfet_01v8": "sky130_fd_pr__nfet_01v8",
      "sky130_fd_pr__pfet_01v8": "sky130_fd_pr__pfet_01v8",
      "sky130_fd_pr__res_generic_po": {
        "kind": "resistor", "class": "sky130_fd_pr__res_generic_po"
      },
      "sky130_fd_pr__res_xhigh_po_1p41": {
        "kind": "resistor", "class": "sky130_fd_pr__res_xhigh_po_1p41",
        "width_um": 1.41
      },
      "sky130_fd_pr__cap_mim_m3_1": {
        "kind": "capacitor", "class": "sky130_fd_pr__model__cap_mim"
      }
    }
  },
  "deck_vars": {"schematic_simplify": "true"}
}
```

What the runset is given for each xschem call:

| Call in `block.spice` | Card the runset reads |
|---|---|
| `XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.5 W=1 nf=1` | `M1 d g s b sky130_fd_pr__nfet_01v8 L=0.5U W=1U` |
| `XR1 a b sky130_fd_pr__res_generic_po L=10.8 W=2` | `R1 a b sky130_fd_pr__res_generic_po L=10.8U W=2U` |
| `XR2 c d sub sky130_fd_pr__res_xhigh_po_1p41 L=10` | `R2 c d sub sky130_fd_pr__res_xhigh_po_1p41 L=10U W=1.41U` |
| `XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10 L=5` | `C1 b a sky130_fd_pr__model__cap_mim A=50P P=30U` |

Three things the request depends on:

- **A `device_map` to the runset's class names.** `deck: "sky130"` alone
  converts to klt's own class names (`nfet`, `pfet`, `res_generic_po`), which
  the runset does not extract, so every device comes back unmatched (for
  example layout class `sky130_fd_pr__res_generic_po` against reference class
  `RES_GENERIC_PO`). Map each model in the schematic to the class the runset
  extracts. For the MOS devices and the poly resistors that is the model name
  itself; for the MIM capacitor it is `sky130_fd_pr__model__cap_mim`. A
  fixed-width resistor call carries no `W=`, so give the width as `width_um`.
- **`schematic_simplify: "true"` when a call has `m > 1`.** `m=2` on a
  capacitor call is written as two parallel cards (`C1_m0`, `C1_m1`), while the
  runset extracts the strapped units as one device. Without the variable the
  compare is `mismatch` (two reference devices against one); with it the
  runset combines the reference cards and the compare is `match`. The report
  then shows the fold: `device_census.reference` counts the combined device
  (1) and `reference_source` the cards as written (2). `klt signoff` requires
  the reference to account for every source card and does not model this fold
  for sky130, so it refuses such a report.
- **The substrate's name.** A bulk that lands on the unconnected substrate
  (the third node of a `res_xhigh_po` or `res_high_po` call, the body of an
  NFET with no labelled tap) is on the net the runset names `sky130_gnd`,
  unless `--deck-var lvs_sub=<name>` gives it another name. The compare pairs
  nets by connection, so the reference may call the node anything (`sub`, `0`,
  `VSS`); the runset's name is the one that appears under `layout` in
  `net_correspondence` and in findings.

Live-verified with KLayout 0.30.12 and the open_pdks `sky130A` `sky130.lvs`
(`f6eeac7dad08`) on `klt gen` cells with one label per port: a 1.8 V NFET
(`mos_array`), a 10.8 x 2 um `res_generic_po` and a 10 x 1.41 um
`res_xhigh_po_1p41` (`res_array`), and a 10 x 5 um MIM capacitor (`cap_array`).
Each reported `match` with the `device_map` above. A wrong `L` on either
resistor reported `mismatch`. The MOS and `res_generic_po` cells reported
`mismatch` with `deck: "sky130"` alone. A two-unit parallel MIM against
`m=2` reported `mismatch` without `schematic_simplify` and `match` with it.
The resistor and capacitor cases are kept as tests in
`tests/test_lvs_runset_value_slots_pdk.py`, which CI skips (neither the
`klayout` application nor the PDK is available there).

### FinFET decks: ASAP7 (issues #2761, #2813)

A `layout.deck` naming a FinFET extraction deck (today `asap7`) compares
**`NFIN` exactly**, never a planar `W`/`L` compare. The pieces:

- **Inline extraction only.** `layout.file` + `layout.deck: "asap7"`. A
  pre-extracted `layout.netlist` with a FinFET deck is refused, because the
  planar reader would drop `NFIN`.
- **`nfin`-preserving reference reader.** Each reference `M` card
  (`M.. d g s b <model> w=.. l=.. nfin=<N>`) becomes a device of the same
  class the extractor builds (model name lower-cased, so `nmos_rvt` and
  `nmos_lvt` stay distinct classes). `l=`/`w=` are converted from metres to
  micrometres. `nfin=` is validated, never defaulted or rounded: missing,
  non-numeric, non-finite, non-positive or fractional values are an
  application error (exit 1) naming the card. Parallel reference cards are
  merged with the extractor's own finger combiner (`NFIN` summed), so both
  sides count fins the same way; `params.fingers` is extraction metadata,
  not a fin-count multiplier. A missing `l=`/`w=` takes KLayout's 100 um
  default and therefore mismatches.
- **What is compared.** `NFIN` exactly and `L` to an absolute 1e-5 um (float
  noise from the metre/micrometre conversion). `W` is derived from `NFIN`
  for a FinFET and is not compared. A different model class
  (`nmos_lvt` vs `nmos_rvt`) is a `device.class` error; a different fin
  count is a `device.property` error with `property.name: "nfin"`.
- **Passives (issue #4469).** Reference `R`/`C` cards compare against the
  klt-convention `RES`/`CAP` devices the extractor builds from the private
  marker layers 112/0 and 113/0 (convention, assumed coefficients and refused
  markers: [`extract.md`](extract.md#asap7-passives-resistors-and-capacitors-issue-4469)).
  A wrong `R` or `C` value is a `mismatch`.
- **Refused options** (application error, exit 1) because they could relax
  or remove the exact `NFIN` compare: `options.parameter_tolerance`,
  `options.compare_parameters`, `options.combine_devices` and
  `options.combine_devices_per_circuit` (fingers are always merged by the
  extractor), `reference.form` other than `plain-element` or
  `gate-level-verilog`, `reference.device_map`/`device_bulk`, and `"engine": "netgen"`.

#### Gate-level Verilog references on a FinFET deck (issue #4462)

`reference.form: "gate-level-verilog"` is accepted with a FinFET
`layout.deck`, with `reference.library` (and `reference.pdk`/`pdk_root`) or
`reference.pin_order_files` naming the cell library as for a planar compare.
Instead of the pin-only stubs the planar path writes, each instantiated
library cell is **expanded to its transistor-level `.subckt` body** copied
from the library CDL/SPICE file that declared it (M cards with `nfin=`), and
the result goes through the `nfin`-preserving reader and exact-`NFIN`
compare above. A changed `nfin` in a library cell is a `device.property`
error with `property.name: "nfin"`; a cell type with no resolvable body is an
application error naming the instance and cell, never a silent skip (the
filler and tap cells a routed stream places are the common case — see
[Physical-only cells absent from the CDL](#physical-only-cells-absent-from-the-cdl-filler-tap-issue-11570)
below).

- Instances call the cell with its full pin list. A rail pin the Verilog does
  not connect (`VDD`, `VSS`, `VNW`, `VPW`, `GND`) is tied to the
  module-level net of that name; any other unconnected pin gets its own
  unconnected net.
- `options.flatten_reference` defaults to **true** on this route, so the
  expanded cells are inlined and the reference is one flat circuit, which is
  what a single-cell FinFET layout extracts to. A stream of several cells
  keeps one circuit per cell (see
  [Extraction steps on a large block](#extraction-steps-on-a-large-block-issue-12536))
  and needs `options.flatten_layout: true` to be compared at the same
  level. The option is echoed and can be set `false`. A
  request that supplies its own hierarchical `layout.netlist` under this
  default gets a `topology.hierarchy_mismatch` advisory naming
  `options.flatten_layout: true` (see below).
- **`power_connectivity` starts `unchecked`, and is graded after the
  compare** (issue #5757): the stub-form pin-to-net audit does not apply
  because the expanded cells carry their own power pins, so supply
  connectivity takes part in the ordinary compare. When that compare
  matched and at least one requested supply net — an entry of
  `options.supply_nets` (defaults included), which is a candidate
  allowlist rather than a declaration of this block's rails — is proven
  on a matched `net_correspondence` row (its layout-side name, `|`
  aliases included), the verdict is **derived**: `power_connectivity.status`
  is `"match"` with a `reason` naming the expanded-cell derivation and
  exactly the supplies the compare proved. It stays `unchecked` — with
  the original reason — when the compare mismatched, the run opted out
  via `options.power_connectivity: false`, the allowlist is empty
  (`options.supply_nets: []` proves nothing and never derives a
  verdict), or no requested supply net pairs (a reference whose expanded
  rails float on internal nets under other names proves nothing about
  the top-level grid). The derived block keeps the block's usual key
  set; `klt signoff` item 11 grades it exactly as a stub-form `"match"`.
- **A device-less macro withholds the derived `match`** (issue #11263).
  Only a cell expanded to a transistor-level body carries its supplies
  into the compare. A hard macro the library declares as a `.SUBCKT`
  with pins and no devices (an abstract LEF view merged into the GDS as
  pin metal alone; `layout.abstract_cells` is refused on a FinFET deck)
  has no such body, and the default `options.flatten_reference` deletes
  its instance, so the compare matches whatever net each of its pins is
  tied to — a rail, a signal net, or nothing. `klt` cannot tell which of
  such a cell's pins are supplies (`VDDPE`), so a matched compare derives
  `"match"` only when **no** cell beneath the reference top both holds no
  device — its own, or through the sub-calls it makes — and declares a
  pin that is neither a rail pin (`VDD`, `VSS`, `VNW`, `VPW`, `GND`) nor
  an entry of `options.supply_nets`. Otherwise `power_connectivity.status`
  stays `"unchecked"` and the `reason` names every such cell with **all**
  of its pins (`MACRO (VDD, A)`), saying that none of them took part in
  the compare. A device-less cell with rail pins alone (the filler shape)
  declares nothing a device would have to verify, and does not withhold
  the verdict from the routed blocks that instantiate it. A mismatched
  compare or `options.power_connectivity: false` keeps the original
  reason whatever the reference holds. The cells are read from the
  reference before any flatten, so `options.flatten_reference: false`
  and `options.normalize_stacks` see the same list.
- **Tap-less blocks.** In ASAP7 logic cells without taps, the CDL bulk (`VSS` /
  `VDD`) has no counterpart in the layout and the compare mismatches on the
  bulk nets. Grade such a block with `options.finfet_bulk` (see below); the
  tie is a disclosed `device.finfet_bulk_tied` warning, so a `match` reached
  that way is explicit about the assumption.

##### Physical-only cells absent from the CDL (filler, tap; issue #11570)

A routed stream instantiates the fill and tap cells the flow placed. In
ASAP7 the fill masters have **no SPICE subcircuit by design** — no pins, no
devices — so the library CDL does not describe them. (The pinned RVT CDL
does describe the tap cell, as `.SUBCKT TAPCELL_ASAP7_75t_R VDD VSS` with no
devices: it needs no declaration of yours, and declaring it empty beside that
library is the pin-order conflict described under "Guard rails" below.) The
planar route has
two structural ways around such a cell: an instance that no pin-order source
declares converts to a pinless stub when every instance of its cell type is
connectionless (issue #8291), and a cell whose every library-declared pin is
power/ground is pruned from both sides (issues #1622, #2244). **Neither
reaches this route.** A pinless stub has no transistor-level body to expand,
and there is no library declaration to classify, so the conversion refuses
before any compare and no LVS verdict is produced. Since issue #11570 the
refusal names the missing master and the declaration that resolves it:

```
could not convert gate-level-verilog reference netlist 'block_routed.v' to plain-element form:
library cell 'FILLER_ASAP7_75t_R' is instantiated only with empty connection lists and no pin-order source declares it, so it has no transistor-level '.subckt' body to expand for a FinFET compare -- for a master verified to have no pins and no devices (a filler or tap cell), declare it as an explicitly empty '.SUBCKT FILLER_ASAP7_75t_R' / '.ENDS FILLER_ASAP7_75t_R' block in a 'reference.pin_order_files' entry beside the library (see docs/cli/lvs.md, 'Physical-only cells absent from the CDL')
```

A master no source declares whose instance **names** a pin — `.A()` and
`.A(net)` alike — fails earlier with `no resolvable pin order`, whatever is
declared for other masters: an empty Verilog connection list alone never
establishes that a missing model is electrically empty.

**The recipe: declare each verified empty master beside the library.** Write
a small CDL of your own with one explicitly empty block per physical-only
master the routed Verilog instantiates and the library CDL does not
describe, and name it in
`reference.pin_order_files` after the library CDL (paths resolve against the
request file's directory, like `reference.netlist`). Neither the routed
Verilog nor the vendor CDL is edited, so the compare runs on the netlist the
flow wrote:

```spice
* physical_only.cdl -- only masters verified to have no pins and no devices
.SUBCKT FILLER_ASAP7_75t_R
.ENDS
.SUBCKT FILLERxp5_ASAP7_75t_R
.ENDS
```

```json
{
  "layout": {"file": ".klt/place-and-route/block.gds", "deck": "asap7", "top": "block"},
  "reference": {
    "netlist": ".klt/place-and-route/block.v",
    "top": "block",
    "form": "gate-level-verilog",
    "pin_order_files": ["asap7sc7p5t_28_R.cdl", "physical_only.cdl"]
  },
  "options": {"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"}, "flatten_layout": true}
}
```

The routed Verilog stays as written, connectionless instances included
(`FILLER_ASAP7_75t_R FILLER_0_10 ();`). `supply_nets` need not be set when
the block's rails carry a default name (`VDD`/`VSS`); name them otherwise,
since the derived `power_connectivity` verdict described above proves only
requested supplies.

Filler and tap masters draw rail text, so the extraction keeps a circuit for
each that nothing instantiates. Those are pruned before the compare and do
not spare the matching reference stub (issue #11937). When `flatten_layout`
also collapses real hierarchy, the layout side's `topology.flattened` entry
names them; when it changes no circuit count, there is no layout-side entry.

**What the report shows.** `status: "match"`, `error_count: 0` and
`power_connectivity.status: "match"` — the derived verdict of issue #5757,
its `reason` naming the requested supply that paired. The entries in
`mismatches[]` are the recipe's own warnings and nothing about the emptied
masters: `device.finfet_bulk_tied`, `topology.flattened` and
`topology.top_level_pins_anchored`. Every input is identified:

- `environment.reference_sha256` hashes the routed Verilog, unchanged;
- `provenance.pin_order_sources` carries one row per file — the library CDL
  and the supplemental CDL (`cells` counting the `.subckt` headers each
  declares), each with its own `sha256` — and
  `reference_conversion.pin_order_files` lists both paths in declared order;
- `klt lvs --check <report> --layout <gds> --reference <verilog> --rerun`
  reproduces the verdict from those records (`--layout`/`--reference` are
  needed only because inputs outside a checkout are echoed as external
  handles).

**Guard rails.** Each is a regression in `tests/test_lvs_physical_only_cells.py`,
built on the synthetic fixture above: one nFET beside two device-free masters,
the Verilog adding `FILLER_ASAP7_75t_R fill0 ();` and
`TAPCELL_ASAP7_75t_R tap0 ();`, a logical CDL `.SUBCKT MYN G D S` /
`M0 D G S S nmos_rvt w=81n l=20n nfin=3`, and `supply_nets: ["S"]` with
`finfet_bulk: {"nmos": "S"}` standing in for the rail names above.

- *Declare a master empty only once verified.* It must have no electrical
  ports and no circuit elements in the reference model — no pins in its
  LEF/Liberty, no devices in any view. The declaration is the caller's
  assertion, which nothing in `klt lvs` can check; a cell-name pattern would
  be the same assertion made without the verification, which is why there is
  no `physical_only_cells` glob.
- *The declaration is a real pin list.* A wired connection to a declared
  empty master (`FILLER_ASAP7_75t_R fill0 (.A(D));`) is the unknown-pin
  error (`... that are not in its resolved PDK pin list []`), never a
  dropped connection.
- *A declaration the library later contradicts is a conflict, never a
  win.* Should the library CDL come to describe a master the supplemental
  file declares empty, the two declarations disagree and the run is an
  application error naming both sources and both pin lists (the rule under
  "A cell type declared by two sources with different pin lists" above).
- *Only the named masters are emptied.* A device difference in a modelled
  cell is graded exactly as before: the same request with the logical CDL at
  `nfin=2` is `status: "mismatch"` with a `device.property` error whose
  `property.name` is `nfin`, and `power_connectivity` stays `unchecked`.
- *Devices are never hidden.* A master declared empty whose layout does
  extract devices reports them: flattened, `device.unmatched`; compared as a
  cell, a `topology` circuit/instance mismatch. Either way `status:
  "mismatch"`.
- *What the recipe cannot see.* An emptied master contributes no net and no
  device on the reference side, so the compare verifies neither the presence
  nor the placement of its instances: under the declaration the same `match`
  results whether or not the layout places the masters or the Verilog names
  them. That is the cost of declaring a master electrically empty, and the
  reason the verification stays with the request.

#### Bulk policy (`options.finfet_bulk`): opt-in and disclosed

The reference CDL ties NMOS bulk to `VSS` and PMOS bulk to `VDD`. Extraction
gives NMOS a synthesized `vsubs` bulk net and PMOS the drawn well net. Where
an ASAP7 TAPCELL abuts the logic cell's well, N-selected active in that well
can reach a routed M1 supply through SDT, LISD and V0. The PMOS bulk then
shares the physical rail in the extracted netlist. A tapless logic cell
retains separate well and rail nets and mismatches the CDL by default.

`options.finfet_bulk` opts in to a comparison-side assumption:

```json
{"options": {"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"}}}
```

For each polarity named (`nmos`/`pmos`, selected by device-class-name
prefix), the bulk terminals of every such device must land on exactly one
layout net, and that net is joined with the **single** layout net of the
given name before comparing. Geometry and the extracted netlist file are
untouched; only the comparison netlist changes. It is a request error (exit
1) when the named net is absent, when several other nets carry the name
(supply fragmentation is not merged by name), when an affected bulk terminal
is unconnected, or when the bulk terminals span several nets. A polarity
with no devices is not an error and is disclosed as `no_devices`.

The policy is echoed as `options.finfet_bulk` (`null` when omitted) and
replayed by `--check --rerun`. Every applied polarity adds one
`severity: "warning"` `device.finfet_bulk_tied` entry to `mismatches[]`, so a
`"match"` reached under the policy is never silent. Its `details` carries
`polarity`, `net` (the requested name), `bulk_net` (the layout net that was
tied), `device_count`, `device_classes` and `status` (`joined`,
`already_connected` or `no_devices`) and `circuit` (the layout circuit it
was applied in).

##### Multi-cell library streams

The policy is applied per layout circuit, to the selected top and every
circuit beneath it, **before** `options.flatten_layout` runs. Each circuit
resolves the named net inside itself, so `VDD`/`VSS` text labels drawn only in
the unit cells are enough; no rail labels are needed at the top. Recipe for a
stream of several unit cells placed in one top, against a hierarchical
reference (one `.SUBCKT` per unit cell plus a top that instantiates them):

```json
{"options": {"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"},
             "flatten_layout": true, "flatten_reference": true}}
```

One `device.finfet_bulk_tied` warning is emitted per circuit and polarity that
has devices (a polarity with no devices anywhere is disclosed once as
`no_devices`). A circuit with devices of a named polarity but no matching
label is a request error naming that circuit. A `match` reached this way also
carries `topology.flattened` warnings; both sets of warnings are the
disclosure a `klt signoff` T1 item 4 reviewer should acknowledge. Measured on
a two-cell fixture: without `flatten_layout`/`flatten_reference` the
hierarchical compare still does not match (sub-cell circuits are not paired
with differently-named reference `.SUBCKT`s), so the flattened recipe is the
supported path.

##### Diagnosing missing layout port names

When `counts.pins.layout` is smaller than expected, inspect `warnings` and
`ignored_layers`. Inline extraction uses the effective deck, including any
`layout.label_layers` overrides. If the selected top cell has text but none
on a pin-label layer, `warnings` lists the layer/datatype pairs where text
was actually drawn. For example, a SKY130 layout whose li1 labels are on
67/10 can select that purpose with `"label_layers": {"metal0": [67, 10]}`.
Spelling that override `metal1` instead would re-point a role whose
conductor the layout never draws — `metal0` is the level `contact` lands on
— and `warnings` then names the role, the override and the absent conductor
(issue #11715; see "Reading names off a different label purpose" below).
Text inside an instance does not establish that the top cell has port text.
Under `"klayout-runset"` there is no curated deck to point at another
purpose: the runset's own text layers decide, and a compared top with no
layout pin against a reference that declares some gets a `warnings` entry
naming those layers and the layout's labels they do not cover -- see "Zero
layout pins under a runset" above.

`ignored_layers` uses the same `{layer, datatype, shapes}` rows and
stream-wide shape counts as `klt extract`. With a pre-extracted
`layout.netlist`, both extraction diagnostic arrays are empty.

`pin_set_difference` compares the named ports of the selected top circuits
in both input forms. It folds case and applies the same gate-level reference
port aliases used in comparison. `layout_only_pins` and
`reference_only_pins` each show up to 20 names. Their `_count` fields give
the full totals and their `_truncated` flags indicate an incomplete sample.
A layout pin named for the extraction deck’s synthesized substrate appears
under `deck_synthesized_layout_pins`. These fields describe name coverage
independently of the topology verdict. With Netgen inline extraction and
`top_cell_pins` enabled, this diagnostic shows the extracted layout names.
The temporary SPICE input to Netgen uses the single top-cell label for each
unambiguous port, so the compared name can differ from the extracted name.

##### Routed multi-cell blocks (issue #4610)

Measured on `tests/test_asap7_routed_block.py`: two abutted `INVx1` cells
wired `Y -> A` with a hand-drawn M1 bar, or an M2 bar on two V1 vias, reach
`match` under the recipe above (`finfet_bulk` + `flatten_layout` +
`flatten_reference`), with or without top-cell pin labels. Remove the wire
and the compare fails with `device.unmatched`, which is the layout's fault,
not the tooling's. So a routed ASAP7 block that mismatches should be bisected
the same way (cells only, then +M1/V0, then +V1/M2, then labels) before
suspecting extraction.

- **Known native-crash report at scale (#5630, unresolved).** At v0.9.1 /
  KLayout 0.30.12 the full three-option recipe was reported to SIGSEGV
  (exit 139, empty stdout and stderr, no report file) on a routed
  ~1070-instance, 44-cell-type DEF-merged block, while each half of the
  recipe completed to a verdict on the same input (`finfet_bulk` only:
  mismatch; flatten only: mismatch). It has not been reproduced on any
  shape available to this repo: routed 44-type synthetic chains up to 1056
  instances reach `match` (`tests/test_lvs_crash_diagnostics.py`), and the
  in-repo routed canary `blocks/asap7-ucie-phy` slice (2427 logic
  instances, 43 types, tapcells, fillers, router vias, reference CDL
  derived from its own extracted netlist) reaches `mismatch`. The
  v0.9.0 -> v0.9.1 delta on this path is the post-flatten
  `combine_devices()` (#4954), which stays the prime suspect together with
  the per-circuit bulk join (#4514). If the supervised KLayout worker exits
  unexpectedly, `klt lvs` reports the stage it was in (layout resolution,
  FinFET bulk join, layout flatten and FinFET combine, or reference read)
  and says no LVS verdict was reached. The CLI exits 1 with empty stdout.
  With `--format json`, the diagnostic is in `error.message` on stderr.

- **Cell rails must abut.** The fixture's cells share the 648-dbu (0.162 um)
  pitch of the cell's `100/0` boundary so the M1 rails touch; with a gap the
  supplies are separate nets.
- **Pins exist only where text sits on the deck's label layers**
  (`<metal>/251`, `1/251`, `7/251`). The P&R DEF-to-GDS merge writes no text,
  and `--top-cell-pins` / `--def-pins` are refused on `--deck asap7` (see
  [`extract.md`](extract.md)), so a merged routed stream extracts a top cell
  with no signal pins. The compare still matches by topology, but
  `net_correspondence`-style pin counts will be low: draw `<metal>/251` text
  on the port metal. `--pins` does not create pins; it only reconciles
  labelled nets, and on a stream with no pin text it reports
  `N declared pin names ... matched no promoted net in the layout: IN, OUT`
  (pinned in `test_declared_pins_do_not_create_pins_but_name_the_missing_labels`).
  Read that warning as "the labels are missing", not as a layout verdict.
- **Each well island needs a complete tap path to the rail.** Matching labels
  alone leave a tapless well and rail as separate nets (`VDD` and `VDD$1`).
  For such a layout, `finfet_bulk` can tie them per cell before flattening
  for comparison.
- **M2 is `20/0`, M3 is `30/0`** in this deck, with V1 at `21/0`; a wire
  drawn on the wrong layer number is invisible to extraction.

#### Stack normalisation (`options.normalize_stacks`): opt-in and disclosed

ASAP7 draws 28 RVT masters with a different stack topology than their CDL
while the switch-level circuit is the same: the same series devices in
another order (`AND4x1` draws `VSS-A-B-C-D`, the CDL `VSS-D-C-B-A`), parallel
series stacks with distinct internal nodes where the CDL folds them into one
wider stack (`AOI21x1`: two `A1`-`A2` nFET stacks of 3 fins against one of
6), or the single device and the parallel pair of a pull-up exchanged along
the same rail-to-output path (`AOI211xp5`). Issue #8191 closes that gap with
an opt-in mode, FinFET decks only:

```json
{"options": {"finfet_bulk": {"nmos": "VSS", "pmos": "VDD"},
             "normalize_stacks": true,
             "anchor_top_level_pins": true}}
```

Before the comparer runs, every circuit pair the two netlists share by name
(case-insensitive, the selected tops paired first) is reduced to one
canonical form, on the layout and the reference alike, per library cell and
before either `flatten_*` (the cost is per cell, not per placement). Three
reductions, each electrically neutral on its own:

- **Series chain.** Devices joined through *chain nodes* -- a net with
  exactly two MOS source/drain terminals of one device class and no gate,
  bulk, pin or subcircuit pin -- are re-ordered by gate key between the
  chain's two end nets. A pin net keys by its pin name; a net with no stable
  name (the output of a cell's first stage) by a refinement signature of its
  neighbourhood, so the order is the same on both sides whatever the
  extracted nets are called.
- **Parallel fold.** Chains with the same two end nets, the same device
  class and `L` per position and the *same gate net* per position are
  parallel copies: their internal nodes are joined and the now-parallel
  devices folded by KLayout's own combiner (`NFIN` summed), the same fold
  the extractor applies to fingers.
- **Series stages.** A node that carries nothing but same-class MOS
  source/drain terminals and is touched by exactly two groups of devices is a
  series cut; along a path of such cuts the groups are sorted by their key.

Only nodes that carry nothing but same-class MOS source/drain terminals are
ever rewired. A tap, a gate, a pin or a subcircuit pin on a node takes it out
of every reduction, which is what keeps non-commutative stacks and the ICG
latch cells intact; `NetlistComparer.join_symmetric_nets` is not used.

**A pair is rewritten only when its two sides draw their stacks
differently.** The tool first compares how each side draws its chains,
parallel copies and series-stage paths, in terms that do not depend on net
names; a pair that already agrees is left exactly as drawn. On the corpus
that is exactly the 28 masters of the next section -- the 181 that match
today get no entry.

**Blocks.** The pairing is by circuit name, so it needs the layout's cells
to be compared as cells: the hierarchical FinFET extraction against a
hierarchical reference (`gate-level-verilog` with the CDL as
`pin_order_files`, or hierarchical SPICE), with `flatten_layout` /
`flatten_reference` applied *after* the reduction. A labelled net of a
placed cell (its pin label) is keyed by that name like the reference's pin
of the same name. A flat side against a hierarchical one has no per-cell
pairs; it is reduced only once both flattens put every device in the two
tops, and not at all when the request leaves the sides as they are.

Every applied reduction adds a `severity: "warning"`
`topology.stack_normalised` entry to `mismatches[]` (one per side, circuit
and kind), so a `match` reached this way is never indistinguishable from an
identity match. The option is echoed as `options.normalize_stacks` and
replayed by `--check --rerun`; on a planar deck it is an application error
(exit 1). A still-mismatching pinned cell keeps its
`topology.known_limitation` warning, worded for the option's state.

Negative controls, each still `mismatch` with the option on: a series device
omitted from a stack; gates swapped between non-commutative positions,
including across a node with an extra tap (that node is not a chain node, so
the swap survives); a genuine open in one leg of a folded stack (the broken
leg is no longer a parallel copy, so nothing is folded onto it).

#### Pinned ASAP7 RVT corpus

Pinned inputs (lambdapdk v0.2.17, `scripts/fetch-pdks.sh`):
`asap7sc7p5t_28_R.gds.gz` (sha256 `75a7f40e...777a6`) against
`asap7sc7p5t_28_R.cdl` (sha256 `3e3e2548...caf53`), each cell compared as
`klt lvs` with `finfet_bulk: {"nmos": "VSS", "pmos": "VDD"}`. Of the 209
`.SUBCKT` entries in the CDL (verified through the public path, in a
checked subprocess with a timeout, once unanchored and once with
`options.anchor_top_level_pins: true`; no native crash on any cell, ICG cells
included):

- **191 match unanchored** (all 208 cells that draw devices, less the 17
  below): 180 by port identity, plus the 11 series-order-port-swap cells
  below, whose `match` rests on a commutative port swap.
- **11 folded-stack cells: `mismatch` in the default mode.** The layout
  draws parallel series stacks with distinct internal nodes that the CDL
  folds into one wider stack: `AND2x4 AND2x6 AOI21x1 AOI22x1 NAND3x2 NOR3x2
  OAI21x1 OAI22x1 OR2x6 XNOR2x1 XOR2x1` (suffix `_ASAP7_75t_R`). Equating
  them is a parallel-stack fold, which `options.normalize_stacks` performs
  (issue #8191, see "Stack normalisation" above);
  `NetlistComparer.join_symmetric_nets` is not used (applied to one side it
  over-merges ICG cells and segfaulted KLayout 0.30.12). Without the option
  they report `status: "mismatch"`.
- **6 series-order cells: adjudicated as a reference-vs-layout topology
  difference, not an extraction defect.** Layout and CDL order the same
  series devices differently (logically equivalent, topologically
  different), so they also report `status: "mismatch"`. For
  `A2O1A1O1Ixp25`, `AOI211xp5` and `OAI221xp5`, switch-level truth tables
  over every input assignment are identical and fully driven on both sides.
  For `SDFLx1`/`SDFLx2`/`SDFLx3`, exchanging the gates of the two series
  nFETs (`SE`, `SI`) in the scan-mux stack of the reference makes the cell
  match. No normalisation is applied in the default mode.
- **11 series-order-port-swap cells: `match` standalone only through a
  commutative port swap (issue #8084).** `AND4x1 AO21x1 AO21x2 AOI32xp33 FAx1
  OAI31xp33 OAI31xp67 OAI322xp33 OAI32xp33 OAI33xp33 XOR2x2` (suffix
  `_ASAP7_75t_R`). Like the series-order cells, layout and CDL order the same
  series devices differently -- but across two *commutative* inputs, so a
  standalone unanchored compare absorbs the difference by pairing the two
  ports with each other (`A1↔A2`, `A1↔A3`, `B1↔B2`, `B1↔B3`, `A↔B`, or
  `A↔D` with `B↔C`, visible as a non-identity `net_correspondence`) and the
  verdict reads `match`. That swap exists only while the two ports are free to
  trade places:
  - With `options.anchor_top_level_pins: true` (or `hints.same_nets` pinning
    each port to itself) exactly these 11 flip to `status: "mismatch"` on
    their stack devices (2, 4 or 8 `device.unmatched` entries).
    `hints.rejected` identifies the asserted pairings the comparer could
    not confirm. For example, `AND4x1` has six anchored pins and two rejected
    pairings, `A` and `D`. The other 180 device-drawing cells retain their
    identity port pairings.
  - A block can preserve the swap even after flattening. A one-instance
    wrapper that exposes the pins of `AO21x1` matches with both sides
    flattened and pins unanchored, as does the same wrapper around `FAx1`.
    Anchoring the wrapper pins gives two `device.unmatched` entries for
    `AO21x1` and eight for `FAx1`. A `gate-level-verilog` reference enables
    top-level pin anchoring by default. Asymmetric wiring can also
    distinguish the inputs and prevent the swap.
    Issue #8084 reported this on a routed block that used none of the 17
    folded-stack or series-order masters.
  - Permuting each cell's swapped ports in its CDL body, and nothing else,
    restores `match` with the pins anchored: the difference is series order,
    not an extraction defect. No normalisation is applied by default. A block
    that keeps
    the compare matching -- both gates on one net, or a hierarchical instance
    on interchangeable nets -- reports nothing.
- **`TAPCELL`** has no devices and matches its CDL with anchoring off or on
  (exit 0). Including it, 192 of the 209 cells match unanchored and 181
  match anchored. `FILLER*` and `TAPCELL_WITH_FILLER` have no CDL entry.

**With `options.normalize_stacks: true`** (issue #8191, see "Stack
normalisation" above) all 28 match with `options.anchor_top_level_pins: true`
and the bulk policy, each carrying `topology.stack_normalised` entries naming
what was applied; the other 181 match exactly as before with no such entry,
ICG cells included, and nothing else in their reports changes. The counts in
this section are the default mode's.

For these 28 cells (and only when the compare mismatches), `klt lvs` adds one
`severity: "warning"` `topology.known_limitation` entry to `mismatches[]`
naming the cell (`details`: `{"cell", "limitation": "folded-stack" |
"series-order" | "series-order-port-swap"}`), so an agent gets the known-limit
signal in-band. It never changes `status`: the cell stays `mismatch`, and the
real `device.unmatched` / `net.unmatched` errors are still reported. The
port-swap entry's description says that the cell's drawn series-stack order
matches the CDL only under a commutative swap of symmetric input ports, since
the unanchored table above calls that same cell a `match`. The list is
`KNOWN_UNSUPPORTED_ASAP7_CELLS` in `klayout_tools/lvs_known_limits.py`, pinned to the
corpus by the tests. With the option on, a pinned cell that still mismatches
keeps the warning, worded to say the normalisation normally reconciles this
difference and to point at the `topology.stack_normalised` entries and the
device and net errors.

**Block-level compares (issue #6931).** The single-cell warning above fires
only when the compared *top* is itself one of the 28 cells -- exactly where
the top name already tells the reader which cell is involved. A block-level
compare (a routed design whose top *instantiates* the cells) gets the same
never-silent disclosure for every pinned master it instantiates: on a
mismatching FinFET compare, `klt lvs` intersects the instantiated masters of
**both** sides with the pinned list and adds one `topology.known_limitation`
warning per instantiated master (`side: "both"`), in canonical master-name
order:

- `details` carries `{"cell", "limitation", "layout_count",
  "reference_count"}`. The counts are per side and stay separate: two layout
  placements and three reference calls to the same master yield one warning
  with `layout_count: 2, reference_count: 3`. A master seen on only one side
  still gets a warning (the other count is `0`).
- Counts are taken beneath each selected top while the hierarchy is still
  available (before `options.flatten_layout`/`options.flatten_reference`
  collapse it, and before the extraction-side per-cell circuits are merged),
  multiplying through wrapper multiplicity: a wrapper placed twice around one
  pinned leaf counts 2. A pinned master that is only *declared* -- a library
  `.subckt` with no caller, or a GDS cell never placed under the top --
  contributes no instances and emits nothing.
- Circuit names are matched case-insensitively (the SPICE reader upper-cases
  every `.subckt`/`X` name) and reported in the canonical library spelling.
- The warning identifies a **possible contributor** to the block mismatch.
  Use the device and net errors to diagnose the failure, including errors
  within the named master. A matching compare, a non-FinFET compare, or
  a block containing only supported masters emits no warning.

Corpus tests live in `tests/test_asap7_finfet.py` and, for the port-swap cells, `tests/test_asap7_port_swap.py` (unit and synthetic report-path tests in `tests/test_lvs_known_limits.py` and `tests/test_lvs_port_swap.py`); they skip with an
explicit reason when the pinned PDK is not fetched and write only to temp
paths.

#### Keeping the LVS-limited masters out of a routed block (issue #8080)

The warning names the problem; it does not remove it. Since issue #8191
this keep-out is a workaround rather than the end state:
`options.normalize_stacks` (see "Stack normalisation" above) lets a block
that instantiates these masters reach `match` without it. `klt
place-and-route` has no built-in ASAP7 exclusion, and its sizing and buffering choose from
the whole Liberty, so a synthesis-time exclusion alone does not keep a pinned
master out of the routed layout. The opt-in recipe puts one array, every
master of the pinned table -- `"folded-stack"`, `"series-order"` and
`"series-order-port-swap"` alike, 28 as of 2026-11-29 -- into
`constraints.dont_use` of the `klt synthesize` request and `library.dont_use`
of the `klt place-and-route` request, and leaves every other request setting
as it is:

```sh
uv run python - synthesize.json:constraints place-and-route.json:library <<'PY'
import json, sys
from pathlib import Path
from klayout_tools.lvs_known_limits import KNOWN_UNSUPPORTED_ASAP7_CELLS

keep_out = sorted(KNOWN_UNSUPPORTED_ASAP7_CELLS)
for argument in sys.argv[1:]:
    path, section = argument.rsplit(":", 1)
    document = json.loads(Path(path).read_text())
    settings = dict(document.get(section) or {})
    settings["dont_use"] = list(dict.fromkeys([*settings.get("dont_use", []), *keep_out]))
    document[section] = settings
    Path(path).write_text(json.dumps(document, indent=2) + "\n")
PY
```

The names keep the library's mixed-case spelling and `_ASAP7_75t_R` suffix
because both tools match patterns case-sensitively.

**Check that it took effect.** Read both reports before trusting a netlist:

- `klt synthesize`'s `cell_exclusions.engine_supports_dont_use` must be `true`
  and its `effective` must hold all `len(KNOWN_UNSUPPORTED_ASAP7_CELLS)`
  names (28 as of 2026-11-29). `false` means the resolved Yosys build's
  `abc` has no `-dont_use`: the request is dropped, `effective` is `[]`, a
  `dont_use_unsupported` warning lists the patterns, and the mapped netlist
  can still hold the masters.
- Both reports' `validated` must be `true`: every requested pattern matched
  a cell of the resolved Liberty. This needs a complete RVT Liberty view.
  Against the single-family `asap7sc7p5t_OA_RVT_TT_nldm.lib` (34 cells, 8
  of the 28 as of 2026-11-29) `klt synthesize` exits 1 with `pattern
  'A2O1A1O1Ixp25_ASAP7_75t_R' matches no cell in the resolved liberty`.
  `null` means nothing was checked.
- `klt place-and-route`'s `cell_exclusions` is present only when
  `library.dont_use` is supplied; its `effective` is the built-in list (empty
  for ASAP7 RVT) followed by the request's patterns.
- Count the masters where they are instantiated: `klt synthesize`'s
  `instance_counts_by_type` for the mapped netlist, and the as-built
  `verilog_path` or routed DEF for what was actually built
  (`examples/asap7-lvs-keepout/count_pinned.py` reads either). An exclusion
  stops a tool from *selecting* a master; a netlist synthesized without it
  keeps its pinned instances through place-and-route even when
  `library.dont_use` is set.

**Worked result (2026-11-28).** Recorded against the 17-entry table, before
issue #8084 added the eleven `"series-order-port-swap"` masters: the counts
below and the example's `results.json` are that run's, kept as recorded.
[`examples/asap7-lvs-keepout/`](../../examples/asap7-lvs-keepout/README.md)
synthesizes, places and routes a 6-bit registered adder/subtractor twice
from the same RTL and settings, then compares each routed GDS with
`reference.form: "gate-level-verilog"` against its own as-built
`verilog_path`, the pinned CDL as `reference.pin_order_files`, and
`options.finfet_bulk` with `flatten_layout: true`:

| | baseline | keep-out |
|---|---|---|
| `klt synthesize` `cell_exclusions` | `effective` [], `validated` null | `engine_supports_dont_use` true, `effective` 17, `validated` true |
| mapped netlist | 66 instances, `A2O1A1O1Ixp25_ASAP7_75t_R` x1 | 67 instances, none of the 17 |
| as-built netlist / routed DEF | 70 / 555 instances, pinned x1 | 71 / 554 instances, none of the 17 |
| `klt lvs` | `mismatch`: 3 `device.unmatched`, all in the pinned instance, plus one `topology.known_limitation` warning | `match`: 436/436 nets, 800/800 devices |

Tools: klayout-tools 0.9.3.dev5974+g571830333aa6, Yosys 0.67+post, OpenROAD
26Q3-1510-g6cb3f2b704, KLayout 0.30.13. PDK: an ASAP7 root from
`scripts/assemble-asap7-pdk-root.py` (superproject `d24f8b857ff7`, RVT at
TT), whose GDS and LEF are byte-identical to the pinned lambdapdk views, and
the pinned CDL above. Commands and hashes are in the example's README and
`results.json`.

**What the keep-out does not fix.** An exclusion stops a tool from
*selecting* a master; it does not by itself guarantee `match`. When the
result above was recorded the table held 17 masters, and the recipe left a
gap: the eleven `"series-order-port-swap"` masters, which pass the
single-cell compare only because the comparer swaps commutative pins. An
8-bit ALU slice built the same way still reported `mismatch` with the recipe
applied, on every `AO21x1` instance it held (the recorded residual in the
example's `results.json`). Issue #8084 closed that gap by adding the eleven
to the table, so the array above, being derived from it, now excludes them
too and the block-level warning names them. Whether that slice reaches
`match` with the current array is not measured. `status: match` was reached
by the worked example, a fixture that instantiates none of the eleven and,
with the recipe applied, none of the 17 either.

#### Extraction steps on a large block (issue #12536)

**The report.** `klt lvs` 0.10.15, KLayout 0.30.14, one core of a shared
32-core host, on a routed standard-cell block written at 0.00025 um per
database unit: 189 cell definitions, 658,955 standard-cell placements, about
24.3 M flattened polygons, against the block's gate-level Verilog with
`flatten_layout`, `flatten_reference`, `normalize_stacks`, `finfet_bulk` and
`power_connectivity`. The heartbeat named `l2n_extract_netlist` from 192 s to
593 s and then `device_extraction` alone from 684 s until the caller's
`timeout` ended the run at 3,600 s. No report was written, and nothing said
which operation the last 48 minutes went to.

**The extraction is hierarchical, not flat.** The FinFET extractor hands the
stream to KLayout's `LayoutToNetlist` as drawn. Each cell of the layout
becomes one circuit, extracted once however often it is placed, and each
placement becomes a subcircuit call in its parent. `options.flatten_layout:
true` does not change that: it inlines those circuits in the extracted
**netlist**, after the extraction has returned and before the compare, so
that the layout side sits at the level of a flattened reference. It does
nothing to the extraction, and a run that is still extracting has not
reached it.

**The steps.** The extraction now reports, inside `device_extraction`, the
steps `device_recognition`, `l2n_extract_netlist`, `device_combination`,
`pin_promotion` and `netlist_cleanup`, each with its own seconds under
`timing.extract_layout.stages`
([`extract.md`](extract.md#progress-and-timing-issue-3181) says what runs in
each). The three after the connectivity call carry the size of the netlist
they started with on their heartbeat, in the default heartbeat-only mode too.
Two consecutive lines of `klt extract --deck asap7 --no-netlist` at its
default settings, on a 64,000-cell block of the recipe below:

```text
klt extract: l2n_extract_netlist still running (383s in stage, 424s total)
klt extract: netlist_cleanup still running (90s in stage, 515s total) -- 664 devices, 76859 nets, 66 circuits, 353717 subcircuits
```

Device recognition runs **before** `l2n_extract_netlist`, so it was not in
the silent 48 minutes of the report. What follows the connectivity call is
the device combine, the pin promotion and the cleanup.

**Measured step times.** One run per size of `run_extract` (what `klt extract
--deck asap7 --no-netlist` calls, and the extractor `klt lvs` runs inline) on
a seeded synthetic block: rows of abutted cells drawn from 60 masters of the
pinned ASAP7 RVT library (lambdapdk v0.2.17, `asap7sc7p5t_28_R.gds.gz`,
SHA-256 `75a7f40e…6777a6`) with 15 % filler and tap cells, one via cell per
signal pin with an M2 stub, and M3 supply straps with a via cell where a
strap crosses its own rail. klt at `1ee51eeb4` plus this change, KLayout 0.30.14, Python
3.13.18, one thread, on a 16-vCPU Intel Xeon Platinum 8488C host (KVM, 31 GiB)
shared with other jobs at a load average of about 8, 2027-01-01. Seconds are
`timing.stages`, so each is exclusive of the others:

| Standard cells | Top-level subcircuits | Nets | `device_recognition` | `l2n_extract_netlist` | `device_combination` | `pin_promotion` | `netlist_cleanup` | Rest of `device_extraction` | Whole extraction |
| --: | --: | --: | --: | --: | --: | --: | --: | --: | --: |
| 4,000 | 22,062 | 6,100 | 0.46 | 1.09 | 0.01 | 0.00 | 0.18 | 1.73 | 3.8 |
| 8,000 | 44,579 | 10,987 | 0.75 | 3.31 | 0.01 | 0.01 | 0.96 | 3.48 | 9.0 |
| 16,000 | 88,472 | 20,377 | 1.22 | 11.57 | 0.01 | 0.01 | 7.99 | 6.52 | 28.1 |
| 32,000 | 176,421 | 39,076 | 2.33 | 54.98 | 0.01 | 0.02 | 43.65 | 13.01 | 115.3 |

Every size has 66 circuits and 664 devices after the combine (949 before):
the masters are extracted once each. Peak resident memory of the process that
built and extracted the block was 149 MiB at 4,000 cells and 391 MiB at
32,000.

The 64,000-cell block whose heartbeat is quoted above was run once, through
the `klt extract` CLI, while the host's load average was about 40. It spent
383 s in `l2n_extract_netlist` and 332 s in `netlist_cleanup` of 763 s in
all, with 353,717 top-level subcircuits. The load makes those seconds no
fifth row of the table.

**`netlist_cleanup` grows fastest.** Each doubling of the block multiplied it
by 5.3, 8.3 and 5.5, against 3.0, 3.5 and 4.8 for `l2n_extract_netlist` and
about 2 or less for everything else. At 32,000 cells the two are 86 % of the
extraction. The step is one call of KLayout's `Netlist.purge()` around the
named nets it must keep. The table locates the time; it does not establish
the cause inside KLayout, and it describes this recipe only: the reported
block's heartbeat named `l2n_extract_netlist` for about 400 s at 658,955
placements, far less than these rows extrapolate to, so they must not be
scaled up to another stream. A stopped run's own heartbeat is the evidence
for that stream: it names the step and the counts it started with.

**What can and cannot avoid it.** No request option avoids either step on a
FinFET deck today:

- `options.flatten_layout`, `flatten_reference`, `normalize_stacks`,
  `finfet_bulk` and `power_connectivity` all act on the extracted netlist,
  after the extraction. None of them changes its cost.
- `layout.hierarchical` is refused on a FinFET deck (an application error):
  it is the planar decks' opt-in, and the FinFET extraction is already
  hierarchical.
- `layout.abstract_cells` is refused on a FinFET deck, so a block cannot
  black-box its standard cells the way a planar gate-level compare does.
  Whether it would suit them is untested; #12082 tracks it for hard macros.
- `options.compare_timeout_s` bounds the compare only, which such a run has
  not reached.
- `options.keep_extracted` with `options.resume_extract` (see
  [Large flat designs](#large-flat-designs-deadline-heartbeat-and-manual-hierarchy-issue-4165))
  saves a **finished** extraction from being repeated. It does not help one
  that never finishes.
- `--backend batch` runs the same steps on another host.

What does work is a smaller input or a longer limit, chosen from the log: the
step a stopped run names, its counts and the seconds it had been open say
whether the limit was short by minutes or by a multiple. A run ended by
`SIGTERM` also leaves them as JSON at `-o PATH` before it ends (see
[Output file](#output-file--o-issue-4984)).

## Scope: schematic-equivalent, topological compare only

Per the phase 1 spike's resolution (section 4, "Resolving the
`matched_group_id` open question"), `klt lvs` does **not** read
`matched_group_id` — a geometric-matching check deferred to a follow-up
epic — and does no layout-vs-layout geometric diffing. This command compares
device/net/pin topology only, exactly as `NetlistComparer` does natively.

### Top-level pin anchoring (issue #2692)

**The limitation.** `NetlistComparer` pairs nets by **topology**. Net *names*
are a tie-breaker it may use while resolving an ambiguity, never an
assertion — and a **top-level pin name is not an anchor at all**. So two nets
whose topology is identical are interchangeable, and swapping them compares
clean.

On a black-box (pin-only) macro that covers a whole bus. Every bit of an
SRAM's `din`/`addr` bus — or of any IP bus — wired straight from a top-level
port to a macro pin is, topologically, "one top-level pin plus one macro pin,
nothing else": indistinguishable from its neighbours. A **bit-reversed**
layout-side bus therefore reported `status: "match"`, `mismatch_count: 0` on
the real `sky130_sram_1kbyte_1rw1r_32x256_8`. A macro bus taken to the chip
boundary is the ordinary case, not an edge case, so this was a real soundness
gap: a mis-ordered bus could pass sign-off. (A swap *is* caught whenever the
swapped nets differ topologically — e.g. one bit is also driven by a standard
cell.)

**The fix.** For each top-level pin name declared on **both** sides,
`klt lvs` asserts that the layout net that pin lands on and the reference net
of the same-named pin are the same node —
`NetlistComparer.same_nets(..., must_match=True)`, exactly the mechanism
[`hints.same_nets`](#request) exposes by hand, applied automatically. A
permuted bus then contradicts an assertion the comparer must honor, and the
run reports `mismatch` with one
[`hints.rejected`](#hintsrejected-a-declared-hintssame_nets-pairing-the-comparer-refused)
entry per boundary pin the two sides disagree about (each carrying
`details.anchored_top_level_pin`, which tells an automatic anchor's refusal
apart from a hand-written hint's).

**Default and opt-out** — `options.anchor_top_level_pins`:

| `reference.form` | Default | Why |
|---|---|---|
| `"gate-level-verilog"` | **on** | The reference is generated from the same DEF/Verilog the layout's own pin names come from, so a pin name present on both sides names the same boundary node *by construction*. |
| any, with [`reference.gate_level_verilog`](#composite-reference-a-spice-top-plus-gate-level-verilog-referencegate_level_verilog-issue-11156) | **on** | A composite reference compares a top carrying the same kind of digital block. |
| every other form | off | A `plain-element`/`subckt-call` reference is arbitrary SPICE whose pin names are only conventionally related to the layout's — a hand-authored schematic may legitimately spell a boundary node differently on each side. Opt in with `options.anchor_top_level_pins: true`. |

If the KLayout worker dies during the netlist compare, `klt lvs` exits 1
with empty stdout. The diagnostic on stderr identifies the compare stage and
the effective top-level pin anchoring setting, and says that no LVS verdict
was reached. With `--format json`, read the diagnostic in `error.message`.
On POSIX, terminating the CLI also terminates its worker and any deadline preflight.
Python callers can opt into the same supervision with `run_lvs(..., supervise=True)`.

Setting `options.anchor_top_level_pins: false` allows a topology-only
comparison. It can report a match when two top-level pin names are swapped.
The `klayout` engine supports anchoring natively and `klayout-runset`
through its comparison wrapper (issue #11984, "Top-level pin anchoring under
a runset" above; `false` or omitted there is the foundry compare alone). As
with `request.hints`, asking the netgen engine for the stronger comparison is
a request error (exit 1).

**One-device cells (issue #4513).** The same limit applies to a small
`plain-element`/`subckt-call` cell, not only to a macro bus. When every net
is a top-level pin and the connectivity has a pin-relabelling automorphism —
e.g. one PMOS with gate `B`, drain `A`, source and bulk `C` — a reference with
two pin nets exchanged (`gate=A`, `drain=B`) still compares as `match`, and
`net_correspondence` pairs differently named nets. A "swap two nets" negative
control on such a cell is therefore invisible by default. Set
`options.anchor_top_level_pins: true`: the swap is then reported as `mismatch`
with `hints.rejected` entries carrying `details.anchored_top_level_pin`.
(Exchanging gate and source is already a mismatch, because the bulk tie breaks
that symmetry.)

**An open top-level pin (issue #9194).** Anchoring is off by default on every
form but `gate-level-verilog`, and without it `NetlistComparer` does not
notice a top-level pin whose layout net touches nothing: a cut in the pin's
top-level wire leaves a labelled stub, the reference's same-named pin net
pairs with the other fragment, and the rest of the circuit still matches, so
the run used to report `match`. `klt lvs` therefore reports that itself after
the compare, whatever this option is set to: one [`pin.open`](#pinopen-a-top-level-pin-is-open-on-the-layout-side-while-its-reference-pin-is-wired)
error per top-level pin name both sides declare whose layout net touches no
device terminal and no subcircuit pin while the reference pin's net is wired
(`"engine": "klayout"` only), which makes the run `mismatch`. A pin open on
both sides stays a `match`. With anchoring on, the comparer refuses that
pin's anchor as well: the `pin.open` entry is still reported, and the
[`hints.rejected`](#hintsrejected-a-declared-hintssame_nets-pairing-the-comparer-refused)
entry beside it carries `details.pin_open: true` and a `description` naming
the open pin as the reason the pairing failed — not a permuted bus, and
with no advice to switch anchoring off (issue #9928).

**What it does not reach.** Anchoring is licensed by a pin name present on
both sides, so it constrains exactly the nets that are top-level pins. An
**interior** node stays topology-only — including a bit tied to a Verilog
constant (`1'b0`/`1'b1`, converted as the `__CONST0__`/`__CONST1__` nets):
two such tie bits on one black-box macro remain interchangeable and swapping
them still compares clean. Anchoring through the *macro's own* pins would not
reach it either. Issue #2704's spike
([design note](../design/lvs-paired-instance-anchoring-spike.md)) measured
that the comparer already pairs a black-box master's pins by name and already
pairs the parent nets reached through each paired instance, so such an anchor
only restates the comparer's own pairing. The swap is visible only through
what each layout tie node *means*. Today the caller can declare that with
`hints.same_nets` (for example `[["LO", "__CONST0__"], ["HI", "__CONST1__"]]`,
using the layout's own tie-node names), and a swap then reports `mismatch`.
Issue #3014 ships the first-class form of that declaration,
[`hints.constant_nets`](#hintsconstant_nets-explicit-constant-net-binding-issue-3014),
which is strictly opt-in: nothing is inferred, because a reference constant's
layout counterpart (a rail, a tie-cell output, or a bare node) is not
established by construction. Likewise, a pin name present
on only one side is never an error and is simply not anchored (the layout's
`VPWR`/`VGND` rails against a signal-only `gate-level-verilog` reference are
the routine example), and a name declared by more than one pin on the same
circuit is skipped rather than guessed at.

**Repeated-label pin families (issue #4798).** Several units whose pins carry
one label are written by the extractor as `PAD`, `PAD$1`, ...; which `$k` sits
on which unit follows extractor order and can change after an unrelated edit.
Such a `BASE`/`BASE$k` family is never name-anchored (a lone `X$1` with no
`X` sibling is not a family). Separately, KLayout's comparer uses same-named
nets as tie-break hints on symmetric designs and does not backtrack, so a
swapped `$k` pairing can report false `device.unmatched` even with anchoring
off. When the first compare mismatches and a family exists, `klt lvs` runs
**one** more compare with the family nets renamed to neutral unique names on
both sides (topology only). Only a real `match` there is reported, with a
`severity: "warning"` `topology.top_level_pins_anchored` entry whose `details`
gain the additive key `repeated_label_pin_families` (skipped families are
listed under `skipped_repeated_label_pins` when anchoring ran). If the retry
also mismatches, the first-pass result is reported unchanged.

**Anonymous net names (issue #10604).** Nets no label reached are spelled `$1`,
`$2`, ... in extraction order and cause the same false mismatch. When such a
name occurs on both sides and the compares so far did not match, `klt lvs`
runs one more compare with every anonymous net of every circuit renamed as
well, and discloses a match as
[`topology.anonymous_net_names_ignored`](#topologyanonymous_net_names_ignored-anonymous-net-numbers-did-not-decide-the-match).
The retry for repeated labels comes first and leaves anonymous names in place,
because equal numbers are usually right and make a large compare much faster.
The retry that renames anonymous nets has a time limit even when
`options.compare_timeout_s` is not set (see that section). A retry that
reaches no verdict is disclosed as
[`compare.retry_inconclusive`](#compareretry_inconclusive-the-second-compare-reached-no-verdict).

Every run that anchors at least one pin discloses it as a single
`severity: "warning"`
[`topology.top_level_pins_anchored`](#topologytop_level_pins_anchored-top-level-pin-names-were-used-as-compare-anchors)
entry, so a `"match"` that rests on name-anchored boundary pins is never
silently indistinguishable from one reached by topology alone.

**Reading the outcome from the report (issue #8197).** `options.anchor_top_level_pins`
in the response is the *request* echo — `null` when the option was omitted — so that a
committed report round-trips back into the request it came from on `--check --rerun`; it
cannot answer "did anchoring run?". The top-level **`top_level_pin_anchoring`** block
does, from a named field rather than from `mismatches[]`:

```json
"top_level_pin_anchoring": {"enabled": true, "anchored_pin_count": 5}
```

- `enabled` — the effective setting: your boolean, else the form-dependent default
  above (`true` for a `gate-level-verilog` reference that omitted the option). Always
  `false` on `"engine": "netgen"`, which has no anchoring to apply.
- `anchored_pin_count` — how many top-level pin names were asserted as anchors for the
  reported compare: the same number as the disclosure entry's `details.pin_count`, and
  `0` when `enabled` is `true` but no pin name is declared on both sides (a boolean
  alone could not tell that from a run that anchored).

Gate a sign-off check on `top_level_pin_anchoring.enabled == true` (and, if you know the
interface, on `anchored_pin_count`), not on the presence or shape of the informational
entry. The entry itself is unchanged, and `--check --rerun` does not report drift for a
report committed before the block existed. On `"engine": "klayout-runset"`
the block is present since #11984 (`enabled` is the option as given, `false`
when omitted; a report committed before it carries none and reruns without
drift).

### Derived net anchors (issue #9146)

`options.anchor_top_level_pins` pins the boundary down by pin name. A
regular array needs more: its internal nets are interchangeable in large
groups, and `NetlistComparer` cannot break the symmetry. `hints.same_nets`
can, but an unnamed layout net is addressable only by the `$<cluster id>`
expanded name *its own* extraction assigns, so a reusable request cannot
state the pair before the run. Set `options.derive_net_anchors: true` to
derive the anchors inside the compare instead, from the two prepared top
circuits that are both in memory there — after reference flattening, with no
prior layout, cluster id, intermediate SPICE or second extraction.

**Method** (`connectivity_refinement`). Each circuit becomes a graph whose
vertices are its nets, its devices and its subcircuit instances. A net
starts in a class given by the top-level pin names it carries that the other
side declares too (a repeated-label family such as `PAD`/`PAD$1` is not a
seed; nor is a name two pins share). Every device vertex carries its device
class, every instance its circuit name. Both graphs are then refined
together: each round re-classes a vertex by its current class and by its
edges' sorted `(role, neighbour class)` list, until no class splits further.
A role is a terminal name — source and drain of a MOS transistor share one,
as do both terminals of a two-terminal passive, the exchanges
`NetlistComparer` makes itself — or a subcircuit pin name, with an
`hints.equivalent_pins` group sharing one. Two terminals of one device on the
same net are two edges.

A net is a vertex by identity, not by name (issue #12048). An inline
extraction names a net after every drawn label that reaches it, in-cell labels
included, so many nets can share one name, such as the `A,Y` between placed
standard cells; a `layout.netlist` compare reads the suffixed names the SPICE
writer gave them (`A|Y`, `A|Y$1`, ...). Both shapes derive the same anchors,
and on the inline one `derived_net_anchors.pairs` can repeat a layout name.

**What gets asserted.** A final class holding exactly one net on each side is
asserted with `NetlistComparer.same_nets(..., must_match=True)`. A class
holding several nets on either side is a symmetry the refinement cannot
break and is left to KLayout; so is a class holding nets on one side only.
The anchors are applied after `hints.same_nets`, `hints.constant_nets` and
the top-level pin anchors and skip any pair whose endpoint one of them
already pairs: the caller's declaration stays the authority on its nets. The
skip is by net, not by name: a `hints.same_nets` position selector occupies
the one net it picks, and other nets sharing that name stay eligible.
KLayout still decides `status`. A derived pair the comparer refuses is
reported as `hints.rejected` with `details.derived_net_anchor` naming the
method (see "`hints.rejected`" below). A fresh request never needs an intact
extraction to name its pairs.

**Tear tolerance (issue #9179).** The refinement is global, and without a
rule a defect costs far more than its own neighbourhood. A cut wire leaves
its fragments in classes the other side lacks, every vertex next to them
differs the next round, and on a circuit whose supply nets touch every cell
the difference reaches every class within a few rounds. So in each round a
class holding different numbers of vertices on the two sides — a one-sided
class, or one a defect has left unequal — contributes no edge to its
neighbours' signatures. Its own vertices are still re-classed on their own
edges. The tear then stays local: the cut wire's pieces, what they touch and
whatever only they could tell apart lose their anchors, and everything else
keeps its pair. Two circuits that refine alike give every class the same
count on both sides, so the rule never fires on an intact layout and the
pairs and `rounds` are the ones it derives without the rule.

What the tear leaves unasserted is KLayout's to decide, and its verdict
there is its own. On the GF180 256×32 SRAM the rule keeps 1,862 of the
1,863 pairs a cut `CLK` wire used to withdraw, and the compare finishes in
seconds; the pair it drops is the cut wire's own. The run is `mismatch`
(exit 3) with one error,
[`pin.open`](#pinopen-a-top-level-pin-is-open-on-the-layout-side-while-its-reference-pin-is-wired)
naming `CLK`: the finding `kdb.NetlistComparer` does not raise itself for
a top-level pin on a layout net that touches nothing (issue #9194). See
"A large array from GDS" below.

**Reading the outcome from the report.** A run with the option on carries a
top-level `derived_net_anchors` block:

```json
"derived_net_anchors": {
  "enabled": true,
  "method": "connectivity_refinement",
  "pairs": [["$1", "WIRE"], ["IN", "IN"], ["OUT", "OUT"]],
  "pair_count": 3,
  "skipped_occupied_count": 0,
  "ambiguous_class_count": 0,
  "unmatched_class_count": 0,
  "rounds": 2
}
```

- `pairs` — every asserted `[layout_net, reference_net]` pair of the compare
  pass that supplied the verdict, sorted by reference net name, by resolved
  net name (an unnamed layout net by its `$<cluster id>` expanded name). It
  is the automatic counterpart of `same_nets_applied`, which stays the
  caller's own declarations; the two never share an endpoint.
- `skipped_occupied_count` — unique pairs skipped because a declaration,
  binding or pin anchor already named one of their endpoints.
- `ambiguous_class_count` / `unmatched_class_count` — the net classes left
  to KLayout: several nets on at least one side, and nets on one side only.
- `rounds` — refinement rounds run before no class split further.

A run that asserted at least one pair adds a single `severity: "warning"`
[`topology.net_anchors_derived`](#topologynet_anchors_derived-net-pairs-were-derived-from-connectivity)
entry with the same counts and the first 20 pairs (`pairs_truncated: true`
when it truncated), so a `"match"` resting on derived anchors is
distinguishable from one reached by topology alone. The warning never
changes `status`.

Both the block and the `options.derive_net_anchors: true` echo are present
only when the option was on, so a request without it is byte-identical.
`--check --rerun` replays the opt-in, never the pairs — they name nets of
one extraction — so the rerun derives its own; a report committed before
either field existed is not reported as drift.

**Budget (issue #9163).** With `options.compare_timeout_s` set, the
refinement runs under that budget, and the compare that follows gets what is
left of it. The budget is per compare pass — the first pass, each
`parameter_tolerance` re-pass and the repeated-label retry each start with a
fresh `compare_timeout_s` for their own derivation plus compare. Applying
hints, constant bindings and pin anchors, counting nets and devices, and
renaming nets for the retry all happen outside the budget. The refinement
checks the deadline after each graph build, at the start of each round,
before and after collecting candidate pairs, and when the derivation returns. A phase runs to completion, so expiry can overrun
by up to the longest unchecked phase, such as a graph build, a refinement
round, pair collection, or sorting and asserting pairs.

If refinement exhausts the budget, the pass reports `compare.timeout` and
`status: "inconclusive"` (exit 4) without launching a compare. An expiry
observed inside the refinement leaves `derived_net_anchors` absent. If the
deadline is reached when the derivation returns, the report includes its
completed result, even when all candidate pairs were skipped and
`pair_count` is zero. In the repeated-label retry, which only runs after a
first-pass `mismatch`, that expiry keeps the first pass's `status:
"mismatch"` (exit 3) with no `compare.timeout` entry, as a retry compare that
ran out of time does; both add a `compare.retry_inconclusive` warning. A compare that runs out of what is left reports
`timeout_s` as the requested budget and an `elapsed_s` covering derivation and
compare time. Without `derive_net_anchors`, or with `compare_timeout_s` unset,
nothing changes, except that a retry which renames anonymous nets has a
default limit, and its refinement counts against that.

## Netlist form: the schematic-equivalent, plain-element form

A reference netlist's `.include`/`.inc` lines are read as written, with one
convenience (issue #4605): an *unquoted* path is rewritten to a single-quoted
absolute path before reading (a relative path resolves against the reference
file's directory), because KLayout's SPICE reader would otherwise truncate it
at a `-`. Already-quoted paths are untouched and the file on disk is never
modified. Under `reference.form: "subckt-call"` a quoted *relative* path is
resolved against the reference's directory too and keeps its quotes (issue
#9313): that reference is converted and read back from a scratch file, from
which KLayout would otherwise resolve it against the temp directory. For that
form the directory is the one the reference file *resolves to* (symlinks
followed, as KLayout does reading a reference in place), so a symlinked
reference, or one under a symlinked directory, reads its includes -- quoted or
not -- from the real location; every other form resolves against the directory
of the path as given. An absolute or `~`-relative quoted path, and a quoted URI
the reader opens itself (`file:///...`, `data:...`, `http:...`, `pipe:...`), is
left as written. Every file the reference's `.include`/`.inc` lines reach is
pinned in the report as `environment.reference_netlist_closure` (issue #9551)
and re-hashed by `klt lvs --check`, so an edit inside an included reference
file can no longer flip the verdict while a committed report keeps checking
`match`. With a deck, the KLayout engine follows nested `.include` and
`.inc` directives in both the layout and reference netlists when resolving
drawn-resistor and MoM-capacitor X cards. A matching `.SUBCKT` definition
takes precedence over device recovery. An X card with no matching definition
still recovers as a device of its deck class. A corner-selected
`.lib '<file>' <section>` line is followed the same way (issue #6705): only
the named section's definitions count (the selector matches its declaration
case-insensitively), while a colliding definition in another section or
outside every section does not take precedence, so such an X card stays
recoverable. The simulation-form and unresolved-call diagnostics scan the
top-level text.

The `reference.form: "subckt-call"` **conversion** is not so limited: it
runs over the include closure too (issue #9542). Every file the reference's
`.include`/`.inc` lines reach, recursively, is converted like the top-level
text, so a device card in an included file — a top netlist plus the block
netlists beside it, the shape a hierarchical xschem flow produces — becomes a
plain-element device instead of a `reference.unresolved_subckt_call` entry,
and the compare comes out as it would for one flat reference. A file the
conversion changes is read back from a copy in a scratch directory, removed
once the read is done, and each `.include` that named it is pointed at that
copy; a file the conversion leaves unchanged is read in place, as before. No
file on disk is modified: `environment.reference_sha256` still hashes the
top-level reference file alone, and it is `environment.reference_netlist_closure`
(issue #9551) that pins every file of the closure -- by its bytes on disk,
never a scratch copy -- so `klt lvs --check` does see a change inside an
included file. Inside a copy, a relative `.include`/`.inc` path or
`.lib '<file>' <section>` file is made absolute against the file's real
directory so that it resolves from the scratch directory; the content of a
`.lib` section is not converted. An included file the converter refuses — a
device-like `X` card naming a subcircuit no table knows, for instance — is
read as written and named in a `klt: warning:` line on stderr: its device
cards keep the `reference.unresolved_subckt_call` errors they produced before
the issue, so a netlist that compared before is not broken by a card in a
file beside the reference. A `.option scale` is the one thing read from the
whole closure ("A declared `.option scale` is honoured" below). The
`klayout-runset` engine converts the top-level file only.

Analysis cards a schematic export carries (`.op`, `.temp`, `.tran`, `.save`,
`.ic`, `.meas`) are ignored by KLayout's SPICE reader, which prints
`Warning: Control statement ignored: <card> in <file>, line <n>` for each.
(`.option` and `.options` are no longer among them: KLayout 0.30.14 reads those
cards and applies a `scale=` on them; the abbreviation `.opt` is still ignored.) The
reader writes that line to file descriptor 1, outside Python's `sys.stdout`, so
`klt lvs` forwards it to **stderr** for the duration of every netlist read
(issue #9083): under `--format json` stdout stays one JSON document, and the
diagnostic is not dropped. The same covers the reader's `Warning: Line
ignored...` for malformed input; when the run then fails, the forwarded line
precedes the JSON error envelope on stderr (see
[`docs/json-contract.md`](../json-contract.md)'s "Error shape").

The reference (and any pre-extracted layout) netlist must use the same
**schematic-equivalent** device form `klt extract` writes: a plain element
line whose leading letter names the device class and whose parameters are
geometric literals —

```
M1 d g s b nfet L=0.15U W=0.65U
```

— **not** a SPICE simulation deck's subcircuit-call form for a PDK whose
models are subcircuits (`XM1 d g s b sky130_fd_pr__nfet_01v8 L=... W=...`).
Real open-PDK schematic flows (xschem/ngspice against sky130 or gf180mcu) emit
that simulation form, because both PDKs ship their primitive MOS device as a
`.subckt` rather than a built-in model.

### Detection (default): a specific error, not a silent cascade

Handing `NetlistSpiceReader` the subcircuit-call form directly would not
error — it reads the call as an instance of an undefined subcircuit, the
circuit collapses toward a single merged net, and the compare reports a
confusing `net.merged`/`topology` mismatch that reads like a layout bug but is
actually a netlist-form mismatch. `klt lvs` guards against this: when a
reference netlist (in the default `plain-element` form) instantiates a
**curated PDK device subcircuit** (e.g. `sky130_fd_pr__nfet_01v8`,
`nfet_03v3`) via an *undefined* `X` card, the run fails with a specific,
actionable error naming the form mismatch instead of producing the misleading
cascade.

The same guard applies to a pre-extracted `layout.netlist` (issue #2972): a
netlist written by `klt extract --pdk` carries PDK-bound `X` cards (e.g.
`X$1 d g s b nfet_06v0 L=0.6U W=0.82U`) and is rejected with a layout-specific
form-mismatch error naming the offending MOS subcircuits. By default
there is no conversion: re-extract the layout without `--pdk` to get the
plain-element form, or, for a netlist written by another extractor (Magic's,
say) that has no GDS to re-extract, opt in with `layout.form` below. `X` cards naming a deck's custom device classes (MoM
capacitors, drawn resistors), non-MOS devices and subcircuits the file itself
defines are not flagged (only a curated MOS subcircuit call is).

### Conversion (opt-in): `layout.form = "subckt-call"` (issue #8306)

`layout.form` accepts `"plain-element"` (today's behaviour, the refusal above
for simulation-form input) and `"subckt-call"`, which converts a pre-extracted
`layout.netlist` with the same converter as `reference.form: "subckt-call"`
(`layout.deck`, `layout.device_map` and `layout.deck_options` as for
`reference.*`). Any other value is an error naming the two allowed ones.
`layout.form` is for `layout.netlist` only: with `layout.file` (inline
extraction, which never writes the simulation form) it is an error. Without
`layout.deck`, bare micrometre geometry (Magic's `w=0.87 l=2.89`) has no unit
convention and the conversion fails saying so. The conversion is echoed as
`layout_conversion` (`form`/`deck`/`device_map`/`deck_options`) and replayed by
`--check --rerun`; a report without it replays as before.

What is compared for a converted resistor/capacitor card: the same as on the
reference side (issue #1907). The conversion has no sheet-resistance or
capacitance-per-area data, so the card's value is the literal `0` placeholder,
and `klt lvs` excludes that one parameter from the compare — on both sides —
when every layout instance of the class reads `0`, disclosing it as a
`severity: "warning"`, `side: "layout"` `device.placeholder_value` entry
(issue #9361; see "`device.placeholder_value`" below). Before that, a
Magic-style resistor call compared against a schematic's ideal `R1 a b 300k`
card reported `device.property` on `r` for every paired instance, with the
drawn `l_um`/`w_um` beside it. With `R` out, nothing else stands between the
two: a resistor's `L`/`W` are secondary, never compared by default, so that
request reaches `match` as it stands. The drawn geometry stays the caller's
call — name `L`/`W` in `options.compare_parameters` to compare them against
the ideal card's `0`, or scope the class to topology only with
`options.compare_parameters: {"<class>": []}`.

What is compared for a converted MOS card: the four terminals (D G S B), the
device class (`nfet`/`pfet`; sky130's `sky130_fd_pr__pfet_01v8_hvt` is a
curated model since #8306 and maps to `pfet`, so a high-Vt PMOS is not told
from a regular one: `options.compare_mos_flavour` needs inline extraction) and
`L`/`W`. `AS`/`AD`/`PS`/`PD` are dropped by the converter on **both** sides
(a converted reference and a converted layout alike), reported per class in
`device_parameter_coverage[].not_compared`, never kept on one side only. On the
pinned AES case (997 NFETs, 997 hvt PFETs) the junction parameters are not the
cause of the earlier 4,564 errors: see below.

**Netgen source-reading route (`engine: "netgen"`).** When `layout.form` is
`"subckt-call"`, `reference.form` is `"gate-level-verilog"` and `engine` is
`"netgen"` with none of KLayout-side flattening (`flatten_layout` /
`flatten_reference`), device combining (`combine_devices` /
`combine_devices_per_circuit`) or stack normalisation (`normalize_stacks`)
enabled and at least one cell library read, `klt lvs` hands native Netgen the
original `layout.netlist`, every SPICE/CDL cell library resolved by
`reference.library` / `reference.pin_order_files` in declared order, and the
original `reference.netlist` Verilog (`netgen -batch source <run.tcl>`,
hierarchical comparison on both sides, no `-blackbox` flag), rather than
KLayout's pin-only stub conversion. Setting any of those options falls back
to the KLayout-serialized SPICE inputs so those in-memory transforms take
effect. Every `provenance.pin_order_sources` entry records the raw 64-hex
`sha256` of the library file read, and `klt lvs --check` verifies those
digests alongside the layout, reference and deck hashes: intact → `match`
(exit 0), edited library → `drifted` (exit 3) naming the changed library in
`checks[].file`, missing or unresolvable library → `unverifiable` (exit 4),
restored → `match` (exit 0); reports written before the `sha256` key existed
replay unchanged under `--check`, and `--check --rerun` replays them on the
serialized-SPICE route that wrote them (the two routes can disagree on the
verdict: KLayout's pin-only stubs report a clean buffer as a `mismatch`, so
the source route would show the build's improvement as drift).

Netgen follows a library's own `.include` / `.inc` directives, so the library's
digest alone does not pin what it compared. An entry whose library includes
other files therefore also carries `includes`: one record per file Netgen reads
through them, nested ones too, found by the rules Netgen reads them with, not
the off-host staging rules of `klt sim`. The target is the first token after
the directive (quotes are dropped; a `$` or `;` comment after it and a `+`
continuation line change nothing), a relative target resolves from the
including file's directory, and `$VAR` and `~` are not expanded. A readable
file is recorded with its path and SHA-256 digest. Even with `portable_paths`
omitted or false, a file under the resolved PDK root uses `"$PDK_ROOT/<relative>"`.
Files elsewhere in the checkout that Git does not ignore use
`{"path": "<repo-relative>", "scope": "repo"}`. Git-ignored and external
files outside the PDK keep their absolute paths.
`--check` names an edited include in `checks[].file` and reports `drifted`
(exit 3). Deleting the include gives `unverifiable` (exit 4), and restoring
its original bytes gives `match` (exit 0).

Each include is recorded on its own, so one that cannot be pinned is never
silent and never hides a readable sibling: it is recorded
`{"target", "sha256": null, "unhashed_reason"}` with reason `env_var` (a `$VAR`
target with no file at its literal path), `not_found` or `unreadable`.
`--check` lists it under `skipped`, leaving `status` to the checks that did
run. `.inc` is pinned although Netgen
1.5.133 ignores it, so a build that follows it never reads an unpinned file;
`.lib <file> <section>` is not followed by Netgen and not recorded. A library
that includes nothing keeps its entry shape.

Netgen reads those original files, so the in-memory preparation of the
gate-level path never reaches it: `klt lvs` neither applies nor discloses
`topology.power_only_pruned` or `topology.reference_port_alias_joined` on this
route. A power-only filler instance present on the layout alone is compared,
and Netgen's own `device.unmatched` reports it; handle filler or tap cells with
`options.netgen_setup` as native Netgen does (e.g. `ignore class`). A route
that does hand Netgen the transformed netlists (the serialized-SPICE fallback
above) keeps those disclosures.

**Measured on LibreLane `netgen.lvs/001-success-top-level-pins`** (pin
`b221000b404735ce46c2ad7665c5561e832f4a1e`, the two Verilog modules joined,
five pin-order libraries, `layout.form: "subckt-call"`, `layout.deck:
"sky130"`, `reference.form: "gate-level-verilog"`). Native Netgen 1.5.316: 0
errors clean, 1 error with the A input of `X_19987_` changed from `_05409_` to
`VGND`.

| Engine | Input | Exit | Verdict | Wall |
| --- | --- | ---: | --- | ---: |
| netgen (1.5.316, LibreLane sky130A setup) | clean | 0 | match, 0 errors | 23.1 s |
| netgen (1.5.316, same setup) | fault (`X_19987_` A → `VGND`) | 3 | mismatch, 1 `net.unmatched` | 20.4 s |
| klayout (0.30.13, default options) | clean | 3 | mismatch, 4,564 errors | 12.5 s |
| klayout (0.30.13, default options) | fault (`X_19987_` A → `VGND`) | 3 | mismatch, 4,564 errors | 12.3 s |

**Netgen matches the clean AES layout and catches the one-wire fault; KLayout
does not.** With the LibreLane sky130A setup (`MAGIC_EXT_USE_GDS=1`, sourcing
`sky130A_setup.tcl` and equating Magic's `ZI_`-prefixed subcircuits to their
unprefixed cell classes), `engine: "netgen"` reads the cell libraries' real
transistor bodies and matches the unmodified AES core in 23.1 s (exit 0),
catches the grounded `X_19987_` buffer input as 1 `net.unmatched` in 20.4 s
(exit 3), and catches doubling `X0`'s width in `sky130_fd_sc_hd__buf_1` as 2
`device.property` errors (exit 3) — and fast `klt lvs --check` flags that
library edit as `drifted` (exit 3) without re-running Netgen. On `engine:
"klayout"`, the layout converts completely (997 NFET + 997 PFET devices, no
model unresolved), while the planar `gate-level-verilog` conversion writes each
library cell as a pin-only stub (no devices) against Magic's real standard-cell
transistors, so clean and faulted netlists both report 4,564 errors
(`device.unmatched`: 1,064, `hints.rejected`: 522, `net.unmatched`: 1,599,
`pin.unmatched`: 1,300, `topology`: 79; flattening both sides leaves 302,114
layout devices against none, and replacing the layout's `sky130_fd_pr__*` cards
with nothing in a scratch copy matches in 8 s, ruling out class naming and the
dropped junction parameters). KLayout parity requires expanding planar
standard-cell library bodies into the reference.

The mirror image — a plain-element reference whose `M` cards carry the PDK's
own MOS **model** names (`M1 d g s b sg13_lv_nmos L=... W=...`, the form a
simulation netlist for the same cell uses) compared against a curated-deck
extraction, which names its MOS classes `nfet`/`pfet` — is guarded too (issue
#5676): the two class-name sets are disjoint, so the compare would pair
nothing and report every device and net unmatched. When `reference.deck`
resolves and at least one reference device class is one of that deck's
simulation model names whose mapped class the layout side registers (and the
reference does not itself also use), the run fails with a specific error
naming the offending reference classes, the layout classes they map to, and
the fix — set `reference.form: "subckt-call"`, which rewrites `M`-card model
tokens to the deck's device classes even when the reference contains no `X`
cards at all.

An undefined `X` card naming anything **else** — a PDK device with no curated
binding yet (e.g. sg13g2's `npn13G2`), or a typo'd/missing subcircuit — is not
a form mismatch this guard can name, but it is no longer silent either (issue
#2952): each such instance is reported as a `reference.unresolved_subckt_call`
error and forces `status: "mismatch"`, under every `reference.form` except
`gate-level-verilog` (see that category below).

### Conversion (opt-in): `reference.form = "subckt-call"`

To convert the simulation form automatically, set the reference's `form` to
`"subckt-call"`:

```json
{
  "layout":    { "file": "block.gds", "deck": "sky130" },
  "reference": { "netlist": "block.sim.spice", "form": "subckt-call" }
}
```

With `reference.deck` set, plain `M` cards that name the deck's simulation
model (e.g. sg13g2's `MX1 y a vss vss sg13_lv_nmos w=.. l=..`) are also mapped:
the model token is rewritten to the deck's device class (`nfet`/`pfet`), so a
PDK-shipped CDL reference compares like its `X`-call form. An `M` card naming
any other model passes through unchanged (issue #3882).

Likewise, a foundry-style `R` card with no value token, such as
`R_RCG NC GND_VCO GND_VCO ppolyf_u_3k W=1.0u L=5.6u`, is rewritten when its
model names one of the deck's resistor classes: the value token is inserted
(the `0` placeholder, or the deck-computed value for classes listed in
`resistor_value_classes`) and `W`/`L` carry across, exactly like the `X`-call
resistor route. Cards with a value token, or naming any other model, pass
through unchanged, and without `reference.deck` nothing is rewritten. Under
`form: "plain-element"` such a card fails to parse, and the error names
`form: "subckt-call"` plus `deck` as the fix (issue #4670).

The model token may also be the class's foundry model name. sky130's drawn
metal resistors (`res_generic_m1`..`m5`) have no `.subckt`, so a schematic
netlist instantiates one as a primitive `R` card carrying the PDK's `.model`
name: `R1 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000 m=1`. That card now
rewrites to `R1 a b 0 res_generic_m1 L=1000U W=0.14U`, exactly as the bare
class name does (issue #9293). The `sky130_fd_pr__` prefix is read off the
deck's own resistor bindings, never configured, so a deck whose bindings are
the class names themselves (gf180mcu, sg13g2) accepts no other spelling. When
`options.compare_parameters` names `R` for the class, the value is
`rsh · L / W` from the class's sheet resistance instead of the placeholder,
the same figure `klt extract` writes for the drawn resistor. A bare `0` in the
fourth slot, `R1 a b 0 sky130_fd_pr__res_generic_m1 W=1 L=6`, is the explicit
value zero on a class with no bulk terminal (the metal resistors above, and
sg13g2's `res_metal1`/`res_metal2`): the card is already valued and is read
two-terminal, as written. A *valued* card under that model name — what `klt
extract --deck sky130 --pdk` writes for a marked metal resistor, `R$1 RA RB
0.72 sky130_fd_pr__res_generic_m1 L=6 W=1` (issue #10380) — is likewise read
as `res_generic_m1`, on the layout side and the reference side alike, so a
`--pdk` layout netlist reaches `match` against a reference that spells the
device either way, valueless or valued; `options.compare_parameters` then
compares `R`/`L`/`W` as for any other resistor. That card's bare `L=6 W=1`
is micrometres, the unit the model's own library sets with `.option
scale=1.0u` (issue #10429): under the model name a literal with no unit
suffix and no exponent reads as micrometres, and a suffixed or exponent one
as absolute SI, so `L=6 W=1`, `L=6U W=1U` and `L=6e-6 W=1e-6` are all the
6 µm × 1 µm bar and compare equal on `R`, `L` and `W`. An unquoted semicolon ends
the card, so assignments in its trailing comment have no effect.

KLayout uses the evaluated SI value of an expression. In a hand-written
reference, `L=6 * 1e-6` and `L=6*1e-6` both mean six micrometres.
Braced and quoted expressions such as `L={6}` and `L='6'` each mean six
metres. In `L=6 W={L}`, KLayout evaluates
the expression before the model's bare-literal conversion, giving a length
of 6 µm and a width of six metres. Use `L=6U W={L}` for a 6 µm square.
A netlist with a non-unit `.option scale` uses that scale for both dimensions.
KLayout reports the same scale for `.option scale=1` and an omitted directive,
so both use the model's bare-micrometre rule. To specify six metres under a
unit scale, write `L=6e0`.

The rule applies on a side that names `deck`. Under the bare class token
(`res_generic_m1`, the card `klt extract` writes without `--pdk`) a bare
number stays SI metres. On a class that a `.subckt` can
give a bulk pin (`res_high_po`, every gf180mcu class) the same `0` is a
grounded bulk node and the card is rewritten with three terminals. If the
request already carries `form: "subckt-call"` and `deck` and a valueless card
still fails to parse, the error names the model of the card KLayout rejected,
located by the line the reader reports, and says it is not covered by the
rewrite, rather than recommending settings the request already has. A card
the rewrite already fixed is never named.

A foundry-style `C` card with no value token, such as
`C_X1 n1 n2 cap_nmos_03v3 W=50u L=50u M=2`, is read the same way (issue
#4729): when its model names one of the deck's curated capacitor classes it is
routed through the `X`-call capacitor conversion, so `M=2` expands to two
parallel devices exactly as for `X_X1 ...`. A model naming one of the deck's
read-side subcircuit aliases (gf180mcu's `fF` MiM spellings, issue #7031) is
routed the same way. Valued `C` cards and other models
pass through unchanged.

Device subcircuit names resolve through the same curated table `klt extract
--pdk` uses (`klayout_tools.pdk_models`), so the common case needs no map.
When a device name is not one of the curated devices, supply it explicitly:

- `reference.deck` — `"sky130"` / `"gf180mcu"` / `"sg13g2"` /
  `"sg13cmos5l"`, selects that deck's device map (and validates names
  against it). Its coverage is not a hand-maintained MOS list: every
  resistor and capacitor class the named deck's own `ExtractionDeck`
  declares is resolvable, so a deck recognises the same devices on this
  reference side that it recognises for extraction (issue #1464 — see
  "Per-deck coverage" below). Adding a new PDK family's device map
  (`_MOS_MODEL_TABLE` in `klayout_tools.pdk_models`, plus the family
  declaration itself — `KNOWN_PDK_FAMILIES`/`PDK_VARIANT_FAMILY_ALIASES` in
  `klayout_tools.pdk_families`) is covered in
  [`../guides/pdk-family-port-checklist.md`](../guides/pdk-family-port-checklist.md).
- `reference.device_map` — an explicit `{ "<subckt-name>": <override> }`
  override, merged on top of the deck's map, for a device subcircuit name
  the curated table does not cover. `<override>` is either a bare
  device-class string (`"nfet"`/`"pfet"`, always a 4-terminal MOS `l`/`w`
  binding — the original shape, unchanged) or an object naming an explicit
  non-MOS (or MOS) binding, e.g. `{ "kind": "resistor", "class":
  "res_generic_po" }` (issue #1271) — see the `reference.device_map` field
  description below for the full object shape.

The converter recognises four device families through that same curated
table, never a second, independent device-name mapping — MOS, resistor,
capacitor, and bipolar (issue #1130 extended the original, MOS-only #280
converter), plus sky130's junction diodes (issue #4319) and sg13g2's antenna diodes
(issue #5491) — both below. See `netlist_normalize.py`'s module docstring for the full
per-family rationale. It is deliberately narrow and loud (a wrong
parameter/unit mapping into a sign-off tool must never pass silently):

- **Detection.** An `X` card is a conversion candidate when its subcircuit
  name resolves in the curated table (any family, including bipolar — see
  below), *or*, for MOS/resistor/capacitor only, when it carries an
  `l`/`w`/`r_length`/`r_width`/`c_length`/`c_width`-style geometry parameter
  even though the name did not resolve (the original #280 MOS-only
  heuristic, now shared across those three families). Bipolar carries no
  distinguishing geometry parameter at all, so it is recognised **only** by
  a positive subcircuit-name match against the curated table — never by the
  geometry-parameter heuristic. Anything else (a genuine hierarchical
  subcircuit instance) passes through untouched. A device-like `X` card
  whose subcircuit name is not in the resolved device map is a hard error,
  never a silent pass-through.
- **Custom device classes pass through** (issue #2327). An `X` card naming
  one of `reference.deck`'s own *custom*
  (`kdb.GenericDeviceExtractor`-recognised) device classes, including
  IHP MoM and CMOS5L labelled MOS capacitors, is left
  untouched, `PARAMS:` separator and all, rather than converted or
  rejected: that family has no plain-element card form to convert *to*, and
  the round-tripped `X ... PARAMS:` card is already the shape `klt lvs`'s
  own reader reads as a real device ("Custom device classes round-tripped
  through an `X ... PARAMS:` card" below). So a single `form:
  "subckt-call"` request carries a mixed netlist — curated MOS/resistor
  cards converted, MoM-capacitor cards passed through — instead of failing
  on the MoM card. This needs `reference.deck`: the pass-through is keyed
  off that deck's own declared classes, never a global name list, so an
  unrecognised name is still the hard error above. (SPICE's `PARAMS:`
  keyword is read as the separator it is for *every* family, so a curated
  device call written `X... <name> PARAMS: L=... W=...` converts exactly
  like the same call written without it.)
- **MOS** converts to a plain `M` card. `L`/`W` are carried and converted to
  explicit micrometre-suffixed literals (`0.5u` → `L=0.5U`; SI metres
  `1.5e-6` → `W=1.5U`). A `.option scale` bare-micrometre convention is
  **not** inferred from the deck — emit explicit unit suffixes (see "Unit
  suffixes matter" below), or state the scale in the netlist itself with
  `.option scale=<s>`, which is honoured (see "A declared `.option scale` is
  honoured" below). Every other parameter is dropped: the parasitic-only
  `ad`/`as`/`pd`/`ps`/`nrd`/`nrs`/`sa`/`sb`/`sd` (which `klt extract` does
  not carry either) and any other model parameter. **A folded `nf>1` call
  is expanded, not rejected** (issue #1487): it converts to `nf` parallel
  unit-width plain `M` cards instead of one, named deterministically
  `<instance>_f0`, `<instance>_f1`, ... so device identity (and therefore
  LVS pairing) is stable across repeated conversions. `w` on the call site
  is the device's **total** (un-folded) width — the verified SPICE/BSIM
  convention (confirmed empirically against the installed sky130A ngspice
  model library: a diode-connected device measures the same drain current
  at `nf=1` and `nf=4` for the same `w`, and a quarter of that current at
  `w/4`) — so each expanded finger gets `w / nf`, matching the per-finger
  width a real drawn multi-finger layout extracts as. Pair this with
  `options.combine_devices` (see below) to reconcile the expanded fingers
  against a real layout's own folded fingers. `nf` must be a positive
  integer — a fractional or negative value is still a hard error, since
  there is no way to fold a fractional number of physical gate fingers.
- **Resistor and capacitor** convert to plain `R`/`C` cards the same way —
  their own length/width call-site parameters (`l`/`w` for sky130,
  `r_length`/`r_width` or `c_length`/`c_width` for gf180mcu) are carried
  onto explicit `L=`/`W=` (resistor) or a derived `A=`/`P=` plate
  area/perimeter (capacitor: `area = L*W`, `perimeter = 2*(L+W)` —
  elementary geometry, not a PDK-specific coefficient). Geometry is carried
  only when the call actually supplies it; the subcircuit's own default
  geometry applies otherwise. **The card's positional *value* token is a
  literal `0` placeholder** — `klt lvs` has no PDK sheet-resistance /
  capacitance-per-area table to compute a real resistance/capacitance from
  the call's geometry. That value is therefore excluded from the compare on
  both sides (otherwise it defeats `NetlistComparer`'s device pairing for the
  whole class, issue #1907) and disclosed as a `severity: "warning"`
  `device.placeholder_value` entry — see "`device.placeholder_value`" below.
  The class's `L`/`W` (resp. `A`/`P`) geometry is *also* outside the compare,
  since KLayout declares it secondary — so nothing about such a device is
  compared and the pairing rests on topology alone, disclosed as a companion
  `device.geometry_not_compared` entry (issue #2461).
- **Bipolar** converts to a plain `Q` card. It carries no length/width-style
  parameter at all (sky130's fixed-geometry `pnp_05v5` cells are selected
  purely by subcircuit name); its only real call-site parameter is an
  optional `mult`, carried onto the plain-element `Q` card's `NE`
  (KLayout's `DeviceClassBJT3Transistor` natively represents multiple
  parallel emitters via `NE`). **The emitter geometry the call site omits is
  stated anyway** (issue #2335): the curated cell name encodes it, so the
  converted card carries the nominal emitter area `AE=` and, for these
  square-emitter cells, the derived perimeter `PE=` (`side = sqrt(AE)`,
  `PE = 4 * side`) — e.g.

  ```
  XQ1 c b e sky130_fd_pr__pnp_05v5_W3p40L3p40 mult=1
  ```

  becomes `Q1 c b e pnp AE=11.56P PE=13.6U NE=1`, matching byte-for-byte the
  `AE=`/`PE=` the sky130 extraction deck itself writes for that cell. This
  matters because `AE` is one of `DeviceClassBJT3Transistor`'s two *primary*
  (compared) parameters — `AE` and `NE` — so a geometry-free reference card
  is a zero-vs-nonzero difference against the layout side's extracted `AE`,
  which cascades into `device.unmatched` on *every* bipolar (and cannot be
  rescued by `options.parameter_tolerance`, which is relative). With the
  geometry carried, the **default** full-parameter compare reaches `status:
  "match"` — no `options.compare_parameters` override needed. `AB`/`PB`/
  `AC`/`PC` are deliberately *not* emitted: they measure drawn
  base/collector geometry the fixed-geometry cell name does not encode, and
  they are *secondary* parameters — once the primary `AE`/`NE` agree the
  devices pair and the comparer never reports them. A **`device_map`
  bipolar** — a cell the curated table does not list, bound as
  `{"kind": "bipolar", "class": "bjt"}` — has no curated area to carry, so
  its card states no `AE=` and compares as `0` against the extracted
  emitter area (`device.property` on `ae`, cascading into
  `device.unmatched`). Reach `match` by either scoping
  `options.compare_parameters` for that class — the emitter area is then
  *not* verified, disclosed as `device.parameter_excluded` — or, when the
  emitter geometry is known, stating it on the entry (issue #8242):

  ```json
  {"pnp_05p00x05p00": {"kind": "bipolar", "class": "bjt", "emitter_area_um2": 25.0}}
  ```

  converts `xq1 c b e pnp_05p00x05p00` to `q1 c b e bjt AE=25P PE=20U`
  (`PE` derived for a square emitter; an optional `emitter_perimeter_um`,
  which requires `emitter_area_um2`, states a non-square emitter's), which
  matches a layout BJT with a 5 x 5 um emitter under the default
  full-parameter compare with no `compare_parameters` override. Without
  `emitter_area_um2` the entry converts exactly as before (no `AE=`), and
  both keys are refused on any other `kind`.
- `nf`/`m`/`mult`/`mf` > 1 on a resistor call, or `nf`/`mult` > 1 on a capacitor call (a multiplied device the
  curated plain-element form cannot represent) is **rejected** with a specific error naming the device —
  never silently dropped or misinterpreted. Flatten it (one device per
  drawn gate) in the schematic netlist first. A value below 1 (`m=0.5`) is
  not rejected and has no effect on the converted card, so it is reported as
  dropped (issue #10538, below). Two exceptions: bipolar's
  `mult` is carried onto `NE`, not rejected, since
  `DeviceClassBJT3Transistor` can represent multiple parallel emitters that
  way; MOS's own `nf` and `m` are *expanded*, not rejected (see above); and a
  capacitor's `m=N` (positive integer) becomes `N` parallel plain `C` cards named
  `<instance>_m0` ..., each with the per-copy `A`/`P` (issue #4318). A capacitor `mf` > 1 equal to `m` (the
  `MF=N m=N` schematic-exporter form) is the same multiplier, expanded once (not `mf*m`);
  `mf` > 1 with `m` absent or different is **rejected** with an error naming the `mf`/`m`
  combination and asking to drop one or make them equal (issue #4951).
  MOS `m=N` (positive integer) becomes `N` parallel plain `M` cards named
  `<instance>_m0` ... (`nf*m` cards named `<instance>_m0_f0` ... when
  combined with `nf`), total width `m*W`; pair with `options.combine_devices`
  to match an N-unit layout. MOS `mult` is ignored (it must still be
  numeric): in the sky130 model subckt it only feeds the mismatch-sigma
  expressions (`sqrt(l*w*mult)`), never the device card.

- **Every other instance parameter is dropped, and the report says so**
  (issue #10538). The plain-element form has nowhere to put a parameter the
  conversion does not map: gf180mcu's `par=2` on a MIM capacitor, `s=2` on a
  `ppolyf_u_1k` card (whose subcircuit computes its body length as
  `s*(r_length-2*r_dl)`), or a name no model defines. The compare runs as if
  the card did not state it, while a simulator reading the same card sees a
  different device. `reference_parameter_coverage` lists, per device class,
  the parameters the conversion read, the ones it ignores by a stated rule
  (a MOS card's `ad`/`as`/`pd`/`ps`/`nrd`/`nrs`/`sa`/`sb`/`sd` parasitic
  estimates and its non-unit `mult`, above) and the ones it dropped. Each class that
  dropped any gets one `reference.parameter_dropped` warning naming the
  parameters and the cards that state them, and
  `options.strict_reference_parameters: true` turns those warnings into
  errors that force `status: "mismatch"`. See
  "`reference.parameter_dropped`" below.

A reference netlist that *mixes* plain-element (`M`/`R`/`C`/`Q`) cards and
subckt-call `X` device cards converts correctly under `form:
"subckt-call"` — the plain-element cards pass through unchanged.

**Per-deck coverage** (issue #1464). What `reference.deck: "<deck>"` resolves
is the union of two sources:

| Source | Contributes | Example |
|---|---|---|
| Curated subcircuit-name tables in `klayout_tools.pdk_models` | Every MOS/resistor/capacitor/bipolar subcircuit name hand-verified against a real fetched PDK install, including the ones whose subcircuit name differs from the deck's device-class label | sky130's `sky130_fd_pr__cap_mim_m3_1` (class `sky130_fd_pr__model__cap_mim`), `sky130_fd_pr__pnp_05v5_W0p68L0p68` (class `pnp`), sg13g2's `cap_rfcmim` (class `rfcmim`, issue #1470) |
| The named deck's own `ExtractionDeck.resistors`/`.capacitors` | One assumed-identity binding per declared class — the class name taken as its own subcircuit name — but **only** for a family that has no curated table entry for that deck at all, and only useful where that identity assumption actually holds upstream | `sg13cmos5l`'s `rsil`/`rppd`/`rhigh` |

The second source exists so a deck cannot recognise a device for extraction
and then refuse to read that same device back here — the round-trip
asymmetry issue #1464 reported. A curated entry always wins over a derived
one, and a family the curated tables *do* cover is never extended by
derivation, so a class a curated entry deliberately omits (`sg13g2`'s
`res_metal1`/`res_metal2`, which the IHP PDK ships as a bare
model-reference `R` card rather than a subcircuit) is not fabricated.
Bipolar is never derived at all: it carries no geometry parameter to
cross-check a name against, so an assumed identity could silently rewrite a
genuine hierarchical instance into a `Q` card.

**sky130 junction diodes** (issue #4319). Each of the deck's `diodes` classes
(`diode_pw2nd_05v5{,_lvt,_nvt}`, `diode_pw2nd_11v0`,
`diode_pd2nw_05v5{,_lvt,_hvt}`, `diode_pd2nw_11v0`) resolves from its PDK
subcircuit name `sky130_fd_pr__<class>`: `X<n> anode cathode
sky130_fd_pr__diode_pd2nw_05v5 area=<A> perim=<P>` becomes `D<n> anode cathode
diode_pd2nw_05v5 A=.. P=..`, the `DeviceClassDiode` the layout-side extractor
emits. `area` is um² and `perim` (alias `pj`) um under sky130's ambient
`.option scale` for bare numbers (`area=1 perim=4`); suffixed/exponent literals
are SI (`area=1p perim=4u`) unless the reference declares `.option scale`
itself, which scales `area` by its square and `perim` by the scale (see "A
declared `.option scale` is honoured" below). Either may be omitted (class
default). Anode is the
first node, cathode the second, and polarity is compared. `mult`/`m` > 1 is
rejected like resistors/capacitors. `device_map`'s `kind` enum has no `diode`.

**sg13g2 antenna diodes** (issue #5491). `dantenna`/`dpantenna` resolve from
their PDK subcircuit names, which on this deck *are* the device-class names.
Unlike sky130's cells these take `l`/`w` rather than `area`/`perim`, so
`X<n> anode cathode dantenna l=4.5U w=4.5U` becomes `D<n> anode cathode
dantenna A=20.25P P=18U` — area `l·w` and perimeter `2(l+w)`, the elementary
inverse of the equivalent-rectangle recovery `klt extract --pdk` uses when it
*writes* that call (see `extract.md` → "SPICE model binding"), so an
extract-written netlist read back here compares on exactly the area and
perimeter the extractor measured. Both dimensions must be given together; a
call stating neither leaves `A`/`P` at the class default rather than assuming
the subcircuit's own `l=780n w=780n` defaults. `mult`/`m` > 1 is rejected as
above. Other decks' diodes are not mapped.

**gf180mcu MiM capacitor spellings** (issue #7031). The deck's curated MiM
classes keep the previous PDK revision's `cap_mim_{1f0,1f5,2f0}_m4m5_noshield`
names, while the current PDK's own LVS deck and foundry CDLs write
`cap_mim_{1f0,1f5,2f0}fF`, and its ngspice models define the case-folded
`…ff` `.subckt` names. Both spellings of a density resolve to the same curated
class — `X` calls and valueless `C` cards alike — so a reference written
against either PDK revision converts with no `device_map` entry. The aliases
(`klayout_tools.pdk_model_aliases`) are read-side only: `klt extract --pdk`
still emits exactly the `*_m4m5_noshield` subcircuit names.

Anything outside that union — including a subcircuit whose real upstream
name differs from the deck's device-class label and has no curated entry yet
— still needs an explicit `reference.device_map` entry, and the
"not a known device for the requested deck" error lists the full resolved
set so the gap is visible from the failure itself.

**Native-Vt NMOS on sky130 (issue #3600).** A `form: "subckt-call"` card naming
`sky130_fd_pr__nfet_05v0_nvt` is accepted, and `klt gen mos_array
--params '{"voltage_flavor": "nvt"}'` draws the `hvi` + `lvtn` markers the deck
extracts it from (see `gen.md`, `voltage_flavor`), so gen -> extract -> lvs
reaches `match`. Like every MOS flavour subcircuit, it is compared by default
as the base `nfet` class: `klt lvs` does not distinguish flavour models, so a
reference naming a different `nfet` model of matching topology also matches.
Set `options.compare_mos_flavour: true` (issue #3650) to close that gap: the
native-Vt layout device then mismatches an `nfet_g5v0d10v5` reference with a
`device.unmatched` finding on each side. The model binding is also verified at
the extract layer (`klt extract` emits `nfet_05v0_nvt`).

**`sg13g2`'s `rfcmim` was the one live case of that gap** (issue #1470, now
closed). Derivation binds the *declared class* name as its own subcircuit
name, so it never reached `rfcmim`: IHP ships the device as `.subckt
cap_rfcmim`, not `.subckt rfcmim`. Derivation is deliberately not taught to
guess `cap_<class>`-style aliases — the identity assumption is the only one
that can be made without a hand-verified name, and a wrong guess here is a
silently wrong device binding. The gap is closed instead by a curated
`_CAPACITOR_MODEL_TABLE` entry for `("sg13g2", "sg13g2")`, verified against a
real fetched IHP-Open-PDK v0.3.0 install, mapping `rfcmim -> cap_rfcmim` (and
`cap_cmim -> cap_cmim`, since a curated entry for the pair takes the whole
family out of the derived fallback's reach — see the table above). Both of
`sg13g2`'s declared MIM capacitors now round-trip from `reference.deck`
alone, with no `device_map` override required:

```
XC1 PLUS MINUS cap_rfcmim w=5u l=5u
```

converts to `C1 PLUS MINUS 0 rfcmim A=25P P=20U` with no `reference.device_map`
entry at all.

**Fixed-width resistor wrappers** (issue #2459): some PDKs ship a family of
`.subckt`s whose width is fixed by the *name* rather than accepted as a
call-site parameter — sky130's `sky130_fd_pr__res_high_po_0p35`/`_0p69`/
`_1p41`/`_2p85`/`_5p73` (and the `res_xhigh_po` equivalents) are each their
own subcircuit that bakes in one of those five widths, taking only `l`
(and `mult`) at the call site. A real xschem/ngspice schematic-flow netlist
instantiating one of these emits an `X` card carrying `L` but no `W`:

```
XR_LP OUTN1 VDD GND sky130_fd_pr__res_high_po_0p35 L=22 mult=1 m=1
```

All ten of these sky130 wrapper names are curated (`reference.deck:
"sky130"` alone resolves them, converting to the *same* `res_high_po`/
`res_xhigh_po` class the generic parent binds to, matching the deck's own
extraction side, which reports one class per family regardless of which
fixed-width cell was drawn) — this converts with no `reference.device_map`
entry at all, to `R_LP OUTN1 VDD GND 0 res_high_po L=22U W=0.35U`.

For a PDK-generic fixed-width wrapper the curated table does not (yet)
cover, `reference.device_map`'s object form accepts `"length_um"`/
`"width_um"` (only for `kind: "resistor"`/`"capacitor"`) to state the
constant dimension the wrapper's name bakes in, e.g.:

```json
{"reference": {"device_map": {"some_pdk_res_w2p85": {
  "kind": "resistor", "class": "res_high_po", "width_um": 2.85
}}}}
```

A call-site value for the *same* dimension still wins when the reference
netlist happens to supply one — the fixed value only fills the dimension
the call omits, matching a real override's precedence over a subcircuit
default. Before this, the only ways to convert such a call were rewriting
the reference netlist to the generic parent form (losing the
schematic-derived artifact `environment.reference_sha256` is meant to
cite) or naming call-site parameters that do not exist as a sentinel (an
unreadable trick that also silently dropped the `L` the card did carry).

**gf180mcu MOS flavour subcircuits** (issue #1111): the curated table also
recognises `nfet_06v0`/`pfet_06v0` (gf180mcu's `Dualgate`-scoped 5V/6V MOS
flavour `klt extract --pdk` binds a transistor drawn inside `Dualgate` to —
see [`klt extract`'s "Voltage-domain markers and per-flavour MOS binding"
section](extract.md#voltage-domain-markers-issue-552-and-per-flavour-mos-binding-issue-1111))
alongside the default `nfet_03v3`/`pfet_03v3`. Both flavours convert to the
*same* plain-element class, `nfet`/`pfet` — not a separate `nfet_06v0`
class — matching the layout side: `klt extract`'s own structural
`devices[].class` never varies by MOS flavour either (only the *bound SPICE
model name* does, under `--pdk`), so a reference netlist naming either
flavour's subcircuit compares correctly against the extracted layout's
`nfet`/`pfet` devices.

GF180 standard-cell references can also use `nfet_05v0` and `pfet_05v0`.
These PDK wrappers connect the same four terminals to the 6 V models and
pass through explicit W/L. Both spellings resolve to `nfet__06v0` or
`pfet__06v0` when `options.compare_mos_flavour` is enabled. Extraction
continues to write `nfet_06v0` and `pfet_06v0` for Dualgate devices.

The native-Vt NMOS `nfet_06v0_nvt` (issue #8334) is also recognised, with no
`reference.device_map`. It converts to plain `nfet` by default, so a regular
6 V NFET still matches it. With `options.compare_mos_flavour` it becomes
`nfet__06v0_nvt`, and a layout drawn without `NAT` (5/0) is a
`device.unmatched` mismatch.

Which class the *layout* device gets under that option is decided per gate
(that gate's own Poly2-over-COMP area), the same for every finger of a
multi-finger device (issue #9394):

| each gate touches | layout class under `compare_mos_flavour` | bound model |
|---|---|---|
| `NAT` (5/0) and `Dualgate` (55/0), outside `Nwell` (21/0) and `DNWELL` (12/0) | `nfet__06v0_nvt` | `nfet_06v0_nvt` |
| `Dualgate` only | `nfet__06v0` | `nfet_06v0` |
| `NAT` only, or neither marker | `nfet` | `nfet_03v3` |

The flavour needs both markers on the gate itself, not only on the poly gate
strap outside the diffusion. With the option on, a layout device reported as
`nfet__06v0` means `NAT` did not reach the gate, and one reported as plain
`nfet` means `Dualgate` did not reach it (`NAT` alone selects nothing): check
that both boxes are on the drawing datatypes above and cover the gate where
it crosses the diffusion.

The drain-extended LDMOS pair `nfet_10v0_asym`/`pfet_10v0_asym` (issue #4570)
is recognised the same way. Both convert to plain `nfet`/`pfet` by default;
with `options.compare_mos_flavour` an `nfet_10v0_asym` card becomes
`nfet__10v0_asym_n` and a `pfet_10v0_asym` card `pfet__10v0_asym_p` — the
classes the layout's MVSD- and MVPSD-marked devices are split into (issue
#9394).

sky130 standard-cell references can likewise use
`sky130_fd_pr__special_nfet_01v8` and `sky130_fd_pr__special_pfet_01v8_hvt`
with no `reference.device_map` (issue #9070). The PDK defines each as a
one-device wrapper around the regular model, and `sky130_fd_sc_hd.spice`
instantiates both, so the library's own SPICE is a `reference.deck: "sky130"`
reference as shipped. They convert to plain `nfet`/`pfet`; with
`options.compare_mos_flavour` the pFET wrapper becomes `pfet__hvt`, as
`sky130_fd_pr__pfet_01v8_hvt` does. On `engine: "klayout-runset"` they now
take the curated conversion rather than the `DEVICE_LIST` pass-through (see
`"klayout-runset"` above).

**Unit suffixes matter.** `NetlistSpiceReader` interprets a bare numeric
literal for a MOS `W`/`L` parameter as plain SI (metres) per the SPICE
standard, but an explicit `U` (or `UM`) suffix as micrometres — the
convention `klt extract`'s `M`-card writer uses (`W=0.65U`). A reference
netlist authored without unit suffixes will parse with a `1e6`-scaled
device parameter that only ever mismatches or matches *relative to itself*
consistently, but produces a nonsensical absolute value in a
`device.property` mismatch's reported numbers. Always write reference
netlists with explicit unit suffixes on `W`/`L`.

This is a **reader-side** rule for `form: "plain-element"` (the default),
and is deliberately unaffected by issue #1396, which changed only what `klt
extract --pdk sky130*` writes onto a **simulation-form** `X` card (bare
micrometres, matching that vendor deck's own `.option scale=1.0u`). `klt
lvs`'s layout netlist is the unbound `M`-card form, which still carries
explicit suffixes.

**`form: "subckt-call"` resolves parametrised geometry (issue #2953).** An
exported schematic netlist often writes `L=lacc W=wparam` or `W='w*2'` /
`{a+b}` against `.subckt X ... lacc=0.5u` header defaults or `.param` lines.
`klt lvs` resolves such a value against the enclosing `.subckt`'s header
defaults, then the top-level `.param` lines, before the bare-literal rule
below applies. Supported: identifiers, `+ - * /`, parentheses, unary sign and
SPICE suffixes (`u`, `n`, `meg`, ...); no function calls, and a sibling
parameter on the same `X` card is not a symbol. A value that cannot be
resolved still fails with an error naming the parameter and the unresolved
symbol — never a silent fallback. Already-literal values are untouched, and
`ad`/`as`/`pd`/`ps` (never carried) can use any expression.

Call-site parameters are **not** propagated into the definition: a device
card is converted once, against the `.subckt` header defaults. If a
geometry or multiplicity expression (`m={SCALE}`, `W`, `L`, `nf`, ...) depends
on a header parameter that some `X` call overrides to a different value,
`klt lvs` fails with a `NormalizeError` naming the card, the expression, the
parameter and the calling card (issue #4406) rather than silently using the
default. A call that passes the default value, or omits the parameter, is
unaffected.

**`form: "subckt-call"` resolves a bare literal per `reference.deck`
(issue #1492).** A real xschem/ngspice schematic-flow netlist for a deck
whose model library sets an ambient `.option scale=1.0u` (confirmed for
sky130 against a real fetched `open_pdks` install) writes a *bare*
`L=0.15`/`W=0.84` meaning already-micrometres, not SI metres — handing that
straight to `NetlistSpiceReader` (or reading it as `1.5e-1` SI metres) used
to silently multiply every device geometry by `1e6` with no diagnostic
pointing at units, indistinguishable from a genuine topology mismatch.
`normalize_reference_netlist` now resolves this per `reference.deck`'s
`klayout_tools.pdk_models.geometry_style_for_family` convention instead of
always assuming SI metres:

- `sky130` (`GEOMETRY_STYLE_BARE_UM`): a bare literal is read as
  already-micrometres, matching its real `.option scale=1.0u` convention.
- `gf180mcu`/`sg13g2`/`sg13cmos5l` (`GEOMETRY_STYLE_UNIT_SUFFIX`, unchanged):
  a bare literal is still SI metres — these decks' model libraries set no
  ambient scale.
- No `reference.deck` given: a bare literal is now a hard `NormalizeError`
  naming the ambiguous device/parameter/value, rather than a silent
  metres assumption — pass `reference.deck`, or write an explicit unit
  suffix or exponent literal (`L=0.5u` / `L=0.15e-6`), either of which is
  unambiguous and unaffected by `reference.deck` either way.

**A declared `.option scale` is honoured (issue #9069).** The deck rules
above settle bare literals only. A library-sourced reference states its own
convention instead: sky130's standard cells ship `w=420000u l=150000u` and
rely on an ambient `.option scale=1.0u`, which ngspice applies to every
geometry value after parsing it, whatever its spelling. `form: "subckt-call"`
does the same **when the reference netlist itself carries the directive**:
with a non-unit scale, each geometry literal on a device card is read
as `value * scale` in SI units, so `w=420000u l=150000u` is 0.42 µm × 0.15 µm
and `w=0.42 l=0.15` gives the same device. A length-style parameter (`l`, `w`,
`perim`, `r_length`, ...) scales by `scale` and an `area=` by `scale²`, the
rule ngspice applies to a MOS card's `l`/`w` and `ad`/`as`. The directive is
deck-independent and read wherever its line appears in the reference file —
top level or inside a `.subckt`, before or after the device cards; equal
repeats are one declaration. This also applies to multiple assignments on
one options card, including its `+` continuation lines. With an explicit
`.option scale=1`, a valued sky130 metal-resistor card under its PDK model
name still reads bare `L=` and `W=` in micrometres.

```spice
.option scale=1.0u
.subckt top D G S B
X0 D G S B sky130_fd_pr__nfet_01v8 w=420000u l=150000u
.ends top
```

Without the directive nothing changes: a suffixed literal is still absolute
SI, so `w=420000u` is still 420000 µm — now reported as one
`device.implausible_dimensions` warning per device (see "Metre-scale device
dimensions" below), since that is above any real die.

The netlist's own statement is the only source of a scale. `klt lvs` never
infers one from `reference.deck` or from a value's magnitude, so a reference
that carries `.option scale=1u` **and** writes explicit micrometre suffixes
(`W=0.42u`) is read the way ngspice reads it — 4.2e-13 m, not 0.42 µm. That
spelling used to be accepted unchanged; drop the directive or write bare
micrometres. A value that is not a positive SPICE number
(`.option scale={s}`) or two declarations that disagree fail the conversion
with an error naming the directive rather than being ignored. The converted
netlist applies the scale to both converted calls and existing plain devices.
Lengths and perimeters use the scale, and areas use its square. The converter
drops the consumed directive before KLayout reads the devices. A netlist
split over `.include` files is one netlist, and KLayout's reader applies the
directive to every file of it: under `form: "subckt-call"` `klt lvs` reads it
from the reference's whole include closure, applies that one scale to every
file it converts — the top-level file included — and drops it from each
(issue #9542). Two files that disagree fail the conversion. A directive
inside a `.lib` file is still not read by `klt lvs`, but the reader does read
it and applies it to the converted sizes: state the directive in the
reference file itself. The default `plain-element` form is not converted:
KLayout's own reader applies the directive as written (a bare
`W=0.42` under `.option scale=1u` is 0.42 µm), so give both sides the same
convention.

#### SG13G2 poly resistor and MIM capacitor references

For a three-terminal `rppd` resistor, put the actual substrate net after
the two resistor ends. A `cap_cmim` capacitor takes two plate nets. For
example, this reference connects the resistor substrate to VSS.
Declare that net as a top port only if it is a port of the circuit.

```spice
.SUBCKT FILTER IN OUT VSS
XR1 IN OUT VSS rppd w=0.5u l=2u
XC1 OUT VSS cap_cmim w=1u l=1u m=12
.ENDS FILTER
```

```json
{
  "layout": {"file": "filter.gds", "deck": "sg13g2", "top": "FILTER"},
  "reference": {"netlist": "filter.cdl", "form": "subckt-call",
                "deck": "sg13g2", "top": "FILTER"}
}
```

With the native runset, set `engine` to `klayout-runset`, supply
`deck_file` pointing to `sg13g2.lvs`, and omit `layout.deck`. Both
engines accept the same reference X cards. The converter expands `m=12`
on the capacitor to twelve parallel capacitors with the specified per-unit
geometry. For parallel resistors, write one uniquely named three-node X
card per unit on the same nets. A resistor multiplier greater than one
raises a conversion error. A native runset can simplify devices after
conversion. Its reported reference census describes the devices it read.
A source count and a compared count can differ for several reasons.

The optional `sg13g2_passive_pairing` object describes the two
engines' comparison of `rppd` and `cap_cmim`. Each finding lists the
actual model names and ordered device terminals. `compare_event` means
both devices occurred in the same failed comparison. `unmatched_classes`
compares observed signatures for the same underlying model across failed
devices, including a literal CDL token such as `$[RPPD]`. Model and
terminal spelling are compared case-insensitively. A finding identifies a
specific discrepancy and can accompany other unresolved mismatches.

The status is `discrepancy_observed` for a model or terminal discrepancy,
`all_devices_paired` when the device counts and comparison confirm pairing,
or `insufficient_evidence` otherwise. A census difference alone cannot
identify a multiplier as the cause. Check `device.placeholder_value` and
`device.geometry_not_compared` for the extent of parameter checking.
A topology match with placeholder R/C values and unchecked geometry
establishes connectivity only.

### Independent source cards (opt-in): `reference.source_cards` (issue #9183)

A schematic-derived reference commonly carries independent source cards — a
bias current source (`I1 p a 1m`), a supply voltage source (`V1 p a 1.2`) —
and none of them has a layout counterpart. KLayout's `NetlistSpiceReader`
rejects each one outright: the run exits `1` with an error envelope on
stderr and produces no report (`could not parse reference netlist '…': Not a
known element type: 'I' in …, line 4`). The same reader rejects every
controlled source (`E`/`G`/`F`/`H`), the behavioural source (`B`) and mutual
inductance (`K`), and reads `R`/`C`/`L`/`D`; `tests/test_lvs_source_cards.py`
pins that table letter by letter, so a KLayout release that changes either
half is noticed. `reference.form: "subckt-call"` does not help on its own:
that conversion rewrites known device subcircuit calls only.

**The gap this closes.** The reference is one of the two inputs a compare
result is bound to (`environment.reference_sha256`). The only route used to be
a hand-edited copy of the reference with the sources deleted — a second
netlist to keep in sync, and not the file the schematic flow produced. The
committed report then bound that copy, and nothing tied the copy to the
schematic flow's output except the claimant's discipline: a source value
edited in the schematic changed the original file and left the compared copy
untouched.

`request.reference.source_cards` opts in, per element letter, to one stated
LVS treatment that is applied to the reference **text** before KLayout parses
it:

```json
{
  "reference": { "netlist": "dut.schematic.spice", "top": "dut",
                 "source_cards": { "I": "open", "V": "short" } }
}
```

- **`"open"`** — the card's two nodes stay distinct nets, unless something
  else already joins them. The treatment for a current source.
- **`"short"`** — the card's two nodes are joined into one net, in the
  circuit that owns the card and nowhere else (a same-named node of a sibling
  subcircuit is untouched). The treatment for a voltage source, and a **caller
  assertion about the intended layout connectivity**: nothing infers it from
  a voltage or from a card's presence.

Each selected card is removed complete, continuation lines included. Its
lines become blank, so every other card keeps the line number the reader
reports for it. Before the card goes, its instance name, element letter,
ordered nodes, enclosing circuit and one-based source line are recorded for
the disclosure below. The file on disk is never written:
`environment.reference_sha256` is still the digest of the file as the
schematic flow produced it, so `klt lvs --check` catches a later change to a
source value that the compare itself cannot see.

With the issue's two references — a `dut` cell of two labelled Metal1 wires,
no resistor drawn — `klt lvs --format json` now returns a report for both:

| Reference (`.subckt dut a b p`) | `reference.source_cards` | Result |
| ----- | ----- | ----- |
| `R1 a b 1k` | — | exit 3, `status: "mismatch"` (unchanged) |
| `R1 a b 1k` + `I1 p a 1m` | `{"I": "open"}` | exit 3, `status: "mismatch"`, one `reference.source_card_applied` warning |
| `R1 a b 1k` + `V1 p a 1.2` | `{"V": "short"}` | exit 3, `status: "mismatch"`, one `reference.source_card_applied` warning |

A mismatch is a valid compare result — the layout holds no resistor. With a
layout that does implement the reference, the treatment reaches the verdict:
against two resistors on three nets, the `I` card left open compares
`"match"`, while the `V` card shorted joins `p` to `a` on the reference, and
the layout's three nets no longer pair with the reference's two.

Notes on the semantics:

- **Opt-in only.** Omitting a letter preserves the reader's behaviour for it:
  a `V` card still fails a request that selects `I` alone, and a request with
  no `source_cards` at all produces a report byte-identical to before the
  field existed. Nothing is removed, joined or echoed unless asked.
- **Without the opt-in, the error names it.** The read still fails (exit `1`,
  empty stdout), and the message ends with a hint pointing at
  `request.reference.source_cards` and the two treatments.
- **One disclosure per removed card.** Each removed card emits one
  `severity: "warning"`, `category: "reference.source_card_applied"` entry —
  see "`reference.source_card_applied`" below. It never changes `status`.
- **The policy is echoed and replayed.** The response's
  `reference_conversion` block carries `source_cards` (letters normalised to
  upper case), and `--check --rerun` re-applies it; without the replay the
  reference could not be re-read at all.
- **Scoped to the top-level reference file's text.** A selected card inside a
  file an `.include`/`.lib` line pulls in is not seen by the filter. The read
  then fails naming that card, with a note saying that the policy already
  selects the letter and why the card survived.
- **Both SPICE forms.** The filter runs on the original text, so it also
  serves `reference.form: "subckt-call"` (the conversion never sees the
  card). It has no meaning for `"gate-level-verilog"`, which is Verilog, and
  is an application error there.
- **Malformed values are application errors (exit 1)**, raised while the
  request is parsed, before any layout extraction: a non-object value, an
  empty object, a letter other than `I`/`V`, a value other than
  `"open"`/`"short"`, one letter spelled twice in different cases with
  different actions (`I` and `i` — the second must not silently win, above
  all not as a `"short"`), use with `"engine": "netgen"`, and use with
  `reference.form: "gate-level-verilog"`. A selected card naming fewer than
  two nodes is an error naming the card and its line.
- **A letter the reference does not use filters nothing**: no card is
  removed, nothing is disclosed, and the echo still records the policy.
- **`"engine": "klayout-runset"` takes `"open"` only (issue #9316).** The
  PDK-runset path stages the same filter for both SPICE forms: the selected
  cards leave the reference text before top handling and `subckt-call`
  conversion, the runset reads a prepared copy, and each removed card is the
  same `reference.source_card_applied` warning with the original file's
  coordinates. Nothing joins the source's terminals. A policy containing
  `"short"` is an application error (exit 1) raised with the other request
  refusals, before the runset is launched: the curated engine applies
  `"short"` by joining nets in the netlist it parsed itself, and that depends
  on reader semantics the PDK's own reader owns here. **When the nodes must
  be joined, add `hints.short_nets.nets` naming the card's two nets beside
  the policy** (issue #9731: the runset engine rewrites the reference text,
  so the two nodes are one net by the time the reader meets them), or the
  schematic flow should export an LVS reference that represents that
  connectivity (or the compare belongs on `"engine": "klayout"`). See
  "klayout-runset" above.

## Custom device classes round-tripped through an `X` card (issue #1942)

For CMOS5L MOS capacitors, specify `sg13cmos5l` as the layout and reference
deck. The reader recognises `X` calls to `sg13_moscap_n G SUB` and
`sg13_moscap_p G NW` as devices with ordered terminals. Both W and L are
compared. A reference instance can be written as
`Xc GATE VDD sg13_moscap_p w=5u l=1u`.

IHP’s `cap_cmomi` and `cap_cmomf` MoM capacitors also use subcircuit calls.
Since issue #2355 the card
drops the non-standard `PARAMS:` keyword and carries its `W`/`L` geometry
with the same unit-suffix style the drawn-resistor `X` cards below already
use (a bare-micron `PARAMS: W=4 L=10` reads as 4/10 *metres* under
`.option scale=1`, silently oversizing the device by `1e6`x):

```
XD_$1 A B cap_cmomi W=4U L=10U MMIN=1 MMAX=5
```

(`MMIN`/`MMAX` — the measured finger-stack metal-index range — joined the
card in issue #2435; they carry no unit suffix because a metal index is a
dimensionless 1-based ordinal. A pre-#2435 card omitting them still reads
back fine; see "Reference cards may omit `MMIN`/`MMAX`" below.)

Reading that card back through a plain `kdb.NetlistSpiceReader()` (no
delegate) does not error: an `X` card naming an undefined subcircuit
synthesises an *abstract circuit* whose parameters are baked into its own
mangled name (`CAP_CMOMI(L=10U,W=4U)`), and the device is then compared by
that circuit-name string, never as a device — invisible in `counts.devices`,
unreachable by `options.parameter_tolerance`, and any real mismatch degrades
to a generic `topology`/`circuit could not be matched to a counterpart`
finding with no device/parameter/net name.

**Resistor `X` cards need `layout.deck` (issue #3078).** `klt extract` writes a
bulk-bearing drawn resistor as `X$n a b vsubs <class> r=… L=… W=…`. A bare
pre-extracted `layout.netlist` (no `layout.deck`) containing such a card whose
class belongs to `reference.deck` is refused with an error (exit 1) naming
`layout.deck`, rather than being compared as an undefined subcircuit and
reported as a spurious `mismatch`. Add `layout.deck` to read it as a resistor
device.

**Inductor `X` cards (issues #6726, #10071, #10072).** The spiral inductors of
every curated deck that declares them (`sg13g2`, `sg13cmos5l`, `sky130`,
`gf180mcu`) extract as devices with no SPICE element letter and write `X` cards:
`XD_$1 a b vsubs inductor PARAMS:` for a two-terminal `inductor2` winding,
`XD_$1 a b tap vsubs inductor3 PARAMS:` for a centre-tapped `inductor3`. With
`layout.deck`/`reference.deck` set, such a card in a pre-extracted
`layout.netlist` or a `reference.netlist` is read as a real device of that
class (terminals `A`/`B`/`SUB`, plus `C` for the tap of `inductor3`;
`A`/`B` interchangeable, `C` its own terminal) and compared in
`counts.devices`; a card whose net count is not its class's terminal count
is refused by the reader. IHP's own CDL writes the devices as model-bearing
`L` cards with three or four nodes, which KLayout's SPICE reader rejects
before any recovery runs, so rewrite them as the `X` cards above first. No
parameters are compared.

**`layout.deck`/`reference.deck` fixes this.** When a pre-extracted
`layout.netlist` gives `layout.deck`, or `reference.netlist` gives
`reference.deck` (any `reference.form`), `klt lvs` recognises an `X` card
naming one of that deck's own custom device classes (today: its
`mom_capacitors` entries) and creates a real device of that class instead —
the identical `kdb.DeviceClass` shape (`A`/`B` terminals, declared
equivalent, `W`/`L` parameters plus the `MMIN`/`MMAX` finger-stack range
issue #2435 added) the layout-extraction side itself registers, built from
one shared function (`klayout_tools.extract.mom_capacitor_device_class`) so
both sides cannot drift apart. The device then participates in `klt lvs`'s
ordinary device-level compare exactly like an `M`/`R`/`C`/`D` card already
does:

- **Device census.** `counts.devices.layout`/`.reference`/`.matched` counts
  it like any other device — no longer silently absent.
- **`options.parameter_tolerance` reaches it.** A small `W`/`L` delta within
  tolerance absorbs (`status: "match"`, a `device.parameter_tolerated`
  entry) instead of hard-failing on circuit-name string inequality.
- **A real mismatch is actionable.** A parameter/connectivity difference
  reports the ordinary `device.property`/`device.unmatched` entry, naming
  the device instance and its class (`cap_cmomi`), instead of a generic,
  un-named `topology` finding.

**Reference cards may omit `MMIN`/`MMAX`.** Both are declared *non-primary*
(KLayout's "secondary parameter" flag) on the shared device class, so
`kdb.NetlistComparer` never compares them and `klt lvs` never reports a
`device.property` finding for them. That is deliberate: a hand-written or
pre-#2435 reference card is free to leave `mmin`/`mmax` at the PDK
`.subckt`'s own defaults, and such a card is not describing a *different
device* from the drawn one — turning a modelling-parameter difference into a
connectivity-style LVS failure would misreport it. `W`/`L` stay primary and
are compared exactly as before. A card that does carry them recovers them as
the plain 1-based integers it spelled (they are dimensionless, so the
reader's SI-suffix conversion does not apply); one that does not leaves the
recovered device at the class's own `0` default, which is why `0` is treated
as "this side never stated it" rather than as a measurement.

A hand- or tool-generated reference netlist for this family must emit an
`X <name> <net> <net> cap_cmomi W=<value>U L=<value>U` card naming the same
class and unit-suffixed `W`/`L` values — the ones `klt extract`'s own writer
produces (see the example above), or for `cap_cmomi` the PCell's own `w`/`l`
(see below) — there is no plain-element card form for this device family to
convert to instead. The recovery reader converts a
suffixed value back to micrometres the same way the drawn-resistor `X`
cards below already are (issue #2355); a *bare* (unsuffixed) `W`/`L` value
is read as SI metres per this family's own convention (`sg13g2`/
`sg13cmos5l` default to `GEOMETRY_STYLE_UNIT_SUFFIX`, "`form: "subckt-call"`
resolves a bare literal per `reference.deck`" above) and recovers to a
wildly wrong micrometre value — always suffix `W`/`L` on a hand-authored
card for this family. The optional `PARAMS:` separator itself is still
accepted either way (KLayout's reader treats it as a no-op token), even
though `klt extract` itself no longer writes it.

**Works under `reference.form: "subckt-call"` too** (issue #2327). A
reference that needs the conversion for its *other* cards (a curated MOS or
drawn-resistor `X` card) can carry such a card in the same netlist: the
converter passes it through untouched for this reader to pick up
("Conversion (opt-in)" above). Before #2327 it could not — `PARAMS:` was
read as a positional token, so the resolved subcircuit name was the literal
string `PARAMS:` and the conversion raised `subcircuit 'PARAMS:' is not a
known device`, leaving no single request shape that compared both device
families at once.

**Residual gap: no deck given.** `layout.deck`/`reference.deck` are already
required for `layout.file` (inline extraction) and commonly given for
`reference.netlist` (`form: "subckt-call"`'s own device-name resolution,
"Netlist form" above), but both are optional for a pre-extracted
`layout.netlist`, and `reference.deck` is not required for `form:
"plain-element"`/`"gate-level-verilog"`. Omitting the relevant side's `deck`
on a netlist that round-trips a custom device class leaves this recognition
unable to run — the pre-#1942 mangled-abstract-circuit degradation described
above still applies, silently, on that side. Since issue #9923 the layout side
of that case is no longer silent: an `X` card that a curated deck's resistor,
inductor or MoM-capacitor table would recover, read with no `layout.deck`,
produces a `device.deck_missing` warning naming the cards and the deck (see
"`device.deck_missing`" below). That diagnostic covers the layout side and
the three deck tables above only; give `layout.deck`/`reference.deck`
whenever a pre-extracted netlist may contain a custom device class.

### `cap_cmomi` size is compared by PCell tile count (issues #11789, #11832)

A `cap_cmomi` layout device's `w_um`/`l_um` are the **recognition marker's
extents, not the PCell's `w`/`l`**, and the two generally differ, whatever the
`feed` setting. On the `"klayout"` engine a reference card may state either one: the
parameters the cell was generated from (the simulation netlist's own `W=30U
L=30U`), or the extents `klt extract` reports (`W=30.01U L=31.2U` for that
cell with `feed=double`). Both match, with no `options`. The size is compared
as the number of unit tiles the PCell draws, not as the two numbers.

The PCell rounds `w`/`l` down to whole tiles and draws the marker around the
tiles and the feed pads, using `nx = max(1, floor(l/0.84 + 1e-6))` and
`ny = max(2, floor(w/0.89 + 1e-6))`. The epsilon protects exact pitch
multiples from floating-point rounding.

| `feed`   | `l_um`            | `w_um`            |
|----------|-------------------|-------------------|
| `double` | `nx*0.84 + 1.8`   | `ny*0.89 + 0.64`  |
| `same`   | `nx*0.84 + 1.25`  | `ny*0.89 + 0.42`  |
| `none`   | `nx*0.84 + 0.1`   | `ny*0.89`         |

Because a simulator floors `W`/`L` to tiles again, the marker extents are not
a substitute for the cell parameters in simulation — see
[`docs/cli/extract.md`](extract.md#cap_cmomi-w_uml_um-are-marker-extents-not-the-pcells-wl).

**How each axis is read.** The rule applies to a `cap_cmomi` class when at
least one layout marker reads as the PCell's: its `feed` is measured and both
extents fit the table, unambiguously. A reference value then stands for:

- that marker's tile count, when the value is the extent of such a layout
  marker (to the nanometre);
- otherwise, the tile count the PCell would draw for it as `w`/`l`.

`w` and `l` are read independently, and `feed` is not compared. So a `match`
says each axis draws the same tiles as the reference. It does not check a
difference inside one tile (below 0.89 µm in `w`, 0.84 µm in `l`), which no
drawn geometry records. A matched device whose values differ is disclosed as
[`device.parameter_tile_matched`](#deviceparameter_tile_matched-a-cap_cmomi-size-was-compared-by-tile-count).
A value one or more tiles off is a `device.property` mismatch, on that axis
only. `options.parameter_tolerance`, when given, still applies to such an axis
as a tolerance between the two numbers (marker extent and stated value), so a
wide enough one absorbs a tile of difference.

A value that could be read both ways is taken as a marker extent when some
layout marker has exactly that extent. An omitted or zero `W`/`L` draws no
tiles and never matches by count.

**Markers the PCell does not draw** (an unmeasured `feed`, extents off the
table, or the ambiguous rotation described below) are not compared against
PCell parameters: a reference must state their `(w_um, l_um)` pair as
extracted. A reference pair equal to such a marker's extents is compared as two
numbers, as on every other class. This goes by the pair, not the device: a
PCell-readable `cap_cmomi` in the same layout whose extents are that same pair
is compared as two numbers too. A
layout with no PCell-readable `cap_cmomi` marker at all is compared that way
throughout.

The PDK's own LVS deck does not compare this size at all. To skip it here too,
use `options.compare_parameters: {"cap_cmomi": []}`, disclosed as
`device.parameter_excluded`. Naming parameters instead, `{"cap_cmomi": ["W",
"L"]}`, compares the marker extents as plain numbers and drops the tile rule.
`cap_cmomf` is unaffected: its PCell draws the marker as exactly `l` × `w`,
and it is compared by value. The `"netgen"` engine does not apply the tile
rule.

On a `device.property` entry for `w_um`/`l_um`, both the `description` and
`details.marker_extent` say that the layout value is a marker extent:

```json
{
  "feed": "double",
  "pcell_parameter": "l",
  "tile_um": 0.84,
  "overhang_um": 1.8,
  "layout_tiles": 35,
  "reference_as_pcell_tiles": 35
}
```

`layout_tiles` is the inferred PCell column count `nx` on an `l_um` entry
or row count `ny` on a `w_um` entry. The layout value is
`layout_tiles * tile_um + overhang_um`. When the reference supplies a
positive dimension, `reference_as_pcell_tiles` gives the count it would draw if
interpreted as a PCell `w` or `l`. Compare these counts per axis to see
whether the reference would draw the same number of tiles.

The explanation, like the tile rule, requires a measured `feed` and extents
that fit the PCell axes as labelled. A 90° or 270° rotation swaps the
extents. If both axis assignments fit and imply different tile counts, the
marker is compared as two numbers and the report gives the standard
`device.property` mismatch.

### Migrating a plain-element sg13cmos5l reference from 0.6 (issue #4424)

For a GDS layout and a caller-generated SPICE reference, set
`layout.deck` and `reference.deck` to `"sg13cmos5l"` and use
`reference.form: "plain-element"` (the default). A MoM capacitor uses an
`X` card and a three-terminal drawn resistor can use an `R` card.

```spice
XC1 n1 gnd cap_cmomi W=40U L=40U
R1 in n1 bulk 347641.4191419142 rppd L=810U W=0.6U A=486P P=1621.2U
```

The 0.6-era rewrite `cap_cmomi PARAMS: W=40 L=40` supplied bare micrometre
counts. Since #2381, the reader interprets these lengths in SI units, so
the layout measures 40 µm while the reference reports 40,000,000 µm.
Emit `W=40U L=40U`. When the resistor card supplies area and perimeter,
use `P` (10⁻¹² m²) for a value expressed in µm² and `U` (10⁻⁶ m) for a
value expressed in µm. In the example, `A=486P` means 486 µm² and
`P=1621.2U` means 1621.2 µm of perimeter.

Compute the positional resistance in ohms from the sg13cmos5l device
symbol for the schematic dimensions. For the straight `rppd` above,
with `L` and `W` in µm, the deck uses `70/W + 260*L/(W+0.006)`.
A sheet-only reference gives 351,000 Ω and still fails after correcting
the units. Each resistor flavour has its own constants. Correcting both
the units and the resistance restores device pairing at the default
tolerance. A small block can report all devices and nets unmatched,
while a larger block with matching MOS devices can instead identify the
same stale values in individual `device.property` entries.

## Bulk-bearing drawn-resistor classes round-tripped through an `X` card (issue #1157)

Since issue #1157, `klt extract`'s bare (non-`--pdk`) output writes a
**three-terminal** (bulk-bearing) drawn-resistor class — sky130's
`res_high_po`/`res_xhigh_po`, gf180mcu's `ppolyf_u` family and its
`npolyf_u`/`nplus_u`/`pplus_u` (issue #9403), sg13g2's
`rsil`/`rppd`/`rhigh` — as an `X` subcircuit call rather than the
KLayout-shaped 3-net `R` card, because ngspice's native `R` element accepts
exactly two nodes and the old card was not a simulatable deck at all (see
`docs/cli/extract.md` → "Verified compatible with `klt sim`'s netlist
convention" for the written contract and the caller-supplied `.subckt`
wrapper it expects):

```
X$1 A B W res_high_po r=3248.27 L=6U W=1U
```

Read back through a plain `kdb.NetlistSpiceReader()`, that card degrades to
the same mangled abstract-circuit fallback the #1942 section describes.
**`layout.deck`/`reference.deck` fixes this too**: `klt lvs` recognises an
`X` card naming one of that deck's own drawn-resistor classes (including
every selectable flavour name, so a `--deck-option poly_res=2k` extraction
round-trips even when the request names no `deck_options`) and restores a
real `kdb.DeviceClassResistorWithBulk` device — `A`/`B`/`W` terminals,
`R` (from the card's declared `r=`, ohms) and `L`/`W` (micrometres)
parameters — the exact class shape and parameter set the pre-#1157 3-net
`R` card's own read-back produced, so series `combine_devices` folding, the
deferred `fixed_offset_ohm` correction (issue #585), `parameter_tolerance`,
and every device-level finding behave identically to before the card shape
changed. Two-terminal classes keep their native `R` card and never needed
this recovery; a deck-resistor-named `X` card without the writer's 3-net
shape or `r=` parameter is left to the default (abstract-circuit) handling.

The same residual gap as #1942 applies: omit the relevant side's `deck` and
this recognition cannot run — on the layout side that is now reported as a
`device.deck_missing` warning (issue #9923, see below). Give
`layout.deck`/`reference.deck` whenever a pre-extracted netlist may contain
drawn-resistor `X` cards. Note what `layout.deck` couples together for this
shape: it both recovers the cards and switches the resistor `fixed_offset_ohm`
correction on (issue #585). To recover a **default-extracted** chain and still
compare its written `r` values as they stand, add
`options.apply_resistor_fixed_offset: false` (issue #9923).

## Folded (serpentine) resistor bodies (issue #9428)

KLayout's resistor extractor values any body as a straight bar (`L =
area / W`), which a PDK model that counts bends does not. For a deck class
that declares a bend model (sg13g2's and sg13cmos5l's `rsil`/`rppd`/`rhigh`),
`klt extract` values a folded body through the PDK's closed form instead --
see `docs/cli/extract.md`, "Folded (serpentine) bodies": `L` is the
model-effective length `(b + 1) * l + (2 / kappa * weff + ps) * b` (`weff`
differs between the two decks), and `R`
follows from it with the class's own coefficients. A folded layout body
therefore compares equal to a schematic card carrying the model value, e.g.
`R1 A B SUB <r> rhigh L=<leff>U W=1U` under `options.compare_parameters`
scoped to `R`/`L`/`W`, with no `device.property` entry on either.

`b` and `ps` themselves are compared when, and only when, the reference card
states them in the vendor runset's own spelling (`b=31 ps=0.54U`; `ps`
SI-scaled like `L`/`W`): a differing count or spacing is then a
`device.property` error on `bends` / `bend_space`. A card that states
neither is compared on `R`/`L`/`W` alone -- no new error -- and a
`compare_parameters` scope that names the class still wins: it narrows the
class to exactly the parameters it lists. The pre-extracted `layout.netlist`
shape carries no bend measurements (`NetlistSpiceWriter` does not write
secondary parameters), so `b`/`ps` are compared only for an inline
`layout.file` extraction.

## When every device of one class reports `device.unmatched`: check scoped parameter values first (issue #6313)

The most alarming-looking LVS report shape is also the one with the most
misleading first impression: every instance of one device class fails to
pair — a `device.unmatched` entry per layout-side device *and* per
reference-side device, their resistor nets cascading into `net.unmatched`
— while every device of an unaffected class still pairs. Two things about
that signature are worth knowing before debugging it:

- **The two class spellings are not a cause.** The report names each side's
  own spelling of the class — a deck-declared resistor keeps its
  lower-case deck name (`rppd`) on the layout side, while a reference
  `R` card's model name is upper-cased by `NetlistSpiceReader` (`RPPD`).
  `kdb.NetlistComparer` pairs device classes whose names differ only in
  case, so this spelling split pairs fine and never caused a mismatch — a
  request whose compare reached `status: "match"` under klt 0.6.0 had the
  same two spellings in it.
- **A parameter named in `options.compare_parameters` takes part in device
  pairing, not just in post-compare reporting.** The option enables exactly
  the listed parameters on both sides' class (see its field documentation
  above), and a device whose enabled parameters differ does not pair at
  all — it is reported as unmatched on both sides, not as a
  `device.property` entry. So one stale value on the reference side fails
  the whole class, and the report does not name the differing parameter.

The concrete instance that motivated issue #6313: the sg13g2 deck gained
its current poly-resistor extraction (`rsil`/`rppd`/`rhigh`) inside the
0.6.0 -> 0.8.0 window the issue measured across — IHP's abutting-heads
recognition topology at 0.8.0 (issue #2679) and the transcription of IHP's
device-symbol resistance formulas at 0.7.0 (issue #2652):
`R = end_term/W + sheet_rho * L/(W + width_offset)` per flavour; the
constants and their upstream citations are in `decks/sg13g2.py`. The
pre-0.8.0 deck measured a plain sheet-rho body, so
a reference netlist committed against a 0.6.0-era extraction carries
resistor values that no longer match what the deck extracts from the same
GDS — and under a `compare_parameters` scope naming `R` (and/or `L`,`W`)
every resistor fails exactly as the bullet above describes, with MOS
devices untouched. The values moved *toward* the PDK's own simulation
models: the current extraction reproduces the pinned IHP `rspec` formula
to full precision, so a schematic-authored reference built from the same
device-symbol formula matches it without adjustment.

**Migration**: re-derive the reference's resistor values from the current
deck — either `klt extract` the same GDS and read each device's `r_ohm`/
`l_um`/`w_um` from its report, or evaluate the flavour's formula above at
the schematic's `L`/`W` — and update the reference cards. Narrowing the
`options.compare_parameters` scope to drop `R` also restores a verdict, at
the cost of no longer verifying resistance at all; prefer re-deriving the
values. Raising `options.parameter_tolerance` **on its own** does not
restore a verdict for the measured cascade, even when wider than the
resistance delta: the stale scoped `R` prevents pairing, leaving no pair
for the tolerance retry and no `device.parameter_tolerated` entry in that
request (a `0.15` tolerance against an ~11% resistance delta returns the
same `status`, device counts and finding categories as no tolerance at
all). For structureless cells with two or more out-of-agreement devices,
also setting `options.anchor_top_level_pins: true` (and `hints.same_nets`
for internal nets that are not declared pins) is the documented workaround:
anchoring can enable pairing and tolerance recovery; see the **Known
limit** under "`device.parameter_tolerated`". This workaround has not been
tested against this sg13g2 request and verifies resistance only to the
chosen tolerance, so prefer re-deriving the reference values. Since issue
#11339 the tolerance also reaches devices the comparer never paired when a
connectivity refinement can tell them apart from their neighbourhood; this
array's two resistors sit on nets that touch nothing else, so it cannot,
and the measurement above is unchanged for it.
`tests/test_lvs_sg13g2_resistor_reference.py::test_sg13g2_resistor_value_drift_reports_the_class_cascade`
pins this signature, and the
`test_inline_extracted_sg13g2_resistor_pairs_plain_element_reference` /
`test_mixed_sg13g2_mos_and_resistor_inline_pairs_plain_element_reference`
guards in the same file pin the pairing working end to end for all three
flavours.

## Digital gate-level LVS: `reference.form = "gate-level-verilog"` (issue #1336)

`klt place-and-route`'s `verilog_path` (issue #996) writes the as-built,
gate-level Verilog netlist of a routed digital design — module
instantiations of standard-cell library types, port-connected by name. `klt
lvs` compares SPICE netlists only, so nothing in `klt` could turn that
Verilog into a comparable reference: `klt extract --abstract-cells` (issue
#620) gives the *layout* side of a digital gate-level LVS a black-box SPICE
netlist, but the reference side had no code path at all. Setting
`reference.form` to `"gate-level-verilog"` closes that gap: `klt lvs` reads
`reference.netlist` as Verilog instead of SPICE and converts it to
plain-element-shaped SPICE first, exactly like `"subckt-call"` converts a
schematic flow's simulation-form SPICE. That conversion — and every
reference-input error it can raise — happens **before the layout is
extracted** (issue #7822): a reference the narrow grammar below rejects
names the failing input immediately, rather than after a full device
extraction (minutes on a large layout) has already run. LVS converts the Verilog once and reuses that conversion after extraction.
Its `environment.reference_sha256` hashes those original file bytes, and
`environment.reference_module_names` records any escaped names mapped from
them, even if synthesis replaces the file during the run.

**The layout side must be abstracted too.** Both sides of this compare
describe a standard cell as a pin-only black box, so the layout netlist has
to come from `klt extract --abstract-cells`, not a default extraction — a
default extraction recognises the real transistors inside every cell and
would compare thousands of real devices against device-less stubs, which
can never be clean. The full worked sequence, on a `klt place-and-route`
result (this is exactly what `scripts/place-and-route-smoke.sh` runs per
design, and what was measured live for `gcd` in issue #1336):

```bash
# 1. place-and-route -> routed GDS (gds_path) + as-built netlist (verilog_path)
klt place-and-route par_request.json --format json >par.json

# 2. layout side: every standard cell a pin-only black box, with the
#    design's own DEF net names recovered so top-level pin names line up.
#    Abstract every instantiated cell, filler/tap included --
#    `sky130_fd_sc_hd__fill_*` (issue #1442's row-rail fix inserts these
#    unconditionally, even without `request.power`, to close standard-cell
#    row gaps) and `sky130_fd_sc_hd__tapvpwrvgnd_1` (the `tapcell` stage's
#    own unconditional insertion) carry no logical function, so
#    `write_verilog` (the reference side) correctly never emits them --
#    `klt lvs` recognizes a power-only cell (every declared pin is a
#    power/ground pin of `reference.library`, derived from that library's
#    own .subckt data) as out of scope for this signal-only compare and
#    prunes it before comparing (issue #1622; see
#    "`topology.power_only_pruned`" below). No cell-name glob needed.
klt extract "$(jq -r .gds_path par.json)" --deck sky130 \
  --abstract-cells 'sky130_fd_sc_hd__*' --def-net-names \
  -o gcd.gate.spice --format json >extract.json

# 3. compare against the same run's own verilog_path
klt lvs lvs_request.json --format json
```

```json
{
  "layout": { "netlist": "gcd.gate.spice", "top": "gcd" },
  "reference": {
    "netlist": ".klt/place-and-route/gcd.v",
    "top": "gcd",
    "form": "gate-level-verilog",
    "library": "sky130_fd_sc_hd"
  }
}
```

For `gf180mcu`, the only changes are the deck and the library — `--deck
gf180mcu --abstract-cells 'gf180mcu_fd_sc_mcu9t5v0__*'` on the layout side
and `"library": "gf180mcu_fd_sc_mcu9t5v0"` on the reference side. Nothing
else in the request differs: the pin names and pin order that library uses
(`I`/`ZN` and signals-before-supplies, versus sky130's `A`/`Y` and
alphabetical interleaving) are read out of its own `.spice`/`.cdl` file.

`reference.library` (required for this form) names the standard-cell
library (e.g. `"sky130_fd_sc_hd"`, `"gf180mcu_fd_sc_mcu9t5v0"`) whose real
`libs.ref/<library>/spice/<library>.spice` (falling back to
`.../cdl/<library>.cdl` when no `spice/` asset exists — both are byte-
identical `.SUBCKT` headers on a PDK that ships both, e.g. gf180mcu)
resolves each instantiated cell type's real pin order — via the same
`libs_ref` asset `klt pdk`/`klt place-and-route` already resolve, never a
second, hardcoded pin-order table. `reference.pdk`/`reference.pdk_root`
select the PDK install exactly like `klt extract`'s own `--pdk`/`--pdk-root`
flags (omit both to fall back to `klt pdk find`'s usual `$PDK_ROOT`/store
resolution). A cell type no named source defines is an application error
(exit 1) naming the missing cell — never a silent skip. The one exception
is an instance with an **empty connection list** (`test_cell
test_instance();`, issue #8291): it names no pin, so it needs no pin order —
the conversion writes a pinless `.SUBCKT test_cell` / `.ENDS test_cell` stub
and a call with no nets (`Xtest_instance test_cell`), keeping the instance
in the compare (a layout without it mismatches) rather than aborting. The
decision is per cell type across every instance: an unknown cell with any
named pin, `.A()` and `.A(net)` alike, still errors. A `.subckt <name>`
header with no pins is read as an explicit zero-pin order, which also
converts — but, as an instantiated master with no supply pins, it then
leaves `power_connectivity` `unchecked` (see "How the power-pin universe is
derived"), so prefer not declaring such a cell at all. That exception is the
planar route's: on a FinFET deck the conversion needs a transistor-level
body for every instantiated master and refuses an undeclared one instead —
see [Physical-only cells absent from the CDL](#physical-only-cells-absent-from-the-cdl-filler-tap-issue-11570)
for the explicit empty-body declaration that route takes.

**More than one library, because a macro-backed design needs more than one**
(issue #2693). A digital design containing a hard macro instantiates cells
from **at least two** libraries: the standard cells plus the macro's own.
Macro libraries also ship a different file layout — one file *per macro* and
no aggregate `<library>.spice` at all (`sky130_sram_macros` ships
`spice/sky130_sram_1kbyte_1rw1r_32x256_8.spice` and friends;
`gf180mcu_fd_ip_sram` ships `cdl/gf180mcu_fd_ip_sram__sram64x8m8wm1.cdl`).
So `reference.library` accepts a **list** of library names as well as a
single name, and each named library resolves by whichever of the two shapes
it ships:

```json
{
  "reference": {
    "netlist": ".klt/place-and-route/soc.v",
    "top": "soc",
    "form": "gate-level-verilog",
    "library": ["sky130_fd_sc_hd", "sky130_sram_macros"]
  }
}
```

Resolution per named library: the aggregate
`libs.ref/<library>/spice/<library>.spice`, then
`.../cdl/<library>.cdl`; and when the library ships neither, every `.spice`
(then every `.cdl`) file in its asset directory — the per-macro shape. The
per-library enumeration is eager rather than a lazy per-cell probe because
the resolved mapping also derives the power-pin universe (see "No
power/ground pins" below), which must not depend on which cells a conversion
happened to look up.

`reference.pin_order_files` names explicit `.spice`/`.cdl` paths merged into
the same lookup, for a pin-order source the `libs.ref/<library>/...`
convention does not reach at all (a macro netlist delivered beside the
design, a hand-written stub). Paths resolve against the request file's
directory, like `reference.netlist`. It can be used **instead of**
`reference.library`, in which case the run resolves no PDK at all and
`provenance.pdk` is `null`.

**A cell type declared by two sources with different pin lists is an
application error (exit 1), never "first wins"** — naming the cell, both
source paths, and both pin lists. The conversion emits a positional
`X <nets...> <cell>` call that parses perfectly under either order, so a
silent pick would mis-wire one side of a sign-off compare with nothing to
notice it. An *identical* redeclaration is accepted (there is nothing to
choose between), which is what lets a library shipping byte-identical
`.spice` and `.cdl` views co-exist with an explicit file.

Every source actually read is recorded in
`provenance.pin_order_sources` — see the response table below.

**The Verilog reference and the pin-order sources may be gzipped** (issue
#12282), on all three engines, so a netlist archived as `.v.gz` needs no
unpacking. This covers `reference.netlist`, a composite reference's
`reference.gate_level_verilog` files, and every pin-order source.

- Gzip is detected by content, not by the `.gz` suffix.
- Named-library discovery (`reference.library`) looks only for the `.spice` and
  `.cdl` names. Supply a file that carries an added `.gz` suffix through
  `reference.pin_order_files`.
- Every digest (`environment.reference_sha256`,
  `provenance.pin_order_sources[].sha256` and its `includes[]`) is over the
  bytes **as stored**, so `klt lvs --check` and `klt signoff` verify the
  committed `.gz` itself. Recompressing a file can therefore change its
  digest although its text did not (`gzip -n` leaves the name and timestamp
  out of the header).
- A truncated or corrupt stream is an application error (exit 1):
  `could not decompress '<path>': truncated or corrupt gzip stream`.
- Netgen cannot read gzip. Where it is handed the files by path
  (`layout.form: "subckt-call"`), it gets temporary decompressed copies, with
  relative `.include` targets made absolute. Three cases on that route are
  errors: an `.include` target that is itself gzipped (whether or not the
  including source is), a gzipped source whose resolved include path holds
  whitespace or a quote, and a gzipped source with a quoted include target
  that holds whitespace or is never closed.

**Each standard-cell instance becomes a black-box subcircuit call on both
sides.** The conversion writes `X<inst> <nets...> <cell_type>` for every
instance, with a pin-only `.SUBCKT <cell_type> ... .ENDS` stub for every
distinct instantiated cell type — the same shape `klt extract
--abstract-cells` already writes for the layout side (issue #620), so both
sides describe a standard cell as a pin-only black box rather than a real-
devices-vs-black-box mismatch that could never be clean.

**No power/ground pins — this compare is signal-connectivity only.**
`docs/cli/place-and-route.md`'s "As-built netlist" section documents that
`verilog_path` is written without `-include_pwr_gnd`, so it never carries
`VPWR`/`VGND`/well-tie connections — there is nothing in the Verilog to
recover them from, and this converter deliberately does not invent them.
Each converted stub's declared pin list is therefore the real library pin
order's *signal-only* subset.

A layout side that *does* carry power pins (which `klt extract
--abstract-cells` normally will, since sky130's and gf180mcu's own cells
draw in-cell `VPWR`/`VGND`/well-tie labels) still compares **cleanly**:
KLayout's comparer matches the black-box cell circuits on their common,
name-matched signal pins and tolerates the layout's extra pins and extra
power nets — measured on the real routed `gcd` sequence above (460
abstracted, non-filler `sky130_fd_sc_hd` instances, re-measured against
the fixture #1443 regenerated with #1442's row-rail fix applied): `status:
"match"`, `mismatch_count: 0`, with no `pin.unmatched` entry. You
do **not** need to narrow the layout-side pin resolution to signal pins to
get a verdict.

**A cell with *only* power/ground pins is pruned automatically from
whichever side instantiates it** (issue #1622, extended symmetrically to
the reference side by issue #2244) — a filler cell
(`sky130_fd_sc_hd__fill_*`, inserted unconditionally whenever issue #1442's
row-rail fallback fires), a tap cell (`sky130_fd_sc_hd__tapvpwrvgnd_1`,
inserted unconditionally by the `tapcell` stage), or an endcap carries no
logic function, so `klt place-and-route`'s own `verilog_path` writer never
instantiates it on the reference side — there is nothing for a signal-only
compare to describe. `klt lvs` recognizes this structurally — every one of
the cell's *library-declared* pins is a power/ground pin, derived from the
library's own `.subckt` data rather than a cell-name glob like
`fill_*`/`tap*` or a hardcoded PDK power-pin table — and removes the
instance from every side that has one before comparing, disclosing what it
removed as a `severity: "warning"`, `category: "topology.power_only_pruned"`
entry — see "`topology.power_only_pruned`" below — rather than reporting a
false `topology` mismatch. You do not need to exclude these cells from
`--abstract-cells` yourself.

**Troubleshooting: a direct `lvs` on a standard-cell GDS mismatches
wholesale.** Running `klt lvs` straight on a routed standard-cell GDS against
a gate-level Verilog reference compares the library cells' *transistors*
against device-less cell stubs, so nearly everything reports as unmatched.
Extract with `klt extract --abstract-cells` first and compare that netlist, as
shown above. This note is documentation only: the command does not detect
that shape and print a hint.

**Not every `write_verilog` consumer honors the "never instantiates a
power-only cell" assumption above.** A gate-level netlist produced by
reading a routed DEF back through `write_verilog` (as opposed to `klt
place-and-route`'s own `verilog_path` writer) can carry a filler/tap/endcap
instantiation line per placed physical-only component, each with an empty
connection list (`library__fill_4 FILLER_0_10 ();`), because the cell has
no signal pins to connect. `klt lvs` detects this the same structural way —
by the *library's* full declared pin order for that cell type, not by what
the reference itself happens to connect (which can be nothing at all for
this shape) — and prunes it from the reference side too. See
"`topology.power_only_pruned`" below for the full symmetric-prune contract.

**A reference port declared only via `assign` is joined onto its target's
net automatically** (issue #2021) — gate-level Verilog routinely carries a
port-to-port alias like `assign dbg_uart_byte[i] = rx_byte[i];` (e.g. a
debug/monitor tap port for a "real" signal port), and the conversion above
resolves an `assign` alias for every *instance* connection but never for a
module's own declared port list, so the aliased port would otherwise read
back as its own isolated, disconnected reference net even though the layout
has exactly one physical net for both names. `klt lvs` joins the alias
port's net onto its canonical target's net before comparing, disclosing
what it joined as a `severity: "warning"`, `category:
"topology.reference_port_alias_joined"` entry — see
"`topology.reference_port_alias_joined`" below — rather than reporting a
false `pin.unmatched`/`net.unmatched` mismatch. A genuinely unconnected or
differently-wired reference port is untouched and still reports as a real
mismatch.

What that costs is real and must not be misread: **a power-net defect is
invisible to `status`**. A standard cell whose `VGND` pin is wired to
the power rail in the layout still reports `status: "match"`, because the
reference has no power connectivity to contradict it (verified directly —
see `tests/test_lvs.py`'s
`test_run_lvs_gate_level_verilog_power_miswire_leaves_signal_status_match`).
A gate-level-Verilog reference proves the routed layout implements the
netlist's *signal* connectivity, and `status` says exactly that and nothing
more.

**Since issue #1952, that is no longer the whole report.** The power/ground
half is checked separately and reported in its own `power_connectivity`
block — the same miswire above is caught there, while `status` stays
`"match"` (see `test_run_lvs_gate_level_verilog_power_miswire_is_detected`).
Read "Power/ground connectivity" below before citing a gate-level LVS report
as evidence: **a caller wanting full LVS on a digital block gates on both
`status` and `power_connectivity.status`.** Power-*grid* correctness in the
physical sense — rail continuity, IR drop, electromigration — is still a
separate check (`klt power`'s IR-drop/EM analysis, `klt ring-check`'s
annulus assertion, `klt drc`'s deck rules), and neither this form nor that
block claims to establish it.

**Deliberately narrow, deliberately loud**, mirroring `"subckt-call"`'s own
discipline: only the constructs a flattened, technology-mapped netlist
actually needs are supported — `module`/`endmodule`, `input`/`output`/
`inout` port declarations (with an optional `[msb:lsb]` bus range, expanded
to one boundary pin per bit), named (`.PORT(NET)`) instance connections
only (a plain net, a single-index bit-select `bus[3]`, a `1'b0`/`1'b1`
constant, `.PORT()` for an explicit no-connect, or one of the multi-bit
forms under "Vector-ported macros" below), a simple `assign
<net> = <net>;` alias, and a plain concatenation alias `assign <net> =
{ <net>, <net>, ... };` (issue #2372 — the form Yosys routinely emits for a
vector alias or tie-off padding). A concatenation is expanded MSB-first into
one per-bit alias using the module's own `wire`/`input`/`output`/`inout`
declared widths; both sides must be exactly the same total width, and each
operand must be a plain net, a single-index bit-select, a fixed part-select
of a declared bus in its declared direction (`a[7:4]`, also on an escaped
base `\bus [7:0]`; issue #7822 — Yosys emits exactly this in a concatenated
bus alias, `assign x = { a[7:0], a };`), a nested
concatenation (`{ {a, b}, x }`), or a replication with a literal positive
integer count (`{2{a}}`, `{2{ {a, b} }}`; issue #4117). Literals (`1'b0`)
inside a concatenation, a part-select with non-integer bounds, a part-select
of an undeclared bus or against its declared direction, a zero or non-integer
replication count, and unbalanced braces remain unsupported and fail with the
same "only a plain `assign`" error. A Verilog **escaped identifier** (`\name`) is
accepted wherever a name is, and is read exactly as Verilog defines it —
one atomic token running from the backslash to the next whitespace, so
every character in between belongs to the literal name. A backend-emitted
name that embeds a flattened `generate`/`genvar` hierarchy path, e.g.
`\my_array[0].u_inst/_01_`, is therefore the net named
`my_array[0].u_inst/_01_`, never re-read as a bit-select of a bus
`my_array` (issue #1371). A genuine bit-select of an escaped net is
written the way Verilog requires, with the terminating whitespace explicit:
`\bus [3]`. A **module declaration** may also use an escaped name — e.g.
Yosys's parameterized-submodule `\$paramod\child\W=s32'd64` (issue #4810).
It is mapped to a legal SPICE subckt name by replacing every character outside
`[A-Za-z0-9_]` with `_` (`_paramod_child_W_s32_d64`); if two declared names
would then collide, each affected name gets a short stable hash suffix
(`_<sha256[:8]>`). The same mapping is applied to the declaration and every
instantiation, and the report records `environment.reference_module_names`
(`{original: mapped}`; present only when at least one name was mapped). The
Verilog file is never rewritten. A hierarchical module (uncommon for `verilog_path`,
which is always a single flat module post-place-and-route, but not assumed
away) converts correctly too — an instantiated cell type that matches
another parsed `module` in the same file is treated as a genuine
subcircuit reference, never confused with a library cell of the same name.

**Vector-ported macros** (issue #2657). A black-box hard macro with bus pins
(an SRAM, any IP block) is instantiated by Yosys and OpenROAD `write_verilog`
with multi-bit connections, and those are accepted on a `.PORT(<expr>)`
too: a concatenation `{a, b[3], c[7:4], 2'b01}`, a multi-bit range slice
`bus[7:0]` (or `\bus [7:0]` on an escaped base), a sized constant wider than
one bit (`8'h00`, `16'hffff`, `4'b1010` — each bit tied to the
`__CONST0__`/`__CONST1__` net its value selects), and a whole declared bus
named plainly (`.D(data)`). Each expands MSB-first to one net per bit, using
the module's own declared widths. A plain `assign` between two declared
buses (`assign dout = _05_;`, Yosys's routine bus output) aliases bit for
bit and needs equal widths, so a whole-bus connection resolves through it.
The same per-bit expansion covers the other `assign` shapes Yosys emits
(issue #2941): a part-select on either side (`assign imm = word[7:0];`,
`assign bus[15:8] = hi;`), a sized constant on the right-hand side in any
base (`assign flags = 8'h00;`, `assign unused = 1'h0;` — each bit tied to
`__CONST0__`/`__CONST1__`, `x`/`z` digits rejected), and a left-hand-side
concatenation of plain nets/bit-selects (`assign { w[7], w[4] } = 2'h0;`).
Both sides must be the same width.

In a library's `.subckt` header, a bus pin can have a single numeric index
in square or angle brackets, such as `D[7]` or `D<7>` (issue #12464). Bits bind
**by numeric index, highest first**, following the `[N-1:0]` convention.
For example, given `input [1:0] a;` and `.A(a)`, a header listing `A<0> A<1>`
connects `a[1]` to `A<1>` and `a[0]` to `A<0>`. The converted SPICE keeps
the library's pin names and header order. For a parsed Verilog sub-module,
the bus port's own declared range determines bit order.

If a connected port has two pins for the same bit, such as `A[0]` and
`A<0>`, the error names both pins. A width mismatch names the instance,
port and both widths. These are application errors (exit 1), as are a
range slice of an undeclared bus or against its declared direction, an
undeclared plain concatenation operand, an unsized, `x`/`z`, or overflowing
constant, replication (`{N{x}}`), and nested concatenation.

By default, [top-level pin anchoring](#top-level-pin-anchoring-issue-2692)
makes a swap of two shared top-level address pins a `mismatch`. With
anchoring disabled, KLayout can pair topologically identical nets even
when swapped. Interior nets such as constant ties remain unanchored.

Anything else — positional (non-named) instance connections, a general
expression, `always`/`case`/other behavioral statements, an ANSI-style
inline port declaration — is an application error (exit 1) naming the
offending construct, never a silent best-effort guess.

## Composite reference: a SPICE top plus gate-level Verilog (`reference.gate_level_verilog`, issue #11156)

A mixed-signal top is usually described by two artefacts: a device-level SPICE
netlist that instantiates the digital block, and that block's gate-level
Verilog from synthesis or place-and-route. `reference.gate_level_verilog`
names the Verilog beside `reference.netlist`, so neither has to be converted by
hand: no pin-only stubs for the digital part and no per-tap reference cards.

```json
{
  "layout": {
    "file": "chip.gds", "deck": "sky130", "top": "chip_top",
    "abstract_cells": ["sky130_fd_sc_hd__*"]
  },
  "reference": {
    "netlist": "chip_top.spice",
    "top": "chip_top",
    "gate_level_verilog": ["synth/controller.v"],
    "library": "sky130_fd_sc_hd"
  }
}
```

- `reference.gate_level_verilog` is a non-empty list of paths, resolved like
  `reference.netlist`. The accepted Verilog is that of
  [`"gate-level-verilog"`](#digital-gate-level-lvs-referenceform--gate-level-verilog-issue-1336).
  The files are converted as one source, so a module may instantiate a module
  from another file. Two modules whose names differ only in case are an error.
- `reference.form` describes `reference.netlist` alone: `"plain-element"` (the
  default) or `"subckt-call"`, with that form's usual fields.
- `reference.library` and/or `reference.pin_order_files` (with
  `reference.pdk` / `reference.pdk_root`) are required, as for the gate-level
  form.

### Binding an `X` card to a module

`reference.netlist` instantiates a module with an `X` card naming it (SPICE
ignores case). Nets bind **by position**, to the module's ports in port-list
order, with each vector port expanded bit by bit in its declared order (`[3:0]`
gives `3, 2, 1, 0`):

```spice
* module counter(clk, rst_n, count);  output [1:0] count;
Xdig clk rst_n count1 count0 counter
```

A module carries signal ports only, so the card lists no supplies. The report
records each module's order in `environment.reference_verilog[].modules`, and a
card with the wrong number of nets is a parse error that names it. Ports the
Verilog joins with `assign` both keep their place on the card, and the nets
bound to them are joined. Escaped identifiers are renamed as for the
gate-level form; `environment.reference_module_names` records the mapping.

A module the layout holds no same-named circuit for (an extracted layout is
usually flat) is inlined into its caller before comparing, disclosed as
[`topology.flattened`](#topologyflattened-optionsflatten_referenceoptionsflatten_layout-collapsed-a-sides-hierarchy-before-comparing)
with `details.inlined_modules`.

### What is compared, graded and pruned

- The SPICE side is compared as usual, supply nets included: a supply shared
  by an analog device and the digital cells must still match through that
  device.
- The digital cells' own supply pins are **not** on any reference net. They are
  checked by [`power_connectivity`](#powerground-connectivity-issue-1952), so
  read `power_connectivity.status` beside `status`: a standard cell's supply
  pin on the wrong net is a power mismatch, not a compare mismatch.
- The power-pin universe is derived from the masters the Verilog instantiates.
  Grading and `topology.power_only_pruned` pruning cover only cells the
  pin-order sources declare that `reference.netlist` neither defines nor
  instantiates. The SPICE side's own subcircuits, including a supply-only one
  such as a decoupling macro, are never graded or pruned.
- `options.power_connectivity` (`expected_nets`, `domains`, `false`) applies as
  for a gate-level reference.
- [`options.anchor_top_level_pins`](#top-level-pin-anchoring-issue-2692) is
  **on** by default, as for a gate-level reference, so top-level pin names must
  agree between the layout and `reference.netlist`.
- Under `options.flatten_reference: true`, the stub of a Verilog-instantiated
  library cell with a signal pin stays un-flattened even when the selected
  layout hierarchy lacks the cell. LVS can then report the missing digital
  instance alongside the analog devices (issue #11995).

### Errors and limits

Each of these is an application error (exit 1), never a partial compare:

- a module the compared reference top never instantiates, directly or through
  another module;
- `reference.top` naming a module rather than a circuit of
  `reference.netlist`;
- `reference.netlist` defining a `.subckt` named like a module or like a
  library cell the modules instantiate, or instantiating such a cell itself
  (it is a signal-only stub there);
- `reference.form: "gate-level-verilog"` beside `gate_level_verilog`;
- `engine: "netgen"` or `"klayout-runset"`, or a FinFET `layout.deck`.

A composite report carries `reference_conversion` (`gate_level_verilog`, the
library fields and the SPICE side's form) and `environment.reference_verilog`
(one `{path, sha256, modules}` per file). `--check` re-hashes each Verilog file
beside `reference.netlist`, and `--rerun` replays the whole reference. With
`--backend batch` the Verilog files must be tracked files under the batch root,
and `reference.netlist` must be self-contained (no `.include` / `.inc`, and no
`.lib` that names a file).

## Power/ground connectivity (issue #1952)

The section above is the *signal* half of a digital compare. This is the
other half: **`power_connectivity`**, a report block that verifies, per
abstracted standard-cell instance, that every pin the PDK library declares
as power/ground actually lands on the net it should.

The full design record — why this lives on `klt lvs` rather than `klt erc`
or a new `klt pg-check` verb, what was measured about each option, and the
contract decisions behind the shape below — is
[`docs/design/pg-connectivity-check-decision.md`](../design/pg-connectivity-check-decision.md).

### What it checks, and what it does not

**In scope: per-cell-instance pin-to-net verification.** For every
subcircuit instance in the layout netlist, every power/ground pin its master
declares must reach the net it is supposed to reach.

**Out of scope: rail/grid continuity.** Whether the `VPWR` rail is
geometrically unbroken across the die is a different question, answered
elsewhere — `klt ring-check` (is this guard/tap ring a single closed
annulus?) and `klt power` (does the grid carry the current without
excessive droop?). It needs the routed *geometry*, which `klt lvs` never
sees: by the time this compare runs, the layout side is already abstracted
to black-box cells.

In practice the pin-to-net question catches most of what people mean by "the
power grid doesn't connect what it should", because the extraction probes
each pin against the actually-routed conductor: a broken rail segment, a
filler cell shorting a rail onto a signal net (issue #1442), or a via-less
tie all surface as *some instance's power pin reaching a different net than
its peers'*.

### Why it is checkable when the reference is signal-only

The reference Verilog carries no power connectivity, so there is nothing to
compare *against*. The check does not need one. It needs:

- **which pins are power/ground** — derived from the resolved standard-cell
  library's own `.subckt` pin orders (the same structural derivation issue
  #1622's power-only pruning already uses). No hardcoded per-PDK power-pin
  table, no `fill_*`/`tap*` cell-name glob. See
  "How the power-pin universe is derived" below for the exact rule, the
  evidence it rests on, and where it stops.
- **what each instance's power pins are connected to** — the layout netlist
  already carries it. `klt extract --abstract-cells` resolves and probes
  *every* declared pin, power pins included; the signal-only compare simply
  ignores the power ones.

…plus one **invariant** the layout must satisfy on its own:

> In a single-power-domain block (what `klt place-and-route` produces),
> every instance's same-named supply pin must reach the same net.

When the layout SPICE comes from `klt extract --abstract-cells`, extraction
preserves the original instance-transformed well polygons as conductors.
Abutted cells' well/body pins therefore retain their real continuity; actual
well gaps, wrong well ties, and metal-supply disconnects remain detectable.
This is resolved in the extracted connectivity, with no pin-name exception
in LVS. Re-extract older standalone SPICE artifacts that lost well geometry:
without their layout, LVS cannot distinguish that loss from a real defect.
See [cell abstraction](extract.md#cell-level-black-box--pins-abstraction---abstract-cells-issue-620).

### How the power-pin universe is derived (issue #2076)

A pin name is admitted to the power/ground universe — the `power_pins` list,
and the same universe issue #1622's filler/tap pruning classifies against —
only when **both** of these hold:

1. **No circuit in the reference carries that pin name.** The Verilog
   conversion emits, per cell, only the pins the Verilog actually connects,
   and it structurally never connects a supply — so any pin name the
   reference does carry is a signal pin.
2. **Every library cell the reference instantiates declares that pin name.**
   A genuine supply is declared by every standard cell in the library's logic
   set; a signal pin is declared by only some of them. The fillers and tap
   cells the reference instantiates count as one cell between them (issue
   #10160, see "Fillers and tap cells are counted together" below).

Condition 2 is what issue #2076 added, and condition 1 alone is not enough.
An ordinary `place-and-route` output breaks it: CTS hangs clock-load cells
off each leaf clock net with **their outputs unconnected** —

```verilog
sky130_fd_sc_hd__inv_1 clkload0 (.A(clknet_1_0__leaf_clk));   // Y dangling
```

— so if no other instantiated cell declares a pin of the same name (the
flip-flops output `Q`, the clock buffers `X`), nothing in the converted
reference mentions `Y` at all, condition 1 has nothing to subtract, and a
signal output was admitted as a supply. That inflated `power_pins`, and with
clock loads on two different leaf nets it produced a spurious
`power.inconsistent_pin_net` finding — a `power_connectivity.status:
"mismatch"` naming a pin that was never a supply, on a layout whose supplies
were perfectly connected.

**Where the evidence stops, and what the report says about it.** Condition 2
is a *cross-master* corroboration, so it corroborates nothing when the
instantiated masters are all the same declared-pin **shape** — either a
single standard-cell master, or several drive-strength variants of one
logical cell (`mylib__inv_1`/`mylib__inv_2`, both `A VGND VNB VPB VPWR Y`):
a pin any of them declares but never connects is then indistinguishable from
their supplies, and `len(masters) > 1` is not by itself evidence otherwise —
two identically-shaped masters corroborate exactly as little as one. The
check still runs (the common single-master case connects every signal pin,
and the universe is exactly right), and `power_pins_derivation.corroborated`
is `false` with a `reason` naming the limitation (which masters, and whether
it's a single master or several sharing one shape), rather than a guessed
universe presented as a corroborated one.

**A multi-library (macro-backed) design derives the universe per library**
(issue #2707, following #2693). A hard macro declares its own supply pin names
(`sky130_sram_macros`' `vccd1`/`vssd1`) rather than the standard cells'
(`VPWR`/`VGND`/`VPB`/`VNB`), so a single intersection across every
instantiated master would be empty. When the instantiated masters come from
**two or more** pin-order source libraries (attributed per cell from the same
sources `provenance.pin_order_sources` records), condition 2 is applied
*within* each library and the results are unioned; condition 1 (subtract
every pin any reference circuit carries) is library-independent and applied
once. `power_pins_derivation.rule` is then the new identifier
`"declared-by-every-instantiated-master-per-library"`, and
`power_pins_derivation.libraries[]` lists, per library, its `masters`,
`master_count`, `corroborated`, and the `power_pins` it contributed. A
reference whose masters all come from one library (including cells from
`reference.pin_order_files` alone) keeps the original rule, unchanged, and
carries no `libraries` key.

**Single-master libraries are admitted, flagged uncorroborated.** A library
contributing one instantiated master (typically one SRAM macro) cannot
corroborate anything on its own, but dropping it would silently remove the
power check from exactly the macro-bearing designs that need it, so its
supply set joins the union with that library's `corroborated: false`. No
second source of evidence is required: the check only reports pins actually
observed on layout instances, and the limitation (a macro signal pin left
dangling in the reference is indistinguishable from a supply) is the same one
the single-library single-master case already discloses. The top-level
`corroborated` is `true` only when **every** contributing library is
corroborated, and `reason` names each library that is not, so a reader can
discount that library's names.

**A library cell that declares zero pins is no evidence, and is skipped**
(issue #8297). Condition 2 intersects the declared pin set of every
instantiated master, and a master whose library declaration lists no pins
contributes an empty set — which would empty the intersection, and with it the
whole universe, however many well-formed masters share it. Read literally,
that lets a declaration carrying no information about supplies switch the
power check off: *declaring* such a cell (the natural workaround when a
reference instantiates a cell the library does not list) would turn
`power_connectivity` `unchecked` for the whole design, while *not* declaring
it leaves the check on. A pin-less cell declares no pin that could be mistaken
for a supply — condition 2's whole purpose — and has no layout-side pin
connection to compare, so skipping it loses no guard; it is the same "zero
declared pins is no evidence" discipline the filler/tap pruning already
applies. The skip happens before the evidence is gathered, so such a cell is
absent from `power_pins_derivation.masters` (and, under the per-library rule,
from `libraries[]` — its own library's intersection is therefore never emptied
by it either), from `master_count`, and from the distinct-shape count behind
`corroborated`: the derivation is exactly what it would have been had the
reference not instantiated that cell. When *every* instantiated library cell
declares zero pins the result is the same "no evidence" as a reference that
instantiates no library cell at all — an empty universe, `masters: []`, and
`power_connectivity.status: "unchecked"`, never a `match`.

**Fillers and tap cells are counted together, not one by one** (issue
#10160). A tap cell can declare fewer supplies than the rest of its library.
gf180mcu's `filltie` declares `VDD VSS`, while `fill_*`, `endcap` and every
logic cell declare `VDD VNW VPW VSS`. sky130's `tapvpwrvgnd_1` declares `VGND
VPWR`, while `fill_*` and `decap_*` also declare the two well ties. A
DEF-derived reference instantiates the tap cell and the fillers together, and
intersecting each one separately cut the universe to the tap cell's two pins.
The filler then no longer counted as power-only on the reference side. A
layout whose abstract cells declare only the pins they carry (`VDD VSS`)
still pruned it, and the compare reported one `topology` error per filler and
endcap master plus one per instance.

Condition 2 therefore sorts the instantiated masters into two kinds:

- A **supply-only candidate** is a master none of whose declared pins the
  reference carries on any circuit. Every filler, tap, endcap and decap a
  reference instantiates as `cell X ();` is one.
- Every other master is **signal-bearing**. That includes a cell instantiated
  without connections when another circuit carries one of its pin names, such
  as a spare inverter or an antenna diode whose `I` pin an inverter connects.

A pin passes condition 2 when every signal-bearing master declares it and at
least one supply-only candidate declares it. When the reference instantiates
no candidate, or no signal-bearing master, condition 2 is the plain
intersection over every master, as before.

For a reference that instantiates `inv_1` and `nand2_1` from the gf180mcu
9-track library, plus the cells in the first column:

| Also instantiated | Universe before #10160 | Universe now |
| --- | --- | --- |
| `fill_1` | `VDD VNW VPW VSS` | `VDD VNW VPW VSS` |
| `filltie` | `VDD VSS` | `VDD VSS` |
| `fill_1`, `filltie` | `VDD VSS` | `VDD VNW VPW VSS` |
| `fill_1`, `endcap`, `filltie` | `VDD VSS` | `VDD VNW VPW VSS` |

The last two rows are the only kind of reference whose universe changed: one
with a signal-bearing master and two or more candidates that declare
different pin sets. `power_pins` lists the pins observed on layout instances,
so it gains `VNW`/`VPW` for such a reference only when the layout's abstract
cells carry them. `power_pins_derivation` is otherwise unchanged. `masters`
and `master_count` still list every instantiated master that declares a pin,
candidates included and each by its own name. `corroborated` and `rule` are
computed as before.

The candidates still guard against a dangling signal pin. If the reference's
only signal-bearing master is `inv_1` with `ZN` unconnected, nothing in the
reference carries `ZN`, and a filler that does not declare `ZN` is what keeps
it out of the universe. That holds with or without a tap cell beside the
filler.

Three limits remain:

- **A tap cell that is the only candidate still narrows the universe to its
  own pins** (the `filltie` row above). The pin lists cannot separate "the
  tap cell omits the well ties" from "the filler omits `ZN`", so the well
  ties are not checked for that reference, and a layout-side filler whose
  abstract carries them is not pruned.
- **Without a signal-bearing master the candidates are intersected one by
  one.** Their union alone would admit every pin any connectionless cell
  declares, including an antenna diode's `I`.
- **The joint count admits one kind of pin the one-by-one intersection
  rejected:** a pin that every signal-bearing master declares, that none of
  them connects anywhere, and that some but not all candidates declare. Take
  a reference whose only signal-bearing master is `inv_1` with `ZN`
  unconnected on every instance. If it also instantiates a filler and,
  without connections, a second cell that declares `ZN` but no pin the
  reference carries, `ZN` is admitted.

Narrowing further — requiring a supply to be declared by every cell in the
*whole* library, not just the instantiated ones — was measured against both
supported PDKs and rejected: 9 of sky130's 437 `sky130_fd_sc_hd` cells and 2
of gf180mcu's 229 `gf180mcu_fd_sc_mcu7t5v0` cells omit a well-tie pin. (Six of
sky130's nine are actually `sky130_fd_sc_hd__lpflow_lsbuf_*_isowell_tap_*`
level-shifter buffers, not physical tap/endcap cells — but `klt synthesize`
denylists the whole `lpflow_*` family, so none of them can reach a reference
netlist through this flow anyway.) That rule admits only `VGND`/`VPWR` (resp.
`VDD`/`VSS`) and drops the well ties out of both the checked universe and the
tap-cell classification — real supply-defect coverage traded away to fix a
case the rule above already fixes.

### The finding rules

| `findings[].rule` | Fires when |
| --- | --- |
| `power.inconsistent_pin_net` | One power/ground pin name reaches **more than one distinct net** across the design's instances — the single-power-domain invariant, violated. One finding per offending *pin name*, naming every net and the instances on each. It deliberately does **not** nominate which net is correct: with two instances disagreeing there is no majority to appeal to. Declare `options.power_connectivity.expected_nets` to get a verdict that does, or `options.power_connectivity.domains` when the disagreement is a second supply domain by design (see "Several power domains" below). **This same signature — every instance's supply pin landing on its own distinct net — is also exactly what a layout with no power distribution network routed at all produces** (issue #1978's first-tester report); the finding's `description` names `request.power` in `klt place-and-route` as the more likely fix for that case, alongside `expected_nets`/`domains`/`power_connectivity: false`. |
| `power.unexpected_pin_net` | An expectation names this pin and at least one instance reaches a **different net than declared**: `options.power_connectivity.expected_nets` for the instances no `domains` entry claims, or a `domains` entry's own net for the instances it does (that finding carries the entry's `domain_index`). Strictly stronger than the consistency rule — it also catches a design in which *every* instance is miswired the same way, which no amount of cross-instance agreement can. Replaces the consistency rule for any group of instances an expectation covers. As with the rule above, the finding's `description` also names a missing `request.power` block as a possible cause, alongside re-checking the declaration itself. |
| `power.unconnected_pin` | An instance's power/ground pin resolved to **no net at all** — it never landed on routed conductor. Reported separately because the defect differs in kind: not "wired to the wrong rail" but "wired to nothing". |
| `power.merged_domains` | Issue #8996, and only when `options.power_connectivity.domains` is declared: a declared power domain resolves to a net that instances *outside* it also reach, or that another entry naming the same net also claims an instance of — the declared domains are not distinct, the signature of a short between two supply domains, or of a declaration that splits one domain in two. Each group is internally consistent in that case, so without this rule a short between the domains would pass as two clean ones. One finding per such entry, carrying its `domain_index`, the shared net as `expected_net`, and in `nets[]` the one group of instances on that net. |

**Nets that share a name (issue #11196).** These rules tell nets apart by
net, not by label text. Inline extraction can leave several disjoint nets of
one circuit under one name, such as unjoined rails each labelled `VDD`. In
`findings[].nets[].net` they are spelled `VDD`, `VDD$1`, `VDD$2`, ..., as the
written SPICE spells them, so an inline run and a `layout.netlist` run of the
same layout report the same groups. Names differing only in case count as one
name here (`vdd`, then `VDD$1`). The suffix is counted per circuit: each
circuit's own `VDD` still groups with the others'. An `expected_nets` entry or
a literal domain `net` of `VDD` is satisfied by the unsuffixed net only. Which
piece keeps the bare name follows net order, not size or position, so read the
`instances` of every group to find the stray one.

The NMOS bulk nets behind a substrate-layer pin (see `substrate_pin_method`)
follow the same rule (issue #11233). Two substrate islands whose taps each
carry the label `VSS` are two nets, so bodies split across them no longer
read as one tied network: the pin gets `power.unexpected_pin_net` with
`VSS$1` in `nets[]`, where it matched before, and `vss` beside `VSS` is the
same collision. A tap network drawn as one net, or joined by
`layout.join_same_named_nets: true`, matches as before. Only the unsuffixed
net satisfies the expectation here too, and net order decides which net that
is: a tied island beside a separate `VSS`-labelled conductor no body reaches
matched in the layouts measured (the tap's net came first and the stray one
became `VSS$1`), and a finding naming `VSS$1` on such a layout means the
body-less net came first. There is no `instances` sample to tell the pieces
apart by, so the finding names the net reached only. A body on the deck's
synthesized substrate identity is still read as one, with its hint, when a
drawn net of that name makes it `vsubs$1`.

**Ground pins and substrate continuity (issue #2971).** For a ground-class
pin (`VSS`, `VGND`, `GND`, `VNB` — matched by pin name),
`power.inconsistent_pin_net`, `power.unexpected_pin_net` and
`power.merged_domains` append a caveat to `description`: abstract-cell
extraction black-boxes each cell and erases the substrate taps that join
separate Metal1 ground rails in a transistor-level extraction of the same GDS
(substrate continuity through taps is **not modelled in abstract mode**), so the
finding may be an artifact rather than a defect. Classify it by re-running `klt
extract` **without** `--abstract-cells` and comparing the pin's net count: one
net there means the abstract-mode finding is the modelling gap, several means a
real defect. `VDD`/power-pin findings, the rule ids and the JSON fields are
unchanged.

Every finding is `severity: "error"`. These are `findings[].rule` values on a
new field, **not** `mismatches[].category` values — `category_counts` and
`category_error_counts` are untouched, and every existing consumer keyed on
them sees no change.

**Note what is deliberately *not* a rule: two distinct power pins of one
instance landing on the same net.** It looks like an obvious short, and it
is not — sky130's `VPWR`/`VPB` legitimately share a net, as do `VGND`/`VNB`,
so such a rule would fire on every correctly-wired cell in the PDK.

### Checked before filler/tap pruning, not after

Issue #1622's `_prune_power_only_circuits` removes every circuit — layout
side, reference side (issue #2244), or both — whose entire pin list is
power/ground — fillers, taps, decaps — because a signal-only compare has
nothing to say about them (see "`topology.power_only_pruned`" below). This
check runs **before** that prune, deliberately, and only ever inspects the
*layout* side's extracted connectivity (the reference carries no power
nets to check either way): those cells are precisely the ones whose power
connectivity is the *only* thing about them any check could ever verify, and
issue #1442's unconditional filler placement shorting `VPWR`/`VGND` onto
signal nets is exactly that defect class. A check running after the prune
would silently exempt them.

### Report shape

```json
"power_connectivity": {
  "status": "mismatch",
  "reason": null,
  "power_pins": ["VGND", "VNB", "VPB", "VPWR"],
  "power_pins_derivation": {
    "rule": "declared-by-every-instantiated-master",
    "masters": ["SKY130_FD_SC_HD__BUF_1", "SKY130_FD_SC_HD__DFXTP_1", "SKY130_FD_SC_HD__INV_1"],
    "master_count": 3,
    "corroborated": true,
    "reason": null
  },
  "instance_count": 462,
  "expected_nets": null,
  "unchecked_expected_pins": [],
  "excluded_pins": [],
  "well_pin_method": null,
  "substrate_pin_method": null,
  "findings": [
    {
      "rule": "power.inconsistent_pin_net",
      "severity": "error",
      "pin": "VGND",
      "expected_net": null,
      "description": "standard-cell power/ground pin 'VGND' reaches 2 distinct nets across 462 instance(s) -- ...",
      "instance_count": 462,
      "nets": [
        {
          "net": "VGND",
          "instance_count": 461,
          "instances": [{"circuit": "TOP", "instance": "1", "cell": "SKY130_FD_SC_HD__INV_1"}],
          "instances_truncated": true
        },
        {
          "net": "VPWR",
          "instance_count": 1,
          "instances": [{"circuit": "TOP", "instance": "417", "cell": "SKY130_FD_SC_HD__BUF_1"}],
          "instances_truncated": false
        }
      ]
    }
  ],
  "finding_count": 1
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `status` | `"match"` \| `"mismatch"` \| `"unchecked"` | The power/ground verdict, **independent of the report's top-level `status`** (which stays exactly `NetlistComparer.compare()`'s own signal-connectivity result). `"match"` when the check ran and found nothing; `"mismatch"` when it produced findings; `"unchecked"` when it did not run — never a clean verdict on absent evidence. |
| `reason` | string \| `null` | Why the check did not run, for `status: "unchecked"`; the derivation note on the FinFET `gate-level-verilog` route's derived `"match"` (issue #5757 — the expanded-cell compare matched and a requested supply net (`options.supply_nets`) paired in `net_correspondence`, the reason naming which); `null` otherwise. The `unchecked` reasons, one of: a `reference.form` other than `"gate-level-verilog"` without `reference.gate_level_verilog` (such a reference carries its own power pins and nets, which the ordinary compare already checks; when the layout instantiates pin-only black-box cells (issue #2853), the reason also names them and says their pins, power/ground included, were compared by name as ordinary subcircuit-pin connectivity); `options.power_connectivity: false`; a `gate-level-verilog` reference on a FinFET deck whose compare did not match, which ran with `options.power_connectivity: false`, or whose requested supply nets (`options.supply_nets`, an empty list included) did not pair in `net_correspondence` (issue #5757 — the route grades a matched compare with at least one proven requested supply as a derived `"match"` and leaves this stub reason only when one of those inputs does not hold), or, with all of those holding, a device-less cell beneath the reference top declaring a pin the compare cannot grade (issue #11263 — a reason of its own that names every such cell and all of its pins; see "Gate-level Verilog references on a FinFET deck"); no power-pin universe derivable from the reference library's pin-order data; or a layout netlist whose instances declare none of those pins (e.g. an `--abstract-cell-lef` that never declared PG pins). |
| `power_pins` | array\<string\> | The power/ground pin names actually found on layout-side instances, upper-cased and sorted — what was checked, not what the library declares. `[]` when `status` is `"unchecked"`. |
| `power_pins_derivation` | object \| `null` | Issue #2076. Where `power_pins` came from: `rule` (a stable identifier for the derivation — `"declared-by-every-instantiated-master"` for a single-library reference, or — issue #2707 — `"declared-by-every-instantiated-master-per-library"` when the masters span several pin-order libraries; a future rule would be a new value, never a silent change of meaning for an existing one; issue #10160 changed how these two rules count fillers and tap cells without adding a value, and "Fillers and tap cells are counted together" above names the one kind of reference whose result changed), `masters` (the library cells the reference instantiates, upper-cased and sorted — the evidence the rule was applied to; a library cell declaring zero pins is no evidence, is skipped, and is absent — issue #8297, see "How the power-pin universe is derived" above; fillers and tap cells are listed one by one although the rule counts them together — issue #10160), `master_count`, `corroborated` (`true` only when the instantiated masters include at least two genuinely distinct declared-pin shapes — not merely more than one master *name*; two drive-strength variants of one logical cell declare the same shape and corroborate nothing), and `reason` (`null` when corroborated; otherwise what the evidence could not establish, including a same-shape-only multi-master case). Populated — never `null` — whenever `reference.form` is `"gate-level-verilog"` and `power_connectivity` was not disabled, even when the reference instantiates no cell of the resolved library at all (`masters: []`, `reason` naming that). `null` only when the check never attempted a derivation: a non-gate-level `reference.form`, or the `power_connectivity: false` opt-out. Under the per-library rule the object additionally carries `libraries` (additive; absent under the original rule): one `{library, masters, master_count, corroborated, power_pins}` record per library, `library` being `null` for cells from `reference.pin_order_files`. **Read `corroborated` before quoting `power_pins` as a coverage claim**: a `false` means this design gave the derivation nothing to cross-check against (see "How the power-pin universe is derived" above). |
| `instance_count` | integer | How many distinct layout-side instances carried at least one of those pins. `0` when `status` is `"unchecked"`. |
| `expected_nets` | object\<string, string\> \| `null` | The resolved `options.power_connectivity.expected_nets` mapping (upper-cased, key-sorted), or `null` when none was declared. |
| `unchecked_expected_pins` | array\<string\> | Issue #1978. `expected_nets` keys that named a power/ground pin no layout-side instance was actually observed to carry — a typo, or a PDK standard cell whose tie pin has no in-cell label/LEF port at all. Such a pin matches zero rows in `_power_pin_connections` and so produces zero findings, which reads identically to "checked and found correct" unless this field is consulted; a non-empty list means at least one declared expectation was never exercised by this run. Keyed by pin name, not by master: a key is listed only when no checked instance carried it, so a key checked on at least one master is omitted even when other masters' instances of the same pin were excluded (issue #8437 — an n-well pin the extraction bound on some masters only, see `well_pin_method`); read `excluded_pins[].cells` / `instance_count` for that uncovered part. A key excluded on every master is checked nowhere and is listed here like any other unobserved pin. `[]` on a clean check, and always `[]` when `status` is `"unchecked"`. |
| `unmatched_domains` | array\<object\> | Issue #8996. **Present only when `options.power_connectivity.domains` was declared** — a request without it reports the block it always did. One `{index, domain}` per declared entry whose glob matched no checked layout-side instance: the entry's position in the request list, and the entry as written. Nothing was graded for such an entry, which `status` and `findings` cannot distinguish from "checked and found correct"; read it exactly like `unchecked_expected_pins` and assert it is `[]` beside that field. `[]` when every entry matched. |
| `excluded_pins` | array\<object\> | Issue #4363. Power/ground pins set aside rather than checked, because the LEF given as `layout.abstract_cell_lef` draws them only on a well/substrate layer (`pwell`/`nwell`/`psub`/`nsub`/`subs` in the LEF `LAYER` name) — e.g. sky130's `VNB`/`VPB`. Decided from the pin's LEF layer, never its name. An abstract-cell probe of such a pin lands on whatever conductor crosses the well, so its per-instance net is arbitrary, and substrate continuity through the cells' taps is not modelled; checking it produced a spurious `power.inconsistent_pin_net`. Each entry is `{pin, cells, instance_count, reason}`. **Issue #8319 narrows it:** an n-well-layer pin (sky130 `VPB`, gf180mcu `VNW`) is checked instead — not listed here — whenever the layout netlist was extracted with the n-well body binding (see `well_pin_method`); a pin the extraction did not bind stays here, with a `reason` that depends on what is known: an inline run, or a pre-extracted `layout.netlist` whose header binds other pins, was extracted by this klt, so the `reason` says the extraction declined the binding (a non-well access point such as a metal label, or an instance missing the `nwell` conductor; see the extraction warnings) and that a re-extract gives the same result; a pre-extracted netlist with no binding header at all is indistinguishable between one made before #8319 and one where this klt bound nothing, so its `reason` offers both and advises re-extracting only for the first. Substrate-layer pins (`pwell`/`psub`/`subs`: sky130 `VNB`, gf180mcu `VPW`) are listed here too when `expected_nets` does not name them, or when no GDS is available: abstract-cell extraction binds them to the deck's synthesized substrate global, which cannot tell a tied substrate from an untied one. **Issue #8325:** a substrate-layer pin that `expected_nets` names and a placed instance carries, in a run whose `layout` is a GDS (`layout.file`) this klt extracts itself, is checked instead -- not listed here -- from a flat NMOS bulk-net analysis of the same GDS, scoped to the devices inside the cells that declare the pin (see `substrate_pin_method`); a pin that analysis could not answer stays here with a `reason` naming the cause: a pre-extracted `layout.netlist` (no GDS to analyse -- rerun `klt lvs` on the GDS to check it), a failed flat extraction (the error is quoted), a layout with no NMOS device, or no NMOS device inside a placed instance of the cell(s) that declare the pin (bodies elsewhere in the layout are not evidence about it). A pin that only an unplaced LEF macro declares has nothing to be checked on: it is in `unchecked_expected_pins` alone. A pin excluded on *every* master appears in neither `power_pins` nor `findings`. The n-well binding is decided per master (see `well_pin_method`), so after #8319 one pin name can be checked on some masters and excluded on others (issue #8437): such a pin appears in `power_pins` *and* here, its `findings` cover only the checked masters' instances, and this entry's `cells` and `instance_count` give the uncovered part — a `VPB` in `power_pins` does not mean every instance of it was checked. The metal power pins are still checked in full. If *every* declared power pin is excluded the status is `"unchecked"`. `[]` when nothing was excluded (always, without `layout.abstract_cell_lef`). `layout.abstract_cell_lef` may accompany either an inline-extraction layout or a pre-extracted `layout.netlist` (issue #5842, disclosure-only there). |
| `well_pin_method` | object \| null | Issue #8319, additive. Which method answered the well-pin expectations: `{"method": "abstract-well-conductor", "pins": [...]}` when at least one n-well-layer LEF pin (from `layout.abstract_cell_lef`) was checked — each abstracted instance's pin was bound by `klt extract` to the net its restored, merged n-well reaches, so a cut well tie shows as a floating net and a well tied elsewhere as that net, both reported as ordinary `findings` against `expected_nets`. `pins` lists the pin names it answered. Trusted when this run extracted the layout itself, or when the pre-extracted `layout.netlist` carries `klt extract`'s per-pin header comment `* klt: abstract-cell n-well body pin bound to the restored well conductor: <MASTER> <PIN>` for that master and pin (a binding for one master never qualifies another). `null` when no well pin was checked. |
| `substrate_pin_method` | object \| null | Issue #8325, additive (a sibling of `well_pin_method`, same shape -- widening that field to carry two methods would be a breaking change). Which method answered the substrate-layer pin expectations: `{"method": "flat-device-bulk", "pins": [...]}` when `expected_nets` named a substrate-layer LEF pin (from `layout.abstract_cell_lef`: sky130 `VNB`, gf180mcu `VPW`) and `layout` was a GDS this run extracted itself. Abstract-cell extraction binds such a pin to the deck's synthesized substrate global, so the abstract netlist cannot tell a tied substrate from an untied one; instead `klt lvs` runs a second, **flat** extraction of the same GDS (no abstraction, so the abstracted cells' taps and devices are seen; same deck, top, deck options, label layers and pin options, so its net names are the abstract run's) and reads the NMOS devices' bulk nets: the labelled ground rail when the tap cells tie it, `vsubs` (the synthesized global) when no tap survives, the wrong rail when miswired. **A pin is graded only on the NMOS devices attributable to it** -- those inside a placed instance of a cell whose LEF declares that pin, found from the extraction's own positional instance paths -- never on the whole layout, so another master's or another DNWELL island's bodies neither blame a correctly tied pin nor vouch for a pin with no evidence of its own. Every such body must reach the net `expected_nets` declares for the pin, else the pin gets one `power.unexpected_pin_net` finding (see `findings[].nets[]` for how its counts read). A body on the deck's synthesized substrate identity (`vsubs` or a DNWELL island's `vsubs_iso<n>`) never matches a declared rail, even one named `VSUBS`: a drawn net that differs from it only in case is a different conductor, and the finding says so. Bulk nets that share a name are told apart the way the power rows are (issue #11233; see "Nets that share a name" under "The finding rules"): bodies on two disjoint nets both labelled `VSS` are a mismatch naming `VSS$1`, where they read as one tied network and matched. Reported at pin-name level: no per-instance listing is given, so a finding names the net reached, never a placed cell. `pins` lists the pin names it answered. The flat extraction runs **only** when a placed substrate-layer pin is named in `expected_nets` and the run needs a fresh census. With `keep_extracted: true` a completed census can serve later `resume_extract: true` runs. On a ~6,200-device GF180 digital top the flat extraction measured 3.4–4.2 s and under 188 MiB. `null` when no substrate pin was answered (not named, no placed instance carries it, no GDS, or indeterminate -- see `excluded_pins`). A block whose only checkable power pins are such pins is a real verdict (`match`/`mismatch`) carrying the resolved `expected_nets`, with every declared pin nothing observed left in `unchecked_expected_pins`. |
| `findings` | array\<object\> | One entry per offending **pin name** (never per instance) — see the rule table above. With `domains` declared (issue #8996), one entry per offending *grading group*: the instances a declared entry claims, and those no entry claims. An entry about a declared domain carries that entry's `domain_index`; every other finding has no such key. `[]` on a clean check. |
| `finding_count` | integer | `len(findings)`. |
| `findings[].nets[]` | array\<object\> | Per finding, the nets that pin reached, each with the exact untruncated `instance_count` and a bounded `instances` sample (at most 10 `{circuit, instance, cell}` entries, with `instances_truncated` saying whether anything was left out). A real routed block puts hundreds of instances on one rail; a finding that dumped all of them would bury the few that differ. A `net` of `null` is an unconnected pin. For a pin in `substrate_pin_method.pins` (issue #8325) the units are NMOS devices, not placed instances: each `net` is a bulk net the flat extraction found for a device attributable to the pin (spelled `VSS$1` when another net of the circuit shares its name, issue #11233 — see "Nets that share a name" under "The finding rules"), `instance_count` counts the NMOS devices whose body reached it (on the finding, the attributable devices the answer rests on), and `instances` is always `[]` with `instances_truncated: true` because no per-instance mapping is reported -- the finding names the net reached, never a cell. |

**Reading `power_connectivity.status: "unchecked"` on a non-`gate-level-verilog`
reference (issue #1985).** The first `reason` case above — any `reference.form`
other than `"gate-level-verilog"` — deserves a second look before it is cited
as all-clear. On that path the check did not run, and the *only* thing standing
between a fragmented power grid and a top-level `status: "match"` is the
reference's own pin declarations: a well-formed SPICE reference declares
`VDD`/`VSS` as pins on every instance, so the ordinary signal compare really
does require rail continuity and the `reason`'s "the ordinary compare already
checks" claim holds. But that protection is exactly as strong as the reference's
own declarations — a reference whose instances declare placeholder or incomplete
power pins gives the comparer nothing to contradict, and a fragmented PDN slips
through under `status: "match"`. An org-wide audit (issue #1985's evidence) found
that five of seven committed digital layouts carrying an LVS `match` compare
against SPICE references — all five report `power_connectivity: "unchecked"`
under klt. They happened to be fine, but a fleet remediation policy of "re-run
LVS under new klt, check for `match`" would pass them on a technicality:
**"re-ran LVS, got `match`" is not, on its own, a complete power-grid signoff**
for a non-`gate-level-verilog` reference. Confirm the reference's own power pin
declarations are real (every instantiated cell declares its supply pins, as the
`"plain-element"` form requires of a schematic-equivalent netlist) or gate the
block through a `gate-level-verilog` compare, where `power_connectivity` does
run.

### Recommended usage

Run the default (consistency-only) check on any gate-level compare — it
costs nothing and catches the asymmetric miswires. For a block being taken
to signoff, additionally declare `expected_nets`, which is the only form
that catches a *uniformly* miswired design:

```json
"options": {
  "power_connectivity": {
    "expected_nets": {
      "VPWR": "VPWR", "VGND": "VGND", "VPB": "VPWR", "VNB": "VGND"
    }
  }
}
```

A design whose second supply domain rides on a pin name the first domain
also uses — one that routes the same pin name to two different nets *by
design* — declares that domain with `domains` (next section) and keeps the
audit. `"power_connectivity": false` remains the blunt opt-out for a design
whose domains cannot be named per instance; the response records that
opt-out in `reason` rather than reporting an empty result that reads like a
clean one.

### Several power domains: `domains` (issue #8996)

The consistency invariant above is single-power-domain. A design in which a
second supply domain rides on a cell type the first one already uses — most
instances tie `DVDD` to the main rail, one ties the same pin to a switched
supply, on purpose — reports `power.inconsistent_pin_net` on that pin, and
neither `expected_nets` nor `false` reaches `match`: the first names one net
per pin name, the second only opts out to `unchecked`.

`options.power_connectivity.domains` declares each further domain per
instance:

```json
"options": {
  "power_connectivity": {
    "expected_nets": {"VPWR": "VPWR", "VGND": "VGND"},
    "domains": [
      {"pin": "VPWR", "instances": "u_iso_*",
       "net": {"same_as": {"instance": "u_iso_1", "pin": "VPB"}}},
      {"pin": "VPB", "instances": "u_iso_*", "cell": "sky130_fd_sc_hd__*",
       "net": {"same_as": {"instance": "u_iso_1", "pin": "VPWR"}}}
    ]
  }
}
```

| Entry key | Meaning |
| --- | --- |
| `pin` | The power/ground pin name the entry is about, matched case-insensitively. |
| `instances` | An `fnmatch` glob on the instance name, matched case-insensitively. |
| `cell` | Optional `fnmatch` glob on the master (cell) name, narrowing `instances`. It narrows the instances the entry claims only: a `same_as` anchor may sit on any master. |
| `net` | The net those instances' `pin` must reach: a net name, or `{"same_as": {"instance": "<exact instance>", "pin": "<power/ground pin>"}}` — the net that instance's pin reaches. |

**What an entry does.** The instances it claims leave that pin's consistency
group and must each reach the entry's net. On another net they get the
existing `power.unexpected_pin_net`, with `expected_net` the entry's net and
`domain_index` the entry; on no net at all, `power.unconnected_pin`. The
instances no entry claims are graded exactly as before: by `expected_nets`
when it names the pin, otherwise by cross-instance consistency among
themselves. That is the precedence between the two keys — **a `domains` entry
wins for the instances it claims, `expected_nets` grades the rest** — and
both may be declared for the same pin. In the issue's own shape nothing has
to name the main domain's net: only the switched domain is declared, and the
main domain is the remaining group, consistent as ever. Every further domain
but one has to be declared, though: an undeclared one stays in the remaining
group and is still `power.inconsistent_pin_net`.

**Domains stay distinct.** A declared domain whose net an instance outside it
also reaches is `power.merged_domains` — the two supply domains are shorted
together. So is one whose instance a second entry naming the same net also
claims: the declaration splits one domain in two, and both entries are
reported, each naming the other. Each group is
internally consistent in that case, so without this rule a short between the
domains would pass as two clean ones. A `same_as` anchor is read off the
layout, never trusted: with the switched cell's supply and body on two
different nets each entry names the other's net, and both are flagged.

**Naming an anonymous net: `same_as`.** With `layout.abstract_cells` and no
top-level label, an extracted net is anonymous (`$1`, `$2`, …), and `klt
extract` does not promise the same numbering on another host or KLayout
version — an `expected_nets` entry that spells `$N` is not reproducibly
committable. `same_as` names that net by another instance's pin instead,
typically the domain's own body pin (`VPWR` anchored on `VPB` and `VPB` on
`VPWR`, the two supplies of one switched cell), so the committed request
carries no `$N`. The anchor is resolved from the same per-instance rows the
findings grade, across every master — `cell` does not narrow it — and the net
it names is folded to upper case, as a literal `net` is, so a lowercase label
in an in-process extraction (`vdd_sw`) compares equal. An anchor no checked instance carries — a misspelt name, a
pin outside this run's power-pin universe, or a well/substrate-layer pin in
`excluded_pins` — one that is on no net, or one whose rows reach several
nets is a clean application error (exit 1) naming the entry: it cannot name a
net, and guessing one would grade the domain against anything. For an anchor
no instance carries, the error goes on to name the checked instances that do
carry the requested pin — as extracted, at most ten, then `... and N more` —
or to state that no checked instance carries that pin (issue #9056). Anchors
are not chained; each resolves against the observed rows alone.

**Naming an instance.** `klt extract --abstract-cells` names each black-box
instance `<cell name>_<index>`, the index being its rank among its cell type
by `(x, y, transform)` in top-cell coordinates — `gf180mcu_fd_io__dvdd_1` in
the issue's reproducer, whose reference Verilog calls its two instances `a`
and `b`: the abstracted extraction does not carry the Verilog instance
names. The rank comes from klt's own placement sort, so it does not depend on
the order the stream lists placements in, nor on KLayout's net numbering; it
does change when instances are added, removed or moved. A pre-extracted
`layout.netlist` spells the name upper-cased (`NetlistSpiceReader`), which is
why the globs are folded. Those are the names of this run's extracted layout
netlist, whichever engine produced it: `klt extract`'s `X` cards list the
`klayout` engine's, not the ones the `klayout-runset` engine extracts on its
own (issue #9056). An entry whose glob matches nothing claimed no instance,
so nothing was checked for it: it is named in `unmatched_domains` and must
not be read as a pass.

A wrong-shaped `domains` value — not a non-empty array, an entry that is not
an object or carries an unknown key, a missing or blank `pin`/`instances`/
`net`, or a `net` that is neither a net-name string nor
`{"same_as": {"instance", "pin"}}` — is a clean application error (exit 1),
like every other option. `domains` is echoed verbatim as part of
`options.power_connectivity` and replayed by `--check --rerun`. On
`engine: "klayout"`, like the rest of the option, it is honored only for
`reference.form: "gate-level-verilog"`, and it applies to the pins the check
actually grades — not to a pin left in `excluded_pins` or answered by
`substrate_pin_method`. `engine: "klayout-runset"` honors it on the runset's
own extracted netlist too (issue #9022; see "klayout-runset" above), where
the instance globs match that netlist's instance names.

**Check `unchecked_expected_pins` alongside `findings`, not just
`status`.** Declaring `expected_nets` for a pin name and then reading
`status: "match"` is not, on its own, proof that pin was verified — if the
layout never actually carried an instance with that pin (see the field
table above), `status` is `"match"` because there was nothing to disagree
with, not because the pin was checked and found correct. A signoff gate
that wants "every pin I named was actually exercised" should additionally
assert `power_connectivity.unchecked_expected_pins == []`.
An empty `unchecked_expected_pins` does not imply no `excluded_pins`,
though: the field is keyed by pin name, so a pin checked on one master and
excluded on another is omitted from it (issue #8437) — a gate that wants
full coverage should assert `power_connectivity.excluded_pins == []` as
well.

## Negative controls: two independent corruptions

Per this issue's field notes, "LVS clean" alone is not evidence — a
mis-wired invocation that silently compares nothing also passes. A negative
control needs **two independent corruptions**, because they fail
independently:

- **topology** — short two nets that should be separate (`net.merged`), or
  split one net into two (`net.split`).
- **device parameters** — change one device's width without touching
  connectivity (`device.property`). This is the one that catches a compare
  that checks the connection graph and ignores parameters entirely.

`tests/test_lvs.py` exercises both independently, per this guidance.

### On a minimal cell, read the severities

`NetlistComparer` pairs devices from the *surrounding* net structure and only
then compares their parameters. On a cell small enough that the corrupted
device's own terminals are that structure — the canonical case being a
two-device inverter whose bulk terminals sit on their own substrate/well nets
rather than on the supplies — a parameter-only defect leaves it nothing to
anchor the pairing on. Its raw event stream degrades: an unmatched device on
each side, plus one unmatched net for every net only those two devices
touched, and no parameter event at all.

`klt lvs` recovers the intended signal from that stream (issue #282). When
exactly one device per side is unmatched, the two share a device class (by
name, or as an `options.device_class_pairs` pair — issue #9361) and terminal
set, every terminal lands on the same net on both sides, and a parameter
actually differs, the report gets the `device.property` entry the
negative control is looking for — with the `property: {name, layout,
reference}` naming the wrong parameter — and the collateral
`device.unmatched`/`net.unmatched` entries are downgraded to `severity:
"warning"`. So on a minimal cell:

- **filter on `severity: "error"`** and the width change is the only finding;
- `category_counts` still counts the collateral entries (they did happen, and
  `mismatches[]` never disagrees with the comparer's own log), so assert on
  `category_counts["device.property"]`, not on the exact `category_counts`
  dict.

The recovery is deliberately narrow, since a wrong claim would mask a real
connectivity defect: any additional unmatched device, a device-class
difference, or a terminal that lands on a *different* net on each side makes
it decline, and the degraded `device.unmatched` + `net.unmatched` cascade is
reported as-is, all at `severity: "error"`. Two corrupted devices in the same
minimal cell also decline — nothing in the event stream says which layout
device belongs to which reference device.

The recovery applies identically to both `request.layout` shapes (issue
#2317): the inline-extraction shape (`layout.file` + `layout.deck`) and the
pre-extracted shape (`layout.netlist`) reach the comparer through different
code paths but produce the same recovery. Every *name* the recovery compares
— device class, terminal, parameter, net — is matched case-insensitively:
SPICE names are case-insensitive and `NetlistSpiceReader` normalises them to
upper case, so the pre-extracted shape's SPICE round-trip has always compared
upper-cased names on both sides, while the inline shape has no round-trip and
keeps the deck's registered spelling verbatim (`nfet`, `vsubs`) against an
upper-cased reference side (`NFET`, `VSUBS`). An exact-name comparison
therefore silently declined every inline-shape recovery (#2317), degrading
the very same parameter defect to a plain `device.unmatched` +
`net.unmatched` error cascade — losing the actionable `w_um`-style finding
exactly on the shape a caller runs against a GDS. Case-folding is the
SPICE-honest reading of "same name" (the same case-insensitive convention
request-side device-class resolution already applies) and loosens nothing
structural: the pairing is still proven by the terminal-by-terminal net
correspondence, never by a name.

The verdict itself is unaffected either way: `status` and the exit code come
from `compare()`, which reports the mismatch in every one of these cases.

**Also worth knowing**: `klayout.db.NetlistComparer`'s default net matching
does not lock onto layout net *labels* to constrain the compare — a pure
pin/device-topology isomorphism is accepted even when net names differ
structurally (only a top circuit's own declared *pin order* is a hard
anchor). A clean LVS run therefore does not by itself establish that a
top-level pinout is correct; something else (e.g. comparing `pins[]` names
directly) has to check pin order.

## Machine-generated macro-scale fixture (issue #389)

`docs/cli/drc.md`'s own "Macro-scale, machine-generated (standard-cell)
layout" section documents running `klt drc`/`klt precheck`/`klt
layout-metrics` against a real `sky130_fd_sc_hd` GCD macro produced end to
end by `klt synthesize` + `klt place-and-route` (real Yosys + real OpenROAD,
see `tests/corpus/place_and_route/README.md`'s provenance note) — thousands
of instances, one level of real hierarchy, `met1`-`met5` routing. Issue #389
closed the one verb that macro-scale check left uncovered: `klt lvs`.

Applying "Negative controls" above to that same committed fixture
(`tests/corpus/place_and_route/gcd.gds.gz`, top cell `gcd`), via the
corpus round-trip / self-consistency methodology `#456` established for a
real OpenROAD-produced layout:

- **Clean self-compare.** Extracting the macro's own netlist (**4857
  devices**, 2048 nets, 541 pins across the flattened layout — re-measured
  against the fixture #1443 regenerated with #1442's row-rail fix applied;
  see `tests/test_power.py`'s docstring on the same fixture for why the
  exact counts shifted) and comparing the layout against it reports
  `status: "match"`, with every device accounted for on both sides
  (`counts.devices` layout = reference = matched = 4857 — no silently-
  dropped devices at this scale). The only mismatches are the same
  tap-coverage **warnings** the hand-drawn corpus round-trip already carries:
  one `device.body_unverified` (the synthetic-substrate net every NMOS body
  lands on, since sky130 draws no distinct NMOS tap layer — see
  [`docs/cli/extract.md`](extract.md), "Coverage"; no PMOS counterpart, since
  sky130's `well_label` names every PMOS body here) plus ambiguous-net and
  unused-device-class `topology` warnings. None are `error` severity.
- **Deliberately-broken variant.** Corrupting exactly one standard-cell-
  region transistor's drawn width in the reference netlist (`W=0.42U` →
  `W=1.0U` on a single device line, a pure `device.property` change leaving
  all connectivity intact) is caught: `status: "mismatch"`, exit 3, a single
  `device.property` entry (`severity: "error"`, `class: "nfet"`,
  `description`: "matched device parameter 'w_um' differs") naming that exact
  instance — correctly attributed to the one changed device, not smeared
  across the ~4800 unchanged standard-cell devices.

This is a **self-consistency** check (the layout's own extracted netlist as
its own reference), not an independent-reference LVS: a true golden-reference
check (translating `klt synthesize`'s gate-level Verilog netlist to SPICE)
is out of scope — no Verilog→SPICE bridge exists in this repo today. What it
establishes is that `klt lvs`'s extract-and-compare path scales to macro-
scale, thousands-of-device input without dropping devices, and that a single-
instance parameter defect in the standard-cell fabric is caught and correctly
attributed. See `tests/test_lvs.py`'s "Corpus round-trip: machine-generated
macro-scale fixture" tier for the regression pin.

## Mixed sky130_fd_sc_hd + analog-macro netlist (Epic #393 Phase 3, #456)

Applying "Negative controls" above to a genuinely **mixed** design: issue
#456 extracted a real mixed layout (a `klt gen diff_pair` analog macro
placed by `klt place-and-route`'s `request.macros` alongside ~15 real
`sky130_fd_sc_hd` standard cells — real Yosys + real OpenROAD, see
[`docs/cli/drc.md`](drc.md)'s own "Mixed sky130_fd_sc_hd + analog-macro
layout" section for the same artifact) and used its own extracted netlist
(256 devices: 129 nfet + 127 pfet) as the reference, per the two-independent-
corruptions negative-control methodology above — but with each corruption
placed in a **different domain** rather than both in the same cell:

- A `device.property` corruption on a standard-cell-region transistor (one
  of the ~254 devices contributed by the digital fabric — identifiable by
  device class/parameter combination unique to the standard-cell library)
  was caught: `status: "mismatch"`, a `device.property` entry naming that
  exact instance.
- A `device.property` corruption on one of the analog macro's own two
  transistors (identifiable by their unique `w_um`/`l_um` — the only nfet
  pair in the merged extraction matching the standalone macro's own
  reported device parameters) was caught the same way, naming that
  instance.
- The unmodified reference against the unmodified layout reports `status:
  "match"` (`counts`: 173/173/173 nets, 256/256/256 devices, 71/71/71 pins),
  modulo the two documented `severity: "warning"` entries above
  (`device.body_unverified`, the class-with-no-instances `topology` note).

This confirms `klt lvs` does not have an implicit single-domain assumption
that silently drops connectivity from either the analog macro or the
digital standard-cell fabric on a layout produced via `klt
place-and-route`'s `request.macros` field — a defect in either region's
devices is caught and correctly attributed regardless of which domain it
came from. See #456 for the full transcript (extracted reference, both
corrupted variants, and all three `klt lvs` runs).

## Composing macros with opposing `combine_devices` needs (issue #1552)

`klt gen-compose`-ing several already-independently-verified macros into one
top-level design, then running a single top-level `klt lvs` pass, can hit a
gap the whole-request `options.combine_devices` boolean cannot close: two
macros with genuinely opposing `combine_devices` needs, each already reached
at their own scope. `options.combine_devices_per_circuit` closes it by
letting each macro keep its own already-verified setting once composed.

Two macros, each its own `.subckt`, sharing a top-level `VPWR`/`VGND` rail:

- `macroa`'s layout draws its NMOS as two parallel W=0.325µm fingers (a
  common matching/drive-strength construction); its reference declares one
  lumped W=0.65µm device. It needs `combine_devices: true` to re-lump the
  fingers before comparing.
- `macrob`'s layout draws the *same-looking* two parallel W=0.325µm fingers,
  but its own reference deliberately keeps them as two separate
  device-for-device cards — the workaround for issue #1497's silent
  parameter-corruption risk in `Netlist.combine_devices()` at scale (a large
  binary-weighted unit-capacitor array, in the original report; two devices
  is enough to reproduce the shape here). It needs `combine_devices: false`
  so nothing folds it.

Composed under a shared rail and flattened for comparison (mirroring `klt
extract`'s always-flat layout output — see `options.flatten_layout`/
`options.flatten_reference` above), **neither** whole-request setting gets
both macros right at once:

- `combine_devices: false` never folds `macroa`'s fingers, so it mismatches
  against `macroa`'s lumped reference (`device.unmatched`).
- `combine_devices: true` folds `macroa` correctly — but `Netlist.
  combine_devices()` is a whole-netlist operation, applied symmetrically to
  *both* the layout and reference netlists, so it also folds `macrob`'s
  identical-looking fingers on **both** sides. The compare still reports
  `status: "match"` (both sides were folded the same way), but it has
  silently collapsed `macrob`'s own already-verified device-for-device
  reference down to one lumped device too — visible only as `counts.devices`
  dropping below the honest per-macro total, not as any mismatch entry.

`options.combine_devices_per_circuit` gives each macro its own setting,
applied via `Circuit.combine_devices()` before either side is flattened, so
`macrob`'s circuit boundary is never crossed by `macroa`'s combine choice
even after the top-level rail connects them:

```json
{
  "layout": { "netlist": "composed.layout.spice", "top": "top" },
  "reference": { "netlist": "composed.reference.spice", "top": "top" },
  "options": {
    "combine_devices_per_circuit": { "MACROA": true, "MACROB": false },
    "flatten_layout": true,
    "flatten_reference": true
  }
}
```

This reports `status: "match"` with the honest device count (`macroa`'s
folded 2 plus `macrob`'s real, uncombined 3 — 5 total, not `combine_devices:
true`'s silently-corrupted 4), plus the two `topology.flattened` disclosures
from the flatten step. Note the upper-case `"MACROA"`/`"MACROB"` glob keys —
`NetlistSpiceReader` upper-cases circuit names read back from SPICE, so a
pattern written in the source `.subckt`'s own lower-case spelling would
silently match nothing (surfaced as a `combine_devices_per_circuit.unmatched`
warning, not an error — see below). The full runnable fixture (both SPICE
netlists and every request variant above) lives in `tests/test_lvs.py`'s
`test_combine_devices_per_circuit_satisfies_both_composed_macros_simultaneously`
and its neighboring tests.

**This worked example's `layout.netlist` is hand-written, not `klt
extract`-produced — that distinction matters.** `combine_devices_per_circuit`
only has something to scope against on a side that already has separate
circuits to match its glob patterns against, which is true of `macroa`/
`macrob` above only because `composed.layout.spice` was authored directly
with two `.subckt`s. Run the *same* top-level `klt gen-compose` + `klt lvs`
workflow against a layout side produced by `klt extract` instead — the
`layout.file` shape, or a `layout.netlist` that `klt extract` itself wrote —
and `combine_devices_per_circuit` is a no-op there: `klt extract` has no
hierarchical extraction mode (issue #1085 was closed without adding one), so
it always writes one flat `.SUBCKT` for the whole composed GDS, with no
per-macro boundary left for this option to scope on that side. See the
`options.combine_devices_per_circuit` field description below for the full
explanation and the currently-working alternative (issue #1552's option 3:
`klt extract --abstract-cells` plus a matching hand-authored reference).

## gf180mcu LDMOS PCell against a single reference device (issue #5277)

The PDK's own `nfet_10v0_asym` PCell extracts as **two** per-finger `nfet`
devices sharing a drain (`docs/cli/extract.md`, "Drain-extended LDMOS"), so a
one-device `nfet_10v0_asym` reference only matches after `options.combine_devices`
folds the fingers. Measured on klayout 0.30.13, gf180mcuA, PCell `w=4`, `l=0.6`
(`klt gen --pdk-pcell gf180mcu_klayoutapi/nfet_10v0_asym`):

```json
{"layout": {"file": "ldmos.gds", "deck": "gf180mcu"},
 "reference": {"netlist": "ref.spice", "form": "subckt-call"},
 "options": {"combine_devices": true}}
```

```spice
.SUBCKT nfet_10v0_asym_0 B D G S
X1 D G S B nfet_10v0_asym L=0.6U W=8U
.ENDS
```

Result: `status: "match"` (1 device, 4 nets), the two `W=4U` fingers folded to
`W=8U`. Conditions, all measured:

- **Label the layout** with Metal1 text (layer 34/10) on the centre drain
  stripe (`D`), both gate pads (`G`), both source stripes (`S`) and the tap ring
  (`B`). Two same-named labels on *unconnected* metal are **not** merged: the
  raw PCell extracts pins `G`/`G$1` and `S`/`S$1`, and `combine_devices` then
  folds nothing (`device.unmatched` 3, `net.unmatched` 10).
- **Strap the fingers' gates together and their two source stripes together**
  in Metal1 (the PCell leaves them separate). Only devices sharing D, G, S and
  body are parallel and foldable.
- Without `combine_devices` the same strapped layout reports `device.unmatched`
  (2 layout devices vs 1 reference); a reference with `W=6U` reports
  `device.property` on `w_um`, so the folded width is really compared.
- `form: "subckt-call"` is needed for an `X`-card reference using the
  `nfet_10v0_asym` model name.

Only the NMOS PCell was exercised; `pfet_10v0_asym` was not. The PCell also
trips 17 known DRC false positives, waived as described in `docs/cli/drc.md`
("Known false positives: the PDK's own `nfet_10v0_asym` PCell").

## Large flat designs: deadline, heartbeat and manual hierarchy (issue #4165)

`NetlistComparer.compare()` is a single blocking call. On a flat design of
tens of thousands of devices built from thousands of repeated cells it can run
for tens of minutes with no output, which looks identical to a hang.

- **Heartbeat.** While the compare runs, `klt lvs` writes a line to **stderr**
  every 30 s (`klt lvs: comparing netlists, 120s elapsed (layout_devices=...)`).
  stdout stays pure JSON. With `options.compare_timeout_s` set the lines come
  from the waiting parent process. Without it the comparer runs in the
  `klt lvs` process itself and **holds the interpreter lock for the whole
  call** (measured on KLayout 0.30.14: a helper thread cannot run during
  `NetlistComparer.compare()` at all), so that line's own thread never gets
  to write; the open `compare` stage's forked heartbeat then writes
  `klt lvs: compare still running (…s in stage, …s total)` for it instead
  (issue #11647, see the next bullet). A line is never waited for (issue
  #10747): while stderr is a pipe that is full and not being read, or its
  reader has gone, the heartbeat is skipped and the run ends with the report
  and exit code it has when stderr is read, the deadline included. The lines
  resume once there is room again.
- **Run stages (issue #10074).** The work around the extraction runs long on
  a large gate-level block too, so `klt lvs --progress` names each phase on
  stderr as it starts and finishes, in the order the run executes them:

  | Stage | What runs in it |
  |---|---|
  | `reference_conversion` | A `gate-level-verilog` reference resolved and converted to SPICE. Runs **before** the extraction; no other `reference.form` has it. |
  | `extract_layout` | The inline `layout.file` extraction (next bullet). |
  | `reference_preparation` | The reference read, which reuses that conversion, and its pre-compare transforms: alias joins, the power-connectivity check, the power-only prune, per-circuit combine, flatten. |
  | `netlist_preparation` | Stack normalisation, circuit selection, deck resolution and the whole-netlist device combine. |
  | `compare` | The engine's compare with its setup and the classification of its result, for either engine. |

  For example (the times are illustrative):

  ```text
  klt lvs: reference_conversion started (0s total)
  klt lvs: reference_conversion finished in 41.3s (41s total)
  klt extract: extract_layout started (0s total)
  ...
  klt extract: extract_layout finished in 4315.6s (4316s total)
  klt lvs: reference_preparation started (4357s total)
  ```

  These stages are written with a `klt lvs:` prefix and count `total` from
  the start of the run; the extraction keeps its `klt extract:` lines, whose
  `total` counts from the start of the extraction. Every 30 s of the run,
  the stage open at that moment writes
  `klt lvs: <stage> still running (…s in stage, …s total)`. A single KLayout
  call that holds the interpreter lock stops the thread that writes it, so
  with a descriptor stderr (every `klt` process) a forked heartbeat writes the
  same line once the thread has been silent for the stage for 90 s, and then
  every 30 s, until the thread reports again (issue #11647): the compare of
  a block whose `compare` stage runs for hours names it throughout, as the
  extraction now does through its own silent stretches. The defaults are the
  extraction's: without the flag only the heartbeat is written, and only when
  stderr is not a TTY; `--no-progress` writes none of it. While the
  `klayout` engine's comparer itself runs, the heartbeat above is the one
  periodic line and the `compare` stage's own is paused, so that stretch gets
  one line per interval rather than two — from whichever of the two can
  write. Inside `reference_preparation`, the `substrate_bulk` stage names the
  observed substrate pins in `options.power_connectivity.expected_nets` that
  triggered the check. It announces a fresh flat extraction or reuse of a
  retained census. On a fresh pass the `klt lvs:` lines for `read_layout`,
  `device_extraction` and later stages follow that announcement. The report
  carries the same stages as `timing.stages` (issue #11432) -- see the `timing` row under "Top-level
  fields" -- so a slow stage is attributable from the JSON alone; the inline
  extraction is the `extract_layout` entry there, with its own sub-stages
  under `timing.extract_layout`.
- **Inline-extraction progress (issue #4347).** `layout.file` extraction of a
  large block can also run for minutes. `klt lvs --progress` writes
  `klt extract`'s stage start/finish lines plus a 30 s heartbeat to stderr;
  by default only the heartbeat is written, and only when stderr is not a TTY.
  `--no-progress` forces it off. stdout stays pure JSON. The long GIL-holding
  `LayoutToNetlist.extract_netlist()` call is announced on entry by an
  `l2n_extract_netlist started (…s total) -- no further output until it
  returns` line (issue #8469), so its silence is not mistaken for a hang;
  see `docs/cli/extract.md`'s "Progress and timing". With
  `layout.abstract_cells` the extraction's sub-stages are narrated too:
  `region_preparation`, `netlist_postprocess` and, inside it,
  `abstract_cell_wiring`, whose heartbeat and `finished` line carry
  `-- done/total instances` across every matched cell type (issue #10075).
  The passes after the last instance -- `abstract_cell_pin_joins` and
  `abstract_cell_tied_pin_check` -- are stages of their own, so the heartbeat
  never shows the full count while they run (issue #11432). On a FinFET deck
  the stage is split into `device_recognition`, `l2n_extract_netlist`,
  `device_combination`, `pin_promotion` and `netlist_cleanup`, and the last
  three carry the netlist's device, net, circuit and subcircuit counts on
  their heartbeat (issue #12536; see
  [Extraction steps on a large block](#extraction-steps-on-a-large-block-issue-12536)).
  For measured sky130 stage times on repeated cells, see the
  [hierarchical extraction benchmark](extract.md#hierarchical-sky130-extraction-benchmark).
- **Deadline.** Set `options.compare_timeout_s` to bound the compare. On
  expiry the report is `status: "inconclusive"` with a `compare.timeout`
  entry, and the exit code is 4 (the same as `klt equiv` timeouts). Treat it
  as "no verdict", not as a failure of the design. The budget also covers
  `options.derive_net_anchors` (issue #9163): it applies per compare pass,
  each pass's refinement is paid from its own fresh budget before the
  compare gets the remainder, the check between the refinement's phases is
  not preemptive (a pass overruns by at most one phase), and an expiry in
  the optional neutral-name retry keeps the first pass's `mismatch` and adds
  a `compare.retry_inconclusive` warning. See "Derived net anchors" above. A
  compare with a deadline runs in a child process, which is killed when `klt`
  (or the Python process that called `run_lvs`) ends, however it ends. A
  daemonic `multiprocessing` worker, such as one of a `multiprocessing.Pool`,
  may not start that child, so a deadline is an error there.
- **Resuming without extracting again (issue #11647).** A cap the compare
  outlives used to discard the extraction before it, two hours on the
  block below. Run with `options.keep_extracted: true`: the extracted
  netlist is retained at `<request-dir>/.klt/lvs/<top>.spice`, and a
  `<top>.spice.checkpoint.json` beside it records SHA-256 digests of the
  layout and the retained netlist, the deck and its content hash, every request input that shapes the
  extraction (`layout.hierarchical` and each `abstract_cell_lef` file's
  content hash among them), and the klt and KLayout versions that produced it. Re-run the
  same request with `options.resume_extract: true` and the netlist is read
  back instead of extracting: `klt lvs: extract_layout resumed from <path>`
  on stderr (any progress mode but `--no-progress`), and the report's
  `layout_checkpoint` block says so in JSON. The checkpoint is used only
  when both file digests, the deck, extraction inputs and KLayout version all
  match; otherwise the run extracts as before, says why
  (`extract_layout runs again: <reason>`), and records the reason under
  `layout_checkpoint.reason`. A resumed report compares what a
  pre-extracted `layout.netlist` run compares: the verdict, `counts` and
  `abstracted_cells` are the first run's, circuit names are spelled as
  SPICE reads them (`top` is `TOP`), the classes-extracted-none advisories
  do not arise, and `net.merged`/`net.split` entries carry no layout
  location — there is no extractor to read one back from. The drawn labels
  [`pin.short`](#pinshort-one-layout-net-connects-two-reference-ports) reads
  are recorded in the checkpoint, so a resumed run reports it as the first
  one did; a checkpoint written without them is not used.
  The optional substrate-pin check retains its own
  `substrate-bulk-<digest>.json` in the same directory. Its input key covers
  the layout bytes, selected top, deck contents and options, pin and label
  settings, and klt and KLayout versions. The check validates the census
  before grading the current rail expectations. `--check --rerun` takes
  fresh evidence for both extractions.
- **Bounding the problem by hand.** `flatten_reference: true` forces the worst
  case for large regular designs. Inline extraction with a planar deck hands
  the comparer one flat circuit, so there is no built-in cell-by-cell mode; to
  approximate one, compare each repeated cell as its own request (extract or
  abstract that cell, and compare it against the matching reference
  subcircuit), then compare the top level with those cells black-boxed on both
  sides (`layout.abstract_cells` and a reference that instantiates the cells as
  subcircuit calls). Each request is small and gets its own verdict. This does
  not apply to a FinFET (`asap7`) deck: its extraction keeps the layout's
  hierarchy, and it refuses `layout.abstract_cells` (see
  [Extraction steps on a large block](#extraction-steps-on-a-large-block-issue-12536)).
- **Not provided.** Net-ambiguity or symmetric-backtracking statistics:
  KLayout's comparer is not known to expose them, so a slow match cannot be
  told apart from a mismatch beyond the deadline.

### Abstracted-cell compares at scale (issue #11647)

**The report.** `klt lvs` 0.10.0, KLayout 0.30.14, curated deck `sky130`,
one top with about 1.6 M instances — about 470 k abstracted standard-cell
instances of one library and about 1.1 M via cells, a 16.5 MB OASIS —
against the as-built `gate-level-verilog` of the same block (24 MB, about
470 k cell instances), `flatten_layout: false`, on an idle 32-vCPU host.
The extraction finished in 6,954 s and was then followed by 21,831 s
(6 h 3 min) of nothing, on one core, until the job's 8 h cap; an earlier run
on another host was silent for 3,918 s the same way. Neither run reached a
verdict, and the output could not say whether the time went to the
reference read or to the compare. The 0.10.0 output also went silent for
3,047 s inside `device_extraction`, past the documented `l2n_extract_netlist`
silence: a native stretch that held the interpreter lock with no note. Both
silences are now covered by the stage heartbeat above.

**Measured: instance count alone is not the cost.** On 2026-12-28, with klt
`0.10.15.dev47+gd58ad3fb7c9d` and KLayout 0.30.14 on a `loom-crew-11`
dispatch host (Xeon Platinum 8488C, one process under `nice`), a synthetic
flat top of N pin-only stub instances drawn from five cell types (two to
four signal pins each beside `VPWR`/`VGND`; every input driven by an earlier
instance's output or one of six top-level pins), layout side with anonymous
internal nets and reference side with names — the shape
`layout.abstract_cells` with a `gate-level-verilog` reference hands the
comparer — was compared with one `NetlistComparer.compare()` call:

| instances | compare | peak RSS |
| --------: | ------: | -------: |
| 8,000     | 1.1 s   | 121 MB   |
| 32,000    | 13.0 s  | 247 MB   |
| 128,000   | 34.9 s  | 752 MB   |
| 512,000   | 236.9 s | 2.7 GB   |

All four reached `match`. Time grows roughly as N^1.5 over the range (64x
the instances for 215x the time), with a sharply superlinear step from 8 k
to 32 k (12x for 4x) and a near-linear one from 32 k to 128 k. So half a
million abstracted instances compare in four minutes when each one's
neighbourhood tells it apart; a 470 k-instance compare that runs for six
hours is being spent on ambiguity, not on size. Two shapes produce it:

- **Identical instances on indistinguishable nets.** The regular array
  below is the extreme case (over 10 minutes at 24 k devices flat). A
  standard-cell block is close to it wherever many cells of one type share
  the same few neighbours' topology; `options.anchor_top_level_pins` (on by
  default for this form) anchors the top's pins only, and a block has a
  handful.
- **Layout-only hierarchy.** A cell the layout instances and the reference
  does not — via, fill and other physical-only cells that were not
  abstracted — is a subcircuit instance with no counterpart, and every one
  is a candidate the comparer has to rule out. Which of the two applied to
  the reported block is not recorded: nothing in that run's output could
  say. The `compare` stage's heartbeat and `options.compare_timeout_s`
  now bound it, and `layout_checkpoint` keeps the extraction from being
  paid again on the next attempt.

**A recipe for a ~1 M-instance flat-top gate-level compare.**

1. Abstract every cell the reference does not model, via cells included
   (`layout.abstract_cells` patterns, with `abstract_cell_lef` for their
   pins), so the layout instances what the Verilog instances and no more;
   a cell abstracted on one side only is reported, not resolved.
2. Give the comparer anchors where the topology cannot:
   `hints.same_nets` for named nets, or `options.derive_net_anchors`.
3. Bound the compare with `options.compare_timeout_s` and run with
   `options.keep_extracted: true`. Budget for a second, whole-layout flat
   extraction before the compare if `options.power_connectivity.expected_nets`
   names a substrate-layer LEF pin on a placed cell (for example, sky130
   `VNB`). On a layout with roughly 470,000 placed cells, the reporter
   measured 1,424 s for abstract extraction and over 14,000 s in
   `l2n_extract_netlist` alone before the flat run was interrupted
   ([issue #12259](https://github.com/2AMLogic/klayout-tools/issues/12259)).
   The `substrate_bulk` progress lines identify the triggering pins and
   whether the run extracts or reuses evidence.
   A completed flat census is saved under `<request-dir>/.klt/lvs/` before
   the compare. Set `options.resume_extract: true` on a retry to reuse the
   layout checkpoint and the census. Changing only an expected rail regrades
   the retained body nets. A missing, damaged or incompatible census triggers
   a fresh flat extraction even when the layout checkpoint resumes.
4. Compare repeated cells as their own requests against their own
   reference modules and abstract them at the top, as "Bounding the problem
   by hand" describes; the top is then a graph of pin-only stubs the size
   of the table above.

**Reproduce:** `python scripts/lvs_abstract_cell_bench.py --size N` builds
the pair (seeded) and prints the compare's seconds and verdict as one JSON
line; bound a size with `timeout`, since the call holds the interpreter lock
for its whole run.

## Large regular arrays: keep the repeated cell hierarchical (issue #5310)

A flat compare of a regular array is the slow case, and the cost is superlinear
in device count. Measured with `scripts/lvs_array_bench.py` (an R x C array of a
6-device bitcell, layout side with anonymised internal nets as extraction
produces them, one `NetlistComparer.compare()` call, single process, `nice`,
on a `loom-worker-N` dispatch host):

| devices | flat (all devices in the top circuit) | hierarchical (`BITCELL` x R*C) |
| ------: | ------------------------------------: | -----------------------------: |
| 384     | 0.11 s                                | 0.001 s                        |
| 1,536   | 1.4 s                                 | 0.004 s                        |
| 6,144   | 19.6 s                                | 0.02 s                         |
| 24,576  | not finished after 10 min (CPU-bound) | not measured                   |
| 49,686  | not measured (extrapolates to hours)  | 0.18 s `match`                 |

Flat time grows about 15x per 4x devices (roughly N^2). The cause is that the
identical bitcells cannot be told apart by their neighbourhood, so the comparer
backtracks. With the cell kept as a subcircuit on both sides it is compared
once, and the top level is a small graph of `R*C` instances.

**Bound.** A 49,686-device array compares in under 1 s hierarchical (0.18 s
clean, 0.2-0.3 s with a fault). `options.compare_timeout_s` repeats a finishing
compare in the report worker, so with it set the cost is at most 2x that, still under 1 s.
These are comparer times: extraction of a GDS is separate and not included.

**One broken instance is reported.** Same 49,686-device case, hierarchical:

- one cell wired to the wrong wordline (top-level wiring): `mismatch`, 0.33 s;
- a gate tied to the wrong net inside the cell definition: `mismatch`, 0.23 s.

### When to use it

Use it when the design is a regular array of one repeated cell and the
reference is, or can be written as, a hierarchical netlist with that cell as a
subcircuit. Give `klt lvs` hierarchical netlists on both sides (`layout.netlist`
and `reference.netlist`, each with the cell as a `.subckt` and no
`flatten_layout` / `flatten_reference`); the comparer then matches circuits
bottom-up. From a layout, extraction is flat, so the hierarchy comes from
`layout.abstract_cells` (see "Mixed-level LVS" above) plus one separate request
for the cell itself, as in "Large flat designs" above. A top level too regular
for the comparer to resolve on its own also needs net anchors:
`options.derive_net_anchors` derives them inside the compare ("Derived net
anchors" above), or `hints.same_nets` states them by hand. Both are measured
in "A large array from GDS" below.

### What it does not prove

- **Cell-internal correctness is checked once, not per instance.** A fault that
  is present in the cell definition is caught (and is caught in every instance).
  A fault that exists in only one *placed* instance of a hierarchical layout
  netlist cannot be seen inside the cell, because every instance is the same
  circuit by construction; only its connections at the top level are checked.
- **Top-level wiring is checked against the cell's pins.** Swapping two pins
  of a cell that is symmetric in those pins is an isomorphic circuit, and both
  the flat and the hierarchical compare report `match` for it, as they should.
- **GDS to verdict.** At CI size an abstracted array starting from a GDS
  reaches `match` in one request, and a broken top-level wire reports
  `mismatch` (`tests/test_lvs_regular_array.py`,
  `test_gds_abstracted_array_*`). The ~50k-device GF180 SRAM was measured
  out of band, not in CI; see "A large array from GDS" below.

### Request shape, GDS to verdict

```json
{
  "layout": {"file": "array.gds", "deck": "sky130", "top": "TOP",
             "top_cell_pins": true, "abstract_cells": ["BITCELL"]},
  "reference": {"netlist": "array_ref.spice", "top": "TOP"},
  "options": {"flatten_reference": ["BITCELL"]}
}
```

The reference carries a pin-only `.subckt BITCELL` stub (same name as the GDS
cell); `flatten_reference` flattens any other reference hierarchy but keeps the
stub. Verify the cell itself in a separate request, as in "Large flat designs".
Run it as a single `klt lvs` request; do not loop it.

**Pins.** Labels drawn *inside* the abstracted cell resolve that cell's
instance pins and do not become top-level pins, with `top_cell_pins` on or off.
Top-level pins come from labels drawn in the top cell; a label of the same text
drawn in the top cell is a real top-level pin. If the layout reports far more
pins than the reference, look for per-instance labels drawn in the top cell
and use `top_cell_pins`/`declared_pins` to restrict them.

Reproduce: `python scripts/lvs_array_bench.py --rows 91 --cols 91 --form hier
[--broken wiring|internal]`. CI runs a 12 x 12 instance of the same shape
(`tests/test_lvs_regular_array.py`).

### A large array from GDS: the GF180 256×32 SRAM (issues #5322, #9147)

The measured case is the GF180 256×32 SRAM from
[`2AMLogic/gf180-sram`](https://github.com/2AMLogic/gf180-sram): 8,192 bitcell
instances and 4,476 peripheral devices. Its top level is a graph of thousands
of identical instances, and the comparer cannot tell those nets apart by their
neighbourhood. Without hints the native comparer was still running after 30
minutes of CPU time on the intact macro and reached no verdict.

Two routes have been measured on it. The current one compares the macro as
committed and derives the anchors inside the compare (issue #9147). The
earlier one prepared the inputs by hand and stated 1,863 precomputed pairs
(issue #5322); it is kept at the end of this section as the historical
record.

**Inputs.** Four files from gf180-sram commit `4351c26`, each used as
committed except for the stub ([preparation, commands and reports of the runs
below](https://github.com/2AMLogic/klayout-tools/issues/9147#issuecomment-7465561736)):

- Physical, macro: `sram_256x32.gds`, compared as committed. Its SHA-256 is
  `6f676f00bea7d557c714a2cf58403ce512060a32fe4e0b88a5346166a3a9657c`. It has
  109 top-level labels and no pin text in its `sram_bitcell_6t` cell.
- Physical, leaf: `sram_bitcell_6t.gds`, the standalone labelled bitcell. Its
  five interface labels give the request's pin declarations, and it is the
  layout of the separate leaf request.
- Schematic, macro: `macro-with-stub.spice`, the `sram_256x32.spice` netlist
  with the bitcell definition replaced by a pin-only stub of the GDS cell's
  name, `.subckt sram_bitcell_6t BL BLB WL VDD VSS`, at all 8,192 calls. The
  periphery is kept as written.
- Schematic, leaf: `bitcell_6t.spice`.

**Request.** One `klt lvs` request per layout; extraction, anchor derivation
and comparison run in the same process.

```json
{
  "layout": {"file": "sram_256x32.gds", "deck": "gf180mcu",
             "top": "sram_256x32",
             "top_cell_pins": true,
             "declared_pins": ["A[0]", "...", "VDD", "VSS", "..."],
             "abstract_cells": ["sram_bitcell_6t"],
             "abstract_cell_pins": {
               "sram_bitcell_6t": {
                 "BL":  [[34, 10, 350, 2700]],
                 "BLB": [[34, 10, 4110, 2700]],
                 "WL":  [[30, 10, 180, 1010]],
                 "VDD": [[36, 10, 960, 2700]],
                 "VSS": [[36, 10, 2230, 1350]]
               }}},
  "reference": {"netlist": "macro-with-stub.spice", "top": "sram_256x32",
                "form": "subckt-call"},
  "options": {"flatten_reference": ["sram_bitcell_6t"],
              "derive_net_anchors": true}
}
```

- `layout.abstract_cells` black-boxes every bitcell instance, so the leaf is
  compared once, not per instance.
- `layout.abstract_cell_pins` declares the five pin texts the committed cell
  is missing, at the cell-local database-unit positions read from the
  standalone leaf (`30/10` is gf180mcu's `poly_label`, `34/10` its Metal1
  label purpose and `36/10` its Metal2 label purpose). They are drawn in
  memory, so the committed GDS is the file compared and the report's
  `environment.layout_sha256` is its digest.
- `options.flatten_reference` is the keep-list: every other reference
  subcircuit is flattened, and the pin-only stub stays hierarchical to pair
  with the layout's black box.
- `layout.declared_pins` restricts the boundary to the 109 schematic ports.
  Automatic `top_cell_pins` alone finds the same 109.
- `options.derive_net_anchors` derives the net pairs inside the compare
  ("Derived net anchors" above), so the request states no `hints.same_nets`.

**The `CLK` cut.** `broken-clk.gds` is the control. It is built from a fresh
read of the committed macro by removing the Metal2 box
`(323240, -248050, 323590, -247950)` in database units from the top cell,
which opens a 100 nm gap across the 350 nm-wide top-level `CLK` wire. `CLK`
is the only label on that wire and no Via1 or Via2 sits in the cut. Its
request is the one above with `layout.file` changed and nothing else.

**Results.** Measured on 2026-12-06 and 2026-12-07 on shared Linux
dispatch hosts, one process at a time under `nice 10`, with KLayout 0.30.13
and the default `gf180mcu` deck options. Each row is one request in a fresh
process. "Extractions" counts that process's calls to
`klayout_tools.lvs.extract_netlist_from_layout`. "Derived pairs" is what the
run's anchor derivation asserted: `derived_net_anchors.pair_count` in the
report, or the same count from the run's trace when no report was written.
The first two rows ran klt `0.10.1.dev696+g616a83edfe03`, before the tear
tolerance (issue #9147). The last three ran klt
`0.10.1.dev779+g2a47560fb31d` — `main` at `2a47560fb`, with issue #9179's
tear tolerance and issue #9194's `pin.open` — on a host whose load average
was 20 to 25 from other sweeps. At that revision the intact request gives
the same `match` and the same 1,863 pairs in 37 rounds (25.16 s).

| Macro | Request | Verdict | Exit | Nets (layout / reference) | Peripheral devices matched | Errors | Extractions | Derived pairs | Wall time |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Intact, as committed | as above | `match` | 0 | 1,863 / 1,863 | 4,476 / 4,476 | 0 | 1 | 1,863 | 24.25 s |
| `CLK` cut | as above, before issue #9179 | no verdict in 60 min | — | — | — | — | 1 | 0 | stopped at 3,600 s |
| `CLK` cut | as above, `layout.file` changed | `mismatch` | 3 | 1,864 / 1,863 | 4,476 / 4,476 | 1 | 1 | 1,862 | 23.16 s |
| `CLK` cut | the same plus `options.compare_timeout_s: 600` | `mismatch` | 3 | 1,864 / 1,863 | 4,476 / 4,476 | 1 | 1 | 1,862 | 24.22 s |
| `CLK` cut | as above plus `options.anchor_top_level_pins: true` (guarded by `compare_timeout_s: 600`) | `mismatch` | 3 | 1,864 / 1,863 | 4,474 / 4,476 | 4 | 1 | 1,754 | 39.30 s |

The intact report binds the committed files: `environment.layout_sha256` is
the macro's digest above and `environment.reference_sha256` is the stub's.
`error_count` is 0 and `mismatch_count` is 3, all warnings: a `bjt` device
class with no devices, the reference flattening and the derived anchors.
`abstracted_cells` lists `sram_bitcell_6t` with 8,192 instances and 5 pins.
Of the 24.25 s, the extraction took 15.6 s, the anchor derivation about 7 s
and the compare 0.4 s. With the tear tolerance the intact request is
unchanged: the same `match`, and the same 1,863 pairs in 37 rounds, pair for
pair the ones the derivation asserts with the rule switched off (14.71 s).

**Anchor provenance.** The intact report's `derived_net_anchors` block gives
`method: "connectivity_refinement"`, `pair_count: 1863`,
`skipped_occupied_count: 0`, `ambiguous_class_count: 0`,
`unmatched_class_count: 0` and `rounds: 37`. Of the 1,863 pairs, 109 pair a
labelled boundary net with the reference port of the same name and 1,754 pair
an anonymous layout net -- by the `$<cluster id>` expanded name of this
extraction -- with a named reference net. Two earlier runs of the same
request in fresh processes produced byte-identical reports (18.70 s and
19.04 s when the host was less loaded), so the names and the pairs are
stable across extractions of the same file.

**The cut keeps 1,862 anchors, and its one error is `pin.open`.** Before
the tear tolerance the cut macro's derivation asserted nothing: all 3,727
final net classes held nets from one side only. The `CLK` classes split in
the first refinement round and `VDD` and `VSS` followed in the second,
because the control block the `CLK` wire feeds also touches both supplies;
by the fourth round no net class held nets from both sides. The compare
then ran with no anchors at all -- the regime described at the top of this
section -- and was stopped after 60 minutes (3,600 s of wall time, about
3,300 s of it on the CPU) with no report. With the tolerance (issue #9179)
the same request derives 1,862 of the 1,863 pairs in 37 rounds; of its
23.16 s, the extraction took 13.1 s, the reference preparation and the
derivation 7.3 s and the compare 0.5 s. Only `CLK` is left out: its
labelled stub and its internal piece `$146` end in one-sided classes, as
does the reference `CLK`, so `derived_net_anchors` reports
`unmatched_class_count: 3`.

That run is `mismatch`, exit `3`, with `error_count: 1` and no
`hints.rejected` entry: the derivation asserted no pair for `CLK`, so
nothing was refused, and every device matches. The error is reported after
the compare, not by it. The labelled stub keeps the `CLK` pin and touches
nothing; `$146` still feeds the two gates of the clock buffer
`XCTRL.XCB1`. `kdb.NetlistComparer` pairs `$146` with the reference `CLK`
and leaves the pin-only layout net without a finding, so in the compare the
open clock shows only as `counts.nets` being `1864 / 1863` and as
`net_correspondence` holding `{"layout": "CLK", "reference": null,
"pin": true}`. After the compare `klt lvs` reads the two circuits, finds
a layout pin net that touches no device terminal and no subcircuit pin
where the reference pin's net is wired, and reports it
([`pin.open`](#pinopen-a-top-level-pin-is-open-on-the-layout-side-while-its-reference-pin-is-wired),
issue #9194): the entry's `net` is `{"layout": "CLK", "reference": "CLK"}`
and its `details.pin` is `CLK`. The compare's behaviour there is KLayout's
own, whatever the anchor options (issue #9194); on this macro this request
finishes only with the tear tolerance, so before it that finding had
nothing to be read from. A request that adds
`options.compare_timeout_s` as a guard gives the same report apart from
that echo. With `options.anchor_top_level_pins: true` the verdict is the
same `mismatch` and the report differs: the comparer refuses the `CLK` pin
anchor itself, so its `hints.rejected` entry joins the report, and
`net.unmatched` for `$146` and the two unmatched devices join it -- the last
row of the table, the four errors that revision (`2a47560fb`) reported, the
same four as the historical explicit-pair run below. Since issue #9928 that
run reports the `pin.open` entry for `CLK` beside the refused anchor, which
carries `details.pin_open: true`, so the open pin is stated specifically
there too.

**The leaf check is a separate request** with its own extraction, and it
needs no anchors:

```json
{"layout": {"file": "sram_bitcell_6t.gds", "deck": "gf180mcu",
             "top": "sram_bitcell_6t"},
 "reference": {"netlist": "bitcell_6t.spice", "form": "subckt-call"}}
```

It reaches `match` (exit 0): six devices, seven nets, zero errors.

#### Historical prepared-input runs (issue #5322)

The first route to a verdict on this macro prepared the inputs by hand. The
timings and verdicts here describe a GDS with the five bitcell pin texts
restored and a request carrying 1,863 precomputed pairs, not the request
above.

**Inputs.** Four files, prepared once
([preparation script](https://github.com/2AMLogic/klayout-tools/issues/5322#issuecomment-7113803529)):

- Physical, macro: `intact.gds`, `sram_256x32.gds` with the five bitcell pin
  texts (`BL`, `BLB`, `WL`, `VDD`, `VSS`) restored in its `sram_bitcell_6t`
  cell. The published GDS has 109 top-level labels and no in-cell pin text.
- Physical, leaf: `sram_bitcell_6t.gds`, the standalone labelled bitcell for
  the separate leaf request.
- Schematic, macro: `macro-with-stub.spice`, the `sram_256x32.spice` netlist
  with the bitcell definition replaced by a pin-only stub of the GDS cell's
  name, `.subckt sram_bitcell_6t BL BLB WL VDD VSS`, at all 8,192 calls. The
  periphery is kept as written.
- Schematic, leaf: `bitcell_6t.spice`.

**Request.** One `klt lvs` request per layout; extraction and comparison run
in the same process. `broken-clk.gds` is the labelled macro with the same
100 nm gap cut across the top-level Metal2 `CLK` wire.

```json
{
  "layout": {"file": "intact.gds", "deck": "gf180mcu", "top": "sram_256x32",
             "top_cell_pins": true,
             "declared_pins": ["A[0]", "...", "VDD", "VSS", "..."],
             "abstract_cells": ["sram_bitcell_6t"]},
  "reference": {"netlist": "macro-with-stub.spice", "top": "sram_256x32",
                "form": "subckt-call"},
  "options": {"flatten_reference": ["sram_bitcell_6t"]},
  "hints": {"same_nets": [["$1409", "..."], ["...", "..."]]}
}
```

- `layout.abstract_cells` black-boxes every bitcell instance, so the leaf is
  compared once, not per instance.
- `options.flatten_reference` is the keep-list: every other reference
  subcircuit is flattened, and the pin-only stub stays hierarchical to pair
  with the layout's black box.
- `layout.declared_pins` restricts the boundary to the 109 schematic ports.
  Automatic `top_cell_pins` alone finds the same 109.
- `hints.same_nets` carries the connectivity-derived pairs described next.

**Where the pairs come from.** The recorded runs below state the pairs by
hand: the caller computed them from connectivity, refining both netlists'
graphs together. Every net and device starts in a class given by its kind,
and each round re-classes a vertex by its kind and by its neighbours'
classes, until each of the 14,531 vertices on a side sat in a class of its
own. Two nets that end in one class are a pair; this macro gives 1,863. The
script is in the
[hint-derivation comment](https://github.com/2AMLogic/klayout-tools/issues/5322#issuecomment-7115183049).

The layout side of a pair is the extracted net's `Net.expanded_name()`. A net
that no drawn label reached has no stored name, and KLayout displays it as
`$<cluster id>`; `$1409` is one from these runs. `hints.same_nets` binds such
a net by that expanded name. **These names belong to this extraction.** They
are not drawn in the layout, and a pair list is specific to the inputs it was
derived from: regenerate it when the layout or the extraction settings
change. `klt extract` output and the report's `net_correspondence` spell the
same net `\$<cluster id>`; a hint takes the unescaped `$<cluster id>`.

**Results.** Measured out of band on a single host with KLayout 0.30.12 and
issue #5322's lookup change applied locally to `main`. Each run was one
GDS-start request with 1,863 pairs, and both sides had 109 boundary pins
([single-request results](https://github.com/2AMLogic/klayout-tools/issues/5322#issuecomment-7124075851)):

| Macro | Verdict | Exit | Nets (layout / reference) | Matched peripheral devices | Errors | Wall time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Intact | `match` | 0 | 1,863 / 1,863 | 4,476 / 4,476 | 0 | 204.02 s |
| `CLK` cut | `mismatch` | 3 | 1,864 / 1,863 | 4,474 / 4,476 | 4 | 204.30 s |

On the cut layout KLayout refused the `CLK` pair and reported the extra
layout net and two unmatched devices. The standalone leaf matched in its own
request: six devices, seven nets, zero errors.

The wall times above include inline extraction. They do not compare with the
sub-second figures in the table at the top of this section, which are
comparer times on pre-built netlists. They also differ from the earlier
two-stage measurement, which extracted to SPICE first and compared the
written netlists: there the intact comparison took 1.71 s after its own
extraction
([staged results](https://github.com/2AMLogic/klayout-tools/issues/5322#issuecomment-7115183049)).

CI does not run the macro. `tests/test_lvs_regular_array.py` keeps a
two-buffer GDS with one unnamed wire between its instances.
`test_gds_same_nets_hint_binds_an_unnamed_wire` reaches `match` (exit 0) on a
correct pair, and
`test_gds_same_nets_hint_refuses_a_wrong_pairing_of_an_unnamed_wire`
reaches `mismatch` (exit 3) with one `hints.rejected` entry when that wire is
paired with an incompatible reference net. `tests/test_lvs_derived_anchors.py`
runs the same GDS through `options.derive_net_anchors`: a single extraction
discloses the wire paired with the reference `WIRE`, a physical gap in the
bridge reaches a native `mismatch` with `IN` and `OUT` still asserted and
both fragments left to KLayout, and two wires with identical neighbourhoods
are left unasserted. `tests/test_lvs_derived_anchors_tear.py` keeps the
CI-sized form of the tear: four cells on shared `VDD` and `VSS` rails derive
a byte-identical block with the tolerance switched off, and one cut signal
wire costs that wire its pair and nothing else.

## Output file (`-o`, issue #4984)

`klt lvs <request> -o PATH` also writes the report envelope to `PATH`,
byte-identical to `--format json` stdout (gzip-compressed when `PATH` ends
`.gz`), written for match, mismatch and inconclusive runs alike; stdout and
exit codes are unchanged. An unwritable `PATH` is the standard error envelope
(exit `1`). The report is staged as a sibling temporary file and renamed into
place, so `PATH`'s parent directory must be writable; a failed write
preserves the previous file. Rejected with `--check`, which emits no run
report. Mirrors `klt drc -o` (#4393).

**A run ended by a signal (issue #12536).** If `SIGTERM` (what `timeout`
sends) or `SIGINT` interrupts a `klt lvs` run of the `klayout` engine, the
CLI writes an error envelope with `error.code: "interrupted"` to stderr.

```json
{
  "schema_version": 1,
  "error": {
    "command": "lvs",
    "message": "interrupted by SIGTERM during netlist_cleanup (5.9s in that stage) after 82.0s; no LVS verdict was reached",
    "code": "interrupted",
    "interrupted": {
      "signal": "SIGTERM",
      "stage": "netlist_cleanup",
      "stage_seconds": 5.91,
      "elapsed_seconds": 82.001,
      "counts": {
        "stage": "netlist_cleanup",
        "devices": 664,
        "nets": 39076,
        "circuits": 66,
        "subcircuits": 176421
      }
    }
  }
}
```

That envelope is a recorded one: `SIGTERM` sent 5.9 s into `netlist_cleanup`
of the 32,000-cell block of
[Extraction steps on a large block](#extraction-steps-on-a-large-block-issue-12536).

With `-o PATH` the same envelope is written to `PATH`, **replacing** whatever
an earlier run left there, so a stale `match` cannot be read as this run's
result. `error.interrupted` names the innermost stage that was open, the
seconds it had been open, the seconds since the run started, and the last
counts the extraction reported with the step that took them (`null` where
there is none; field by field in
[`docs/json-contract.md`](../json-contract.md#error-shape)). The file is an
error envelope, not a report: it has no `status` and no `mismatches`, `klt lvs
--check` answers `drifted` (exit `3`) for it and `klt signoff` grades it
`kind: "error"`, not passed. stdout stays empty.

**The process still ends by the signal.** Handling it is for the report
alone: once the envelope is written, `klt` sends itself the signal again, so
the run ends as it did before: a shell reports status `143` for `SIGTERM` and
`130` for `SIGINT`, `timeout` reports `124`, and a caller that checks for
death by the signal still sees it. There is no exit code of `klt`'s own to
read. For `SIGINT`, Python's `KeyboardInterrupt` traceback follows the
envelope on stderr, as it has always followed a Ctrl-C; the file at `PATH` is
the envelope alone. A program that calls the CLI in its own process with its
own handler for the signal gets the signal after the report, and exit code
`1` if it survives it. Signals the caller set to be ignored stay ignored.
For example, a background job that inherits an ignored `SIGINT` keeps running
after Ctrl-C.

The KLayout worker can be inside a single native call for an hour and cannot
react to a signal itself. The `klt` process that waits for it can: it notes
the signal, reads what the worker had already reported, writes the envelope
and ends the worker and every process it started. It looks for the signal
five times a second. The worker runs on until then, so the time of the signal
is the cutoff: a stage it opened, or a verdict or error it reached, after the
signal is not used. If a caller stops the whole job and the worker exits
first without a result, the CLI waits up to 0.2 seconds for its own signal
before reporting a worker failure. A report the worker had already sent when
the signal arrived is still emitted with its own exit code.

Writing the envelope never keeps the process from ending. If stderr is a pipe
that is full because nobody reads it, `klt` waits up to one second for room and
then drops the envelope there; a stderr that fails the write is skipped too. A
regular file at `PATH` is replaced as usual. A FIFO or device at `PATH` gets
the envelope only if it can take it at once, and the message on stderr says so
when it could not.

Not covered:

- **`SIGKILL`** cannot be handled. The run ends at once, writes nothing, and
  `PATH` keeps what it held; the worker is still ended with the `klt`
  process. A caller that escalates (`timeout -k 10 3600 klt lvs ...`) gets
  the envelope from the `SIGTERM` that comes first.
- `--check` and `--check --rerun`, `--backend batch`, and the `netgen` and
  `klayout-runset` engines keep the signal's default action. Those engines
  run in the `klt` process itself, where a handler could only act after the
  native call returned.

## Deck-pin assertion (`--expect-deck-hash`)

`klt lvs` accepts the same opt-in deck-pin assertion as `klt drc`
(issue #5806; the full rules are in [`drc.md`](drc.md), "Deck-pin assertion"):
pass the exact `provenance.deck.content_hash` value an earlier report recorded
and every later run vouches for those deck bytes.

```bash
klt lvs request.json \
  --expect-deck-hash sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad \
  --format json
```

- The comparison happens after the compare, against the run's own recorded
  hash, before anything is written or emitted. A **mismatch** is the error
  envelope (exit `1`) naming the deck, the expected and the observed hash —
  a deck bump becomes a loud, reviewed event instead of a silent re-score of
  locked expectations.
- A pre-extracted `layout.netlist` request records no `provenance.deck`
  hash unless `layout.deck` is given, so an assertion against that shape
  **fails loudly** rather than passing vacuously. With `layout.deck` the
  assertion covers that LVS-time deck; the extraction deck a request inherits
  through `layout.extract_report` (issue #11045) rides under
  `provenance.extraction_deck`, which this flag never reads — `klt lvs
  --check` compares that hash instead.
- The value must be the `sha256:<64 hex>` form `provenance.deck.content_hash`
  emits; anything else is a usage error (exit `2`) before the compare runs.
- A **matching** run reports exactly what a run without the flag does, apart
  from the per-run `timing` object: no exit-code change, no report field, no
  `schema_version` bump.
- Rejected with `--check`, which re-verifies the committed report's own
  recorded deck hash instead.

## A verdict that flipped after a toolchain bump (issue #10304)

A layout that compared `match` under one `klt` build can report `mismatch`
under a later one with no design edit. A deck revision or a change to the
extraction or comparison code can affect the result on the same bytes. The
`mismatch` report lists the devices and nets that failed to pair exactly as
it would for a real layout error, and it carries no memory of the earlier
`match`. Three readings separate the cases, and all three start from the
**earlier report** — keep it (`--format json`, committed beside the design).
When a report cannot locate its own inputs, pass them with `--layout` and
`--reference` ("Explicit inputs" under "`--check` / `--rerun`" below).

1. **Did an input change?** `klt lvs --check <earlier report>` (cheap mode)
   re-hashes the layout, the reference and the deck. If every hash reads
   `[OK]` in text output (`match: true` for each `checks[]` entry in JSON),
   the checked bytes match the earlier report.
   `[DRIFTED] environment.layout_sha256` is a layout change.
   `[DRIFTED] provenance.deck.content_hash` can indicate a deck revision.
   When the only failures are known curated-deck hashes that changed, JSON
   includes `"deck_only_drift": true` and text includes a `note:` line.
   The result has `status: drifted` and exit `3` ("Deck drift alone"
   under "`--check` / `--rerun`" below).
2. **Did the build change?** Read each `[DRIFT] provenance.*` line after
   the hash checks, or each `advisories[]` entry in JSON.
   `provenance.klt_version` identifies a change in the `klt` build.
   A change in the KLayout Python wheel appears as
   `provenance.klayout_version` or, for a binary-backed report, as
   `provenance.klayout_module_version`. These advisories leave the check
   status and exit code unchanged. If every hash is `[OK]`, the check
   still prints `status: match` and exits `0`.
3. **Does this build compare those bytes differently?** `klt lvs --check
   <earlier report> --rerun` (full mode) re-runs the compare under the
   current build from the report's own inputs. If the layout and reference
   hashes matched in step 1, a `status` drift row from `match` to `mismatch`
   confirms the flip on the same design bytes. Text output shows the drift
   rows. With `--format json`, look for
   `{"field": "status", "committed": "match", "fresh": "mismatch"}` in
   `drift[]` and inspect the new mismatches in the embedded `fresh` report.
   Other rows can reflect fields the newer build added or recomputed, such
   as `counts.*` or `body_verification.*`. The version advisories from
   step 2 are excluded from `drift[]`.
   For a pre-extracted layout, this step reuses the supplied netlist.
   To test the installed extraction deck, follow "Deck drift alone" below.

```text
status: drifted
  [OK] environment.layout_sha256
  [OK] environment.reference_sha256
  [DRIFTED] provenance.deck.content_hash
      expected: sha256:c3f2cce4…
      actual:   sha256:51626a28…
  note: only the curated deck differs among the checks that ran
        (this does not show the verdict holds under the new deck)
  [DRIFT] provenance.klt_version: 0.9.2 (report) vs 0.10.11.dev90+g20da29826b34 (current)
```

The layout and the reference are the bytes that matched; the deck moved, and
so did the build. To re-create the earlier verdict from the report alone,
run the build that produced it in a throwaway environment on the same
inputs. For a deck hash a release shipped, resolve the hash to its release
with `klt deck resolve --content-hash <hash>` and run that release
([`deck.md`](deck.md#reproducing-a-run-under-a-pinned-deck)). For a hash
`klt deck resolve` exits `1` on — unreleased, the usual case for a report
whose `provenance.klt_version` is `X.Y.Z.devN+g<sha>` —
`provenance.klt_reinstall_spec` is the `uvx --from`/`pip install` spec that
re-obtains the producing build, deck included, straight from its commit
(`null` when that tree was dirty, which no spec can reproduce):

```bash
uvx --from "<provenance.klt_reinstall_spec>" klt lvs request.json --format json
```

[`version.md`](version.md#reproducing-a-recorded-pin-issue-3985) describes
the spec, and the `--with "klayout==<klayout_version>"` that pins the engine
axis beside it.

**An unchanged deck hash does not rule out an extraction change.**
`provenance.deck.content_hash` is the identity of the deck module and its
rule sources; the recognition and binding code that reads them is not part
of it. #8337 moved the body of a 5 V/6 V NMOS inside a `DNWELL` island onto
the island's net — a `match` → `mismatch` flip for a reference written
against the earlier binding (see
[`extract.md`](extract.md#the-8337-binding-can-turn-a-matching-design-into-a-mismatch-issue-10304))
— while the `gf180mcu` hash stayed `6cb7af10…` on both sides of the commit.
`--expect-deck-hash` passes through such a change. When the layout and
reference hashes also match, cheap mode can report `match` alongside a
version advisory. Use step 3 to see whether the build change affected LVS.

**Going forward.** Pass `--expect-deck-hash` with the
`provenance.deck.content_hash` of a reviewed report on every fresh run, so a
deck bump fails loudly (exit `1`) naming the deck and both hashes, and
identify the revision with `klt deck resolve --content-hash <hash>`. Pass
the full hash from the report. The example above abbreviates it for display.
`klt deck hash --deck <name>` reads the hash a build will use before any
run. The deck pin covers only the deck. Review the version advisories
against the last accepted report even when the pin passes.

To confirm that MOS bulks alone are the cause, re-run the same request with
`options.ignore_mos_bulk: true` ("`device.bulk_ignored`" below): a verdict
that becomes `match` says the two sides disagree on nothing but bulk
connectivity. That is a diagnostic, not a repair — it disconnects every MOS
bulk on both sides, so the `match` it reaches verifies G/D/S topology only.

For #8337, check which net the island's P+ tie actually connects to for
each isolated 5 V/6 V NMOS. If that is the intended body net, put the
reference bulk on that net. If the tie connects to the wrong net, correct
the layout. If the reduced case still reports `mismatch` with the tie and
reference bulk both on the intended net, report the regression with the
reduced layout, both reports and the `--check --rerun` output.

## Batch backend

`--backend batch` runs one `layout.file` compare on the batch runner (issue
#10076) through the same S3 job contract and transport as
[`klt drc --backend batch`](drc.md#batch-backend) and `klt extract
--backend batch`: the same `KLT_BATCH_PROVISION_SCRIPT` /
`KLT_BATCH_JOB_BUCKET` / `KLT_BATCH_REGION` / `KLT_BATCH_PROFILE` /
`batch-fleet.env` resolution and the same runner-version preflight. It is
for the compare that outlives a session: a routed block abstracted against
its gate-level netlist, the shape
[`layout.abstract_cells`](#mixed-level-lvs-a-transistor-level-region-plus-black-box-cells-layoutabstract_cells-issue-2853)
and ["Digital gate-level LVS"](#digital-gate-level-lvs-referenceform--gate-level-verilog-issue-1336)
describe, or a large flat device-level compare against a SPICE netlist
(issue #12180). You choose it: there is no size threshold.

```bash
klt lvs lvs.json --backend batch --format json -o lvs-report.json
klt lvs --check lvs-report.json --format json   # re-hashes the committed stream
```

- **Host default.** `--backend` > `$KLT_LVS_BACKEND` > `local`. A dedicated
  variable, not `$KLT_SIM_BACKEND`. `--backend local`, or no backend set, is
  byte-identical to a run before this flag existed.
- **The shape it carries.** The inline-extraction `layout.file` form — with
  or without `layout.abstract_cells`, `layout.abstract_cell_lef` and
  `layout.abstract_cell_pins` — on engine `"klayout"` (the default), against
  one of the reference shapes below. `layout.netlist`, `engine: "netgen"` /
  `"klayout-runset"` (with `--deck-file` / `--deck-var`) and an unknown
  `reference.form` are refused before any S3 write, naming the field. Run
  those with `--backend local`. Every shape needs `layout.file`,
  `layout.deck`, `layout.top`, `reference.netlist` and `reference.top`.

  | Reference | `reference.form` | Pin-order source (`reference.library` or `reference.pin_order_files`) |
  | --- | --- | --- |
  | Standalone SPICE | `"plain-element"` (or omitted), `"subckt-call"` | Not needed. A local run ignores both fields, and batch leaves them out of the runner's request. That does not exclude the files they name: the tracked-tree selection ("What is uploaded", below) decides what is uploaded. |
  | Gate-level Verilog | `"gate-level-verilog"` | Required. |
  | [Composite](#composite-reference-a-spice-top-plus-gate-level-verilog-referencegate_level_verilog-issue-11156) (SPICE top plus `reference.gate_level_verilog`) | `"plain-element"` (or omitted), `"subckt-call"` | Required. |

- **Standalone SPICE.** No Verilog, pin-order library or PDK selection is
  needed. `subckt-call` is converted on the runner with the request's
  `reference.deck` / `reference.device_map`, and the collected report's
  `reference_conversion` records them. A `plain-element` request's
  `reference.deck` is recorded there too.

  ```json
  {
    "layout": {"file": "layout/dac.gds", "deck": "sky130", "top": "dac"},
    "reference": {
      "netlist": "netlist/dac.spice",
      "top": "dac",
      "form": "subckt-call",
      "deck": "sky130"
    }
  }
  ```

  ```bash
  klt lvs lvs-dac.json --backend batch --wait-for-capacity 600 --format json -o lvs-report.json
  klt lvs --check lvs-report.json --format json   # re-hashes the stream and netlist
  ```

- **A SPICE netlist must be self-contained.** The collected report pins the
  files the request names, not an include closure, so a SPICE
  `reference.netlist` (standalone or composite) that reads another file is
  refused before any S3 write, naming the card: any `.include` / `.inc`, and
  any `.lib` other than a one-argument `.lib <section>` opening (bare or
  quoted). Its line breaks must be LF or CRLF: a lone CR, form feed, vertical
  tab or other Unicode line break is refused too, because the `subckt-call`
  converter starts a new card there and the SPICE reader does not. The check
  reads the netlist as archived for upload. This holds
  whether the other file is tracked or not. Inline it (or flatten the netlist) to use
  batch, or run `--backend local`, which records the closure.
- **One compare per job.** `--check` (with or without `--rerun`), `--layout`
  and `--reference` run on this host; with an explicit `--backend batch`,
  `--check` is refused (exit `1`).
- **What is uploaded.** The git-tracked files under the layout's checkout
  (narrow with `--batch-root` / `--batch-include` / `--batch-exclude`, as for
  `klt extract`; capped at 64 MiB uncompressed) plus a generated
  `request.json`: the caller's [request](#request) field for field, every
  input path made root-relative, executed on the runner as
  `klt lvs request.json` with `KLT_LVS_BACKEND=local` (no recursion).
  `layout.file`, `layout.def_pins`, `layout.abstract_cell_lef`,
  `reference.netlist` and (where one is read) `reference.pin_order_files` must
  be tracked files under the root, so the runner has them where the request says. So must
  every file a pin-order library pulls in through `.include` / `.inc`
  (resolved as a local run resolves them, nested ones too): one that is
  untracked, outside the root or left out by `--batch-exclude` is refused
  before any S3 write, since the runner would pin a smaller closure than a
  local run does. A `$VAR` or missing include is recorded unhashed on both
  routes. `--deck` and `--omit-mismatches` travel as `layout.deck` /
  `omit_mismatches`, and `--omit-net-correspondence` as
  `omit_net_correspondence` (issue #11147). An explicit `false` is the
  default and is omitted from the runner request, so older runners accept it.
  `--expect-deck-hash` is asserted on this host, against the collected
  report's own `provenance.deck.content_hash`.
- **Request errors are the local ones.** `request.reference` must be an
  object, `request.reference.netlist` and `request.layout.deck` are
  required, and `reference.pin_order_files` is a non-empty list of path
  strings (a bare string is an error there, though not for
  `layout.abstract_cell_lef`): each is exit `1` with the message a local run
  gives, before any S3 write. So is every option the local request parser
  refuses for this request shape, because that parser runs on this host
  first: `reference.source_cards` on a `gate-level-verilog` reference,
  `options.compare_mos_flavour` without a `subckt-call` reference,
  `options.normalize_stacks` or `options.finfet_bulk` without a FinFET
  `layout.deck`, and `layout.abstract_cell_lef` with no
  `layout.abstract_cells` to use it. None of them uploads a tree or starts a
  worker. An explicit `--progress` / `--no-progress` is
  passed to the runner's `klt lvs`, so its stage lines reach
  `environment.remote.stderr_tail`; without either, the runner's default
  applies.
- **Refused before any S3 write.** `reference.pdk_root` (the runner resolves
  its own PDK install; name `reference.pdk` to pick its variant) and
  `options.keep_extracted` (its netlist would be written under the runner's
  scratch tree, and the report binds the original stream, so no intermediate
  SPICE is needed). For a shape that reads pin orders,
  `reference.library` needs `reference.pdk` on the batch
  path — it selects the runner image's PDK variant, whose own install
  resolves the library — while a pin-order library tracked in the checkout
  goes through `reference.pin_order_files` and needs no PDK at all.
  Those shapes need at least one of the two pin-order sources. Batch also checks the
  engine-specific options before upload and rejects `options.runset_timeout_s`,
  `options.klayout_binary` and `options.abstract_cell_name_binding`. A field
  the collected report would not echo as requested is refused too, since the
  report could not be bound to it (see "The input chain is checked at
  collection"): `hints.constant_nets` and `hints.equivalent_pins` (echoed only
  as applied), `hints.same_nets` (echoed as resolved net names),
  `hints.short_nets`, `hints.layout_short_nets`, `deck_file` and `deck_vars`
  (not echoed). `layout.top` and `reference.top` are required: a report
  records the resolved top, not whether it was named.
- **What comes back.** The runner's report becomes this run's report, with
  its provenance bound to your checkout. The runner extracts the tree into a
  git-less scratch directory, so its own `layout` / `reference` envelopes
  and pin-order paths would name nowhere a verifying host can resolve; they
  are rebuilt here, from the very files that were staged, into the
  `{path, scope}` forms a local run writes. The collected report therefore
  equals a local run's field for field, plus `environment.remote` (`job_id`,
  `state`, instance, `timeout_s`, `capacity_wait_s`, `job_ceiling`,
  `stderr_tail`). In particular `provenance.input.content_hash` is the digest
  of the stream that was uploaded, with role `layout`, beside the
  `environment.reference_sha256` and `provenance.deck` bindings. `-o` writes
  the collected report on this host, and the exit code is recomputed from
  the report: `0` / `3` / `4` mean what they mean locally (the runner treats
  `3` and `4` as finished verdicts). `power_connectivity` is the runner's
  own verdict block, findings and all, and still never moves the exit code.
- **The input chain is checked at collection.** The digests of the uploaded
  bytes — read back from the archive, not from the checkout — must be the
  report's `provenance.input.content_hash` (role `layout`),
  `environment.layout_sha256`, `environment.reference_sha256` and the
  `sha256` of every staged pin-order source, and each staged include of a
  pin-order library must appear in that source's `includes` with its staged
  digest. A SPICE reference's `environment.reference_netlist_closure` must be
  the netlist alone, and it is renamed to your checkout's path with the other
  envelopes. Each requested PDK library must have a named source record with a
  `$PDK_ROOT/` file path and SHA-256 digest, including when the request also
  supplies tracked pin-order files. `provenance.deck` must name the requested
  `layout.deck` and carry a `content_hash` that `--check` can verify, so a
  report without it is not evidence. The report's whole request-side echo
  must also be the staged request's: the `options` block key for key,
  `top` (exact) and `reference_top` (case-insensitive, as the comparer looks
  circuits up), `reference_conversion`, `parameter_tolerance`,
  `mismatches_omitted`, `net_correspondence_omitted`, `engine`, the `layout`
  echoes (`abstract_cells`,
  `abstract_cell_lef`, `abstract_cell_pins`, `def_pins`, `def_net_names`,
  `label_layers`, `join_same_named_nets`, `ignore_devices_in_cells`,
  `layout_conversion` and the pin options `top_cell_pins`, `declared_pins`,
  `pin_source_cells`, `rename_declared_pins`, `label_scope`) and the passed
  `provenance.deck` options. The expected values are built from the staged
  request with the local option parser and the report writer's own echo
  builders, so they are what a genuine report carries; the LEF, DEF and
  pin-order files are the root-relative paths that were uploaded, and an echo
  the request did not give must be absent. One exception: a runner predating
  `net_correspondence_omitted` writes the full list with neither it nor
  `net_correspondence_count`. When compaction was not requested, that report
  collects and both fields are filled in from its rows; when it was requested,
  the report is refused. Otherwise both fields must be present, with a boolean
  omission marker and a nonnegative integer count. The collected correspondence
  must be a well-formed row array, empty when omission was requested and of
  length `net_correspondence_count` otherwise. In either mode, including after
  a legacy upgrade, that count must not exceed `counts.nets.matched`, and is
  `0` only when the tally is (rows are deduplicated, so the two can differ;
  the batch route supports the `klayout` engine only). The digests cannot tell two
  requests over the same bytes apart: the same stream compares `match` plain
  and `mismatch` under `options.flatten_layout`, and a power finding becomes
  `unchecked` under `options.power_connectivity: false`. A report that
  disagrees is exit `1`
  with `error.code: batch_report_input_mismatch` and
  `error.input_mismatches[]`, never a verdict. A layout edited on this host
  after the upload changes neither the report nor that check: that is drift,
  and `--check` reports it.
- **Verifying afterwards.** `klt lvs --check <report>` re-hashes the stream,
  the reference, the pin-order library and the deck against the report on
  this host: exit `0` while they match, `3` once any of them changed — the
  committed stream is the input, not an extracted SPICE. `klt signoff`
  verifies `provenance.input.content_hash` against `layout.path` the same
  way (`citation.input_verified`, issue #9705). A library the runner read
  from its own PDK (`reference.library`) is recorded as a `$PDK_ROOT/`
  token and verifies on a host whose `$PDK_ROOT` carries that variant, as
  for any committed report; `--pin-order-file` and
  `--skip-external-pin-order` apply. `--check --rerun` replays the compare
  locally; `environment.remote` (where it ran, never what it compared) is not
  part of that comparison, nor of the view `klt evidence canonicalize --kind
  lvs` writes, so an unchanged batch report replays `match`. The request's
  relative paths resolve from the working directory, as for any replay.
- **`portable_paths` is applied on this host**, not by the runner (as for
  `klt drc --backend batch`, issue #9007). The field never reaches
  `request.json`: the collected report is rewritten here, by the same walk
  as a local `portable_paths: true` run, once its provenance is rebound — so
  `environment.remote.batch_root` is the `{path, scope}` envelope of the
  uploaded checkout and a LEF's `abstracted_cells[].lef_path` is
  repo-relative. Without the field, those two are the absolute host paths a
  local run and `environment.remote` write.
- **Capacity wait.** `--wait-for-capacity SECONDS`, or the request
  document's `batch.capacity_wait_s` (the flag wins), waits through a
  `batch_no_capacity` / `batch_concurrency_cap` launch refusal exactly as
  `klt sim` does, using the same launch loop. `batch` is accepted only on
  the batch path; a local run refuses it as an unknown field, and
  batch-only flags given to a local run are refused.
- **Timeout and ceiling.** `--batch-timeout-s` (default 3000 s) bounds the
  runner's `klt lvs`; the job's `timeout_seconds` is that plus the batch
  overhead (120 s). The fleet kills a job still running at its whole-job
  ceiling, `max_job_seconds`: 3600 s by default, so the largest admissible
  runner timeout with those defaults is 3480 s. The effective limit follows
  the fleet's configuration (`$KLT_BATCH_MAX_JOB_SECONDS` / the fleet env),
  not this repo. A bound above the resolved ceiling is refused before any S3
  write: exit `1` with `error.code: batch_job_ceiling_exceeded`, naming the
  ceiling, its source and the largest admissible `--batch-timeout-s`; a
  bound equal to it is submitted, and the report's `job_ceiling.check` reads
  `enforce`. `options.compare_timeout_s` keeps its meaning on the runner.
- **No fallback, ever.** Every batch failure is exit `1` with a `batch_*`
  `error.code` where the transport assigns one — `batch_job_failed` (a
  non-verdict exit on the runner, including its own `timeout`, exit 124, or
  the runner's `klt lvs` error, which the message carries), `batch_job_timeout`
  (the fleet stopped it), `batch_no_capacity`, `batch_poll_timeout`, ... —
  or the runner's own uncoded error, and names the job id (`error.job_id`);
  the compare is never run on this host instead. `provenance.klt_version`
  and `provenance.klayout_version` are the runner's own: a `--check` on a
  different build reports the difference as an advisory, never as drift.

### Submit now, collect later

The blocking run keeps what its collection needs in memory, so a session
that ended before the job did — a wall-clock limit shorter than the compare —
lost the result although the job kept running (issue #11486). Two flags
split the run at the job, as `klt place-and-route`'s `--submit-only` /
`--attach` do:

```bash
klt lvs lvs.json --backend batch --format json --submit-only   # upload, launch, exit 0
klt sim --job-status klt-lvs-0123456789ab                        # optional: one state read
klt lvs lvs.json --backend batch --format json \
    --attach klt-lvs-0123456789ab -o lvs-report.json             # collect, from any process
```

- **The job id is printed at submit.** Every batch run, blocking or
  `--submit-only`, writes `klt lvs: batch job <id> submitted to
  s3://<bucket>/jobs/<id>` to stderr as soon as the job is uploaded — before
  the capacity wait and before any polling, with or without `--progress` —
  so a session that dies in the wait still has the id in its transcript.
  stdout stays the report / payload. A failed upload or launch names the id
  in its error envelope (`error.job_id`).
- **`--submit-only`** runs the same preflight, upload and launch as the
  blocking run (`--wait-for-capacity` included), then exits `0` with a
  `status: "submitted"` payload (`schema_version: 1`) instead of a report:
  `job_id`, `job_uri`, `bucket`, `region`, `jobs_prefix`, `launched_at`,
  `request_sha256` (SHA-256 of the `request.json` the job carries) and
  `job_ceiling`. No polling, no collection. Read the job's state later with
  `klt sim --job-status <id>`, which needs no request. Refused with `-o`,
  `--markers` and `--expect-deck-hash` — there is no report yet; pass them
  to `--attach` — and with `--attach` (`lvs_async_unsupported`).
- **`--attach JOB_ID`** collects a job by id: it waits for the job to end
  with the submitting run's poll budget (the job's own bound, from its
  `job.json`, plus 30 minutes of provisioning slack), counted from when the
  attach starts waiting — an attach that ends in `batch_poll_timeout` leaves
  the job alone and can be run again — then reports, writes `-o` / `--markers`, asserts `--expect-deck-hash` and
  exits `0` / `3` / `4` exactly as the run that submitted it would have.
  Pass the request the job was submitted from, with the same `--deck`,
  `--omit-mismatches` and `--omit-net-correspondence`: the job's own uploaded `request.json` is compared
  with it first. `portable_paths` applies here as on any collection;
  `--batch-root` names the checkout to bind to (default: the layout's).
  Nothing is uploaded and no job is launched, whatever it finds. Refused
  with `--wait-for-capacity`, `--batch-timeout-s`, `--batch-include`,
  `--batch-exclude`, `--progress` and `--no-progress`
  (`lvs_async_unsupported`): each shapes a launch, an upload or a runner
  command that the attach makes none of.
- **What the caller must keep.** The job id; the request document with the
  `--deck`, `--omit-mismatches` and `--omit-net-correspondence` it was submitted with; and the checkout its
  paths resolve in (or `--batch-root` naming it). No other state: everything
  the collection checks against is read back from the job.
- **The collection checks against what was submitted, not the checkout
  now.** The attach downloads the job's own `inputs/tree.tar.gz` — the very
  bytes the runner compared, and the `request.json` it answered — and takes
  the input digests, the pin-order include closure and the expected request
  echo from there, never from the checkout's current files. A layout or
  reference edited after the submit changes nothing in the report: it still
  binds the uploaded digests, so `klt lvs --check` on it reports drift (exit
  `3`) — never a clean verdict over bytes the runner never saw. The
  checkout is read only to locate the batch root and to spell the request's
  paths as the caller did; it is not hashed.
- **A job that is not this request's is refused by id, before anything is
  polled** — exit `1`, nothing launched. `attach_request_mismatch` when the
  job was submitted from another request (`error.message` names the fields
  that differ, e.g. `layout.file: 'layout/pads.gds' submitted,
  'layout/pads-swap-y.gds' given`), when it is another verb's job (its
  `job.json` `tool`, or no uploaded `tree.tar.gz`, or a `request.json` that
  is not a `layout.file` request), or when this request names an input the
  job did not upload; `batch_unknown_job` when the configured bucket holds
  no `job.json` for the id (never submitted, wrong bucket/profile/region, or
  expired); `batch_job_id_invalid` for a malformed id. Past that point the
  outcomes are the blocking run's: a job still running is waited for and
  collected; a failed job is `batch_job_failed` carrying the runner's own
  error; a job uploaded but never launched ends as `batch_poll_timeout`
  (`never started`). None of them falls back to a local compare or submits a
  new job.
- **`environment.remote`** of an attached report is the blocking run's
  block: `timeout_s` and `job_ceiling` are read from the job's own
  `job.json`; `capacity_wait_s` is `0` (the attach launches nothing);
  `input_files` / `input_bytes` count the uploaded archive.

## Request

Accepted as a file path, `-` (stdin), or an inline JSON object string on the
command line — see the `<request>` bullet above for the three forms and how
each resolves relative paths inside the document.

Unknown fields at the top level or directly inside `layout`, `reference`,
`options`, or `hints` cause an application error (exit 1). The error names
the unrecognized fields and lists the known fields in the affected object.

**Inline annotations (`_comment`, issue #10096).** The one exception is the
exact key `_comment`, accepted at the top level and in each of those sections
and ignored. Its value may be any JSON value and is opaque: it is never read,
validated or echoed, and it satisfies no required field. A request with
`_comment` produces exactly the report the same request without it does, so
a generated request can record what produced it and the command that replays
it. Nothing else is exempt: `_typo`, `_commment`, `_other` and `$comment`
are unknown fields like any other.

```json
{
  "_comment": "generated by scripts/make_lvs.py; re-run: klt lvs layout/digital/trng_top.lvs-request.json --format json",
  "schema": "klt.lvs.request/1",
  "engine": "klayout",
  "layout": { "file": "design.gds", "deck": "sky130", "top": "ota_5t" },
  "reference": { "netlist": "ota_5t.schematic.spice", "top": "ota_5t" },
  "hints": {
    "same_nets": [["vsubs", "GND"]],
    "equivalent_pins": { "ota_5t": [["inp", "inn"]] }
  },
  "options": { "keep_extracted": true, "combine_devices": false }
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema` | string | Request contract identifier (not required — `load_request` does not validate it, matching `klt sim`'s convention for user-authored input). |
| `_comment` | any | Optional annotation (issue #10096), accepted here and inside `layout`, `reference`, `options` and `hints`, and ignored: any JSON value, never read, validated or echoed — see "Inline annotations" above. |
| `engine` | string | Engine selector: `"klayout"` (default) or `"netgen"` — see "Engine" above. |
| `deck_file` | string \| omitted | A deck file, read per `engine`: under `"klayout"` a deck module (issue #11060) that becomes the layout-side deck in place of `layout.deck`; under `"klayout-runset"` the PDK's runset (see "`klayout-runset`"). Resolved like other request paths; echoed as the committable `{path, scope}` of the module under `"klayout"`. |
| `portable_paths` | boolean \| omitted | Additive field (issue #3798, mirroring `klt place-and-route`'s from #3820). With the default `false`, paths retain their emitted form. Since #5812, `provenance.pin_order_sources[].path` for a file under the resolved PDK root is always the `"$PDK_ROOT/<relative>"` string, never an absolute host path, and since #9778 so is the file's entry in `reference_conversion.pin_order_files`; a pin-order file inside the request's checkout is recorded in both as `{"path": "<repo-relative>", "scope": "repo"}` by the same checkout rules as `layout`/`reference` (the PDK token wins when the PDK sits inside the checkout; an input git ignores stays absolute), and one in neither scope stays absolute; since #8493 the `klayout-runset` engine's `deck_file` and `provenance.runset.deck_file` are written the same way for a runset inside a PDK install. `true` rewrites every absolute host path in the *returned* report (the compare still runs on the real paths) — the `layout`/`reference` echoes, `provenance.pin_order_sources[].path`, `environment.extracted_netlist`, `environment.netgen_binary`, and paths embedded in messages — so it can be committed as evidence and passes `klt env-provenance lint-envelope`: inside the repo → `{"path": "<repo-relative>", "scope": "repo"}`; outside it (or no git root) → `{"path": null, "scope": "external"}`; under the PDK root → a `"$PDK_ROOT/<relative>"` string. Since issue #9514 "the repo" is the request's *checkout*, decided per path by git as the `layout`/`reference` envelopes are under #9457 — a `.git`-less copy of a checkout staged under an unrelated repository is wholly `external` instead of carrying the sandbox prefix, and an input git ignores is `external` too — while `environment.extracted_netlist` (under `.klt/lvs/`) is the run's output and follows the request's directory, keeping its handle in an ordinary checkout; every tracked or un-ignored path is byte-identical. For `engine: "klayout-runset"` it also rewrites an absolute `deck_file` and `provenance.runset.deck_file` (a `$PDK_ROOT/` token is already portable and is left as is), and `environment.klayout_binary` is the binary's basename string in default mode too (issue #5795; the version stays in `environment.engine_version` and `provenance.runset.klayout_application_version`). Limitation: `klt lvs --check` of a portable report reports `unverifiable` for recorded digests whose rewritten input paths cannot be resolved; for the pin-order digests, `--pin-order-file INDEX=PATH` supplies the file and `--skip-external-pin-order` waives them (issue #9886); keep a default-mode report if you need `--check`/`--rerun` of the rest. Not a boolean → `LvsError`. No `schema_version` bump. |
| `omit_mismatches` | boolean \| omitted | Additive field (issue #5610, the request-document counterpart of `klt lvs --omit-mismatches`, mirroring `klt erc --omit-antenna-tables`). Default `false`: the response is unchanged apart from the always-present `mismatches_omitted: false` echo. `true` emits the response's `mismatches[]` as `[]` (the key stays present; it is schema-required) beside `mismatches_omitted: true`, so a failing flat compare's report stays small enough to commit verbatim — while `status`, `mismatch_count`, `error_count`, `category_counts`, `category_error_counts` and the exit code keep their full-run values: the compare still runs in full and the per-category tally still runs over the full list, only the per-entry echo is dropped. Applied for every engine (`"klayout"`, `"netgen"`, `"klayout-runset"`). The `--omit-mismatches` flag wins over this field when both name it; a non-boolean value is an application error (exit 1). `klt lvs --check` verifies such a report as-is (cheap mode never reads `mismatches[]`), and `--check --rerun` replays the omission from the report's own `mismatches_omitted` echo. No `schema_version` bump. |
| `omit_net_correspondence` | boolean \| omitted | Additive field (issue #11147, the request-document counterpart of `klt lvs --omit-net-correspondence`): the *passing* case's compaction knob, since on a matched compare of a routed block `net_correspondence[]` is nearly the whole report. Default `false`: the response is unchanged apart from the always-present `net_correspondence_omitted: false` and `net_correspondence_count` echoes. `true` emits the response's `net_correspondence[]` as `[]` (the key stays present; it is schema-required) beside `net_correspondence_omitted: true` and `net_correspondence_count: <rows dropped>` — while `status`, `counts`, `mismatches[]` and `power_connectivity` (the FinFET gate-level derivation included) keep their full-run values: the compare still runs in full and everything read off the list is computed before the list is blanked, only the per-row echo is dropped. `mismatches[]` is not touched (`omit_mismatches` blanks that one). Applied for every engine (`"klayout"`, `"netgen"`, `"klayout-runset"`); on `"netgen"` the list is always `[]`, so `net_correspondence_count` is `0` and only the echoes change. The `--omit-net-correspondence` flag wins over this field when both name it; a non-boolean value is an application error (exit 1). `klt lvs --check` verifies such a report as-is (cheap mode never reads `net_correspondence[]`), and `--check --rerun` replays the omission from the report's own `net_correspondence_omitted` echo. Two readers of a saved report refuse it by that echo: `klt extract --net-names-from-lvs` (`lvs_report_unreadable`, see [`extract.md`](extract.md)) and `klt signoff`'s T1 item 11 analog branch (`lvs_net_correspondence_omitted`, see [`signoff.md`](signoff.md)). No `schema_version` bump. |
| `layout` | object | The layout side — see "`layout` shapes" below. Exactly one of `file`/`netlist` is required. |
| `layout.deck_options` | object\<string, string\> | Optional `{"<key>": "<value>"}` pairs, the JSON-request-document counterpart of `klt extract --deck-option <key>=<value>` (issue #600/#595) — selects a caller-visible sheet-rho flavour of a shared-geometry resistor family (e.g. gf180mcu's `poly_res`, one of `1k`/`2k`/`3k`). Honored for both `layout` shapes wherever `layout.deck` is given — inline extraction (`layout.file`) and the pre-extracted `layout.netlist` shape (issue #585). Omitting it (or giving `{}`) resolves every deck exactly as before this field existed. An unrecognised key or value is an application error (exit 1), not a silent no-op or a silently-kept default; giving it without `layout.deck` is likewise an application error (there is no deck to apply it to). The fully resolved mapping — every option key the deck declares, including those it applied by default because `deck_options` did not name them (issue #2394) — is recorded under `provenance.deck.options`, alongside `provenance.deck.options_explicit`/`options_hash`; see "`layout` shapes" below and the `provenance` row further down. |
| `layout.extract_report` | string | Optional, issue #11045. The `klt extract --format json` report that wrote `layout.netlist` (a path; relative paths resolve against the request document's directory like `layout.netlist`). Valid only on the pre-extracted `layout.netlist` shape — an application error (exit 1) with `layout.file`, which extracts inline under `layout.deck`. It binds the compare to the deck that extracted the netlist: the report's `netlist_sha256` must equal the layout netlist's SHA-256 (the digest `environment.layout_sha256` records), and its `provenance.deck` is recorded under the response's `provenance.extraction_deck` as `{name, content_hash, report}`. `provenance.deck` is unchanged (`null` unless `layout.deck` is given). Only a curated-deck (`klt extract --deck`) report can be inherited: a `--engine klayout-runset` report's `provenance.deck.name` is the runset's filename, which no deck klt ships resolves, so `--check` could not verify its hash. Refused, naming the cause, when the report cannot be read, is not an extract report (`status: "extracted"`), was written by the runset engine or with a deck module (`deck_file`), records no `netlist_sha256` (`klt extract --no-netlist`) or no `provenance.deck` name and content hash, records a content hash that is not `sha256:<64 hex>`, or names another netlist's digest. Only `name` and `content_hash` are inherited: the extract report's deck options (`provenance.deck.options_hash`) are not, so neither `--check` nor `deck_drift` sees two extractions that differ only in deck options. `klt signoff` reads the inherited hash in a citation's `deck_drift`, `klt lvs --check` compares it under `provenance.extraction_deck.content_hash`, and `--check --rerun` replays it. Omitting it (or `null`) leaves every report field as before. |
| `layout.join_same_named_nets` | boolean | Optional, default `false`. With `layout.file` and `layout.deck`, `true` connects disjoint nets carrying the same label before inline extraction. See [Implicit connections by label](#implicit-connections-by-label). |
| `layout.label_layers` | object\<string, [int, int] \| null\> | Optional, issue #2686. The request-document counterpart of `klt extract --label-layer <role>=<layer>/<datatype>` — the same `{"<role>": [layer, datatype] \| null}` shape as `klt extract`'s own `label_layers` request field (issue #2656). Re-points each named label role (`well`, `poly`, `metal<i>` — 0-based, index-aligned with the deck's metal stack) at the GDS purpose this layout actually wrote its net/pin name text on, *replacing* the deck's own pair for that role; `null` reads no label layer for that role. **Inline extraction only**: a non-empty value requires `layout.file` + `layout.deck` and is an application error (exit 1) on the pre-extracted `layout.netlist` shape, whose net names were fixed when it was extracted (unlike `layout.deck_options`, which that shape does honor). Omitting it, `null`, or `{}` extracts exactly as before this field existed. A value that is not an object, a role value that is neither `null` nor a `[layer, datatype]` pair of non-negative integers (no coercion — `true`, `8.0`, `"8/25"` are all rejected), and a role the deck has no slot for are all application errors. An applied override is echoed as the response's top-level `label_layers` field and replayed by `--check --rerun` — see "Reading names off a different label purpose" below. |
| `layout.label_scope` | string | Optional, issue #9298. `"top"` names layout nets from the pin labels drawn **directly in the top cell** only. Inline extraction is flat, so by default a label inside an instanced sub-cell lands on whatever parent net touches it and joins its string onto the net's name — a buffer built from two labelled inverters promotes the net between the child pins as `A,Y`, and each child-labelled well as its own pin. Under `"top"` no sub-cell label reaches the connectivity graph, so the layout netlist is the one the same stream with the child text removed extracts: labelled source cells can be instanced as committed. Conductors, vias and devices are still extracted recursively and the layout is still inlined; `warnings[]` says so. Needs `layout.file` + `layout.deck`, except on the `klayout-runset` engine, which takes it without a `deck` and applies it differently (see "Top-cell label scope under a runset"). A non-`"top"` value (any other string, number, boolean or object), the pre-extracted `layout.netlist` shape, and a layout without `deck` are application errors (exit 1). `null` or omitting it reads labels recursively, exactly as before the field existed. An applied scope is echoed as the response's top-level `label_scope` field and replayed by `--check --rerun` — see "Reading only the top cell's labels" below. |
| `layout.rename_declared_pins` | boolean | Optional, issue #2854, default `false`. The request-document counterpart of `klt extract --rename-declared-pins`: renames each surviving promoted pin net whose comma-joined component labels contain **exactly one** `layout.declared_pins` name to that name, so the layout side's pin names are the canonical interface names — which is what lets `options.anchor_top_level_pins` pair a boundary pin with a same-named reference pin even when the boundary conductor carries extra drawn labels (a macro's internal node label plus the parent's boundary label, extracted as one joined `Y\|dout`-style name). A net matching 2+ declared names is reported as a `pin.declared_short` `mismatches[]` entry (a short between interface pins — reported, never repaired); a rename colliding with an existing net name is skipped and stays extract-report-only. **Inline extraction only** — like `top_cell_pins`/`declared_pins` it has no effect on a pre-extracted `layout.netlist`, whose pins are already fixed. A non-boolean value, and `true` without `layout.declared_pins` or `layout.def_pins`, are request errors (exit 1). `false` (the default) is byte-identical to before this field existed. An applied `true` is echoed as the response's top-level `rename_declared_pins` and replayed by `--check --rerun` (issue #8203). See `klt extract`'s "Renaming promoted pins to their declared name" section ([`docs/cli/extract.md`](extract.md)) for the full mechanism. |
| `layout.form` | string | Optional, issue #8306. `"plain-element"` (default behaviour) or `"subckt-call"`; see "Conversion (opt-in): `layout.form`". `layout.netlist` only. Echoed as `layout_conversion` and replayed by `--check --rerun`. Also accepts `layout.device_map` with the same shape as `reference.device_map`. |
| `layout.def_net_names` | boolean | Optional, issue #4347, default `false`. The request-document counterpart of `klt extract --def-net-names`: recovers the design's real net names from the DEF-merged GDS that `klt place-and-route` writes (property 1 on routed shapes). **Inline extraction only**: `true` on the pre-extracted `layout.netlist` shape, or a non-boolean, is a request error (exit 1). Echoed as the response's top-level `def_net_names` (only when `true`) and replayed by `--check --rerun`. `false` is byte-identical to before this field existed. |
| `layout.def_pins` | string | Optional, issue #4347. The request-document counterpart of `klt extract --def-pins`: a DEF path (relative paths resolve against the request document's directory) whose `PINS` section supplies the declared top-level port net names, reconciling promoted pins against the design's real interface. Also satisfies `layout.rename_declared_pins` without `layout.declared_pins`. A DEF with no parseable `PINS` section, a non-string value, or use on the pre-extracted `layout.netlist` shape is a request error (exit 1). Echoed as given as the response's top-level `def_pins` and replayed by `--check --rerun` (a relative path then resolves against the current directory). |
| `layout.abstract_cells` | string \| array\<string\> | Optional, issue #2853. The request-document counterpart of `klt extract --abstract-cells <glob>` (issue #620): the same shape `klt extract`'s own `abstract_cells` request field takes (a bare string is a one-element list). Every instantiated cell whose name matches one of these `fnmatch` globs is extracted as a pin-only black box: its devices are erased, and its pins are resolved from in-cell labels or `layout.abstract_cell_lef`. It does not contribute devices to the flat top circuit. One request can then compare a transistor-level region next to placed cells against a reference carrying pin-only stubs for those cells (see "Mixed-level LVS" below). **Inline extraction only**: a non-empty value on the pre-extracted `layout.netlist` shape is an application error (exit 1). Abstract with `klt extract --abstract-cells` instead, or give `layout.file`. Omitting it, or giving `null` or `[]`, extracts exactly as before this field existed. A value that is neither a string nor an array of strings is an application error. Echoed as the response's top-level `abstract_cells`, with the per-cell report as `abstracted_cells`, and replayed by `--check --rerun`. |
| `layout.abstract_cell_lef` | string \| array\<string\> | Optional, issue #2853. The counterpart of `klt extract --abstract-cell-lef <path>`: LEF files whose `MACRO`/`PIN`/`PORT` data supplies pins for a `layout.abstract_cells`-matched cell type: an in-cell label wins per pin name and LEF-only pins are merged in on top (issue #3749, see `klt extract` "LEF merge"), so a LEF's well/substrate ports are added even to types whose label pins were complete. Paths resolve against the request document's directory (the same rule as `layout.file`) and are echoed as given. Requires a non-empty `layout.abstract_cells` on the inline-extraction shape (an application error otherwise, mirroring `klt extract`). **On the pre-extracted `layout.netlist` shape it is accepted alone, as a disclosure-only input (issue #5842):** nothing is extracted, and the LEF only populates `power_connectivity.excluded_pins` (well/substrate-layer LEF pins), so a two-step `klt extract --abstract-cells --abstract-cell-lef … -o out.spice && klt lvs` run discloses the same pins as the inline route. An unreadable LEF there yields an empty `excluded_pins` rather than an error. An unreadable LEF, or a matched cell type that resolves no pins from either source, is an application error. `klt lvs` has no `layout.pdk`, so a LEF `PORT` is probed the way `klt extract --abstract-cell-lef` probes it without `--pdk`: bottom-up across the deck's metals, with no PDK `.map`-file layer lookup. |
| `layout.abstract_cell_pins` | object | Optional, issue #9145. The pin texts an abstracted cell is missing, declared instead of restored in a scratch GDS: `{"<exact cell name>": {"<pin name>": [[layer, datatype, x, y], ...]}}`. Every key must name a cell `layout.abstract_cells` selected, exactly (never a glob, never a cell with no selected instance, not even when the globs matched nothing); each access point is a GDS label layer and an integer point in **cell-local** database units, and a pin may declare several access points (the same rule as repeated in-cell labels, issue #1181: every point is probed and the routed one wins). A layer must be one the effective deck reads a pin from -- its `poly_label` or a `metal_labels` entry (`layout.label_layers` overrides apply); a well label is not a declared pin source. One label layer and point names one pin, whether the other name is declared or already drawn in the cell, and a declared point that repeats a label the cell already draws is merged with it. Inline extraction draws each label once into the matched cell's definition **in memory**, before pin resolution and terminal-poly collection, so the file on disk is never written and the report's layout digest stays the digest of the committed stream. From there a declared pin behaves exactly as an in-cell one: it wins per pin name over a `layout.abstract_cell_lef` port and LEF-only pins still merge, while `abstracted_cells[].resolution_source` still names the request (`request`, or `in_cell_labels+request` beside labels the cell draws; issue #9929). An unknown cell, an unsupported layer or a conflicting point is an application error (exit 1) naming the cell or the `layout.abstract_cell_pins.<cell>.<pin> [layer, datatype, x, y]` entry; a malformed entry (wrong length, a non-integer, a negative layer or datatype, an empty pin or cell) is an application error naming the entry. **Inline extraction only**: a non-empty value on the pre-extracted `layout.netlist` shape, or without `abstract_cells`, is an application error; the `klayout-runset` engine does not support it. Omitting it, or giving `null` or `{}`, changes nothing. Echoed as the response's top-level `abstract_cell_pins` and replayed by `--check --rerun`. |
| `layout.ignore_devices_in_cells` | string \| array\<string\> | Optional, issue #9874. Case-sensitive `fnmatch` cell-name glob(s) (a bare string is a one-element list) whose extracted devices are dropped before pin promotion, net purge, and comparison while keeping those cells' wiring, power rails, wells, and taps intact — intended for decap fill cells (`["*fill*"]`) that carry decoupling transistors absent from a transistor-level SPICE reference. Because connectivity extraction runs unmodified before the devices are dropped, a short between a signal and a rail inside a matched cell is still reported, and internal nets that only connected to dropped devices are purged automatically. **Inline extraction only**: a non-empty value on the pre-extracted `layout.netlist` shape, or on engine `klayout-runset`, is an application error (exit 1). Omitting it, or giving `null` or `[]`, leaves the report unchanged. Echoed as the response's top-level `ignore_devices_in_cells`, with the per-cell matched/dropped tally as `ignored_device_cells` (and a `device.ignored_in_cells` warning when at least one device is dropped), and replayed by `--check --rerun`. |
| `reference.netlist` | string, required | Path to the reference (schematic/golden) SPICE netlist, parsed via `NetlistSpiceReader`. Relative paths resolve against the request file's directory (or the current working directory for the `-`/inline-JSON request forms — see the `<request>` bullet above). |
| `reference.top` | string | The subcircuit in the reference netlist to compare. Omit when the reference file has exactly one top-level circuit (auto-selected, same convention as `layout.top`/`klt extract`'s `--top`). |
| `reference.form` | string | `"plain-element"` (default), `"subckt-call"`, or `"gate-level-verilog"` (issue #1336). `"plain-element"` reads the reference as the schematic-equivalent form `klt lvs` requires, and detects/errors on a misfiled simulation-form netlist — including a plain-element reference whose `M` cards name PDK model names against a deck extraction (issue #5676). `"subckt-call"` converts a PDK schematic flow's simulation-form netlist to the plain-element form first — the top-level file and every file its `.include`/`.inc` lines reach (issue #9542) — see "Netlist form" above; with `reference.deck` set it also rewrites a plain `M` card's model token to the deck's device class, so it is the correct form for a reference that carries PDK model names (issues #3882, #5676). `"gate-level-verilog"` reads `reference.netlist` as a `klt place-and-route` `verilog_path` gate-level Verilog netlist instead of SPICE and converts it to plain-element-shaped SPICE first — see "Digital gate-level LVS" above. Accepted by `"engine": "klayout-runset"` as well, with the same pin-order inputs (issue #11284; see "klayout-runset" above for the runset it needs). |
| `reference.deck` | string | The conversion use is only for `form: "subckt-call"`; on any `reference.form` the field is also consulted by the layout-side resistor `X`-card pre-flight guard (issue #3078), and on `plain-element` by the sim-model pre-flight guard that refuses a reference whose `M` cards name the deck's PDK simulation models (issue #5676). `"sky130"`/`"gf180mcu"`/`"sg13g2"`/`"sg13cmos5l"` — selects that deck's device-name map for the conversion (and validates device names against it). That map is the curated subcircuit-name tables plus, for a resistor/capacitor family those tables do not cover for this deck, one assumed-identity binding per class the deck's own `ExtractionDeck` declares (issue #1464) — see "Per-deck coverage" above. Omit to auto-resolve each device subcircuit name against the whole curated table (curated names only — the per-deck derived bindings are not part of that cross-deck table, so a deck-declared class it does not cover needs `reference.deck` or `reference.device_map`). |
| `reference.device_map` | object\<string, string \| object\> | Only used with `form: "subckt-call"`. Explicit `{ "<subckt-name>": <override> }` overrides, merged on top of `reference.deck`'s map — for a device subcircuit name the curated table does not cover. Two `<override>` shapes (issue #1271): a bare string (`"<nfet\|pfet>"`, e.g. `"nfet"`) always means a 4-terminal MOS (`d g s b`) `l`/`w` binding — the original shape, unchanged, so every existing caller's `device_map` keeps working exactly as before. An object `{ "kind": "mos"\|"resistor"\|"capacitor"\|"bipolar"\|"inductor"\|"varactor", "class": "<device-class>", "length_param": "<param>", "width_param": "<param>", "length_um": <number>, "width_um": <number>, "emitter_area_um2": <number>, "emitter_perimeter_um": <number> }` opts into an explicit non-MOS (or MOS) binding: `kind` and `class` (the plain-element device-class label, e.g. `"res_generic_po"`) are required; `length_param`/`width_param` (the real subcircuit's own call-site geometry parameter spellings, e.g. gf180mcu's `"r_length"`/`"r_width"`) default to `"l"`/`"w"` and are ignored for `kind: "bipolar"` (no geometry call-site parameter at all) and `kind: "mos"` (the MOS conversion always reads the literal `l`/`w` parameter keys). `length_um`/`width_um` (issue #2459, `kind: "resistor"`/`"capacitor"` only) state a constant micrometre value for the dimension a fixed-geometry wrapper subcircuit bakes into its *name* rather than a call-site parameter (e.g. sky130's `res_high_po_0p35` fixes `w=0.35`, only `l` is a real call-site parameter) — a call-site value for that dimension still wins when the reference netlist happens to supply one; omitted (the default) means both dimensions must come from the call site exactly as before this issue. `emitter_area_um2` (square micrometres; issue #8242, `kind: "bipolar"` only) states the nominal emitter area a `device_map` bipolar's subcircuit name does not encode, so its converted `Q` card carries `AE=`/`PE=` exactly as a curated sky130 `pnp_05v5` cell's does — `AE` is a *compared* parameter, so an entry that states no area converts to a card comparing as `0` against the layout's extracted emitter area, and the caller must then scope `options.compare_parameters` to reach `match` (leaving the emitter area unverified, disclosed as `device.parameter_excluded`). `PE` is derived as `4 * sqrt(AE)` (a square emitter); the optional `emitter_perimeter_um` (micrometres, requires `emitter_area_um2`) states a non-square emitter's real perimeter instead — `PE` is a secondary parameter, so it refines the card's stated geometry, not the verdict. Omitting both keys leaves a bipolar entry converted exactly as before. `kind: "inductor"` (3 terminals: `p1 p2 sub`) and `kind: "varactor"` (4 terminals: `p1 p2 well sub`) (issue #3206) cover devices with no native SPICE element letter. They normalize to a subcircuit-call card with the model name rewritten to the device class — `XL1 p1 p2 sub ind_sub` becomes `XL1 p1 p2 sub inductor3` — after validating the terminal count; call-site parameters are not carried and `length_um`/`width_um` are refused. The element form and terminal order were chosen offline (the standalone KLayout binary and an IHP runset are not available to CI): confirm the class label matches the one the runset writes into the `.lvsdb`. When the conversion meets several unknown subcircuits it refuses once, listing all of them. A malformed object entry (an unrecognised `kind`, a missing/empty `class`, an empty `length_param`/`width_param`, a non-numeric/non-positive `length_um`/`width_um`, `length_um`/`width_um` on `kind: "mos"`/`"bipolar"`, a non-numeric/non-positive `emitter_area_um2`/`emitter_perimeter_um`, `emitter_perimeter_um` without `emitter_area_um2`, or an emitter key on any `kind` other than `"bipolar"`) is an application error (exit 1) naming the offending entry, never a silent fallback. A bare-string entry naming a subcircuit that is not actually MOS-shaped (wrong terminal count) still fails with the original `device_map only supports MOS-shaped ...` error — pass the object form naming the real `kind` instead, or `reference.deck` when the device is one of a registered deck's curated classes. |
| `reference.gate_level_verilog` | array\<string\> | Issue #11156. Gate-level Verilog files whose modules `reference.netlist` instantiates; see [Composite reference](#composite-reference-a-spice-top-plus-gate-level-verilog-referencegate_level_verilog-issue-11156). Paths resolve like `reference.netlist`. |
| `reference.library` | string \| array\<string\> | Required with `form: "gate-level-verilog"` (issue #1336) or `reference.gate_level_verilog`, unless `reference.pin_order_files` is given instead; ignored otherwise. Names the standard-cell library (e.g. `"sky130_fd_sc_hd"`, `"gf180mcu_fd_sc_mcu9t5v0"`) whose real `libs.ref/<library>/spice/<library>.spice` (falling back to `.../cdl/<library>.cdl`) file resolves each instantiated cell type's pin order. **An array (issue #2693) names several libraries, resolved left to right** — a macro-backed design instantiates cells from at least two (the standard cells plus each hard macro's own), and a macro library ships one file *per macro* with no aggregate `<library>.spice` at all, so each named library falls back to reading every `.spice` (then every `.cdl`) file in its asset directory when no aggregate exists. Duplicate names are collapsed; a non-string or empty entry is an application error (exit 1), as is naming neither this nor `reference.pin_order_files`, or a named library that ships no pin-order source (the error names every candidate path tried). A cell type declared by two sources with **different** pin lists is an application error naming both sources and both pin lists — never a silent "first wins"; an identical redeclaration is accepted. |
| `reference.pin_order_files` | array\<string\> | Only used with `form: "gate-level-verilog"` or `reference.gate_level_verilog` (issue #2693). Explicit `.spice`/`.cdl` paths merged into the same pin-order lookup `reference.library` builds, for a source the `libs.ref/<library>/...` convention does not reach (a macro netlist delivered beside the design, a hand-written stub for a cell no installed library ships). Paths resolve against the request file's directory, exactly like `reference.netlist`. May be given **instead of** `reference.library`, in which case the run resolves no PDK at all and `provenance.pdk` is `null`. An empty list, a non-string/empty entry, or a path that does not exist is an application error (exit 1) — omit the key entirely rather than passing `[]`. |
| `reference.pdk` / `reference.pdk_root` | string | Only used with `form: "gate-level-verilog"` or `reference.gate_level_verilog`. Forwarded verbatim to `klt pdk`'s resolver (`find_pdk(variant=reference.pdk, root=reference.pdk_root)`) exactly like `klt extract`'s own `--pdk`/`--pdk-root` flags — see `docs/cli/pdk.md`. Omit both to fall back to `$PDK_ROOT`/the ciel/volare store search. When `reference.pdk` is omitted and several variants are installed, the first variant alphabetically is used unless `$PDK` is set — set `reference.pdk` (e.g. `"sky130A"`) for a multi-PDK install; a `reference.library` that variant does not ship is an application error that names `reference.pdk` and any other installed variant shipping the library. An unresolvable PDK, or a resolved variant with no `libs.ref` asset, is an application error (exit 1). |
| `reference.device_bulk` | object\<string, string\> | Optional `{ "<device-class / model name>": "<reference net name>" }` — declares that the reference netlist's device class of that name carries an *implicit* bulk/well/collector terminal on the named net, which the layout side's same-named class declares explicitly (issue #506). `klt lvs` adds that one terminal to the reference class and ties it to the named net on every reference-side instance before `NetlistComparer.compare()` runs, so a deck's bulk-terminal device flavour can match a schematic reference that does not model the terminal at all — the reconciliation `device.class_arity` only diagnoses. The net is looked up on each circuit that instantiates the class (matched exactly, then case-insensitively) and **created** there when the reference does not model that node; to bind the added terminal to a layout-side net of a different name, compose with a `hints.same_nets` pair. Every reconciled class emits a `severity: "warning"`, `category: "device.bulk_reconciled"` disclosure entry — see "`device.bulk_reconciled`" below. The map is echoed as given under `reference_conversion.device_bulk` and replayed by `--check --rerun` (issue #9362). Model names are matched exactly first and then case-insensitively (`NetlistSpiceReader` upper-cases `res_x` to `RES_X`). A name that resolves on neither side, a class the reference is *not* actually missing a terminal from, and a class two or more terminals apart (this hook reconciles exactly one extra terminal per class, since the entry names exactly one net) are each an application error (exit 1), not a silent no-op. `"engine": "klayout"` only. |
| `reference.ideal_passives` | object | On `klayout-runset` with `sg13g2.lvs` or `sg13cmos5l.lvs`, maps source circuit and instance names either to a native binding -- an R/C binding (`model`, `w`, `l`, and for a poly resistor `substrate`; since issue #11559, optionally the drawn multiplicity `m` and, for `cap_cmim`, the top plate node `top`) or, since issue #11087, an L binding (`inductor` or `inductor3` with `w`, `s`, `d`, `nr_r`, `substrate` and, for `inductor3`, `tap`) -- or to a drop of a value-only card that has no layout counterpart (`{"drop": "open" \| "short"}`, issue #11087, disclosed as one `reference.ideal_passive_dropped` warning). See **Value-only passives on the IHP runsets** above. |
| `reference.source_cards` | object\<string, string\> | Issue #9183. Optional `{ "<element letter>": "open" \| "short" }` for the independent source cards of a reference netlist — a bias current source (`I`), a supply voltage source (`V`) — which have no layout counterpart and which KLayout's `NetlistSpiceReader` otherwise rejects (`Not a known element type`: exit 1, no report). Keys are `I`/`V` in any case (normalised to upper case); each value states what the removed card does to its two nodes. `"open"` leaves them distinct, unless something else already joins them. `"short"` joins them into one net in the circuit that owns the card and nowhere else — a caller assertion about the intended layout connectivity, never inferred from a voltage or from a card's presence. Each selected card is removed from the reference text, continuation lines included, before it is read; the file on disk is never modified, so `environment.reference_sha256` still hashes the file the schematic flow produced and `klt lvs --check` catches a later change to a source value. One `severity: "warning"`, `category: "reference.source_card_applied"` entry per removed card names the instance, element letter, nodes, circuit, source line and treatment (see "`reference.source_card_applied`" below); the policy is echoed under `reference_conversion.source_cards` and replayed by `--check --rerun`. A non-object value, an empty object, a letter other than `I`/`V` (controlled sources `E`/`G`/`F`/`H`, the behavioural source `B` and mutual-inductance `K` are not supported), a value other than `"open"`/`"short"`, one letter spelled twice in different cases with different actions, use with `"engine": "netgen"`, and use with `reference.form: "gate-level-verilog"` are each an application error (exit 1) raised while the request is parsed, before any layout extraction; so is a selected card naming fewer than two nodes. Only the top-level reference file's text is filtered: a selected card inside an `.include`d file still fails the read, with a note saying why it survived. A letter the reference does not use filters nothing. Omitting a letter preserves the reader's behaviour for it — without the opt-in the read fails, with a message that names the opt-in. `"plain-element"` and `"subckt-call"` reference forms. `"engine": "klayout"` takes both treatments; `"engine": "klayout-runset"` (issue #9316) takes `"open"` only, stages the filtered text as the copy the runset reads, discloses each removed card the same way, and refuses a `"short"` with an application error (exit 1) before the runset is launched — when the nodes must be joined, add `hints.short_nets.nets` naming the card's two nets (issue #9731), or the schematic flow should export an LVS reference that represents that connectivity. See "Independent source cards (opt-in): `reference.source_cards`" above. |
| `hints.same_nets` | array\<[string \| object, string]\> | Optional `[layout_net, reference_net_name]` pairs — ties a net in the layout's top circuit to a named net in the reference's top circuit. `layout_net` is a net name, or — for one of several nets that share a name — a `{"net": <name>, "at_um": [x, y]}` position selector (issue #11197; see [Position selectors](#hintssame_nets-position-selectors-nets-that-share-a-name-issue-11197) below). A layout name is looked up by stored name first. A `$`-prefixed name that misses binds the unnamed layout net whose `Net.expanded_name()` it is (issue #5322): `$<cluster id>` is how KLayout displays a net that no drawn label reached, which is how a GDS-start request's inline extraction (`layout.file`) leaves every such net, and no stored name finds it. Exactly one such net resolves. None is reported like any other unresolved name, and more than one is reported as ambiguous; both are application errors. Reference names keep the stored-name lookup only. **These expanded names belong to one extraction**: they identify nets of that extracted netlist and are not names the layout carries, so a pair list is specific to the inputs the request compares and must be regenerated when the layout or the extraction settings change (see "A large array from GDS" under "Large regular arrays" below). A name that does not resolve on the stated side is an application error (exit 1), not a silent no-op. Each pair is a hard assertion (`must_match=True`): a pair the comparer refuses is reported as a `hints.rejected` entry, never silently dropped. Its purpose is to **disambiguate** a pairing the comparer would otherwise resolve arbitrarily (or not at all) — it is *not* a way to reconcile two differently-named nets, which the comparer already matches on its own without any finding, nor a way to clear a `topology` "name/identity conflict" entry. See "`hints.rejected`" below for both refusal shapes and why the name-conflict case is not one a hint can fix. Every declared pair is echoed back as the response's top-level `same_nets_applied` field (issue #8670) and replayed by `--check --rerun`, so a `"match"` that depended on these anchors reproduces on unchanged inputs instead of drifting. |
| `hints.equivalent_pins` | object\<string, array\<[string, string]\>\> | Optional per-subcircuit swappable-pin groups, keyed by **reference**-side subcircuit name (`NetlistComparer.equivalent_pins` only accepts circuits from the netlist passed as `compare()`'s second argument, which is always the reference netlist in this command's `compare(layout, reference)` call order). A name that does not resolve on either axis (an unknown subcircuit, or an unknown pin on a subcircuit that does resolve) is an application error (exit 1), the same "typo must be visible" discipline `hints.same_nets` applies. Every grouping actually applied is disclosed back in the response's top-level `hints_applied` field (issue #1998) — see below — since, unlike `hints.same_nets`, it has no "rejected" outcome of its own to otherwise reveal that it changed anything. |
| `hints.constant_nets` | object\<string, string\> | Issue #3014. Optional `{ "<reference constant net>": "<layout net>" }` — binds each reference constant (`__CONST0__` / `__CONST1__`, the nets a `gate-level-verilog` reference renders `1'b0` / `1'b1` as) to the layout node that carries it. Which layout node is logic-0 and which is logic-1 is net *meaning*, not topology, so two tie bits of a black-box macro are interchangeable to the comparer and a swap compares clean; only the caller can say which is which. It is sugar over `NetlistComparer.same_nets(..., must_match=True)` (the mechanism `hints.same_nets` exposes) plus validation and attribution, and is re-applied on every compare pass, including the `options.parameter_tolerance` retry. **Opt-in only — nothing is inferred.** Each of the following is an application error (exit 1) raised before the compare runs: a non-object value; a key that is not a constant net the reference top carries; a layout net that does not exist on the layout top; two constants bound to one layout net; a constant or layout net that a `hints.same_nets` pair also names (ambiguous authority). `"engine": "klayout"` only — rejected on the netgen engine like the rest of `request.hints`. See "`hints.constant_nets`" below. |
| `hints.short_nets` | object | Issue #2653. Resolves a mask-option (metal-option/probe-pad/e-fuse trim) reference netlist — one schematic stating every option *behaviourally* (each link a resistor whose value is an expression over a code parameter, near-zero when "drawn/shorted", near-infinite when "cut/absent") — to one concrete drawn state, *before* the comparer is built. The dual of `hints.same_nets` (a cross-side net *pairing* assertion): a unilateral, reference-only declaration applied directly to the reference's own selected top circuit. Two keys, at least one required: `"nets"` (`array<array<string>>`, two or more reference net names per group) joins every named group into one net via `Circuit.join_nets()`, modelling a drawn/shorted link's real metal connection — the merged net's name becomes KLayout's own comma-joined label, which `klt lvs` reports in the pipe-joined `merged_net_labels` spelling `klt extract` already uses (`"OUT,P0"` → `"OUT\|P0"`); `"devices"` (`array<string>`, exact reference device names — as read back by `NetlistSpiceReader`, which strips a SPICE element-type prefix letter and upper-cases the rest, so a `.subckt` card written `rs1 ...` reads back as device `"S1"` — or `fnmatch.fnmatchcase` glob patterns, matched case-insensitively) drops every named link device from the reference, since neither a "drawn" nor a "cut" link has a fabricated counterpart in a correctly drawn layout. See "`hints.short_nets_applied`" below for the worked example and the full field semantics. A net name that does not resolve, a device pattern that matches nothing, a malformed entry, a non-object value, or an object present but naming neither key is an application error (exit 1), never a silent no-op — the same "a typo'd hint should be visible" discipline `hints.same_nets` applies. `"engine": "klayout"` for the whole key. `"engine": "klayout-runset"` (issue #9731) takes `"nets"` only and applies it to the reference *text* before the runset reads it: each group is `[canonical, net2, ...]` and a node naming `net2..` is rewritten to `canonical` in every `.subckt` and at top level, so the report keeps binding the schematic flow's own file; `devices`, like every other `hints` entry, is still refused there. See "Reference net ties: `hints.short_nets.nets`" under "klayout-runset" above for its rules and refusals. Absent by default — a reference with no option construct present behaves byte-identically to before this hook existed. |
| `hints.layout_short_nets` | object | Issue #5632. The layout-side dual of `hints.short_nets`: a caller-asserted merge of named **layout** nets on the layout's own selected top circuit, applied before the comparer is built. One required key: `"nets"` (`array<array<string>>`, two or more layout net names per group, exact `Circuit.net_by_name()` match) joins every named group into one net via `Circuit.join_nets()` — the merged net's reported name is the pipe-joined `merged_net_labels` spelling (`"vsubs"` + `"VGND"` → `"VGND\|VSUBS"`). Its reason to exist is the abstract-`--abstract-cell-lef` substrate case (#3749/#4571): the deck's synthesized substrate global (`vsubs` by default) is an isolated node when the well/substrate tap cell is itself abstracted, so a PG-pin gate-level reference that ties every instance's body pin to the rails cannot match without the caller asserting the tie — `{"nets": [["vsubs", "VGND"]]}`. The merge is disclosed, not silent: every applied group emits one `hints.layout_short_nets_applied` warning (see below), so a `status: "match"` reached through it is never indistinguishable from a fully independent one. Runs before `options.flatten_layout`, the `options.combine_devices*` steps and the gate-level power-only prune, so the tie survives all of them. A net name that does not resolve, a malformed entry, a non-object value, or an object naming no `nets` key is an application error (exit 1), never a silent no-op — the same "a typo'd hint should be visible" discipline `hints.short_nets` applies. `"engine": "klayout"` for the whole key. `"engine": "klayout-runset"` (issue #11557) takes `"nets"` and/or `"taps"` (`[{"rail", "device_class"}]`, issue #12166, for unlabelled body nets; refused on `"klayout"`) and asserts a drawn tie instead: each group is `[rail, body_net, ...]`, and in every circuit of the extracted layout netlist where both names resolve, klt removes the tap devices (two-terminal resistor-class devices) bridging the rail and each body net and joins the body net into the rail, immediately before the foundry compare — see "Layout ties: `hints.layout_short_nets`" under "klayout-runset" above for its rules, errors and disclosure. Absent by default — a request without the key behaves byte-identically to before this hook existed. |
| `options.keep_extracted` | boolean | When `layout.file` is given (inline extraction), retain the intermediate extracted netlist on disk at `<request-dir>/.klt/lvs/<top>.spice` and echo its path in `environment.extracted_netlist`, where `<request-dir>` is the request file's directory (or the current working directory for the `-`/inline-JSON forms). Default `false` (nothing is written to disk). Written *before* `options.combine_devices` runs (a genuinely intermediate, pre-combine snapshot); when `combine_devices: true` and the deck sets `ResistorDevice.fixed_offset_ohm` (issue #559), the retained netlist also predates that correction (deferred until after combining — see `options.combine_devices` below), so its `R` values are the raw, uncorrected-and-uncombined per-primitive figures, not what the compare itself uses. Under `combine_devices: true` these pre-combine cards are exactly what a finding's `details.constituents` name (issue #9208 — see "`details.constituents` / `details.combined_parameters`" below). Under `engine: "klayout-runset"` the option instead retains the layout-side netlist the runset left in its `.lvsdb` (issue #11103) — see [Retaining the layout-side netlist](#retaining-the-layout-side-netlist-optionskeep_extracted-issue-11103). |
| `options.resume_extract` | boolean | Issue #11647. Default `false`. `true` reads the netlist an earlier run of this request retained with `options.keep_extracted: true` (`<request-dir>/.klt/lvs/<top>.spice`, found by the layout's SHA-256 in the `<top>.spice.checkpoint.json` beside it) **instead of extracting again**, through the deck's reader as the pre-extracted `layout.netlist` shape reads one -- for a compare that outlived a job cap and is run again. Used only when the checkpoint's layout and retained-netlist digests, deck name and content hash, extraction inputs (every `layout.*` key that shapes the extraction) and KLayout version match this run's; otherwise the run extracts as before and `layout_checkpoint.reason` says why, with `klt lvs: extract_layout runs again: <reason>` on stderr under any progress mode but `--no-progress` (the resume itself is `extract_layout resumed from <path>`). The resumed report's verdict, `counts` and `abstracted_cells` are the first run's; its other disclosures are the pre-extracted shape's (upper-case circuit names, no `net.merged`/`net.split` locations, no classes-extracted-none advisories, no `extract_layout` entry in `timing.stages` since the read-back is no extraction) -- see "Resuming without extracting again" under "Large flat designs". Inline `layout.file` + `layout.deck` under `engine: "klayout"` only: an application error with `layout.netlist` (already a saved extraction) or another engine. Not echoed in `options`, and `--check --rerun` never resumes (it re-extracts), so `layout_checkpoint` is excluded from that mode's drift diff. |
| `options.combine_devices` | boolean \| array\<string\> | When `true`, calls `klayout.db.Netlist.combine_devices()` on **both** the layout and reference netlists before comparing — merging devices a device class recognises as combinable (e.g. parallel/series MOSFETs sharing gate/source/drain/body connectivity). This is what makes folded/multi-finger devices (a wide transistor drawn as N parallel fingers of width `W/N`) and split/interleaved matched-pair segments (common-centroid, interdigitated layout) comparable against a single lumped schematic device — without it, each finger/segment reports as its own unmatched device. Default `false` (today's per-drawn-device matching, unchanged) because unconditional merging would also collapse genuinely-distinct parallel devices (e.g. a DAC array's intentionally-separate legs) that some callers want reported individually — opt in only when the layout actually uses folded/split constructions. Applied identically for both engines. After combining, `klt lvs` purges the interior nets `combine_devices()` empties — the N-1 interior nodes of a collapsed series string, left with zero terminals and zero pins once their devices are folded — so `counts.nets.*` and `mismatches[]` reflect the post-combine, post-purge netlist rather than the raw post-combine one (otherwise those disconnected nodes would inflate `counts.nets.layout` and surface as spurious `net.unmatched` findings no caller could act on). The purge is scoped to genuinely-empty nets (no terminals, no pins, no subcircuit pins), so a genuinely-unused top-level pin's net is never dropped and `counts.pins.*` is unaffected; it runs only when combining actually ran (`false` leaves counts exactly as before). On a **partial-match device group** — N real (matching-relevant) instances plus M dummy instances that all share two of three terminals, but only the N real instances also share the third (e.g. a matched bipolar/MOS array's flanking dummies) — `klayout.db`'s own `combine_devices()` can raise an internal-consistency `RuntimeError` rather than combining just the maximal matching subset; `klt lvs` catches that specific error per netlist instead of letting it abort the run, keeps whatever it had already combined, leaves the rest of that netlist's devices individual, and records a `severity: "warning"`, `category: "device.combine_incomplete"` entry in `mismatches[]` — see "`device.combine_incomplete`" below. **Whether this error fires is not fully deterministic across otherwise-identical runs (issue #1185)** — the same layout GDS + reference netlist can combine cleanly on one invocation and hit the error on the next, because KLayout's own `combine_devices()` groups candidates using an ordering that depends on process heap addresses, not on netlist content, and that ordering is not controllable from Python. `klt lvs` runs the **first** attempt against the netlist itself — the ordering that combines correctly, see the `dup()`-copy note below — and retries per side against independent netlist copies of a pre-combine snapshot to cut the observed flake rate sharply (not to zero — it cannot be, per the above); the number of attempts is `options.combine_devices_max_attempts` (default `25`, see its own field-table row below); see "`device.combine_incomplete`" below for the full explanation, the retry budget, and a reported exhaustion-rate observation against a much larger netlist than this budget was originally tuned against. **Fixed-offset resistor correction (issue #559):** for a deck row that sets `ResistorDevice.fixed_offset_ohm` (see `klt extract`'s docs, "Drawn resistors" — currently only sky130's `res_high_po`), inline extraction (`layout.file` + `layout.deck`) normally applies that fixed per-instance correction to `R` at extraction time, once per drawn primitive. When `combine_devices: true`, `klt lvs` instead defers that correction and applies it once, after combining — so N series-connected drawn primitives folded into one logical device get the fixed offset exactly once (`total_L/W*sheet_rho + 1*fixed_offset_ohm`), not once per primitive (`total_L/W*sheet_rho + N*fixed_offset_ohm`), which is what KLayout's own `combine_devices()` would otherwise produce by summing each primitive's already-corrected `R`. Only the layout side is affected (the correction is a layout-deck geometric property, not a schematic one). This deferred correction also applies to the **pre-extracted `layout.netlist` shape when a `layout.deck` is supplied alongside it** (issue #585): `layout.deck` there does not trigger extraction, but it does name the deck whose `fixed_offset_ohm` `klt lvs` applies once per post-combine device, exactly as for inline extraction. For that to produce the correct result the pre-extracted SPICE must have been written with the correction *deferred* — extract it with `klt extract --defer-resistor-fixed-offset` (the CLI, issue #588) or `run_extract(..., apply_resistor_fixed_offset=False)` (the Python API, the same switch), which omits the per-primitive offset from the written `R` so this option can add it once after the series fold. Those two are the extraction-time half of this contract, reachable from a subprocess-only flow and from an importing one respectively; see `docs/cli/extract.md`'s "Deferring the fixed resistor offset". A `layout.netlist` extracted the default way already has the offset baked into each primitive; feeding that through `combine_devices: true` with a `layout.deck` applies any deck width scaling to the entire folded sum, including the embedded head terms, and then adds one head term (see `device.series_fold_offset_absorbed` below). Two pairings are therefore legitimate and reach different references: a deferred extraction (written `R` body-only, compared against a one-element reference), or a default extraction with `options.apply_resistor_fixed_offset: false` (below, issue #9923), which keeps the deck's device-class recovery and compares the written `R` values as they stand — the route to a reference that states a series chain's chained per-primitive resistance. Omitting `layout.deck` entirely (the bare `{"netlist": ..., "top": ...}` shape) attempts no correction either, but since issue #1157 it cannot read a bulk-bearing resistor's `X` card back as a device at all (see `device.deck_missing` below); use `options.apply_resistor_fixed_offset: false` instead. **Parallel resistor folds (issue #12413):** N identical parallel resistors fold into one device of N times the unit width, and the same correction then applies the deck row's `width_offset_um` once at that combined width instead of once per unit. The compared `R` is therefore not the resistance of N separately modeled units; each such fold is disclosed as a `device.parallel_fold_offset_absorbed` warning carrying both values (see the section of that name below). **Restricting which device classes are combined (issue #1370):** this field also accepts an **array of device-class name strings** (e.g. `["nfet_01v8"]`) instead of a boolean, in which case only the named classes are combined and every other class is left as drawn. That is the escape hatch for a netlist where KLayout's own `combine_devices()` trips the internal-consistency error above *deterministically* rather than intermittently — the retry budget below then has nothing to resample, so scoping the combine to the class that actually needs folding (and away from the one whose partial-match group trips the error) is the only way to get the compare the caller wanted to run at all. Names are matched case-insensitively against both netlists' registered device classes, so the SpiceReader-uppercased (`RES_HIGH_PO`) and deck-declared (`res_high_po`) spellings are interchangeable. An empty array, a non-string entry, or a bare string is a request error (exit `1`) — use `false` to disable combining. Naming a class that exists in **neither** netlist is likewise a request error rather than a silent no-op (a typo would otherwise restrict combining to nothing and surface as a full `device.unmatched` cascade that looks exactly like a real design error); a class present on only one side is accepted, since a layout-only parasitic flavour or a reference-only lumped model is legitimate. The resolved value is echoed back verbatim under `options.combine_devices` in the response — a boolean for the boolean shape, the normalised array for the array shape — so `--check --rerun` reproduces the *restricted* compare rather than an unrestricted one whose difference it would then report as drift. **Symmetric degrade and `status: "inconclusive"` (issue #1370):** when the retry budget below is exhausted on either side, `klt lvs` no longer ships the resulting lopsided state to the comparer. Both netlists are rolled back to snapshots taken *before* any combining ran, so the compare that does run is apples-to-apples (exactly the state `combine_devices: false` would have produced on both sides) rather than a partially-folded layout against a fully-folded reference — and this holds for an asymmetric failure too, where one side combined cleanly and the other did not. Because the compare the caller asked for never ran, a resulting `"mismatch"` is reported as `status: "inconclusive"` (exit `4`) instead — see "`device.combine_incomplete`" and "Exit codes" below. A `"match"` is *not* downgraded: an uncombined compare that still matched is strictly stronger evidence than a combined one, and this command never re-derives a verdict the engine did not reach. **Post-combine parameter-conservation check (issues #1497, #2374):** independent of the `RuntimeError` case above, KLayout's own `combine_devices()` can also return **normally** with a combined device's parameters inconsistent with the parallel group it folded — no exception, no `device.combine_incomplete` warning, so the retry budget above has no signal to act on. Two shapes have been reported: a capacitor's `C` left at a single pre-combine instance's own value instead of the group's summed total (issue #1497, while the same group's `A`/`P` parameters combine correctly), and a parallel `DeviceClassBJT3Transistor` array's accumulation *inverted* (issue #2374) — the emitter parameters the fold should sum (`AE`, `NE`) left at one instance's value, and the shared base/collector region parameters it should leave alone (`AB`/`PB`/`AC`/`PC`) summed instead. **The `dup()`-copy exposure (issue #2374):** the #2374 shape was measured on ~24% of `Netlist.dup()` copies of the same array and on 0/1000 runs against the netlist itself — KLayout groups combination candidates by raw heap address, and a freshly allocated copy walks them in an order unrelated to the order they were built in. Since issue #2374 the *adopted* combine therefore always runs against the netlist itself and only the retries (reached solely when the first attempt raised) resample against copies, so the exposed ordering is no longer on the common path. `klt lvs` checks and corrects both shapes in place after every successful combine, whichever attempt produced it, and records a `severity: "warning"`, `category: "device.combine_parameter_corrected"` entry when it fires — see "`device.combine_parameter_corrected`" below. **Tracing a finding back to the drawn devices (issue #9208):** the device id a `device.unmatched` / `device.property` entry names is **post-combine**; when a fold stands behind it, the entry's `details.constituents` / `details.combined_parameters` name every device the fold absorbed — see the section of that name below. |
| `options.combine_devices_max_attempts` | integer | Issue #1412. The retry budget behind `options.combine_devices`'s run-to-run nondeterminism mitigation (issue #1185, see "`device.combine_incomplete`" below): how many independent `Netlist.dup()` attempts `klt lvs` makes per side before falling back to a `device.combine_incomplete` warning and (if it fires on either side) `status: "inconclusive"`. Default `25` (issue #8977: raised from `5`, which exhausted on 6 of 9 fresh-process runs of one reported ~3,600-device block that combined on 6 of 6 runs at 25 — the value that worked on one input, not a derived threshold). The budget is spent only when an attempt raises, so a combine that succeeds on its first attempt pays nothing for it. Must be a positive integer (`>= 1`); anything else is an application error (exit 1), not a silent fallback to the default. Ignored (but still validated) when `options.combine_devices` is falsy. Raising it trades runtime (each attempt is its own full `combine_devices()` pass over a netlist copy) for a lower observed exhaustion rate on a large/complex netlist that still exhausts the default — see "Run-to-run nondeterminism" under "`device.combine_incomplete`" below for reported observations at that scale and why no single value can be recommended generically; lowering it trades the reverse, useful for fast iteration against a small netlist where an occasional degrade is cheap to re-run. Echoed in the response's `options` block as the **resolved** integer (issue #2682) -- the default `25` when omitted -- even when `options.combine_devices` is falsy; it records the configured budget, not how many attempts were consumed. `--check --rerun` replays the echoed value exactly, and a recorded malformed value is rejected by the same validation rather than replaced. A report committed before this echo existed cannot recover a previously unrecorded non-default budget: it replays at the default, and the newly introduced echo alone is not reported as drift for it. |
| `options.combine_devices_per_circuit` | object\<string, boolean\> | Issue #1552. A per-macro alternative to the single, whole-request `options.combine_devices` above, for a **composed** design whose own macros were each already independently verified under their own — possibly *opposite* — `combine_devices` setting: `{ "<circuit-name-glob>": <boolean> }`, applied via `klayout.db.Circuit.combine_devices()` (not the whole-netlist `Netlist.combine_devices()`) to each side's own matching circuits, **before** `options.flatten_layout`/`options.flatten_reference` run — see "Composing macros with opposing `combine_devices` needs" below for the full worked example and why the whole-request boolean cannot satisfy two such macros at once. Keys are `fnmatch`-style glob patterns matched **case-sensitively** against each side's own circuit names — `NetlistSpiceReader` upper-cases circuit names read back from SPICE (a `.subckt macroa` declaration reads back as circuit `"MACROA"`), so a pattern written in the source SPICE's own case will not match; a pattern matching zero circuits on a side is a `severity: "warning"`, `category: "combine_devices_per_circuit.unmatched"` entry (not an application error — a pattern legitimately naming a circuit that exists on only one side, e.g. a reference-only lumped macro, is not itself a mistake) — see "`combine_devices_per_circuit.unmatched`" below. Applied in **declaration order**: the first pattern that matches a given circuit name wins, so listing specific circuit names ahead of a catch-all `"*"` gets "combine everything except these", while listing only the circuits that need combining gets "combine nothing except these" (every unmatched circuit's own default). Mutually exclusive with a truthy `options.combine_devices` (a clean application error, exit 1) — an explicit `combine_devices: false` alongside it is a harmless no-op. Meaningful only for circuits that already exist as separate circuits on that side: a `layout.file` inline extraction with a planar deck is a single flat circuit (no subcircuit boundary yet — see `options.flatten_layout` below), so it is a no-op there (a FinFET deck, whose inline extraction does keep the layout's hierarchy, refuses this option: its extractor always merges fingers) — **and the same is true for a pre-extracted `layout.netlist`, whenever that netlist was itself produced by `klt extract` against a `klt gen-compose`d, multi-macro GDS.** `klt extract` has no hierarchical extraction mode (issue #1085 was closed without adding one — see `klt extract`'s own "flat, not hierarchical" limitation note), so its written/returned netlist is always exactly **one flat `.SUBCKT`** regardless of how many macros the source GDS composed or which of `layout.file`/`layout.netlist` reads it back — there is no per-macro subcircuit boundary on the layout side for this option's glob patterns to match against in that shape either. A hierarchical, pre-extracted `layout.netlist` is only useful here when it comes from somewhere *other* than `klt extract` (hand-written, or produced by a tool that preserves per-macro subcircuit boundaries) — each macro its own subcircuit is where this option has something real to scope against. A composed-macro caller who hits this — exactly the `klt gen-compose` + top-level `klt lvs` workflow this option was filed to help (issue #1552) — should reach for issue #1552's option 3 instead: extract the layout side with `klt extract --abstract-cells` (see "Digital gate-level LVS" above for the full worked sequence) so each macro becomes its own black-box circuit, paired with a matching hand-authored reference at the same per-macro granularity. See also "Composing macros with opposing `combine_devices` needs" below, which notes this same limitation where it first arises. Each named circuit gets its own independent `options.combine_devices_max_attempts`-bounded retry (issue #1185's nondeterminism mitigation, scoped per circuit) and its own `device.combine_incomplete` warning on exhaustion — but, unlike the whole-request `options.combine_devices`'s symmetric degrade (issue #1370), an exhausted circuit is simply left uncombined and reported, never rolled back alongside every other circuit's already-successful combine, since each circuit's own combine choice is already an independent, caller-declared decision. **Carries the same post-combine corrections as `options.combine_devices` (issue #1557):** the fixed-offset resistor correction (issue #559/#585, above) and the capacitor `C` sum-conservation check (issue #1497, above) both apply here too, scoped to just the circuit(s) that combined *cleanly* on that side (an exhausted circuit's devices are left untouched, so neither correction runs against a fold that never completed) — see those two sections above for the mechanism; only the scoping differs. Not echoed as `null`\|`{}` interchangeably — `null` when the option was omitted, the resolved mapping otherwise, both in the response's `options` block and (when non-empty) reconstructed verbatim by `--check --rerun`. |
| `options.parameter_tolerance` | number | Optional relative tolerance for numeric device parameters, expressed as a **fraction** (`0.001` is 0.1%), applied to every parameter of every device class (issue #589). `"engine": "klayout"` only. Omit (or `null`) for today's exact compare — the default is unchanged and no existing verdict moves unless a caller opts in. When given, a device pair whose *every* differing *primary* parameter — the ones `klayout.db.NetlistComparer` compares — is within the tolerance is compared as if those values agreed, so a physically-clean design whose extracted value is a deck's 5–6-significant-figure model fit can reach `status: "match"` against a schematic reference rounded to 2–3 figures. A *secondary* parameter (`is_primary == false`) that differs by more than the tolerance does not veto the snap (issue #11239): the engine does not compare it either, so an inline extraction whose reference `M` card omits `AS`/`AD`/`PS`/`PD` no longer reports a false `mismatch` on a `W` inside the tolerance. Such a value is not snapped or disclosed as tolerated; one inside the tolerance still is. Each absorbed difference is disclosed as a `severity: "warning"`, `category: "device.parameter_tolerated"` entry carrying both original values — see "`device.parameter_tolerated`" below, which also documents the mechanism and its limits. A structure-less cell with 2+ off-value devices (e.g. parallel passives) needs `options.anchor_top_level_pins: true` as well — see the known limit under "`device.parameter_tolerated`". A device the comparer never paired because an off-value device is the only route to its net (issue #11339) needs nothing else: once no other snap is left, `klt lvs` proposes the pairs behind the `device.unmatched`/`net.unmatched` cascade from a connectivity refinement and keeps only those the re-run compare confirms — see "`device.parameter_tolerated`". Must be a number in `[0, 1)`; anything else (a string, a per-parameter object, a negative value, `1.0` or above) is an application error (exit 1), not a silent fallback to the default. |
| `options.compare_parameters` | object\<string, array\<string\>\> | Issue #1928. Scopes *which* device-class parameters take part in the compare at all: `{ "<device-class name>": [<parameter name>, ...] }`. Every numeric parameter a device class declares is compared by default (`klayout.db.NetlistComparer` reads each `DeviceClass`'s own primary-parameter set), with no request-level way to narrow that — so a single always-compared parameter neither side can state identically (e.g. a geometry-derived layout-side value a reference netlist's own device cards never carry at all) makes `status: "match"` unreachable, and `options.parameter_tolerance` cannot help: it is a *relative* tolerance and can never call a zero-vs-nonzero structural difference equal (`_relative_delta()` returns `1.0` whenever exactly one side is zero). An empty list (issue #9361) scopes the class to **no** parameters at all — topology only — and every parameter of it that was being compared is disclosed as excluded (`details.compared_parameters: []`); that is the route to `match` for a deck-typed layout passive against a schematic's ideal card, whose geometry-derived parameters no named subset can state identically. A class one side of an `options.device_class_pairs` pair (below) names is scoped on **both** sides of that pair, so `{"<deck cap class>": []}` also scopes the schematic's generic `CAP`. For each named class, `klt lvs` enables exactly the listed parameters and disables every other parameter that class declares via `klayout.db.DeviceClass.enable_parameter(name, false)`, on **both** sides' own class object (`NetlistComparer` consults each device's own class, not a single shared one — the same reason `reference.device_bulk`/the `subckt-call` placeholder-value exclusion also touch both sides), before the comparer runs. `"engine": "klayout"` only — the `netgen` engine has no equivalent per-parameter compare-scoping hook, so a `netgen` request with this option set is an application error (exit 1), same boundary as `options.parameter_tolerance`/`hints`/`reference.device_bulk` above. Class names are matched case-insensitively against both netlists' registered device classes (`NetlistSpiceReader` upper-cases class names read back from SPICE while a deck-declared class keeps its own casing), and parameter names are matched case-insensitively against that class's own declared parameters. **Validation, never a silent no-op:** a device-class name present in **neither** netlist, or a parameter name not declared by that class on either side it resolves on, is a clean application error (exit 1) naming the typo and what is actually available — the same "typo must be visible" discipline `hints.same_nets` and `options.combine_devices`'s array form already apply (a silently-ignored typo here would look exactly like a device class whose every parameter happens to agree, which is far more dangerous than a typo that simply does nothing). A class named here but present on only one side is legitimate (mirrors `options.combine_devices`'s own "present on just one side is not an error" rule) and is scoped on that side alone. Every parameter this option *narrows away* — one that was primary, and therefore actually being compared, immediately before the option ran — is disclosed as its own `severity: "warning"`, `category: "device.parameter_excluded"` entry — see "`device.parameter_excluded`" below — so a `"match"` reached this way is never silently indistinguishable from a full parameter compare. Because the option can only narrow, naming one parameter also disables every sibling the class declares; a sibling the device class itself declares **secondary** (`is_primary == false`: a resistor's `L`/`W`/`A`/`P`, a MOS class's `AS`/`AD`/`PS`/`PD`) was never in any default compare either, so since issue #2654 it gets no `device.parameter_excluded` entry and reads `reason: "secondary"` in `device_parameter_coverage` rather than attributing its exclusion to this option — scoping a resistor to `["R", "L", "W"]` to *add* geometry coverage no longer answers with two warnings claiming the caller dropped the derived `A`/`P`. It is still disabled for the run either way. A parameter this option disables also takes no further part in the report: since issue #2461 it can no longer produce a `device.property` error finding in the same run that discloses it as excluded (before that fix, scoping a `subckt-call` resistor class to `["L", "W"]` emitted error-severity `device.property` entries on the very `R`/`A`/`P` the same report listed as `device.parameter_excluded`), nor veto an `options.parameter_tolerance` snap for the rest of its device pair. What each class's compare did and did not cover is summarised in the response's `device_parameter_coverage` block. This option does not compute or reconcile a value for the excluded parameter on either side (unlike `reference.device_bulk`'s terminal reconciliation) — it only removes that parameter from the compare; teaching one side to state the missing parameter correctly is explicitly out of scope, narrower, and not what this option does. The resolved mapping is echoed back verbatim under `options.compare_parameters` in the response (`null` when the option was omitted) and reconstructed verbatim by `--check --rerun`, the same always-present-but-nullable convention `options.combine_devices_per_circuit` already follows. |
| `options.device_class_pairs` | object\<string, string\> | Issue #9361. Declares that a layout device class and a reference device class are **the same device**: `{ "<layout device class>": "<reference device class>" }`, e.g. `{"sky130_fd_pr__cap_mim_m3_1": "CAP"}`. `klayout.db.NetlistComparer` pairs device classes by name and nothing else, so an ideal schematic passive — a plain `R1 a b 300k` or `C1 a vss 100f` card, which KLayout's reader files under its generic `RES`/`CAP` class — could never reach `match` against a deck-typed layout passive whose extracted class is the PDK's own name, whatever else the request reconciled. Each pair is applied through `NetlistComparer.same_device_classes(layout, reference)` before every `compare()` pass. The pairing is a caller assertion, so every pair emits its own `severity: "warning"`, `category: "device.class_paired"` entry (see "`device.class_paired`" below): a `"match"` on the pair does not confirm the two netlists name the device alike. The pair's parameters are still compared — a reference carrying a real value still has it checked (a genuine difference is a `device.property` error, a small one within `options.parameter_tolerance` a `device.parameter_tolerated` snap) — and `options.compare_parameters` follows the pair: naming either class scopes both sides of it. The declaration cannot force a match; it only lets the comparer consider the two classes. Both names must resolve on their own side (the key on the layout netlist, the value on the reference netlist), matched case-insensitively as every class-naming option is; a name that does not is an application error (exit 1) naming every missing class and what each side actually registers, never a silent no-op. A wrong-shaped value (anything but a non-empty JSON object of non-empty strings) is an application error too. `"engine": "klayout"` only — a `netgen` request carrying it is an application error, the same boundary `options.compare_parameters` draws, and the `klayout-runset` engine refuses every option it does not understand. Echoed under `options.device_class_pairs` (present only when the option was given, so every other report is byte-identical to before) and replayed verbatim by `--check --rerun`. |
| `options.power_connectivity` | boolean \| object | Issue #1952. Controls the **power/ground connectivity check** that pairs with a signal-only `reference.form: "gate-level-verilog"` compare — see "Power/ground connectivity" below for what it verifies and why it can be verified at all when the reference carries no power connectivity. Three accepted shapes: omitted (the default — the cross-instance consistency check runs), `false` (opt out entirely; for a design whose several power domains cannot be declared per instance with `domains`, recorded in the response's `power_connectivity.reason` rather than silently producing nothing), `true` (identical to omitting it, stated explicitly so a committed request document records that the check was wanted), or an object carrying `expected_nets` and/or `domains` — `{"expected_nets": {"<PIN>": "<NET>", ...}}` (declare which net each power/ground pin name must reach, which upgrades the *relative* consistency check to an *absolute* one — see `power.unexpected_pin_net` below). Declaring a subset of pins is fine: every pin the mapping does not name still gets the consistency check. The same object may carry `domains` instead of or beside `expected_nets`: a list of per-instance power-domain declarations for a design in which one pin name legitimately reaches more than one net — see "Several power domains: `domains` (issue #8996)" below for the entry shape, its precedence against `expected_nets` (an entry wins for the instances it claims, `expected_nets` grades the rest), and the `power.merged_domains` rule and `unmatched_domains` field it adds. Pin and net names are matched case-insensitively (`NetlistSpiceReader` upper-cases what it reads; a netlist handed over in-process from `klt extract` does not). On `engine: "klayout"`, honored only for `reference.form: "gate-level-verilog"` — every other form's reference is arbitrary SPICE that carries its own power pins and nets, which the ordinary compare already checks, so there is no signal-only gap for this option to fill (the response's `power_connectivity.reason` says so explicitly rather than leaving the field absent). `engine: "klayout-runset"` honors every shape too, `domains` included (issues #9021, #9022), on the runset's own extracted netlist — see "klayout-runset" above. A wrong-shaped value is a clean application error (exit 1), never a silent no-op. Echoed back verbatim under `options.power_connectivity` in the response (`null` when the option was omitted) and reconstructed verbatim by `--check --rerun`, the same always-present-but-nullable convention `options.compare_parameters` follows. |
| `options.compare_mos_flavour` | boolean | Issue #3650. Default `false`: every flavour of a MOS model (sky130 `nvt`/`hvi`, gf180mcu `06v0`, sg13g2 `hv`, ...) is compared as the base `nfet`/`pfet` class, so a wrong-flavour reference of matching topology still matches. `true` compares flavour too: each flavoured layout device (the flavour inline extraction tagged it with) and each flavoured reference `X` card is put in a flavour-specific device class (`nfet__nvt`), so a flavour mismatch surfaces as an ordinary `device.unmatched` pair, and those class names appear in `mismatches[].device.class`. Requires `engine: "klayout"`, an inline-extracted `layout.file` (a pre-extracted `layout.netlist` carries no flavour) and `reference.form: "subckt-call"` (the flavour is the model name of the `X` card); any other combination is an application error (exit 1) rather than a silent unchecked match. Options that name a device class (`combine_devices` list, `compare_parameters`) see the flavoured class names `nfet__nvt` etc. Resistor, capacitor and bipolar flavours are not covered. Echoed under `options.compare_mos_flavour` and replayed by `--check --rerun`. A non-boolean value is an application error (exit 1). |
| `options.apply_resistor_fixed_offset` | boolean | Issue #9923. Default `true`: whenever `layout.deck` names a deck, `klt lvs` applies the deck's width scaling to the folded `R`, then adds `fixed_offset_ohm + end_term_ohm_um / W` once per surviving resistor — the #559/#585 correction `options.combine_devices` and `options.combine_devices_per_circuit` above describe, and for `layout.file` the correction inline extraction itself applies when no combine defers it. `false` switches that correction off for the whole run while keeping everything else `layout.deck` drives (device-class recovery of a bulk-bearing resistor's `X` card, `body_verification`, `device_classes`), so the written `R` values are compared exactly as they stand. That is the route for a **default-extracted** `layout.netlist` (one head term already in each written `r`) compared against a reference that states a series chain's chained per-primitive resistance: the deck recovers the devices, and the option lets the comparer use the sum of their written resistances. On `layout.file`, inline extraction is told to leave the head term out and nothing adds it back, so the raw body resistance is compared. Meaningful for both engines (the correction runs before the engine branch). No disclosure of its own: nothing was applied, so there is nothing a `match` could be resting on that the echo does not record — and neither `device.series_fold_offset_absorbed` nor `device.parallel_fold_offset_absorbed` is emitted, since no head term was charged and no width offset applied. Echoed in the response's `options` block as `false` only when the caller set it to `false` (a request without the option produces a byte-identical report), and re-asserted by `--check --rerun` so the uncorrected compare is the one re-run. A non-boolean value is an application error (exit 1). |
| `options.strict_top_level_pin_count` | boolean | Issue #2845. Default `false`: a difference between the two top circuits' pin counts is informational only (visible in `counts.pins`) and never changes `status` — layout-only supply pins against a gate-level reference stay a `match`. `true` makes unequal counts a `status: "mismatch"` with one `pin.count` error finding whose `details` carry `layout_pin_count` and `reference_pin_count`. Pin **names and order are not compared**; equal counts with renamed/reordered pins pass this check, and the ordinary topology comparison (and any anchoring) still runs, its findings preserved alongside. Equal counts do not prove equal connectivity, so this is not a detector for every split net. **Count timing:** counts are taken from the circuits actually compared — after `flatten_layout`/`flatten_reference`, `combine_devices*` and the power-only layout prune — i.e. exactly `counts.pins.layout`/`.reference`. Supported on both engines (the count is read from the parsed circuits, independent of the engine). **With `combine_devices`:** a `pin.count` error is never downgraded to `status: "inconclusive"` by an exhausted `combine_devices` retry (`device.combine_incomplete`) — device combining cannot change a circuit's declared pins, so the pin-count difference is a real mismatch either way and `status` stays `"mismatch"`. `counts.pins.matched` follows the engine's own matching semantics (netgen: the layout count on a match, `0` otherwise) and under permissive comparison can exceed the smaller declared pin count; it is neither clamped nor used to invent pin correspondences. A non-boolean value is an application error (exit 1). Echoed under `options.strict_top_level_pin_count`. |
| `options.strict_reference_parameters` | boolean | Issue #10538. Default `false`: an instance parameter the `reference.form: "subckt-call"` conversion dropped is disclosed as a `severity: "warning"` `reference.parameter_dropped` entry and never changes `status`. `true` makes every such entry `severity: "error"` and forces `status: "mismatch"` (exit 3), also when the compare itself paired every device and net; a reference that drops nothing is unaffected. A parameter on the conversion's ignored list (a MOS card's parasitic estimates and non-unit `mult`, reported under `reference_parameter_coverage[].ignored`) raises no entry, so it does not fail the run either. The option takes no per-parameter allow-list: a flow that accepts some dropped parameters should leave it off and apply its own list to `reference_parameter_coverage[].dropped`. `true` with any other `reference.form` is an application error (exit 1) raised while the request is parsed, before any layout extraction: only that form's conversion drops parameters, so the option could never fail such a run. A non-boolean value is an application error too. Echoed as `options.strict_reference_parameters: true` only when on (a request without it produces a byte-identical `options` block) and replayed by `--check --rerun`. `"engine": "klayout"` and `"netgen"`; the `"klayout-runset"` engine refuses it like any option outside its own list. See "`reference.parameter_dropped`" below. |
| `options.anchor_top_level_pins` | boolean | Issue #2692. Whether every top-level pin name declared on **both** sides is used as a compare **anchor** — for each such name, the layout net that pin lands on is asserted to be the same node as the reference net of the same-named pin (`NetlistComparer.same_nets(..., must_match=True)`, the mechanism `hints.same_nets` exposes by hand). Omitted (the default) means **on for `reference.form: "gate-level-verilog"`** — whose reference is generated from the same DEF/Verilog the layout's pin names come from, so a shared pin name names the same boundary node by construction — and **off for every other form**, whose reference is arbitrary SPICE only conventionally related to the layout; `true` opts any form in, `false` compares on topology alone. Without it, two boundary nets with identical topology (every bit of a black-box macro's bus wired straight through) are interchangeable and a bit-reversed bus compares clean — see "Top-level pin anchoring" above for the full rationale, the disclosure it emits, and what it deliberately does not reach. Names are matched case-insensitively; a name present on only one side, or declared by more than one pin on one side, is skipped rather than treated as an error. `"engine": "klayout"` only — an explicit `true` on the netgen engine is an application error (exit 1), the same boundary `request.hints` has; an explicit `false` is accepted on both. A non-boolean value is an application error (exit 1), never a silent no-op. Echoed back verbatim under `options.anchor_top_level_pins` in the response (`null` when the option was omitted, which means the form-dependent default applied — read the top-level `top_level_pin_anchoring` block for the effective setting and the anchored-pin count, and the `topology.top_level_pins_anchored` entry for *which* pins) and reconstructed verbatim by `--check --rerun`, including `false`. |
| `options.derive_net_anchors` | boolean | Issue #9146. Default `false`. `true` asserts, before comparing, every net pair a joint connectivity refinement of the two **prepared** top circuits finds unique on both sides — the automatic counterpart of a hand-written `hints.same_nets` pair, available where an unnamed layout net has no name a request could state before its own extraction (a regular array's wiring; see "Derived net anchors" above and "Large regular arrays" below). **Method** (`connectivity_refinement`): each circuit is a graph of its nets, devices and subcircuit instances; a net starts in a class given by the top-level pin names it carries that the other side declares too, and both graphs are refined together — each round re-classes a vertex by its current class and its edges' sorted `(role, neighbour class)` list — until no class splits further. A role is a terminal name, with MOS source/drain and both terminals of a two-terminal passive sharing one (the exchanges `NetlistComparer` makes itself), or a subcircuit pin name, with an `hints.equivalent_pins` group sharing one. A final class holding exactly one net on each side is asserted with `NetlistComparer.same_nets(..., must_match=True)`; a class with several members on either side is a symmetry left to KLayout, and one with members on a single side is left unmatched. **Tear tolerance** (issue #9179): in each round a class holding different numbers of vertices on the two sides contributes no edge to its neighbours' signatures, so a defect costs its own neighbourhood its anchors instead of the whole circuit — on the GF180 256×32 SRAM one cut wire leaves 1,862 of the 1,863 pairs asserted, where none were asserted before — and an intact layout derives the same pairs in the same rounds as without the rule. KLayout decides what the tear leaves unasserted: it raises no finding itself for a top-level pin on a layout net that touches nothing, which `klt lvs` reports as `pin.open` instead (issue #9194). Applied **after** `hints.same_nets`, `hints.constant_nets` and the top-level pin anchors, and skips any pair whose endpoint one of them already names: the caller's declaration stays the authority on its nets. `"engine": "klayout"` only (an explicit `true` on the netgen engine is an application error, exit `1`); a non-boolean value is an application error (exit `1`). Echoed as `options.derive_net_anchors: true` and disclosed in the top-level `derived_net_anchors` block, both present only when the option was on, so a request without it is byte-identical; a run that asserted at least one pair adds a `severity: "warning"` `topology.net_anchors_derived` entry, and a derived pair the comparer refuses is a `hints.rejected` entry carrying `details.derived_net_anchor`. `--check --rerun` replays the opt-in only — the pairs name nets of one extraction — so the rerun derives its own. |
| `options.supply_nets` | array<string> | Exact supply names for the additive `net.supply_fragmented` finding. Defaults to `["GND", "VCC", "VDD", "VGND", "VPWR", "VSS"]`; a supplied list replaces the defaults, and `[]` disables this finding. Names are trimmed, upper-cased and deduplicated; matching is case-insensitive. Independent of `options.power_connectivity` and supported with either comparator/reference form. On the FinFET `gate-level-verilog` route the same resolved allowlist also scopes the derived `power_connectivity` verdict (issue #5757 — a candidate allowlist graded by intersection: the derivation fires only when at least one of these names is proven on a matched `net_correspondence` row, so `[]` there means no supply is ever proven, not "all supplies proven"). See "Supply fragmentation" below. |
| `options.ignore_mos_bulk` | boolean | Issue #5125. Default `false`. `true` disconnects the bulk (`B`) terminal of every MOS device on **both** netlists before comparing, so a tap-less planar layout (bulks on deck-synthesized or anonymous nets) can still have its gate/drain/source topology graded against a rail-bulk reference. Each affected device class and side adds a `device.bulk_ignored` warning; `body_verification` is unchanged. `engine: "klayout"` only; a non-boolean or `engine: "netgen"` is an application error. Echoed and replayed by `--check --rerun`. See "`device.bulk_ignored`". |
| `options.finfet_bulk` | object | Issue #2813. FinFET decks only (e.g. `asap7`): `{"nmos": "<layout net>", "pmos": "<layout net>"}` (either key optional) — opt-in tie of each polarity's bulk net to the named layout net before comparing, disclosed as `device.finfet_bulk_tied` warnings. Default off. A non-FinFET deck, an absent/ambiguous net or ambiguous bulk is an application error. See "FinFET decks" above. |
| `options.normalize_stacks` | boolean | Issue #8191. FinFET decks only (e.g. `asap7`); default `false`. `true` reduces both netlists to one canonical stack form before comparing, per circuit pair and before any flatten: series chains are re-ordered by gate key through nodes that carry nothing but two same-class MOS source/drain terminals, parallel series stacks with the same gates are folded (`NFIN` summed), and the device groups along a path of such series cuts are sorted. A pair whose two sides already draw their stacks the same way is left untouched. Every applied reduction is disclosed as a `topology.stack_normalised` warning, so a `match` reached this way is distinguishable from an identity match. A non-FinFET deck is an application error. See "Stack normalisation" above. |
| `options.netgen_setup` | string | Only used with `"engine": "netgen"`. Path to a netgen LVS setup `.tcl` file — see "Engine" -> `"netgen"` above. Omit to run with netgen's own default setup. |
| `options.netgen_timeout_s` | number | Only used with `"engine": "netgen"`. Wall-clock budget (seconds) for the `netgen` subprocess. Default `300`. |
| `options.compare_timeout_s` | number | Issue #4165. Positive wall-clock budget in seconds for the `"klayout"` engine. When omitted, only the [anonymous-net retry](#topologyanonymous_net_names_ignored-anonymous-net-numbers-did-not-decide-the-match) has a default limit. Each compare pass gets a fresh budget, including each `parameter_tolerance` re-pass and each neutral-name retry. With `options.derive_net_anchors` (issue #9163), refinement uses the same budget as that pass's compare. A `parameter_tolerance` re-pass also charges to its budget the connectivity refinement that proposes the device pairs behind an unmatched cascade (issue #11339), when it runs, with or without `derive_net_anchors`; if that refinement uses up the budget, the compare is skipped. The engine checks the deadline after each graph build, at the start of each round, before and after pair collection, and when derivation returns. A phase can finish after the deadline. At the next check, refinement stops and the compare is skipped. Otherwise the native compare runs in a killable child for the remaining time. Expiry normally reports `status: "inconclusive"` (exit 4) with one `compare.timeout` error containing `code: "compare_timeout"`, `timeout_s`, `elapsed_s` and layout/reference device, net and pin counts. Expiry in an optional neutral-name retry keeps the first pass's `mismatch` (exit 3) and adds a `compare.retry_inconclusive` warning. A compare that finishes within its budget runs again to populate the native event log in the process building the report (the supervised worker for the CLI), so it can take up to twice its compare time. The report echoes `options.compare_timeout_s` only when set. A non-positive or non-numeric value, or use with `engine: "netgen"`, is an application error (exit 1). |
| `options.flatten_reference` | boolean \| array\<string\> | **Keep-list form (issue #5322):** an array of circuit-name globs (`fnmatch`, case-insensitive) flattens every non-top circuit *except* those matching a glob, e.g. `["SC_BUF"]` keeps the pin-only stub of an `abstract_cells` cell un-flattened so it still pairs with the layout side's black box. The `topology.flattened` warning names the kept circuits. For SPICE references, inferred black-box stubs are kept alongside the matching globs (see [Black boxes against a SPICE reference](#black-boxes-against-a-spice-reference-issues-12238-12245)). Otherwise, if no glob matches, every called circuit is flattened. An empty list disables flattening. Elements must be non-empty strings. Otherwise, when `true`, calls `klayout.db.Netlist.flatten()` on the **reference** netlist in-process, before comparison (issue #1085) -- with automatic stub handling (issue #9935): the pin-only library-cell stubs of a `reference.form: "gate-level-verilog"` reference that pair, by name, with a pin-only circuit on the layout side (the black box `klt extract --abstract-cells` writes for an abstracted cell, whether the layout came from `layout.file` + `abstract_cells` or a pre-extracted `layout.netlist`) are left un-flattened, exactly as if the keep-list form above had named them, so they still pair with the layout's black boxes after the design's own module hierarchy is collapsed. Flattening such a stub merges nothing -- it has no devices, so the instance is simply deleted -- which left the layout side with no counterpart for any of its black boxes: `status: "mismatch"`, 0 nets matched, and every anchored top-level pin `hints.rejected`. On a FinFET `layout.deck`, the fill/tap exception (issue #11937) requires a `.SUBCKT` definition in the converted reference that KLayout reads. If that circuit has no devices or subcircuits and has only rail pins (`VDD`, `VSS`, `VNW`, `VPW`, `GND` or `options.supply_nets` entries) or no pins, klt keeps it only when the layout *instantiates* it. A rail label alone can leave an uncalled circuit in the layout. For other pin-only circuits, a matching layout declaration is enough to keep the reference instance so the compare can detect a missing layout call. This includes placeholders KLayout creates for nested CDL calls whose definitions were omitted during conversion. It also includes planar stubs, which list only the pins connected in Verilog and can represent masters with devices such as decoupling capacitors. If a cell is absent from the selected layout hierarchy, flattening its stub would delete the reference instance and can hide the missing cell (issue #11995). With a gate-level reference, klt keeps the stub when the selected layout top and its descendants contain no devices. With a [composite reference](#composite-reference-a-spice-top-plus-gate-level-verilog-referencegate_level_verilog-issue-11156), this missing-cell check applies only to library cells instantiated by the Verilog, even alongside analog devices. The stub must be instantiated, have a signal pin (outside `VDD`, `VSS`, `VPWR`, `VGND`, `VNW`, `VPW`, `VPB`, `VNB`, `GND`, `VCC`, `VPP` and `options.supply_nets`) and have no pins tied together internally. The full library pin order identifies signal pins even when every instance leaves them open. Fill and tap cells and feed-through modules (`assign y = a;`) can still flatten. Automatically kept names are literal, including brackets. With `options.flatten_layout` on as well, the layout black boxes are left in place (see its row), so the stubs still pair; klt also remembers which cells the selected top used before layout flattening inlined the rest. For a SPICE reference, see [Black boxes against a SPICE reference](#black-boxes-against-a-spice-reference-issues-12238-12245). `klt extract` always extracts a *flat* layout-side netlist — a single top circuit, no subcircuit calls (see `klt extract`'s "flat, not hierarchical" limitation note) — so a hierarchical reference (one leaf `.subckt` plus N instance calls of it, the shape a macro built by tiling one verified leaf cell naturally takes) can never structurally match it: `NetlistComparer` compares circuit-by-circuit, and the flat layout side simply has no subcircuit-call circuit to pair against the reference's, producing an undiagnosable `topology` "circuit could not be matched to a counterpart" mismatch on both sides. Flattening the reference first collapses every subcircuit-call instance in place, so only its top-level circuit(s) remain — directly comparable against the already-flat layout side. Default `false` (today's unconditional per-circuit matching, unchanged) — a caller who genuinely wants a hierarchy-preserving compare (e.g. because both sides are hierarchical, see `tests/test_lvs.py`'s `test_net_correspondence_scopes_dedup_by_circuit`) is never silently flattened out from under them. When `reference.top` names a circuit instantiated by a wrapper, klt first selects that circuit as the root. It then flattens its descendants and honors any keep globs. Each side that is actually flattened (its circuit count changes) is disclosed as a `severity: "warning"`, `category: "topology.flattened"` entry — see "`topology.flattened`" below — so a `"match"` reached after flattening is never silently indistinguishable from one reached against the netlist's original hierarchy; a netlist that already had only its top circuit(s) (nothing to flatten) adds no such entry. |
| `options.flatten_layout` | boolean | The symmetric counterpart of `options.flatten_reference`, for the **layout** side (issue #1085's item 2): flattens the resolved layout netlist. When `layout.top` selects a circuit inside a wrapper, LVS keeps the selected circuit and inlines its descendants. Meaningful for the pre-extracted `layout.netlist` shape, which can itself be hierarchical (a hand-written or externally-extracted SPICE netlist is under no obligation to be flat the way `klt extract`'s own output always is) — a no-op for the `layout.file` (inline extraction) shape when the extracted netlist is the single top circuit. A stream with device-less cells that carry a net or pin text (the fill and tap cells of a routed block) is not quite that: extraction keeps a circuit for each, with no instance call in its parent, so circuits nothing instantiates sit beside the top. A flatten that collapses the block's real hierarchy leaves them there, and its disclosure names them as pruned before the compare instead of counting them as further top-level circuits — see "`topology.flattened`" below (issue #10816). Default `false`; same `topology.flattened` disclosure and no-op-on-an-already-flat-netlist behaviour as `options.flatten_reference` above. Against a SPICE reference, and against a gate-level or composite one when `options.flatten_reference` is also enabled (`true` or a nonempty keep-list), the layout's black boxes -- instantiated circuits with pins and no devices or subcircuit calls, such as `klt extract --abstract-cells` writes -- are left in place and only the hierarchy around them is collapsed. Inlining one adds nothing to its caller and only deletes the instance, so the cells were lost and a missing or miswired instance could still report `status: "match"`. With a gate-level or composite reference (issue #12209), their power pins are graded, a supply-only one (fill, tap) is then removed by the [power-only prune](#topologypower_only_pruned-a-power-only-circuit-was-removed-before-comparing), and the rest are compared. A pin-only circuit with no pins, or with two pins on one net (a feed-through, whose net has to join its callers' nets), is flattened as before. Against a gate-level or composite reference, so is every circuit when `options.flatten_reference` is unset (a black box inlined that way then reads as a mismatch against the reference's stub). For SPICE reference stubs and rail-only cells, see [Black boxes against a SPICE reference](#black-boxes-against-a-spice-reference-issues-12238-12245) (issues #12238, #12245). |


### Implicit connections by label

Set `"join_same_named_nets": true` inside `layout` when the design intends equally labelled top-level nets to connect implicitly. For example, two disjoint drain islands labelled `Y` then compare as one net. The default compares their drawn connections. The switch accepts only a JSON boolean and enabling it requires inline extraction. A pre-extracted netlist already fixes the connectivity.

The report echoes the switch and records one layout warning even when the nets already have a physical strap. To establish metal continuity, inspect the drawn geometry or run the geometric checks described in [ERC](erc.md).

### `layout` shapes

Extraction and compare are separable steps that also compose in one call:

- **Inline extraction** — `{"file": "design.gds", "deck": "sky130", "top": "ota_5t"}`. Runs `klt extract`'s core extraction (the same `extract_netlist_from_layout` function `klt extract` itself calls) against the named curated deck (`sky130`/`gf180mcu`/`sg13g2`/`sg13cmos5l`), then compares the resulting in-memory netlist directly — no SPICE round-trip is required unless `options.keep_extracted` is set. `top` is optional (defaults to the layout's sole top cell, same as `klt extract --top`); `deck` is required in this shape. An optional boolean `top_cell_pins` (default `false`) mirrors `klt extract --top-cell-pins`: when `true`, only labels drawn directly in the top cell are promoted to top-level pins, so a net named only by a label inside an instanced sub-cell stays internal instead of demanding a matching port in `reference.netlist` (issue #291). An optional array of strings `declared_pins` (default unset) mirrors `klt extract --pins` (issue #514): when given, every promoted pin not named in this set is demoted back to an internal net, so naming an internal node of a lumped schematic device (e.g. one tap of a metal-option ladder) for documentation no longer promotes it to a pin `options.combine_devices` cannot fold through. Applied after `top_cell_pins`'s own reconciliation — it can only further restrict the promoted set. An empty `declared_pins` array is a request error (omit the field entirely to keep every named net promoted). An optional array of strings `pin_source_cells` (default unset, issue #1513) mirrors `klt extract --pin-source-cells`: a *positional* counterpart to `declared_pins`, for a `klt gen-compose`d assembly of several pre-labelled macros with no governing top-level DEF of its own — every drawn pin-name label physically located inside an instance of one of these named cells (anywhere in the hierarchy, at any depth) is resolved to its real net by probing that label's own position, not by matching its text; every currently-promoted pin not reached this way is demoted, exactly as `declared_pins` demotes on a miss. Applied after `declared_pins`'s own reconciliation (when both are given) — it can only further restrict. An empty `pin_source_cells` array is likewise a request error. `top_cell_pins`, `declared_pins`, and `pin_source_cells` are all only meaningful in this inline-extraction shape — they have no effect on a pre-extracted `layout.netlist`, whose pins are already fixed. An applied one is echoed as the response's same-named top-level field (the two lists sorted) and replayed by `--check --rerun` (issue #8203), so a report whose pins depended on it reruns without drift. An optional boolean `rename_declared_pins` (default `false`, issue #2854) mirrors `klt extract --rename-declared-pins`: renames each surviving promoted pin net whose component labels contain exactly one `declared_pins` name to that name, so `options.anchor_top_level_pins` can pair it with a same-named reference pin — see the `layout.rename_declared_pins` field-table row above for the full contract. An optional object `deck_options` (issue #600) mirrors `klt extract --deck-option`: selects a caller-visible sheet-rho flavour of a shared-geometry resistor family for this extraction — see the `layout.deck_options` field-table row above. An optional object `label_layers` (issue #2686) mirrors `klt extract --label-layer`: re-points a label role at the GDS purpose this layout wrote its names on — see the `layout.label_layers` field-table row above. An optional string `label_scope` (issue #9298) mirrors `klt extract --label-scope top`: `"top"` names layout nets from the labels drawn directly in the top cell only, so a labelled sub-cell's own pin text no longer leaks into the parent's net names — see the `layout.label_scope` field-table row above and "Reading only the top cell's labels" below. Optional `abstract_cells`/`abstract_cell_lef` (issue #2853) mirror `klt extract --abstract-cells`/`--abstract-cell-lef`: matched cells become pin-only black boxes. Optional `abstract_cell_pins` (issue #9145) declares the pin texts a stripped abstracted cell is missing, drawn in memory so the GDS on disk is compared unmodified. See the field-table rows above and "Mixed-level LVS" below. Optional `def_net_names` (boolean) and `def_pins` (DEF path) (issue #4347) mirror `klt extract --def-net-names`/`--def-pins`, so a DEF-merged GDS from `klt place-and-route` can be verified in one call; both are inline-extraction only.
- **Pre-extracted netlist** — `{"netlist": "design.spice", "top": "ota_5t"}`. Reads an existing extracted (or hand-written) SPICE netlist directly via `NetlistSpiceReader`, skipping extraction entirely. `top` is optional (defaults to the sole top circuit). `deck_options` is also honored here when `deck` is supplied alongside `netlist` (issue #585's pre-extracted-plus-deck shape): no extraction runs in this shape, so `deck_options` only affects `device_classes` and the deferred resistor `fixed_offset_ohm` correction (`options.combine_devices`) — it has no effect on the SPICE `R` values already baked into the supplied netlist. **`body_verification` with a deck (issue #3177):** when `deck` accompanies `netlist`, the `body_verification` / `device.body_unverified` determination runs against the netlist read back from disk, comparing class and net names case-insensitively and recognizing the escaped `\\$<n>` anonymous-net spelling, so it agrees with the inline-extraction verdict for the same layout. `label_layers` is **not** accepted here (a non-empty value is an application error): it only changes where extraction reads name text from, and this shape runs no extraction — re-extract with `klt extract --label-layer ...` instead. `label_scope` is **not** accepted here either (issue #9298, same reasoning): re-extract with `klt extract --label-scope top` and pass that netlist. `abstract_cells` is likewise **not** accepted here (issue #2853): this netlist was already abstracted, or not, when it was extracted. `abstract_cell_lef` alone **is** accepted as a disclosure-only input (issue #5842): it does not affect extraction, it only feeds `power_connectivity.excluded_pins`. **Capacitor device-class recovery (issue #1876):** `klt extract -o` writes an unbound capacitor's `C` card bare and value-only, with no trailing device-class token (issue #1558 — see `klt extract`'s own docs for why). This shape (and `reference.netlist`, below) recovers that capacitor's real device-class name from the writer's own preceding `* device instance … <class>` comment instead of falling back to KLayout's generic `CAP` class, so a two-step `klt extract -o netlist.spice && klt lvs` pipeline against a reference that names the capacitor's class explicitly still reaches `status: "match"`. A missing or malformed comment (e.g. a hand-edited SPICE file) degrades gracefully to the generic class, exactly as before this recovery existed — it never raises. This is unrelated to `options.combine_devices_per_circuit` immediately below except that both are only meaningful against this pre-extracted shape; recovery runs regardless of whether per-circuit combining is used. **Naming the extraction (issue #11045):** an optional string `extract_report` names the `klt extract` report that wrote this netlist. The compare itself still involves no deck, so `provenance.deck` stays `null` (unless `deck` is given too); what the key adds is the deck the verdict rests on: the report's `provenance.deck` is recorded under `provenance.extraction_deck` once its `netlist_sha256` is shown to be this netlist's digest, and `klt signoff`'s `deck_drift` for the citation reads `current`/`stale` against the installed deck instead of `unverifiable`. See the `layout.extract_report` field-table row above.

`layout.top`/`reference.top` are always compared as a declared pair, even
when their names differ — the two selected circuits are pinned together
(`NetlistComparer.same_circuits`) rather than left to the comparer's default
by-name matching. Without this, a layout top named differently from the
reference's `.SUBCKT` would collapse every finding to a generic `topology`
"could not be matched to a counterpart" entry instead of the specific
`net`/`device` mismatches underneath.

### Reading names off a different label purpose (`layout.label_layers`, issue #2686)

A curated deck reads net/pin name text from one GDS purpose per label role,
and a layout whose flow wrote its names on another text purpose of the same
conductor extracts with anonymous nets and **no** promoted top-level pins —
so the compare against a reference with ports cannot succeed however correct
the layout is (see [`extract.md`](extract.md)'s "Overriding a deck's label
layers" for the full story). `layout.label_layers` is the inline-extraction
fix, the same mapping `klt extract`'s `label_layers` request field takes.
For example, an IHP stream labelled on the `.text` purpose (datatype 25)
under `sg13cmos5l`, whose default is `.pin` (datatype 2):

```json
{
  "layout": {
    "file": "routed.gds",
    "deck": "sg13cmos5l",
    "top": "TOP",
    "label_layers": { "metal0": [8, 25], "metal1": [10, 25], "poly": null }
  },
  "reference": { "netlist": "schematic.spice", "top": "TOP" }
}
```

`metal<i>` is indexed from the level the deck's `contact` lands on, not from
the PDK's own metal names: `metal0` is that first level (`Metal1` on the IHP
decks, `li1` on sky130) and `metal1` the level above it, so `metal1` is
**not** necessarily the PDK's `Metal1`. A `metal<i>` override whose
conductor the layout never draws anywhere under the selected top cell cannot
take effect — its text has no metal to bind to — and it also silences the
"no text on the deck's pin label layers" notice, since the overridden layer
joins the set that notice scans. So `warnings` names the override itself
(issue #11715; `klt extract` emits the same entry with its own flag):

```
layout.label_layers re-points label role 'metal1' to 67/10, but that role's conductor 68/20 draws no shape under 'TOP', so the override reads no net name. Metal roles are indexed from the level `contact` lands on: metal0 is 67/20 on this deck (issue #11715)
```

The entry is advisory: it never changes `status`, `mismatches` or the pin
counts, and `--check --rerun` leaves it out of the comparison so a report
committed before it existed reruns as `match`.

- **Extraction-only.** It needs `layout.file` + `layout.deck`. Given with the
  pre-extracted `layout.netlist` shape it is an application error rather
  than a silent no-op: that netlist's names were fixed when it was extracted.
  Re-extract with `klt extract --label-layer ...` and pass the result as
  `layout.netlist` instead (the cheaper shape for an LVS iteration loop).
- **Replaces, does not extend.** Each named role reads *only* the given
  purpose; `null` reads no label layer for that role. Unnamed roles keep the
  deck's default. Connectivity and device recognition are unaffected.
- **Recorded and replayed.** The applied mapping is echoed as the response's
  top-level `label_layers` (sorted by role, `null` kept), and `--check
  --rerun` replays it. The field is omitted when no override was applied, so
  existing reports, and reruns of reports committed before the field existed,
  are unchanged.

### Reading only the top cell's labels (`layout.label_scope`, issue #9298)

Inline extraction is flat: every child cell is inlined into the one top
circuit, and a label drawn inside an instanced sub-cell lands on whatever
parent net touches it, joining its string onto that net's name. Composing a
block from labelled source cells therefore leaks the children's port names
into the parent — the net between two child pins is named `A,Y` and, being
named, is promoted to a layout pin the reference never declared — and
`layout.top_cell_pins` can only demote that pin *after* the naming. The
workaround was to strip every leaf cell's text before instantiating it.

`layout.label_scope: "top"` removes the cause: only the pin labels drawn
**directly in the resolved top cell** (`layout.top`, else the stream's sole
top) are attached to the connectivity graph, on the deck's label layers as
`layout.label_layers` resolves them. No sub-cell label can name a net, so the
layout netlist is the one the same stream with the child text removed
extracts:

```json
{
  "layout": {
    "file": "buf2.gds",
    "deck": "sky130",
    "label_scope": "top"
  },
  "reference": { "netlist": "buf2_flat.spice", "top": "buf2" },
  "options": { "flatten_reference": true }
}
```

- **Flat on the layout side, whatever `options.flatten_layout` says.** That
  option flattens an already-hierarchical *netlist*; inline extraction is
  flat before it runs. Under the scope the report's `warnings[]` carries one
  notice saying so — `extraction is flat: every cell under 'buf2' is inlined
  into the top circuit, and layout.label_scope top named nets from the N
  label text(s) drawn directly in 'buf2' ... M label text(s) inside instanced
  sub-cells (...) were ignored` — whether or not either flatten option is
  set. Compare against a flat reference, or pass `options.flatten_reference:
  true` for a hierarchy-bearing one (its `topology.flattened` disclosure is
  reported as usual).
- **Genuine top-cell conflicts still surface.** Two labels drawn in the top
  cell on one net still merge (`A|B`), and one top-cell label on two
  disconnected nets still splits; the scope removes sub-cell text, not the
  top cell's own diagnostics.
- **Inline-extraction only.** It needs `layout.file` + `layout.deck`. Given
  with the pre-extracted `layout.netlist` shape it is an application error
  rather than a silent no-op: that netlist's names were fixed when it was
  extracted. Re-extract with `klt extract --label-scope top` and pass the
  result as `layout.netlist` instead. A value other than the string `"top"`
  is an application error naming the accepted value — never a silent default.
- **Recorded and replayed.** The applied scope is echoed as the response's
  top-level `label_scope` (`"top"`), and `--check --rerun` replays it, so a
  report whose pins depended on it reruns without drift. The field is omitted
  when no scope was applied, so existing reports are unchanged.
- **On the `klayout-runset` engine** the runset owns its extraction, so the
  same field stages a copy of the stream instead, and the report is diagnostic.
  See [Top-cell label scope under a runset](#top-cell-label-scope-under-a-runset-layoutlabel_scope-issue-10608).

### Hierarchical inline extraction (opt-in): `layout.hierarchical` (issue #11418)

```json
{"layout": {"file": "block.gds", "deck": "sky130", "hierarchical": true}}
```

The default inline extraction flattens every layer before it reaches KLayout's
extractor, so a layout built from one repeated device-bearing cell pays the
native device and connectivity extraction once per *instance*. With
`layout.hierarchical: true` the derived layers are handed to KLayout on a
`RecursiveShapeIterator` instead, so each cell *definition* is extracted once
(the native benchmark of #11249: 13.4 s flat against 2.9 s hierarchical on a
533 x 533 PMOS array). Every label is then reconciled to its own physical
occurrence -- two private nets of neighbouring instances stay distinct, and
connections that cross an instance boundary stay connected -- and the netlist
is flattened, so the compare, the report and the written netlist see exactly
the circuit the flat path produces: same devices, nets, pin names and verdict.

**Supported inputs.** The curated `sky130` deck, drawn only on its core MOS
and interconnect layers (`diff`, `poly`, `nwell`, `tap`, `licon1`, the
`li1`/`met*`/via stack and their label purposes), with `layout.top`,
`layout.deck_options`, `layout.label_layers` and the name-based pin options
(`declared_pins`, `label_scope`, `rename_declared_pins`).
Everything else is refused with an error naming the field or the layer, before
any device extraction runs:

- another deck, or a FinFET deck;
- an instance with a magnification other than 1, or a rotation that is not a
  multiple of 90 degrees, anywhere under the selected top (90, 180 and 270
  degrees and mirroring are fine);
- a source/drain diffusion shared between an NFET and a PFET gate, that is one
  diffusion crossing the nwell edge between them, including across instance
  boundaries (flat extraction apportions its area and perimeter between the
  two);
- `layout.def_net_names`, `layout.def_pins`, `layout.pin_source_cells`,
  `layout.top_cell_pins`, `layout.abstract_cells`/`abstract_cell_lef`/
  `abstract_cell_pins`, `layout.ignore_devices_in_cells`,
  `layout.join_same_named_nets`, `layout.hierarchical_cells` (which is
  `klt extract`'s separate output-format option and keeps its meaning);
- geometry that switches on a device family this path does not model: a
  resistor, MiM-capacitor, bipolar, diode, inductor or MOS-flavour marker, the
  deep-substrate isolation layer (`dnwell`), the dummy marker or any shape on
  a reserved annotation layer (990-999, at any depth). Implants the flat deck
  never reads (`nsdm`, `psdm`, ...) are fine.

On `layout.netlist` the field is an error: a pre-extracted netlist has already
been extracted. The report echoes the applied opt-in as `"hierarchical": true`
and a rerun replays it.

**No layout locations.** A hierarchical extraction does not record where each
net is drawn. Its report omits `layout_locations` on `net.merged` / `net.split`
entries, `net_correspondence[].layout_anchor` is `null`, and `--markers` gets no
locations to write. To locate a mismatch, rerun without `layout.hierarchical`.

**Stages.** The progress timer reports `region_preparation`,
`l2n_extract_netlist`, `occurrence_resolution` (the occurrence reconciliation,
hierarchical only) and `netlist_postprocess` in both modes, so the native
saving can be read against the post-processing it pays for;
`tests/test_lvs_hierarchical.py::test_stage_timings_recorded_in_each_mode`
records the per-stage split on the same routed layout, and
`scripts/sky130_hierarchical_extract_bench.py` reproduces the native figures.

### Mixed-level LVS: a transistor-level region plus black-box cells (`layout.abstract_cells`, issue #2853)

A layout can hold a transistor-level region, such as an analog block or a
custom cell, next to placed standard cells that you want compared as opaque,
pin-only black boxes rather than device by device. `layout.abstract_cells`
runs that compare in **one** request. Inline extraction abstracts every
matching cell exactly as `klt extract --abstract-cells` does, and extracts
everything else at transistor level.

```json
{
  "layout": {
    "file": "mixed.gds",
    "deck": "sky130",
    "abstract_cells": ["sky130_fd_sc_hd__*"],
    "abstract_cell_lef": ["sky130_fd_sc_hd.lef"]
  },
  "reference": { "netlist": "mixed.ref.spice", "top": "mixed" }
}
```

The reference is the transistor-level netlist of the region, flattened into
the top circuit, plus one **pin-only stub** per abstracted cell type, power
pins included:

```spice
.subckt mixed A STUB_A VGND VPB VPWR VSUBRING Y
M1 Y A VGND VSUBRING nfet W=0.65U L=0.15U
M2 Y A VPWR VPB pfet W=1.0U L=0.15U
X1 VGND STUB_A SC_STUB
.ends
.subckt SC_STUB VGND A
.ends
```

`reference.form: "subckt-call"` works the same way. Its converter turns the
curated PDK device calls (`XM1 ... sky130_fd_pr__nfet_01v8 ...`) into
devices and passes the stub calls through as ordinary subcircuit instances.

- **Stub pin order does not matter.** The extract side writes an abstracted
  cell's pins in alphabetical order (`.SUBCKT SC_STUB A VGND`), and a PDK
  library or hand-written stub usually declares a different order. A pin-only
  circuit has no internal topology to pair its pins by, so the comparer pairs
  its pins **by name**. The pin *names* must agree, but the pin *order* does
  not matter.
- **`body_verification` is real for the transistor region.** The run is
  inline extraction with a deck, so the `device.body_unverified` check and
  the `body_verification` block evaluate every MOS device the region draws.
  The abstracted cells contribute no devices. For example, an NMOS whose
  body falls back to the deck's synthesized `vsubs` is reported as
  `"unverified"`.
- **Power pins of the black boxes are compared as ordinary connectivity.**
  The reference carries every stub's power/ground connections, so a power
  pin wired to the wrong net is a compare mismatch. `power_connectivity`
  stays `"unchecked"` for every form except `"gate-level-verilog"`. When the
  layout instantiates pin-only cells, the `reason` names those cells and
  says that their pins were compared this way. No separate per-instance
  power-pin audit runs, because that audit needs a library-derived
  power/ground pin universe and only the gate-level form has one (see
  "Power/ground connectivity" above).
- **What was abstracted is recorded.** The response echoes
  `abstract_cells`/`abstract_cell_lef` as given and adds `abstracted_cells`,
  which is `klt extract`'s per-cell-type report (`cell`, `instance_count`,
  `pin_count`, `resolution_source`, `lef_path`); here `lef_path` stays the
  plain string it names, whereas `klt extract` has emitted it as a `{path,
  scope}` envelope since its `schema_version` 6 (issue #9595). An empty list
  means the globs matched no instantiated cell. `--check --rerun` replays both
  request fields. `resolution_source` says where each black box's pins were
  read from: `in_cell_labels` for labels the cell draws, `lef_abstract` for
  a `layout.abstract_cell_lef` macro, and `request` or
  `in_cell_labels+request` for pins `layout.abstract_cell_pins` declared
  (next item).
- **A cell published without its pin texts can be declared** (issue #9145).
  A macro may instantiate a cell whose own pin labels were stripped, so
  neither in-cell labels nor a LEF names its pins. `layout.abstract_cell_pins`
  declares them in the request, and the committed GDS is compared as is:

  ```json
  {
    "layout": {
      "file": "array.gds",
      "deck": "gf180mcu",
      "abstract_cells": ["bitcell"],
      "abstract_cell_pins": {
        "bitcell": {
          "WL": [[30, 10, 500, 250]],
          "BL": [[34, 10, 800, 200], [34, 10, 1200, 200]]
        }
      }
    }
  }
  ```

  Each access point is `[layer, datatype, x, y]`: one of the deck's poly or
  metal label layers (`30/10` is gf180mcu's `poly_label`, `34/10` its Metal1
  label purpose), and a point in the cell's own database units. `WL` here is
  a poly wordline pin; `BL` declares two access points of one Metal1 pin --
  every one is probed and the routed one wins, as for repeated in-cell
  labels. Inline extraction draws the texts into the cell in memory, before
  pins resolve and terminal poly is collected, so nothing is written to the
  GDS and the report's layout digest is the committed file's. A declared pin
  then behaves exactly like an in-cell label, including against a LEF. A
  cell the globs did not select, a layer the deck reads no pin from, or one
  point naming two pins is an application error naming the cell or entry.
- **The report still names a declared pin's source** (issue #9929). The
  request's labels are told from the file's, per label, so committed evidence
  never reads as if the cell carried labels a generator stripped.
  `abstracted_cells[].resolution_source` is `request` when the request drew
  every label the cell resolves, `in_cell_labels+request` when the file
  draws some too (a distinct pin, or the same pin at another point), and
  stays `in_cell_labels` when a declared point only repeats a label the cell
  already draws. A LEF merge does not change the source: `lef_path` still
  names the LEF. A report an earlier `klt` wrote for a declared cell carries
  `in_cell_labels` there; `--check --rerun` reports the corrected value as
  its only drift.
- **Prefer this over the two-step form.** The two-step alternative is `klt
  extract --abstract-cells -o mixed.spice`, then `layout.netlist` plus
  `layout.deck`. That form does run the `body_verification` determination,
  but it runs against the SPICE read back from disk. On issue #2853's
  fixture it reported `"verified"` for an untapped NMOS whose body sits on
  `vsubs`. The one-request form above reports `"unverified"` for the same
  layout. Until #3177 is fixed, do not rely on a `body_verification` verdict
  from the two-step form.
- **A reference stub pin the extracted cell lacks is a mismatch** (issue
  #9149). The stub's pins are the abstracted cell's declared interface, and
  a pin the layout does not declare leaves the parent's connections to it
  unverified. `NetlistComparer` tolerates that one-sided pin -- it reports
  the reference pin it could not pair as a *match* -- so `klt lvs` reports
  it itself: one `severity: "error"` `pin.unmatched` entry per missing pin,
  with `side: "reference"`, `net.reference` naming the pin, `circuit` naming
  the cell on both sides and `details` listing what each side's circuit
  declares. `status` is then `"mismatch"` (exit 3) however the rest of the
  compare went, including when every stub terminal lands on the same
  parent net. Only a pin the *layout* lacks is reported: a layout cell
  declaring pins the stub does not, and an equal count under other names,
  are left to the comparer as before. The check does not depend on
  `flatten_layout`/`flatten_reference`: `klt lvs` notes each abstracted
  cell's declared pins before either flatten runs, so a request that
  flattens both sides reports the same `pin.unmatched` entry where it used
  to report a plain `match` (issue #9160). A cell only one side flattened
  is left to the comparer, which reports the hierarchy difference itself.

## Response

```json
{
  "schema_version": 3,
  "engine": "klayout",
  "layout": { "path": "design.gds", "scope": "repo" },
  "reference": "ota_5t.schematic.spice",
  "top": "ota_5t",
  "reference_top": "ota_5t",
  "parameter_tolerance": null,
  "options": {
    "combine_devices": false,
    "flatten_layout": false,
    "flatten_reference": false,
    "netgen_setup": null,
    "parameter_tolerance": null
  },
  "hints_applied": null,
  "constant_nets_applied": null,
  "same_nets_applied": [["vsubs", "GND"]],
  "status": "match",
  "mismatch_count": 0,
  "error_count": 0,
  "category_counts": {},
  "category_error_counts": {},
  "counts": {
    "nets": { "layout": 7, "reference": 7, "matched": 7 },
    "devices": { "layout": 5, "reference": 5, "matched": 5 },
    "pins": { "layout": 4, "reference": 4, "matched": 4 }
  },
  "device_classes": ["nfet", "pfet", "pnp", "sky130_fd_pr__model__cap_mim", "sky130_fd_pr__model__cap_mim_m4", "resistor"],
  "environment": {
    "engine": "klayout",
    "engine_version": "0.30.10",
    "netgen_binary": null,
    "layout_sha256": "1ab7...",
    "reference_sha256": "c93e...",
    "extracted_netlist": null
  },
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.30.10",
    "klayout_version_mismatch": false,
    "pdk": null,
    "deck": { "name": "sky130", "content_hash": "sha256:<hex>", "released": true },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  },
  "mismatches": [],
  "net_correspondence": [
    { "layout": "A", "reference": "A", "pin": true },
    { "layout": "VGND", "reference": "VGND", "pin": true },
    { "layout": "VPWR", "reference": "VPWR", "pin": true },
    { "layout": "Y", "reference": "Y", "pin": true }
  ],
  "device_correspondence": [
    {
      "reference": {
        "circuit": "OTA_5T", "class": "NFET", "name": "1",
        "members": [
          { "name": "1", "class": "NFET",
            "source": { "circuit": "OTA_5T", "device": "1", "instance": "M1" },
            "placement": null }
        ]
      },
      "layout": {
        "circuit": "ota_5t", "class": "nfet", "name": "$3",
        "members": [
          { "name": "$3", "class": "nfet",
            "source": { "circuit": "ota_5t", "device": "$3", "instance": null },
            "placement": { "cell": "ota_5t", "instance_path": [], "x_um": 4.2, "y_um": 1.6 } }
        ]
      }
    }
  ]
}
```

A `"netgen"`-engine mismatch (issue #343), showing `environment.engine_version`
sourced from netgen's own banner and a `details`-carrying entry for a report
section this engine buckets rather than fully structures:

```json
{
  "schema_version": 3,
  "engine": "netgen",
  "status": "mismatch",
  "mismatch_count": 1,
  "error_count": 1,
  "category_counts": { "net.unmatched": 1 },
  "category_error_counts": { "net.unmatched": 1 },
  "counts": {
    "nets": { "layout": 4, "reference": 4, "matched": 0 },
    "devices": { "layout": 2, "reference": 2, "matched": 0 },
    "pins": { "layout": 4, "reference": 4, "matched": 0 }
  },
  "environment": {
    "engine": "netgen",
    "engine_version": "1.5.323",
    "netgen_binary": "/usr/local/bin/netgen"
  },
  "mismatches": [
    {
      "category": "net.unmatched",
      "severity": "error",
      "description": "netgen reported one or more net mismatch(es) -- see the 'details.raw' field for netgen's own side-by-side report",
      "side": "both",
      "net": null,
      "device": null,
      "property": null,
      "details": { "raw": "NET mismatches: Class fragments follow ...\n..." },
      "circuit": null,
      "instance": null,
      "subcircuit": null
    }
  ],
  "net_correspondence": [],
  "device_correspondence": null
}
```

### Top-level fields

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (`3`; per-command, per [`docs/json-contract.md`](../json-contract.md)). |
| `engine` | string | Echo of the request's `engine` (or the default, `"klayout"`). |
| `layout` | object | The layout side this run read and hashed, as the committable `{"path", "scope"}` envelope (issue #2659, `schema_version` 2): `scope: "repo"` with a repo-relative POSIX `path` when it lives inside the request's repo, `{"path": null, "scope": "external"}` when it does not. Built from the *resolved* `layout.file`/`layout.netlist` — the file `provenance.input.content_hash` actually hashes — and so, since `schema_version` 2, no longer the request's own verbatim echo: that echo was anchored to whatever directory the producing run used, which made a committed envelope's `input_verified` re-derivable only there. `klt signoff --manifest`'s gate resolves `scope: "repo"` against the repo root of the *evidence file's* own location, so a committed `klt lvs` envelope now re-verifies from any clone. Same shape `klt sim`'s `netlist` and `klt pex`'s `layout` carry (issue #1261); see [`docs/json-contract.md`](../json-contract.md)'s "Path fields: envelope vs. plain string". |
| `join_same_named_nets` | boolean | Present as `true` when inline extraction applied implicit name joining. The layout warning `layout.join_same_named_nets_applied` records that the comparison used this assumption. `--check --rerun` replays it. |
| `label_layers` | object | Issue #2686. Present **only** when the request applied a non-empty `layout.label_layers` override (omitted otherwise, so every report from a request without it — and every report committed before the field existed — is unchanged): `{"<role>": [layer, datatype] \| null}`, sorted by role, `null` kept for a cleared role. Records which GDS purpose inline extraction read net/pin names from, which `provenance.deck` alone cannot say. `--check --rerun` replays it as `layout.label_layers`. |
| `label_scope` | string | Issue #9298. Present **only** when the run applied `layout.label_scope: "top"` (omitted otherwise, so every report from a request without it — and every report committed before the field existed — is unchanged): the applied scope, `"top"`. Records that layout nets were named from the labels drawn directly in the top cell only, with sub-cell labels ignored; `warnings[]` carries the matching "extraction is flat" disclosure. On a `klayout-runset` report (issue #10608) it records that the runset read a copy of the stream without the sub-cell text on the layers `warnings[]` names, which makes the report diagnostic: `klt signoff` refuses it for T1 items 4 and 11. `--check --rerun` replays it as `layout.label_scope`. |
| `def_net_names` | boolean | Issue #4347. Present **only** when the request set `layout.def_net_names: true`. Replayed by `--check --rerun`. |
| `def_pins` | string | Issue #4347. Present **only** when the request gave `layout.def_pins`; the DEF path as given. Replayed by `--check --rerun`. |
| `abstract_cells` | array\<string\> | Issue #2853. Present **only** when the request gave a non-empty `layout.abstract_cells`, and omitted otherwise, so every other report is unchanged. The cell-name globs, as given. `--check --rerun` replays it. |
| `abstract_cell_lef` | array\<string\> | Issue #2853. Present **only** when the request gave a non-empty `layout.abstract_cell_lef` (alone, on the pre-extracted netlist shape, no `abstracted_cells` accompanies it): the LEF paths, as given (unresolved). `--check --rerun` replays it. |
| `abstract_cell_pins` | object | Issue #9145. Present **only** when the request gave a non-empty `layout.abstract_cell_pins`, and omitted otherwise, so every other report is unchanged: `{"<cell>": {"<pin>": [[layer, datatype, x, y], ...]}}`, cells and pins sorted and each pin's access points in the order given (cell-local database units). `--check --rerun` replays it. |
| `abstracted_cells` | array\<object\> | Issue #2853. Present **only** alongside `abstract_cells`. Inline extraction's per-matched-cell-type report, the same entries `klt extract` emits under this name (`{"cell", "instance_count", "pin_count", "resolution_source", "lef_path"}`), except that `lef_path` stays a plain string here (`klt extract` scopes it to `{path, scope}` since its `schema_version` 6, issue #9595). `[]` when the globs matched no instantiated cell. `resolution_source` is `in_cell_labels` (labels the cell draws), `lef_abstract` (a `layout.abstract_cell_lef` macro), or, for pins `layout.abstract_cell_pins` declared (issue #9145), `request` (the request drew every label the cell resolves) or `in_cell_labels+request` (the file draws some too) -- see "The report still names a declared pin's source" under "Mixed-level LVS" (issue #9929). |
| `abstract_cell_verification` | object | `klayout-runset` engine only, present when `layout.abstract_cells` abstracted at least one instance (issues #8427, #8560). Discloses what the boundary-only compare did **not** check: `interiors_verified` and `equivalent_parent_net_swaps_detected` are always `false`. Under `options.abstract_cell_name_binding` ("klayout-runset" above) it adds `labelled_parent_net_swaps_detected` -- `true` when the overlay bound at least one labelled parent net, as `provenance.runset.abstract_cell_name_binding.bound_parent_nets` lists -- and `unlabelled_equivalent_net_swaps_detected`, always `false`. Two unlabelled equivalent parent nets can still swap undetected. |
| `ignore_devices_in_cells` | array\<string\> | Issue #9874. Present **only** when the request gave a non-empty `layout.ignore_devices_in_cells`, and omitted otherwise, so every other report is unchanged. The cell-name globs, as given. `--check --rerun` replays it. |
| `ignored_device_cells` | array\<object\> | Issue #9874. Present **only** alongside `ignore_devices_in_cells`. Sorted list of matched instantiated cell types: `{"cell": <string>, "instance_count": <integer>, "devices_dropped": <integer>}` (`[]` when the globs matched no instantiated cell), so an over-broad or non-matching pattern is visible. |
| `top_cell_pins` | boolean | Issue #8203, #9875. Present when inline extraction applied `layout.top_cell_pins: true` (including the `"netgen"` engine default), or `false` when explicitly opting out of that `"netgen"` default; omitted otherwise, so every other report — and every report committed before the field existed — is unchanged. Replayed by `--check --rerun`. |
| `declared_pins` | array\<string\> | Issue #8203. Present **only** when inline extraction applied `layout.declared_pins`: the declared net names, sorted (the report does not depend on request order). Omitted otherwise. Replayed by `--check --rerun`. |
| `pin_source_cells` | array\<string\> | Issue #8203. Present **only** when inline extraction applied `layout.pin_source_cells`: the cell names, sorted. Omitted otherwise. Replayed by `--check --rerun`. |
| `rename_declared_pins` | boolean | Issue #8203. Present **only** when inline extraction applied `layout.rename_declared_pins: true`; omitted otherwise. Replayed by `--check --rerun`. |
| `reference` | object \| string | The resolved reference netlist as the same `{"path", "scope"}` envelope as `layout` (issue #4984, `schema_version` 3), built from the file `environment.reference_sha256` hashes — no longer the request's verbatim, request-relative echo, which only re-hashed from the directory it was relative to. `--check` resolves it from the report's own repo, independent of cwd. A report predating v3 (and a `klayout-runset` report) carries the bare request string and is still checked as before. **One root per report (issue #5631):** `layout` and `reference` are normalised against a single repo root -- the innermost root containing every input, i.e. the outermost when inputs sit in nested repos (a vendored clone or submodule), falling back to the layout's root for unrelated sibling repos (the other input then reads `scope: "external"`). **Each input is also judged by git's verdict on its own path (issue #9457):** one the repository excludes -- above all a `.git`-less copy of a checkout staged under an unrelated repository -- reads `{"path": null, "scope": "external"}`, its content hash still pinning it, as for `klt sim` (issues #9454, #9460). Residual limitation: `--check` anchors on the report's own nearest `.git`, so a report committed *inside* the nested repo while its inputs are anchored to the outer root does not re-verify; a report written before this rule with an inner-relative `reference` must be regenerated. |
| `top` | string | The compared top circuit's name (the layout side's resolved top cell/circuit name). |
| `reference_top` | string | The **reference** side's resolved top circuit name (issue #1205). Equal to `top` for the ordinary compare, but different by construction for an LVS negative control — a deliberately-broken `<cell>_shorted` layout compared against the *intact* `<cell>`'s reference netlist. Recording only one top made such a report unreconstructable by `--check --rerun` (it applied the single `top` to both sides and failed with "top cell/subcircuit not found in reference netlist"). |
| `reference_conversion` | object | Issue #2673. Present for `reference.form: "subckt-call"` or `"gate-level-verilog"`, and for any composite reference (`gate_level_verilog` beside the SPICE side's form, issue #11156). For `plain-element`, the block appears when the report records `deck`, `source_cards`, `device_bulk`, `ideal_passives`, or `net_ties`. `deck` is the request's `reference.deck`: it selects how the reference reader classes devices, so it can change the verdict, and `--check --rerun` restores it. The `"klayout-runset"` engine, whose runset reads the reference itself, does not record it. `subckt-call`: `{"form": "subckt-call", "deck": <string\|null>, "device_map": <object\|null>}`; `gate-level-verilog` (issue #4353): `{"form": "gate-level-verilog", "library": <string\|null>, "pdk": <string\|null>, "pdk_root": <string\|null>, "pin_order_files": <array of resolved paths\|null>}`, each path spelled as `provenance.pin_order_sources[].path` is (issue #9778): `"$PDK_ROOT/<relative>"` under the resolved PDK root, `{"path": "<repo-relative>", "scope": "repo"}` inside the request's checkout, else the absolute path it was read from. The request-side context the reference conversion depends on, echoed as given. It lets `--check --rerun` re-convert the reference (and, for `subckt-call`, rebuild its placeholder-value exclusions); a report without it replays the reference as plain-element SPICE, as before. `plain-element` (issue #9183): `{"form": "plain-element", "source_cards": <object>}`; with `device_bulk` instead of or beside the policy (issue #9362): `{"form": "plain-element", "device_bulk": <object>}`. `source_cards` rides either SPICE form's block whenever the request set `reference.source_cards` (issue #9183): the applied policy, `{<letter>: "open"\|"short"}` with the letters normalised to upper case, which `--check --rerun` re-applies — without it a reference that only parses because its source cards were filtered could not be re-read. `device_bulk` rides the block of **any** form whenever the request set `reference.device_bulk` (issue #9362) and echoes the map as given, `{"<device class / model name>": "<reference net name>"}`, which `--check --rerun` re-applies — without it the rerun left the reference class one terminal short and reported its own `device.bulk_reconciled` entry as drift. On either IHP runset, `ideal_passives` echoes the binding map on either SPICE form (issues #9749, #9779). `--check --rerun` uses it to rebuild native passives before applying net ties. The `"klayout-runset"` engine emits the block the same way for an `"open"` policy on either SPICE form (issue #9316); its `subckt-call` block then carries `passthrough_callees` / `passthrough_cards` too, and (issue #9437) `native_cards`: `true` when the runset is IHP's `sg13g2.lvs` or `sg13cmos5l.lvs` and the native-card conversion ran, `false` for every other runset -- absent on reports committed before it existed. On that engine a request that declared `hints.short_nets.nets` adds `net_ties` (issue #9731) to either SPICE form's block: one `{scope, from, to}` row per group, subcircuit and replaced net, in request order -- `scope` is the `.subckt` the rewritten card sits in, as the reference spells it, or `null` outside every `.subckt`; `from` is the replaced net and `to` the group's first member, both as the request spells them. Evidence only: `--check --rerun` replays the top-level `hints` echo and recomputes these, then compares them. `net_ties` and `ideal_passives` can appear together on either SPICE form. An `ideal_passives` entry that drops a card (`{"drop": "open" \| "short"}`, issue #11087) is echoed as given like a binding, as are an R/C binding's `m` and `top` (issue #11559), which the rerun re-applies to the card; `--check --rerun` re-applies it and recomputes its `reference.ideal_passive_dropped` warning. |
| `parameter_tolerance` | number \| `null` | Echo of the effective `options.parameter_tolerance` (issue #589) — `null` when the option was omitted (the default exact compare). Always present, never omitted, so a consumer reading only the response can always tell whether a `"match"` was reached under a caller-supplied design tolerance at all. |
| `options` | object | Echo of every request option that shapes *what was compared*, as resolved (issue #1205): `combine_devices` (boolean, or the normalised array of device-class names when the array shape was used — issue #1370), `combine_devices_max_attempts` (positive integer, issue #2682 — the resolved retry budget, the default `25` when the option was omitted), `combine_devices_per_circuit` (object \| `null`, issue #1552 — the resolved `{"<circuit-name-glob>": <boolean>}` mapping, or `null` when the option was omitted), `flatten_layout`, `flatten_reference` (booleans), `netgen_setup` (string \| `null`, echoed exactly as given, not resolved against the request file's directory), `parameter_tolerance` (number \| `null`, the same value as the top-level field above, repeated here so this block is a complete request-side view), `compare_parameters` (object \| `null`, issue #1928 — the resolved `{"<device-class>": [<parameter>, ...]}` mapping, or `null` when the option was omitted; an empty list per class means topology only, issue #9361), `device_class_pairs` (object, issue #9361 — the resolved `{"<layout class>": "<reference class>"}` mapping; present only when the option was given, so a request without it produces a byte-identical report), and `power_connectivity` (boolean \| object \| `null`, issue #1952 — the caller's own `options.power_connectivity` value verbatim, or `null` when the option was omitted; note that `null` here means the check ran under its default-on setting, *not* that it was skipped — read `power_connectivity.status` for that), and `anchor_top_level_pins` (boolean \| `null`, issue #2692 — the caller's own value verbatim, or `null` when the option was omitted, which means the form-dependent default applied: on for `reference.form: "gate-level-verilog"`, off for every other form). That key is the request echo, **not** the effective value: read the top-level `top_level_pin_anchoring` block (issue #8197) for whether anchoring ran and how many pins it asserted, and the `topology.top_level_pins_anchored` entry in `mismatches[]` for which pins it anchored. Every key is always present, never omitted — so a consumer reading only the response can tell which compare the verdict belongs to, and `--check --rerun` can re-run *that* compare rather than a differently-shaped one whose difference it would then report as drift. `options.keep_extracted` is deliberately not echoed here (it is an output-side flag that cannot change a verdict, and is already visible as `environment.extracted_netlist`), nor is `options.netgen_timeout_s` (a runtime guard, not a compare input), nor `options.netgen_binary` (issue #2373 — host-side binary selection, already visible in its *resolved* form as `environment.netgen_binary`, which is strictly more informative than an echo of the raw request value; `--rerun` re-resolves it on the verifying host rather than replaying a path that may not exist there, and `environment.netgen_binary` is excluded from that mode's drift diff for the same reason — see "Full mode (`--rerun`)" below).  Also echoes the resolved `supply_nets` list, including `[]`, so `--rerun` preserves the chosen supply-name policy, and `finfet_bulk` (object \| `null`, issue #2813 — the resolved FinFET bulk-tie policy), and `normalize_stacks` (boolean, issue #8191 — the effective value, `false` when omitted), and `derive_net_anchors` (`true` only when the option was on, issue #9146 — omitted when off, the convention `compare_timeout_s` follows), and `apply_resistor_fixed_offset` (`false` only when the caller switched the resistor fixed-offset correction off, issue #9923 — omitted when it ran, the same convention). |
| `constant_nets_applied` | object\<string, string\> \| `null` | Issue #3014. The `hints.constant_nets` bindings this run applied, as `{"<reference constant net>": "<layout net>"}`; `null` when none were declared. The echo `--check --rerun` replays the bindings from. |
| `same_nets_applied` | array\<[string \| object, string]\> | Issue #8670. Present only when the request declared `hints.same_nets` pairs: those `[layout_net, reference_net]` pairs in declaration order, by resolved net name (an unnamed layout net by its `$<cluster id>` expanded name, issue #5322; a position selector as written, `{"net", "at_um"}`, issue #11197), whether the comparer confirmed each one or refused it (a refusal is a `hints.rejected` entry in `mismatches[]`). Omitted when no pair was declared and on `"engine": "netgen"` / `"klayout-runset"`, so those reports are byte-identical to before; `hints_applied` above stays the `hints.equivalent_pins`-only echo. The echo `--check --rerun` replays the pairs from — the internal anchors an `options.parameter_tolerance` retry pass needs to pair rounded devices. |
| `hints` | object | Issue #9731. `"klayout-runset"` engine only, and only when the request declared `hints.short_nets.nets` (issue #9731) and/or `hints.layout_short_nets` (`nets`, issue #11557; `taps`, issue #12166): `{"short_nets": {"nets": [...]}}`, `{"layout_short_nets": {"nets": [...], "taps": [...]}}` (each inner key only when given) or both, the request's own groups and selectors echoed verbatim. The echo `--check --rerun` replays: it re-applies the `short_nets` groups to the reference text and recomputes `reference_conversion.net_ties`, which it never reads back, and re-asserts the `layout_short_nets` groups and selectors as tap-device ties of the extracted layout, recomputing their `hints.layout_short_nets_applied` warnings. Omitted on every other request and on the `"klayout"` and `"netgen"` engines, so those reports are byte-identical to before. |
| `hints_applied` | object\<string, array\<array\<string\>\>\> \| `null` | Issue #1998. Every `hints.equivalent_pins` grouping actually passed to `NetlistComparer.equivalent_pins()` for this run, keyed by the (reference-side) subcircuit name it was declared against, with each group echoed verbatim as the caller wrote it — e.g. `{"ota_5t": [["inp", "inn"]]}`. `null` when the request supplied no `hints.equivalent_pins` (including a request with only a `hints.same_nets` hint, or no `hints` at all) — the same always-present-but-nullable convention `options.compare_parameters` follows for an optional dict-shaped echo, never a spuriously present empty `{}`. This is the only visibility a report gives into an applied `equivalent_pins` hint: unlike `hints.same_nets` (a hard assertion the comparer can refuse, surfaced as a `hints.rejected` mismatch entry — see below), a swappable-pin group has no "rejected" outcome, so without this field a reader could not tell whether — or how broadly — an `equivalent_pins` hint reshaped the verdict. Does not itself change `status`, `mismatch_count`, or any other verdict field; it only discloses that the hint was applied. A request naming an unknown subcircuit or pin fails the run outright (`LvsError`, exit 1, per `hints.equivalent_pins`'s own field description above) before any report is produced, so this field is never populated with a partial or invalid entry from a failed application. |
| `status` | `"match"` \| `"mismatch"` \| `"inconclusive"` | `"match"` when `NetlistComparer.compare()` reports the netlists equivalent; `"mismatch"` otherwise. `"inconclusive"` (issue #1370) is the third outcome: the compare the request asked for could **not** be performed, so this run reached no verdict about the design. It has exactly one cause today — `options.combine_devices` was requested and `combine_devices()` exhausted its retry budget on at least one side, so both sides were rolled back to their uncombined state (the symmetric degrade described under `options.combine_devices`) and the resulting engine `"mismatch"` was downgraded. A `"match"` is never downgraded, and neither is a run carrying a `pin.count` error (`options.strict_top_level_pin_count`, issue #2845): device combining cannot change declared pins, so that mismatch is real regardless. A run carrying a `reference.unresolved_subckt_call` error (issue #2952) is always `"mismatch"`, whatever the engine concluded (and never downgraded to `"inconclusive"`): a reference instance the reader could only satisfy with an empty placeholder circuit means the compare did not see the whole reference. So is a run carrying an abstracted-cell `pin.unmatched` error (issue #9149, see "Mixed-level LVS" above): the stub's declared pins are the same whatever the compare concluded and whatever `combine_devices` did. So is a run carrying a `pin.open` error (issue #9194, see "`pin.open`" below) for the same reason: an open top-level layout pin is a property of the compared circuits, and combining devices cannot wire it. So is a run carrying a `pin.short` error (issue #11759, see "`pin.short`" below): combining devices cannot separate two shorted ports. This mirrors `klt equiv`'s own `"inconclusive"` vocabulary and gets its own exit code (`4`, the same value `klt equiv` uses) so an automation gate can tell "the design differs" from "the comparison could not be performed". Never `"error"` in-band — a failed run does not emit this envelope at all (see "Exit codes"). This is always the engine's own verdict, including when `options.parameter_tolerance` is in force — that option is implemented by re-running a real `compare()` on values snapped into agreement, never by re-deriving the verdict from this command's own findings (see "`device.parameter_tolerated`" below). |
| `power_connectivity` | object | Issue #1952. The **power/ground half** of the verdict, reported beside `status` rather than folded into it — see "Power/ground connectivity" above for the full field table, what the check verifies, and the invariant it rests on. Always present, for every `reference.form`: `status` is `"match"`/`"mismatch"` when the check ran, and `"unchecked"` (with a human-readable `reason`) when it did not, so "was power connectivity verified by this run?" is answerable from any `klt lvs` report on its own. **A caller wanting full LVS on a digital block gates on both `status == "match"` and `power_connectivity.status == "match"`** — this field never changes `status`, `mismatch_count`, `error_count`, `category_counts` or `category_error_counts`, all of which stay exactly the signal-connectivity compare's own results. |
| `body_verification` | object | Issue #1983. Whether this layout's MOS **body terminals** were resolved from real drawn/derived tap geometry or from a deck-synthesized net — the machine-checkable form of the `device.body_unverified` warning, reported beside `status` rather than folded into it. See "The same condition, machine-checkable" below for the full field table. Always present: `status` is `"verified"`/`"unverified"` when a `layout.deck` was given and at least one MOS device was eligible for the check, and `"unchecked"` (with a human-readable `reason`) for the pre-extracted `layout.netlist` form or when no MOS device was eligible at all (issue #5749 — a vacuous run no longer reads `"verified"`), so "were the device bodies verified by this run?" is answerable from any `klt lvs` report on its own rather than being inferred from the *absence* of a warning. `inspected_count` (issue #5749) states how many devices the check examined in every branch. The block does not feed grading: `status`, `error_count` and `category_error_counts` are unchanged. With `compare_mos_flavour: true`, previously skipped `device.body_unverified` warnings now fire for untied flavoured bodies, increasing `mismatch_count` by one per newly inspected unverified class and adding to `category_counts["device.body_unverified"]`. |
| `top_level_pin_anchoring` | object | Issue #8197. The **effective** top-level pin anchoring state, `{"enabled": <boolean>, "anchored_pin_count": <integer>}`, so "did anchoring run?" is answerable from a named field rather than by pinning the informational [`topology.top_level_pins_anchored`](#topologytop_level_pins_anchored-top-level-pin-names-were-used-as-compare-anchors) entry in `mismatches[]`. `enabled` is `options.anchor_top_level_pins` *as resolved*: the caller's boolean, else the form-dependent default (on for `reference.form: "gate-level-verilog"`, off for every other form); always `false` on `"engine": "netgen"`, which has no `same_nets` hook to anchor through whatever the form resolved to. `anchored_pin_count` is how many top-level pin names were asserted on the comparer for the reported compare — the same number as the disclosure entry's `details.pin_count` whenever that entry is present, and `0` when `enabled` is `true` but no pin name is declared on both sides (no entry is emitted then, so a boolean alone could not tell it from a run that anchored). After a `compare.timeout` only the timeout is reported, so there a nonzero count states what was asserted before the compare ran out of time (`status` is `"inconclusive"`). The block never feeds grading: `status`, `error_count` and `category_error_counts` are unchanged. `options.anchor_top_level_pins` (the `options` row above) stays the **request echo** — `null` when omitted — so a committed report round-trips into `--check --rerun`, which never reports drift for a report committed before this block existed. On `"engine": "klayout-runset"` (issue #11984) the block is present on every report since: `enabled` is the option as given (`false` when omitted, no form-dependent default) and `anchored_pin_count` the pins the comparison wrapper bound. See "Top-level pin anchoring" above. |
| `derived_net_anchors` | object | Issue #9146. Present only when `options.derive_net_anchors` was on: `{"enabled": true, "method": "connectivity_refinement", "pairs": [[<layout_net>, <reference_net>], ...], "pair_count": <integer>, "skipped_occupied_count": <integer>, "ambiguous_class_count": <integer>, "unmatched_class_count": <integer>, "rounds": <integer>}` — every net pair the compare pass that supplied the verdict asserted on the comparer's behalf, derived from the two prepared top circuits before comparing (an unnamed layout net by its `$<cluster id>` expanded name), with the classes left to KLayout counted. The automatic counterpart of `same_nets_applied`, which stays the caller's own declarations and never shares an endpoint with these pairs. `pair_count` equals the `topology.net_anchors_derived` entry's `details.pair_count` when that entry is present (`pairs` is empty and the entry absent when the refinement found no unique pair). Omitted when the option was off and on `"engine": "netgen"` / `"klayout-runset"`, so those reports are byte-identical to before. Expiry observed during refinement also omits the block. Expiry observed when derivation returns includes the completed result, even with `pairs: []` (issue #9163, "Budget" above). The pairs name nets of one extraction, so `--check --rerun` replays the opt-in (`options.derive_net_anchors`) and derives its own rather than replaying them as `hints.same_nets`; a report committed before the block existed is not reported as drift. See "Derived net anchors" above. |
| `device_parameter_coverage` | array \| `null` | Issue #2461; MOS added by issue #5653; diode by issue #12000. Per participating **resistor/capacitor/diode/MOS** device class, which of its declared parameters this compare actually covered — reported beside `status` rather than folded into it. For a resistor/capacitor/diode class this is the machine-checkable form of the `device.geometry_not_compared` warning (see below); a MOS class's `L`/`W` *are* compared, so its entry never raises that warning — the entry exists so the block positively says its sizing took part instead of leaving an empty array ambiguous. One object per class, sorted by class name: `class` (the device class's own name), `device_kind` (`"resistor"` \| `"capacitor"` \| `"diode"` \| `"mos"`), `layout_devices` / `reference_devices` (how many instances each side contributed), `compared` (the parameters enabled throughout the class's comparison scope, in declaration order), and `not_compared` (one `{"parameter": <string>, "reason": <string>}` object per parameter outside that scope for any participating class, with `reason` identifying the source. `"secondary"` means KLayout declares the parameter non-primary. `"placeholder_value"` identifies a placeholder in the reference, `"deck"` identifies a parameter excluded by the layout deck, and `"compare_parameters"` identifies a parameter excluded by the caller’s option. Each of the latter three has its own `mismatches[]` disclosure. A diode parameter whose configured scope differs between the layout classes that `device_class_pairs` groups has `reason: "varies_by_layout_class"` — not guaranteed compared for any of them — and a `by_layout_class` object giving each class's configured scope, including `"not_declared"` for a class that lacks the parameter). `"compare_parameters"` is reserved for a parameter that was **primary, and therefore actually being compared, until that option scoped its class to a subset that does not name it** (issue #2654): since the option can only narrow, it also disables every sibling the caller did not name, and a sibling the class itself declares secondary reads `"secondary"` — the honest reason — rather than crediting the caller's option with an exclusion that was KLayout's own class default. So a resistor class scoped to `["R", "L", "W"]` reports `compared: ["R", "L", "W"]` with the derived `A`/`P` as `"secondary"`, not as `"compare_parameters"`. Issue #5653: a participating **MOS** class (`device_kind: "mos"`) is reported too, so the block positively says its `L`/`W` took part (`compared: ["L", "W"]`, with `AS`/`AD`/`PS`/`PD` as `"secondary"`; `options.compare_parameters: {"nfet": ["W"]}` narrows it to `compared: ["W"]` with `L` as `"compare_parameters"`). Issue #12000: a participating **diode** class (`device_kind: "diode"`) is reported too, and is the one kind whose `compared` is `[]` under the default scope with every `not_compared` reason `"secondary"` — `DeviceClassDiode` declares `A`/`P` and marks neither primary, so nothing about the device is compared at all and a wrong reference area reads `"match"`; `options.compare_parameters: {"dantenna": ["A", "P"]}` compares both and raises no warning for them. The `device.geometry_not_compared` *warning* is raised for resistor/capacitor/diode classes only — a MOS class's `L`/`W` are compared, so a per-run warning would be noise. Issue #11267: a MOS entry that has `"secondary"` parameters — the case above — additionally carries `warning_absent_reason` (string), the prose that warning would have carried: it names those parameters as **NOT verified**, states what *this run* compared (`The compared parameter(s) in this run were ['W']` after the narrowing above, so it never claims a narrowed-away `L` took part), and says why no `mismatches[]` entry is raised for them. It does not offer the warning's remedy ("name them in `options.compare_parameters`"): under `reference.form: "subckt-call"` the conversion never carries a MOS card's `ad`/`as`/`pd`/`ps` (they are `reference_parameter_coverage[].ignored`), so naming `AS`/`AD`/`PS`/`PD` compares against a reference that does not state them and cannot verify them against the schematic's cards. The field is absent from a resistor/capacitor/diode entry (which carries the warning itself) and from a MOS entry with no `"secondary"` parameter (e.g. all six named in `options.compare_parameters`). **Gating:** a flow that reads only `mismatches[]` / `category_counts` for "what was not verified" sees a resistor's `L`/`W`/`A`/`P` but never a MOS class's `AS`/`AD`/`PS`/`PD`; such a gate must read `device_parameter_coverage[].not_compared`. This is an additive JSON-contract change: a caller asserting `device_parameter_coverage == []` on a MOS design (issue #5653) or on a diode-bearing design (issue #12000, where the block used to be empty and no warning was raised) now sees entries. `[]` means no resistor, capacitor, diode or MOS class participated, and `null` for `"engine": "netgen"`, which builds no KLayout device classes to read this from. This field never changes `status`, `mismatch_count`, `error_count`, `category_counts` or `category_error_counts` — answering "was this class's sizing verified?" is exactly its purpose, and the answer is routinely "no" on a perfectly good `"match"`. |
| `reference_parameter_coverage` | array | Issue #10538. Present **only** for `reference.form: "subckt-call"` (`"engine": "klayout"` and `"netgen"`); absent for every other form, so those reports are unchanged. Per device class the conversion emitted, which **instance parameters of the reference cards** it read, which it ignored by a stated rule and which it dropped — the gradeable form of the `reference.parameter_dropped` finding (see below), present whether or not anything was dropped. One object per class, sorted by class name: `class` (the device class as the conversion names it, e.g. `nfet`, `cap_mim_2f0_m4m5_noshield`), `device_kind` (`"mos"` \| `"resistor"` \| `"capacitor"` \| `"bipolar"` \| `"diode"` \| `"inductor"` \| `"varactor"`), `cards` (how many reference cards of the class were converted; a card with `m=2` counts once), `read` (sorted names of the parameters whose value the conversion used on at least one card: it shaped the converted card — geometry, an expanded multiplier or finger count — or states a unit multiplier or repeats a multiplier the card carries), `ignored` (sorted names, stated on at least one card, that are on the conversion's stated not-carried list for the device kind: for `"mos"` the parasitic estimates `ad`, `as`, `pd`, `ps`, `nrd`, `nrs`, `sa`, `sb`, `sd` and non-unit `mult`, which is only checked to be numeric; always `[]` for every other kind. They are not compared either, and raise no entry) and `dropped` (sorted names of every other parameter, on at least one card: the conversion never looked at it, or checked it and left it off the converted card, as it does a resistor's `m=0.5` or a diode's `pj` beside `perim`; the compare ran as if the card did not state them, and each class with any has one `reference.parameter_dropped` entry). Names are lower-cased, as the conversion reads them. `[]` when the reference converted no device card. Covers `X` cards and the value-less foundry-style plain `C`/`R` cards that take the same conversion, in the top-level file and in every `.include`d file the conversion converts. A plain `M` card, a plain `R`/`C` card that states a value, a custom-device `X` card passed through to the reader and a hierarchical instance are not converted and not listed. A card in a `.subckt` that `reference.top` never instantiates is converted, so it is listed. This is not `device_parameter_coverage`, which says which **device-class** parameters (`L`, `W`, `A`, `P`, …) the comparer covered, and which spells a class as the comparer does (`CAP_MIM_2F0_M4M5_NOSHIELD`): match the two on a case-folded name. |
| `mismatch_count` | integer | `len(mismatches)`. Can be nonzero even when `status` is `"match"` — a `severity: "warning"` entry (e.g. an ambiguity the comparer resolved on its own) does not change the verdict. |
| `mismatches_omitted` | boolean | Issue #5610. Always present; `true` when this run was produced with `--omit-mismatches` / `request.omit_mismatches` — `mismatches` below is then emitted as `[]` (the key stays present, schema-required) while `mismatch_count`/`error_count`/`category_counts`/`category_error_counts` above keep their full-run values, all tallied over the complete list before it was blanked. `false` otherwise: the list is complete. `klt lvs --check` verifies a compacted report as-is (cheap mode never reads `mismatches[]`), and `--check --rerun` replays the omission from this echo. |
| `error_count` | integer | Issue #1132: the number of `mismatches[]` entries with `severity: "error"` — `sum(category_error_counts.values())`. `mismatch_count` alone cannot tell a caller this without re-reading every entry, since a nonzero `mismatch_count` can be entirely `severity: "warning"` (e.g. a report whose only finding is a `device.bulk_reconciled` disclosure). `0` on a `status: "match"` report except for the one diagnostic-only `error` category: a `pin.declared_short` entry (issue #2854) names a layout defect against its *declared interface* that the compare's topology-only verdict may legitimately not reflect (a reference modelling the same short), so a `"match"` can carry it. A `reference.unresolved_subckt_call` error (issue #2952) is never on a `"match"` report: it forces `"mismatch"`. |
| `category_counts` | object\<string, int\> | Per-category mismatch counts (`error` and `warning` entries combined), keys sorted for determinism — the LVS analogue of `klt drc`'s `rule_counts`. Each key's value is whatever entries that category's own rules emit — the granularity is per-category, not uniform, and is defined by each category's own section below. Four documented rules change a count without any new key appearing: [issue #4729's derived-parameter fold](#deviceunmerged_fingers-deviceflavour_mismatch-and-folded-w_um-parameters-issue-4729), [the issue #282 collateral-counting recovery](#on-a-minimal-cell-read-the-severities), [`options.combine_devices`'s run-to-run volatility](#devicecombine_incomplete-optionscombine_devices-could-not-fully-combine-a-partial-match-device-group), and issue #10817's `device.unmerged_fingers` rule, under which a reference device the entry cannot name keeps its own `device.unmatched` entry (see "`device.unmerged_fingers`" below). Before comparing counts across `klt` versions, read `docs/json-contract.md`'s pre-1.0 caveat. |
| `category_error_counts` | object\<string, int\> | Issue #1132: `category_counts`, but counting only `severity: "error"` entries per category — lets a caller gate on "does category X have any real defect" without re-reading `mismatches[]` and re-filtering by `severity` itself. Same sorted-keys convention as `category_counts`; a category with zero `error` entries (all `warning`, e.g. an all-`warning` `topology.flattened` run) is simply absent from this object rather than reported as `0`, matching `category_counts`'s own "no entries of this category" convention. `sum(category_error_counts.values()) == error_count`. For what determines each count — the per-category granularity and the documented rules that change it — see the `category_counts` row above. |
| `counts` | object | Side-by-side `layout`/`reference`/`matched` tallies for `nets`, `devices`, `pins`. `matched` counts only a **strictly successful** pairing (e.g. a device paired with identical parameters and class) — a device paired despite a `device.property`/`device.class` mismatch is *not* counted as matched. **Scope mismatch for `"engine": "klayout"` (issue #1887):** `layout`/`reference` are scoped to the **top circuit only** (`layout_circuit.each_net()`/`pin_count()` and the reference-side equivalents — one circuit's own declared nets/pins), while `matched` is scoped to the **entire compared hierarchy** (every matched circuit, top and subcircuits alike — the same accumulators that back `net_correspondence`, see below). These are genuinely different scopes reported side by side under names that read as three comparable numbers for the same quantity, so `matched` can — and, once any subcircuit below top also matches, routinely does — numerically **exceed both** `layout` and `reference`. That is not a bug in the compare; it is a fact about what each field counts, and a caller comparing `matched` against `layout`/`reference` as if they shared a denominator will misread it. For `"engine": "netgen"`, this scope split does **not** apply: `layout`, `reference`, and `matched` are all top-circuit-scoped, and `matched` is exact on a `"match"` verdict and `0` on a `"mismatch"` verdict (a separate, netgen-only known limitation — see "Engine" -> `"netgen"` above). |
| `device_classes` | array\<string\> \| `null` | The layout-side deck's `ExtractionDeck.device_classes` (see `klt extract`'s own field of the same name) — what that deck is structurally capable of recognising, not what this compare found. Deck-dependent, not MOS-only (issue #1130 added resistor/capacitor/bipolar/diode extraction to both registered decks) — as of 2026-08-21, sky130 reports `["nfet", "pfet", "pnp", "sky130_fd_pr__model__cap_mim", "sky130_fd_pr__model__cap_mim_m4", "resistor"]` and gf180mcu reports `["nfet", "pfet", "bjt", "cap_mim_2f0_m4m5_noshield", "resistor", "diode_nd2ps_06v0", "diode_pd2nw_06v0"]` — re-check the installed deck's own `device_classes` rather than treating either list as a value this doc pins for future decks/versions. Present whenever a `layout.deck` is given — always for `layout.file` (inline extraction, where the deck is required), and also for the pre-extracted `layout.netlist` shape when a `layout.deck` is supplied alongside it (issue #585). `null` only when no `layout.deck` was given (the bare `{"netlist": ..., "top": ...}` shape). |
| `environment` | object | Reproducibility block: `engine`, `engine_version` (the installed `klayout` package version for `"engine": "klayout"`; netgen's own reported version, parsed from its startup banner, for `"engine": "netgen"` — `null` if unparseable), `netgen_binary` (issue #2373 — the absolute path of the netgen executable that produced the verdict, as resolved from `options.netgen_binary` / `$KLT_NETGEN_BINARY` / `netgen` / `netgen-lvs` on `$PATH`; always `null` for `"engine": "klayout"`, which launches no subprocess. A host-local path, so it is excluded from `klt lvs --check --rerun`'s drift diff — the comparator's semantic identity is `engine_version`, which is not excluded), `layout_sha256` (of `layout.file`, or of `layout.netlist` when no extraction ran — the top-level file only), `layout_netlist_closure` / `layout_netlist_closure_error` (issue #8424 — exactly one of the two for a pre-extracted `layout.netlist`, neither for `layout.file`, so a `layout.file` report is unchanged. `layout_netlist_closure` is that file's resolved `.include`/`.inc` closure in resolution order: entry 0 is the top-level file (its `sha256` equals `layout_sha256`), then each include, as `{"path", "scope", "sha256"}` (the committable shape `layout` uses), or `{"target", "sha256": null, "unhashed_reason"}` for a `$VAR` target or an absolute path under this host's `$PDK_ROOT`; the same entries and the same resolver as `klt sim`'s `environment.netlist_closure`. `layout_netlist_closure_error` says why the closure could not be recorded — for example a closure past the shared resolver's limit of 64 included files or 32 MiB of included bytes, which a large pre-extracted layout split across includes can reach — and that `layout_sha256` then pins only the top-level file. Recording the closure never changes the compare; `klt lvs --check` re-hashes it, see "Cheap mode" below), `reference_sha256` (of `reference.netlist` — the top-level file only), `reference_netlist_closure` / `reference_netlist_closure_error` (issue #9551 — exactly one of the two for every SPICE `reference.netlist`, on either engine and under `reference.form: "subckt-call"` too; neither for `reference.form: "gate-level-verilog"`, whose Verilog is converted rather than read through `.include`, so those reports are unchanged. `reference_netlist_closure` is the reference's resolved `.include`/`.inc` closure in resolution order, in the same entry shapes as `layout_netlist_closure`: entry 0 is the top-level file (its `sha256` equals `reference_sha256`), then each include, hashed as the file sits on disk — never the scratch copy a `subckt-call` conversion reads back. A `.lib` section's file is not followed; only `.include`/`.inc` lines are. `reference_netlist_closure_error` says why the closure could not be recorded — the resolver's limit, an include that resolves nowhere — and that `reference_sha256` then pins only the top-level file. Like the layout's, recording it never changes the compare; `klt lvs --check` re-hashes it, see "Cheap mode" below), `extracted_netlist` (path to the retained intermediate netlist when `options.keep_extracted` is set and `layout.file` was given; on `engine: "klayout-runset"`, the retained layout-side netlist the runset left in its `.lvsdb`, issue #11103; `null` otherwise — excluded from `klt lvs --check --rerun`'s drift diff, see "Full mode (`--rerun`)" below). A composite reference adds `reference_verilog` (issue #11156): one `{path, sha256, modules}` per `reference.gate_level_verilog` file, `modules` mapping each module to its `X`-card pin order; `klt lvs --check` re-hashes each. |
| `layout_checkpoint` | object | Issue #11647. Present only when the request set `options.resume_extract: true`: `{requested: true, resumed, path, written_by, reason}`. `resumed` is whether the layout-side netlist was read from the checkpoint instead of extracted; `path` is that netlist (`environment.extracted_netlist` names it too) or `null`; `written_by` is `{klt_version, klayout_version}` of the run that wrote it, or `null`; `reason` is why it was not used (`null` when it was). A property of the run, not of what was compared: excluded from `--check --rerun`'s drift diff, which never resumes. |
| `provenance` | object | Shared reproducibility block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) defined once in [`docs/json-contract.md`](../json-contract.md). `input` (issue #1969) is `{"content_hash": "sha256:<hex>", "role": ...}` for both engines, pinning the layout side of the compare. `role` (issue #2027) says *which kind* of artifact that hash covers, because this verb's two `request.layout` shapes pin different things: `"layout"` for the `layout.file` (inline-extraction) shape, whose hash is of the original GDS/OASIS stream — byte-identical to what `klt drc` hashes for the same file — and `"netlist"` for the pre-extracted `layout.netlist` shape, whose hash is of the supplied SPICE file. A consumer comparing `input.content_hash` across reports must compare only within one role; `klt signoff`'s `provenance_consistency` gate does, which is what stops a pre-extracted LVS report and a DRC report of the same design from being refused as if they described two layout revisions (see [`signoff.md`](signoff.md) and [`../json-contract.md`](../json-contract.md)). The hash itself pins the layout side of the compare — the same file `environment.layout_sha256` hashes, in the `sha256:`-prefixed form the shared block uses (`environment.layout_sha256` itself is unchanged, still a bare hex digest). It was `null` before #1969 on the reasoning that `environment.layout_sha256`/`reference_sha256` already covered it; `klt signoff --manifest`'s staleness gate reads `provenance.input.content_hash` generically and cannot see an LVS-only field, so every `content_hash`-pinned "LVS clean" citation graded `stale_evidence`. `pdk` (issue #1901) is `{"name": ..., "source": ..., "version": ...}` when `reference.form` is `"gate-level-verilog"` and `reference.pdk`/`reference.pdk_root` resolve a PDK (the same resolution the `"gate-level-verilog"` form already performs to read each standard cell's real pin order — see "Netlist form" above), else `null` — a plain SPICE-vs-SPICE (or `"subckt-call"`) reference genuinely resolves no PDK. An unresolvable `reference.pdk`/`reference.pdk_root` fails the run the same as any other application error (exit 1). `pin_order_sources` (issues #2693, #8306) is present **only** for `reference.form: "gate-level-verilog"` and is one `{"library": <name>\|null, "path": ..., "cells": <count>, "sha256": "<64 hex>"}` record per pin-order file actually read, in read order — `library` is `null` for a `reference.pin_order_files` entry, which belongs to no named library, and `sha256` pins the file's raw bytes for `klt lvs --check`. `path` is `"$PDK_ROOT/<relative>"` for a file under the resolved PDK root, `{"path": "<repo-relative>", "scope": "repo"}` for a `reference.pin_order_files` entry inside the request's checkout (issue #9778), and the absolute path otherwise. It exists because `pdk` alone cannot answer "where did this cell's pin order come from" once a macro-backed design resolves several libraries (the standard cells' aggregate file plus one file per instantiated macro); the key is omitted entirely for every other form, which reads no pin-order source at all. `deck` pins the layout-side extraction deck by name and `sha256:` content hash whenever a `layout.deck` is given (both the `layout.file` and the pre-extracted `layout.netlist` shapes), and is `null` only when no `layout.deck` was given (matching `device_classes`). `deck.released` (issue #1193) is a non-fatal tri-state signal for whether that content hash ships in any released `klayout-tools` version — `false` flags an unreleased/dev-edited deck, `null` when unresolvable (e.g. the generated deck history table is missing). `deck.options`/`deck.options_explicit`/`deck.options_hash` (issues #600, #2394) record the *fully resolved* deck-option set for this run — every key the deck declares, with the values it applied by default for the ones `layout.deck_options` did not pin, which of the values the caller pinned, and a digest over the resolved values — matching `klt extract`'s own `provenance.deck` shape exactly, and omitted together for a deck that declares no selectable option (e.g. sky130). `--rerun` replays only the caller-pinned keys, so a changed deck default surfaces as drift rather than being replayed over. `klayout_version` is populated the same way for both engines (it is this process's own `klayout` package build, used for netlist parsing/writing either way, not the comparator). The `klayout-runset` engine is the exception (issue #9670): its `klayout_version` is the standalone application's own `-v` that ran the runset, with the wheel in `klayout_module_version` -- see the `"klayout-runset"` engine section. `klayout_version_mismatch` (issue #1490, `true`\|`false`) flags whether that `klayout_version` differs from the version this `klayout-tools` build/commit was tested against (`klt version --format json`'s `klayout_version_expected`) — see [`../json-contract.md`](../json-contract.md)'s "Pinning the KLayout engine version". `extraction_deck` (issue #11045) is present only when the request named `layout.extract_report`: `{name, content_hash, report}` — the deck that extracted the pre-extracted `layout.netlist`, as that `klt extract` report records it, and where that report was read (`report`, the same `{"path", "scope"}` envelope as `layout`). `deck` keeps meaning the LVS-time deck and stays `null` unless `layout.deck` is given. `klt lvs --check` compares `extraction_deck.content_hash` and `--check --rerun` replays `report`. |
| `mismatches` | array\<object\> | One entry per structured mismatch — see below. Empty on a clean match; always present. |
| `net_correspondence` | array\<object\> | The layout↔reference net pairing `NetlistComparer` produced — see "`net_correspondence[]` entries" below. On `"engine": "klayout"`, `len(net_correspondence) <= counts.nets.matched` (the example above is illustrative, not exhaustive, for a 7-net compare) **whenever `net_correspondence_omitted` is `false`**, and the list is empty only when that tally is `0`; rows are deduplicated by compare scope and net names, so two pairings in one circuit whose names print the same share a row. When it is `true` the list is `[]` because the rows were dropped, and `net_correspondence_count` is the number that were — the count, not the list, is what the bound applies to then. The bound is that engine's only. `"engine": "netgen"` records no correspondence: the list is always `[]` and `net_correspondence_count` is `0`, whatever `counts.nets.matched` says (see "Engine" -> `"netgen"` above). For `"engine": "klayout-runset"` it lists the nets the runset's compare paired successfully (issue #2870), which is what lets `klt signoff` use the report as the LVS half of T1 item 11; rows are deduplicated by circuit and net names, so compare its length with `net_correspondence_count`, not with `counts.nets.matched`. |
| `net_correspondence_omitted` | boolean | Issue #11147. Always present; `true` when this run was produced with `--omit-net-correspondence` / `request.omit_net_correspondence` — `net_correspondence` below is then emitted as `[]` (the key stays present, schema-required) with the dropped-row count in `net_correspondence_count`, while `status`, `counts`, `mismatches` and `power_connectivity` (the FinFET gate-level derivation included) keep their full-run values, all computed from the complete list before it was blanked. `false` otherwise: the list is complete. **An empty list means different things under the two values** — a genuinely pairing-free compare under `false`, dropped rows under `true` — so a reader that needs the rows (`klt extract --net-names-from-lvs`, `klt signoff` item 11's analog branch) keys on this echo and refuses a compacted report by name rather than reading `[]` as "nothing paired". `klt lvs --check` verifies a compacted report as-is (cheap mode never reads `net_correspondence[]`), and `--check --rerun` replays the omission from this echo. |
| `net_correspondence_count` | integer | Issue #11147. Always present: the number of `net_correspondence[]` rows the compare produced — `len(net_correspondence)` when `net_correspondence_omitted` is `false`, the number of rows that were dropped when it is `true` (`0` for `"engine": "netgen"`, which records no correspondence either way). With the flag it is the only trace of how large the list would have been: a committed report still says `26,000` nets paired without carrying them. |
| `device_correspondence` | array\<object\> \| `null` | The layout↔reference device pairing, each side with the input devices it stands for — see "`device_correspondence[]` entries" below (issue #10568). On the `"klayout"` engine `len(device_correspondence) == counts.devices.matched`, and `[]` means no device matched — except after `options.compare_timeout_s` expired, where a `status: "inconclusive"` report with a `compare.timeout` entry carries `[]` because the compare recorded nothing at all (issue #10999). Always `null` for `"engine": "netgen"` and `"engine": "klayout-runset"`, which do not record it. One row per matched pair, with no size bound and no opt-out: `--omit-mismatches` blanks `mismatches[]` only and does not shorten this list. (The example above shows one row of five.) |
| `timing` | object | Issue #11432. Wall seconds of this run, the object `klt extract` emits (`docs/cli/extract.md`, "Progress and timing"): `stages` (exclusive wall seconds per named stage, so `sum(stages) + unattributed_seconds ≈ total_seconds`), `total_seconds` (the whole run) and `unattributed_seconds` (what no stage covers: request parsing and the report's provenance assembly). The stages are the "Run stages" above -- `reference_conversion` (only for a `gate-level-verilog` reference), `reference_preparation`, `netlist_preparation`, `compare` -- plus `extract_layout` for the inline `layout.file` shape, and for that shape `timing.extract_layout` is the inline extraction's own `timing` object verbatim: its `stages` are the extraction's sub-stages (`l2n_extract_netlist`, `abstract_cell_wiring`, ...), on a clock that starts with the extraction, so `timing.extract_layout.total_seconds == timing.stages.extract_layout`. A pre-extracted `layout.netlist` run has neither `extract_layout` key. Present whatever `--progress` said, so a slow stage is attributable without stderr. A measurement, never evidence: it never changes `status` or any verdict field, `--check` does not read it, and `--check --rerun` and `klt evidence canonicalize --kind lvs` exclude it, so two runs of one request whose timings differ are never `drifted`. On `"engine": "klayout-runset"` no stage is named today, so `stages` is `{}` and the whole run reads as `unattributed_seconds`. Additive: a later release may name stages this one does not. |

### `mismatches[]` entries

Field-for-field the LVS counterpart of `klt drc`'s `violations[]`: a stable
`category` id (never renumbered/repurposed once shipped, exactly like a DRC
rule id), a curated human `description` (not raw engine log text), and the
objects involved.

| Field | Type | Description |
| ----- | ---- | ----------- |
| `category` | string | One of `net.unmatched`, `net.merged`, `net.split`, `net.supply_fragmented`, `device.unmatched`, `device.class`, `device.class_arity`, `device.class_family_unsatisfiable`, `device.flavour_mismatch`, `device.unmerged_fingers`, `device.bulk_reconciled`, `device.finfet_bulk_tied`, `device.bulk_ignored`, `device.ignored_in_cells`, `device.placeholder_value`, `device.property`, `device.connectivity`, `device.parameter_tolerated`, `device.parameter_excluded`, `device.parameter_tile_matched`, `device.class_paired`, `device.geometry_not_compared`, `device.implausible_dimensions`, `device.body_unverified`, `device.deck_missing`, `device.combine_incomplete`, `device.combine_parameter_corrected`, `device.series_fold_offset_absorbed`, `device.parallel_fold_offset_absorbed`, `pin.unmatched`, `pin.count`, `pin.declared_short`, `pin.open`, `pin.short`, `port.name_mismatch`, `reference.unresolved_subckt_call`, `reference.gate_level_pin_case_folded`, `reference.source_card_applied`, `reference.ideal_passive_dropped`, `reference.parameter_dropped`, `topology`, `topology.flattened`, `topology.hierarchy_mismatch`, `topology.known_limitation`, `topology.stack_normalised`, `topology.power_only_pruned`, `topology.dangling_output_ambiguous`, `topology.reference_port_alias_joined`, `topology.top_level_pins_anchored`, `topology.top_level_pin_unbound`, `topology.top_level_pins_crossed`, `topology.net_anchors_derived`, `topology.anonymous_net_names_ignored`, `hints.rejected`, `hints.constant_nets_declared`, `hints.short_nets_applied`, `hints.layout_short_nets_applied`, `combine_devices_per_circuit.unmatched`, `compare.timeout`, `compare.retry_inconclusive`, `coverage.no_devices_recognized`, `runset.incomplete`, `abstract_cell.parent_net_unbound`. |
| `severity` | `"error"` \| `"warning"` | `"error"` breaks equivalence; `"warning"` is informational and never changes `status`. Informational cases include an ambiguous net pairing the comparer resolved on its own (see `hints.same_nets` above), a `topology` device-class-mismatch entry for a device class with zero actual instances on the side that registered it (e.g. an all-`nfet` layout compared against an all-`nfet` reference netlist that never mentions `pfet` — `klt extract` always registers both polarities' device classes even when only one is instantiated), every `net.supply_fragmented` entry (see below), every `device.body_unverified` entry (see below), every `device.combine_incomplete` entry (see below), and the collateral `device.unmatched`/`net.unmatched` entries left over when a minimal cell's parameter defect is recovered into a `device.property` entry (see "Negative controls" above). A device-class mismatch where the class has one or more real instances still reports `"error"`. Every `hints.rejected` entry (see below) is always `"error"` — `hints.same_nets` is a hard assertion (`must_match=True`), never a suggestion, so the comparer refusing it is always a real finding. Every `device.class_arity` entry (see below) is always `"error"` — a same-named device class the comparer cannot pair on either side is never merely informational. Every `device.class_family_unsatisfiable` entry (see below) is likewise always `"error"` — a reference netlist that names two or more device classes of one option-selected, shared-geometry family cannot match under any `deck_options` value, which is a real defect in the reference and never merely informational (it is nonetheless *diagnostic*: it explains the mismatch the compare already reported, and never moves `status` on its own). Every `pin.declared_short` entry (see below) is likewise always `"error"` — one conductor shorting two declared interface pins is a layout defect, never a naming artifact (like `device.class_family_unsatisfiable` it is *diagnostic*: it explains a mismatch the compare usually already reports, and never moves `status` on its own — a reference that models the same short can still `"match"` while carrying this entry). Every `reference.gate_level_pin_case_folded` entry (see below) is always `"warning"` — it discloses a case-insensitive pin binding made while converting a `reference.form: "gate-level-verilog"` netlist, so it never changes `status`. Every `reference.unresolved_subckt_call` entry (see below) is always `"error"` and, unlike the diagnostic-only error categories, always forces `status: "mismatch"` (issue #2952). Every `pin.unmatched` entry naming an abstracted cell (issue #9149, see "Mixed-level LVS" above) likewise always forces `status: "mismatch"`. Every `pin.open` entry (see below) is likewise always `"error"` and always forces `status: "mismatch"` (issue #9194), as is every `pin.short` entry (see below, issue #11759). Every `device.bulk_reconciled` entry (see below) is always `"warning"` — it discloses a request-side reconciliation applied before the compare, so it never changes `status` (a request whose only finding is this entry reports `status: "match"` with a nonzero `mismatch_count`). Every `device.placeholder_value` entry (see below) is always `"warning"` for the same reason — it discloses that a `reference.form: "subckt-call"` conversion's placeholder `0` resistance/capacitance was excluded from the compare, so it never changes `status` either. Every `device.parameter_tolerated` entry (see below) is always `"warning"` for the same reason — it discloses a numeric difference `options.parameter_tolerance` absorbed, so it never changes `status` either. Every `device.parameter_excluded` entry (see below) is always `"warning"` for the same reason — it discloses that `options.compare_parameters` removed a parameter from a device class's compare entirely, so it never changes `status` either. Every `device.parameter_tile_matched` entry (see below) is always `"warning"` for the same reason — it discloses that a `cap_cmomi` size was accepted on equal PCell tile counts rather than equal values, so it never changes `status` either. Every `device.class_paired` entry (see below) is always `"warning"` for the same reason — it discloses that two device classes paired on the caller's `options.device_class_pairs` assertion rather than on a shared name, so it never changes `status` either. Every `device.geometry_not_compared` entry (see below) is likewise always `"warning"` — it discloses that a participating resistor/capacitor/diode class's *secondary* parameters (`L`/`W`/`A`/`P` for a resistor, `A`/`P` for a capacitor, and both of a diode's — a diode has no primary parameter at all, issue #12000) took no part in the compare, which is a property of KLayout's own device-class definitions rather than a finding about these two netlists, so it never changes `status` either. Every `device.implausible_dimensions` entry (see below) is likewise always `"warning"` — it discloses a device whose parsed W or L reaches 100,000 µm (10 cm), which usually means a SPICE length suffix or a `.option scale` directive is missing, so it never changes `status` either (a request whose only finding is this entry reports whatever the comparer decided, with a nonzero `mismatch_count`). Every `topology.flattened` entry (see below) is likewise always `"warning"` — it discloses a request-side structural flatten `options.flatten_reference`/`options.flatten_layout` applied before the compare, so it never changes `status` either. Every `topology.hierarchy_mismatch` entry (see below) is likewise always `"warning"` — it is advisory only, so it never changes `status`. Every `topology.power_only_pruned` entry (see below) is likewise always `"warning"` — it discloses that a power-only layout circuit (and every instance of it) was removed before comparing, against a `reference.form: "gate-level-verilog"` reference, so it never changes `status` either. Every `topology.reference_port_alias_joined` entry (see below) is likewise always `"warning"` — it discloses that a reference port declared only via a plain `assign` alias (e.g. `assign dbg_uart_byte[i] = rx_byte[i];`) had its net joined onto its canonical target's net before comparing, against a `reference.form: "gate-level-verilog"` reference, so it never changes `status` either. Every `topology.top_level_pins_anchored` entry (see below) is likewise always `"warning"` — it discloses that `options.anchor_top_level_pins` used the two sides' shared top-level pin names as compare anchors, which only ever *removes* a degree of freedom from the comparer, so it never changes `status` on its own (a pin pairing the comparer refuses is reported separately, as `hints.rejected`). Every `device.combine_parameter_corrected` entry (see below) is likewise always `"warning"` — it discloses that a combined device's parameter was corrected in place after `combine_devices()` produced a value inconsistent with the parallel group it folded, so `status` reflects the corrected value, not the discovery of the inconsistency. Every `device.series_fold_offset_absorbed` entry (see below) is likewise always `"warning"` — it discloses that a series fold charged a resistor class's `fixed_offset_ohm` once for N drawn primitives, so it never changes `status` either (a `match` stays a `match`). Every `device.parallel_fold_offset_absorbed` entry (see below) is likewise always `"warning"` — it discloses that a parallel fold of N identical resistors had the layout deck's `width_offset_um` applied once at the combined width, so it never changes `status` either (a `match` stays a `match`, and a `mismatch` keeps exactly the errors it had). Every `device.deck_missing` entry (see below) is likewise always `"warning"` — it discloses that a deckless pre-extracted layout netlist's `X` cards naming a deck device class were read as abstract circuits, so it never changes `status` either (the finding can accompany a match or a mismatch). Every `hints.short_nets_applied` entry (see below) is likewise always `"warning"` — it discloses that `hints.short_nets` resolved a mask-option reference to one concrete code (merging net groups, dropping link devices) before comparing, so it never changes `status` either. Every `hints.layout_short_nets_applied` entry (see below) is likewise always `"warning"` — it discloses that `hints.layout_short_nets` merged named layout nets before comparing, a tie asserted by the request rather than read from the layout, so it never changes `status` either (a request whose only finding is this entry reports `status: "match"` with a nonzero `mismatch_count`). Every `reference.source_card_applied` entry (see below) is likewise always `"warning"` — it discloses that `reference.source_cards` removed an independent source card from the reference at the caller's request before it was read, so the source's own connection was not compared and it never changes `status` either (a request whose only finding is this entry reports `status: "match"` with a nonzero `mismatch_count`). Every `reference.ideal_passive_dropped` entry (see below) is likewise always `"warning"` — it discloses that an `reference.ideal_passives` drop removed a value-only R, C or L card, and for `"short"` joined its two nets in its own circuit, at the caller's request before the runset read the reference, so the passive's own connection was not compared and it never changes `status` either (issue #11087). Every `reference.parameter_dropped` entry (see below) is `"warning"` by default — it discloses that the `reference.form: "subckt-call"` conversion dropped an instance parameter of a reference card before the compare, so it never changes `status` (a request whose only finding is this entry reports `status: "match"` with a nonzero `mismatch_count`). Under `options.strict_reference_parameters: true` (issue #10538) every such entry is `"error"` and, like `reference.unresolved_subckt_call`, always forces `status: "mismatch"`. |
| `description` | string | Curated, human-readable explanation of this mismatch — never raw `NetlistComparer` log text (which is version-dependent and, per this repo's own testing, sometimes empty). |
| `side` | `"layout"` \| `"reference"` \| `"both"` | Which netlist the offending object(s) live on. |
| `net` | object \| `null` | `{"layout": <name\|null>, "layout_id": <int\|null>, "layout_structural_id": <string\|null>, "layout_circuit": <string\|null>, "layout_anchor": <object\|null>, "reference": <name\|null>, "reference_id": <int\|null>, "reference_structural_id": <string\|null>, "reference_circuit": <string\|null>, "reference_anchor": null}` when a net is involved. The two id fields (issue #5833, `"klayout"` engine only — the
`"klayout-runset"` engine's entries keep their pre-#5833 two-key shape,
and `"netgen"` entries carry `net: null` outright) are the net's
per-report stable identity, assigned by the compare logger from each
compared circuit's own `each_net()` enumeration (see
`net_correspondence[]` entries below). They exist because a display name is *not* a net identity: anonymous net names restart per circuit, so many distinct layout nets — every subcircuit's own internal `\$0` — render under one shared display string, and a report-only consumer could not tell how many distinct nets this list actually accuses or join its entries back to `net_correspondence`. `null` on a side with no net (the same null-not-omitted convention the name fields follow), including `net.supply_fragmented`, whose `layout` names a supply *group* (`details.fragment_count` nets) rather than one net. Ids are unique **within one report and side only** — they are not stable across re-extractions, re-runs against changed inputs, or the two engines (cross-extraction structural net identity is `klt extract`'s own tracked gap), so join on them only inside a single report. The two `*_structural_id` fields (issue #9342) are each side's attachment-list identity — the same derivation and scope as under `net_correspondence[]` entries below, present wherever the logger handed over a net object, and distinguish same-named nets of a single circuit when their displayed attachments differ. They are `null` for a net with no device terminal, and for the entries built without a net object: `hints.rejected` (the hint names nets) and the pre-compare `device.combine_incomplete`. The four issue-#9810 keys (`layout_circuit`, `layout_anchor`, `reference_circuit`, `reference_anchor`) say which circuit a net is in and, on an inline layout, where its own geometry is; they are defined under `net_correspondence[]` entries below and mean the same here, `null` on a side with no net and on every entry built without a net object (`hints.rejected`, `net.supply_fragmented`, the pre-compare `device.combine_incomplete`). |
| `device` | object \| `null` | `{"layout": <name\|null>, "reference": <name\|null>, "class": <string\|null>}` when a device is involved. |
| `property` | object \| `null` | `{"name": <string>, "layout": <value>, "reference": <value>}` for a `device.property` mismatch, and for a `device.parameter_tolerated` disclosure (whose `reference` is always the reference netlist's *original* value, never the snapped one) or a `device.parameter_tile_matched` one. `name` is `w_um`/`l_um` for the width/length parameters (matching `klt extract`'s own convention); every other declared device-class parameter is reported under its own lower-cased name. |
| `details` | object \| `null` | Engine-specific/category-specific data that does not map cleanly onto the fields above (issue #343) — additive, not a schema fork. Populated on the `"klayout-runset"` engine for every `hints.layout_short_nets_applied` entry (issue #11557) with `{"circuit": <string>, "members": [<string>, <string>], "taps": {<tap class>: <integer>}, "merged_net": <string>}` (the layout circuit the tie applied in, the rail and the body net as the request spells them, the tap classes removed with how many devices each, and the rail, the name that survives the join). Also populated for every `reference.source_card_applied` entry (see below) with `{"element": <string>, "instance": <string>, "nodes": [<string>, ...], "circuit": <string\|null>, "line": <integer>, "action": "open"\|"short", "joined": <bool>}` (the removed source card's element letter, its instance name and two node names as the file spells them, the `.subckt` that encloses it, its one-based source line, the treatment applied, and whether that treatment joined two nets). Also populated for every `reference.ideal_passive_dropped` entry (see below, issue #11087) with the same keys and meanings, for a dropped R, C or L card. Populated for every `"klayout"`-engine `device.class_arity` entry (see below) with `{"layout_terminals": [<string>, ...], "reference_terminals": [<string>, ...]}`, and for every `device.class_family_unsatisfiable` entry (see below) with `{"option": <string>, "device_kind": "resistor"\|"capacitor", "family": [<string>, ...], "reference_classes": [<string>, ...]}` (the deck option that selects between the family's members, which device family it is, every class name that option can select, and the classes the reference actually instantiates — spelled as the reference itself spells them), and for every `device.bulk_reconciled` entry (see below) with `{"terminal": <string>, "reference_net": <string>, "reference_net_created": <bool>, "devices": <integer>, "layout_terminals": [<string>, ...], "reference_terminals": [<string>, ...]}` (`reference_terminals` is the pre-reconciliation list), and for every `device.placeholder_value` entry (see below) with `{"parameter": <string>, "device_kind": "resistor"\|"capacitor", "reference_devices": <integer>, "layout_devices": <integer>, "layout_values": [<number>, ...]}` (the excluded parameter's name, the converted family, how many instances each side has, and the distinct layout-side values that were *not* compared, sorted ascending), and for every `device.parameter_tolerated` entry (see below) with `{"relative_delta": <number>, "tolerance": <number>}` (the observed `|layout - reference| / max(|layout|, |reference|)` and the effective `options.parameter_tolerance` it was accepted under), and for every `device.parameter_excluded` entry (see below) with `{"parameter": <string>, "compared_parameters": [<string>, ...]}` (the one excluded parameter's own name, and the full sorted list of parameters `options.compare_parameters` named for that class — `[]` for an empty, topology-only scope, issue #9361; for a parameter the layout deck itself ignores, issue #4312, the list is what is still compared and `"source": "deck"` is added), and for every `device.parameter_tile_matched` entry (see below, issue #11832) with `{"marker_extent": {"feed": <string>, "pcell_parameter": "w"\|"l", "tile_um": <number>, "overhang_um": <number>, "layout_tiles": <integer>}}` (the layout marker's axis, whose tile count the reference value also draws), and for every `device.class_paired` entry (see below) with `{"layout_class": <string>, "reference_class": <string>, "layout_devices": <integer>, "reference_devices": <integer>}` (the paired classes as each netlist spells them, and how many instances each side has). A layout-side `device.placeholder_value` entry (issue #9361, `side: "layout"`) carries the placeholder keys above with `layout_values` the placeholders, plus `"placeholder_side": "layout"` and `"reference_values": [<number>, ...]` (the reference's own, uncompared values). Also populated for every `device.geometry_not_compared` entry (see below) with `{"device_kind": "resistor"\|"capacitor"\|"diode", "compared_parameters": [<string>, ...], "not_compared_parameters": [<string>, ...], "layout_devices": <integer>, "reference_devices": <integer>}` (which parameters of that class the compare did and did not cover, and how many instances each side contributed). Also populated for every `device.implausible_dimensions` entry (see "Metre-scale device dimensions" below) with `{"circuit": <string>, "dimensions_um": {"W": <number>, "L": <number>}}` (the circuit definition holding the device, and the width/length values in µm that reached the 100,000 µm threshold — a key is present only for a parameter that did). Also populated by the `"netgen"` engine for a `net.unmatched`/`device.unmatched` entry bucketing a whole side-by-side report section it does not further structure: `{"raw": <string>}`, netgen's own report text for that section verbatim. `net.supply_fragmented` uses `{"supply": <name>, "fragment_count": <integer>}`. Issue #2692 adds two more: every `topology.top_level_pins_anchored` entry carries `{"pins": [<string>, ...], "pin_count": <integer>, "pins_truncated": <bool>}`, and a `hints.rejected` entry produced by an **automatic** top-level pin anchor (rather than by a hand-written `hints.same_nets` pair) carries `{"anchored_top_level_pin": <string>}` naming the pin that licensed the assertion — which is how the two refusal sources are told apart, since a hand-written refusal's `details` stays `null`. Issue #9928 adds `"pin_open": true` to such an entry whose pin is open on the layout side — the `pin.open` entry for it is reported beside it, and the key is omitted from every other anchor refusal. Issue #3014 adds `hints.constant_nets_declared` (`{"constant_nets": {"<constant>": "<layout net>", ...}, "binding_count": <integer>}`) and a third `hints.rejected` source: a refused `hints.constant_nets` binding carries `{"declared_constant_net": <string>}` naming the constant. Issue #9146 adds `topology.net_anchors_derived` (`{"method": <string>, "pairs": [[<string>, <string>], ...], "pair_count": <integer>, "pairs_truncated": <bool>, "skipped_occupied_count": <integer>, "ambiguous_class_count": <integer>, "unmatched_class_count": <integer>, "rounds": <integer>}`) and a fourth `hints.rejected` source: a refused connectivity-derived anchor carries `{"derived_net_anchor": <string>}` naming the method. Issue #10604 adds `topology.anonymous_net_names_ignored` (`{"layout_net_count": <integer>, "reference_net_count": <integer>, "shared_name_count": <integer>}`) and `compare.retry_inconclusive` (`{"reason": "time_limit"\|"compare_failed"}`). Issue #4729 adds `device.unmerged_fingers` (`{"fingers": [<string>, ...], "finger_count": <integer>, "summed_w_um": <number>, "reference_w_um": <number>, "l_um": <number>, "suggested_option": "options.combine_devices"}`; `suggested_option` is `null` on a FinFET deck, issue #4954), `device.flavour_mismatch` (`{"option": <string>, "device_kind": "resistor"\|"capacitor", "selected_class": <string>, "reference_class": <string>, "suggested_value": <string>}`), and, on a `device.property` entry for `w_um`, `{"derived": [<property object>, ...]}` carrying the `as`/`ad`/`ps`/`pd` differences of the same device pair. Issue #9149 populates it for every abstracted-cell `pin.unmatched` entry (see "Mixed-level LVS" above) with `{"layout_pins": [<string>, ...], "reference_pins": [<string>, ...]}` (what the layout cell and the reference stub each declare). Issue #9194 populates it for every `pin.open` entry (see below) with `{"pin": <string>}` (the open top-level pin, as the reference spells it). Issue #9208 adds `{"constituents": {"layout": [...], "reference": [...]}, "combined_parameters": {"layout": {...}, "reference": {...}}}` to a `device.unmatched` / `device.property` entry that names a device an `options.combine_devices` fold produced (see "`details.constituents` / `details.combined_parameters`" below). Issue #11889 adds `{"terminal_nets": {"layout": {<terminal>: <string|null>, ...}, "reference": {...}}, "differing_terminals": [<string>, ...]}` to a `device.unmatched` entry that names a device on each side (see "`device.unmatched` naming both devices" below). Issue #10538 populates it for every `reference.parameter_dropped` entry (see below) with `{"device_kind": <string>, "cards": <integer>, "read_parameters": [<string>, ...], "ignored_parameters": [<string>, ...], "dropped_parameters": [{"parameter": <string>, "instance_count": <integer>, "instances": [{"instance": <string>, "circuit": <string\|null>}, ...], "instances_truncated": <bool>}, ...]}` (the converted device family, how many reference cards of the class were converted, the parameters the conversion read, and per dropped parameter the cards that state it). Issue #12245 populates it for a reference-side `topology.flattened` entry that removed a black box's calls, with `{"uncompared_cells": [<string>, ...]}` (the cells whose instances were not verified, sorted). Issue #12413 populates it for every `device.parallel_fold_offset_absorbed` entry with the fold's unit and combined widths, the deck's signed width offset and both resistances (see "`device.parallel_fold_offset_absorbed`" below). `null` for every other entry (including `"netgen"`-engine device-class-arity mismatches, which this issue's fix does not cover — see "`device.class_arity`" below). |
| `circuit` | object \| `null` | Issue #1132: `{"layout": <name\|null>, "reference": <name\|null>}` — the circuit (module) involved, for a `net.supply_fragmented` entry or a `topology` entry from an unmatched *circuit* (the circuit itself has no counterpart) or an unmatched subcircuit *instance* (the circuit **containing** the instance, not the instance's own name — see `instance`/`subcircuit` below). Issue #9149 also populates it for a `pin.unmatched` entry naming an abstracted cell (see "Mixed-level LVS" above): the layout cell and the reference stub, each as that side spells it. `null` for every other entry, matching `net`/`device`'s own "populated only on the categories that involve one" convention. Currently only the `"klayout"` engine populates this field — the `"netgen"`-engine `net.unmatched`/`device.unmatched` entries (see `details` above) do not name a circuit, since netgen's own report does not structure one out. |
| `instance` | object \| `null` | Issue #1132: `{"layout": <name\|null>, "reference": <name\|null>}` — the subcircuit instance's own name (e.g. `"Xfill_1_0"`), populated only for an unmatched-subcircuit-*instance* `topology` entry. `null` for an unmatched-*circuit* entry (there is no instance — the whole circuit definition has no counterpart) and for every other category. |
| `subcircuit` | object \| `null` | Issue #1132: `{"layout": <name\|null>, "reference": <name\|null>}` — the name of the circuit the unmatched instance refers to (its "cell type", e.g. `"sky130_fd_sc_hd__fill_1"`), populated only alongside `instance` above. `null` everywhere `instance` is `null`. |
| `layout_locations` | array\<object\> \| omitted | Issue #9502. Present only on a `net.merged` / `net.split` entry of an inline-extraction (`layout.file`) run, and only when at least one of the layout nets the entry's own compare events tie it to could be located. One item per located layout net, `{"net": <string>, "cell": <string>, "layer": <integer>, "datatype": <integer>, "bbox_um": {"left", "bottom", "right", "top": <float>}}` — the bounding box of the net's **first drawn conductor shape** in top-cell coordinates (micrometres, the same `bbox_um` shape `klt extract` reports): the first of the deck's interconnect layers in stack order (`poly`, `contact`, each metal and the via below it, then `nwell`/`tap`) that the net has a shape on, and on that layer the shape whose box sorts first by `(left, bottom, right, top)`, so the same layout always reports the same box. A location is a point to jump to, not a reconstruction of the net. For a `net.merged` entry — whose `net.layout` is `null` — the items name the layout net that absorbed the leftover reference net(s) under `net`; for a `net.split` entry they list the entry's own leftover layout net first, then the fragment(s) the comparer still paired with the reference net, so the break lies between the two boxes. The key is **omitted, never `null`**: for every other category, for a pre-extracted `layout.netlist` compare (no layout was read), for a net drawn on no conductor layer (a bare device terminal), and on `"engine": "netgen"` / `"klayout-runset"`. See "`net.merged` / `net.split`: layout locations and `--markers`" below. |

`mismatches` is sorted by `(category, side, device.layout, device.reference,
net.layout, net.reference, device.class)` (missing fields sort first) so
repeated runs against the same inputs produce identical, diff-clean output —
the same canonical-ordering guarantee `klt drc` makes about `violations`.
`device.class` is the final tie-break (issue #10234): the class-level
`topology` rows for a device class with no counterpart on the other side —
the `error` and the zero-instance `warning` alike — name only their class, so
on either side they come out in class-name order rather than in the
comparer's own event order.

### `device_correspondence[]` entries

Which layout device, or group of devices, is `XM1`? Each row is one device
pair the comparer matched (issue #10568). Both sides have the same shape: the
device that was compared, and under `members[]` the devices of the *input* it
stands for. Without a fold that is one member on each side.

This is the `XM1` row of a `combine_devices: true` compare. The schematic card
has `m=2` and the layout, here a `layout.netlist`, draws two fingers `M1` and
`M1B`:

```json
{
  "reference": {
    "circuit": "INV", "class": "NFET", "name": "1_M0",
    "members": [
      { "name": "1_M0", "class": "NFET",
        "source": { "circuit": "INV", "device": "1_M0", "instance": "XM1" },
        "placement": null },
      { "name": "1_M1", "class": "NFET",
        "source": { "circuit": "INV", "device": "1_M1", "instance": "XM1" },
        "placement": null }
    ]
  },
  "layout": {
    "circuit": "INV", "class": "NFET", "name": "1",
    "members": [
      { "name": "1", "class": "NFET",
        "source": { "circuit": "INV", "device": "1", "instance": "M1" },
        "placement": null },
      { "name": "1B", "class": "NFET",
        "source": { "circuit": "INV", "device": "1B", "instance": "M1B" },
        "placement": null }
    ]
  }
}
```

The row pairs the two groups. It does not say which finger is which `m=` copy:
the compare never decides that.

**Interchangeable devices are not marked.** When several devices pair
interchangeably — parallel devices that were not combined, or a symmetric pair
— KLayout reports one valid pairing, and the row looks like any other. Nothing
says the pairing was one choice among equivalents, so for such a device a
row's layout `name` and `placement` say where *a* counterpart is, not where
*the* one is. A symmetric pair can also raise the ambiguous-net `topology`
warning in `mismatches[]` ("Ambiguous net pairing" below); plain parallel
devices raise nothing (issue #10999).

**To find a schematic instance**, look for the reference member whose
`source.circuit` and `source.instance` are its `.subckt` and card name, both
upper-cased:

```python
rows = [
    row
    for row in report["device_correspondence"] or []
    if any(
        m["source"]["circuit"] == "INV" and m["source"]["instance"] == "XM1"
        for m in row["reference"]["members"] or []
    )
]
```

Expect more than one row when `options.flatten_reference` flattened several
instances of the subcircuit (each copy is its own row, told apart by `name`),
when `m=` copies were not combined, or when a parametrized subcircuit was read
once per parameter set.

Each side (`reference`, `layout`):

| Field | Type | Description |
| ----- | ---- | ----------- |
| `circuit` | string | The compared circuit the device is in. After `options.flatten_layout` / `options.flatten_reference` that is the top circuit. KLayout reads a parametrized subcircuit as one circuit per parameter set, named like `LEAF(W=2U)`. |
| `class` | string | The device class as compared. |
| `name` | string | The compared device. For a fold it is the survivor, under the name it had before the fold. |
| `members` | array\<object\> \| `null` | The input devices the compared one stands for, sorted by `name`. **`null` means the membership is unknown**, see below. Never empty. |

Each member:

| Field | Type | Description |
| ----- | ---- | ----------- |
| `name` | string | The device's name in the compared netlist before any fold. For a layout extracted from geometry it is `klt extract`'s `devices[].name`. It differs from `source.device` only when `options.flatten_*` put the instance path in front, e.g. `1.1B`. |
| `class` | string | The device class as read or extracted; for an extracted layout, `klt extract`'s `devices[].class`. |
| `source.circuit` | string | The `.subckt` that holds the card, or the extracted circuit. |
| `source.device` | string | The device's name in that circuit. KLayout drops a SPICE card's element letter, so `M1` and `R1` are both `1` here, and it drops a backslash from a card name too: a card written `M$x\y` is `$XY` here and in `name`, and `M$XY` as `source.instance` (issue #10999). |
| `source.instance` | string \| `null` | The card name in the netlist file, upper-cased: `XM1` for a `form: "subckt-call"` card, whatever the conversion renamed it to. `null` for an extracted device, which has no card, and when two source cards (say `M1` and `XM1`) were converted to one name, so that the card is not known. |
| `placement` | object \| `null` | Where the device is drawn. **`null` for a device read from a netlist**: every reference member, and every layout member of a `layout.netlist` request. |
| `placement.cell` | string | The leaf cell the device is drawn in. |
| `placement.instance_path` | array\<object\> \| `null` | `klt extract`'s `devices[].instance_path`: the placements from the top cell down to `cell`, and `[]` for a device drawn directly in the top cell. `null` on a FinFET deck for a device in a child circuit: that extraction keeps the cell hierarchy, and the one device stands for every placement of its cell. |
| `placement.x_um`, `placement.y_um` | number | The extracted device's position in micrometres, in top-cell coordinates. When `instance_path` is `null` they are in the cell's own coordinates. |

**Joining to `klt extract`.** On a `layout.file` request, a member's `name`,
`class` and `placement.instance_path` equal one `devices[]` entry of `klt
extract` for the same layout, deck and extraction options. Extracted names are
KLayout's per-extraction numbering, so they are not an identity across changed
layouts. Names here are not backslash-escaped (`$3`), as in `devices[]`;
`mismatches[].device` and `details.constituents` spell the same device `\$3`.

**Unknown membership.** A fold's members are reported only when `klt lvs`
could replay the fold and got KLayout's own result. Where it could not, every
device of that circuit has `members: null`, even one that did not fold; the
pair itself, and both `name`s, still hold. A circuit in which the fold removed
no device keeps its members.

**What is listed.** Only pairs the comparer matched, whatever the report's
`status`. A pair rejected for a differing parameter or class (`device.property`
or `device.class`) has no row. Neither does a device without a counterpart
(`device.unmatched`).

With `options.parameter_tolerance`, `klt lvs` can adjust a reference parameter
to the layout value and retry the compare. Each adjustment produces a
`device.parameter_tolerated` warning in `mismatches[]`. If the comparer matches
the pair on retry, the report counts it as matched and lists it here
(issue #10999). The comparer can also accept a small difference on the first
pass without a warning. Even within tolerance, parallel devices can remain
unmatched if the comparer cannot pair them (see `device.parameter_tolerated`
below).

On a `status: "inconclusive"` report that carries `compare.timeout` the field
is `[]` beside `matched: 0` whatever the design: the compare ran out of
`options.compare_timeout_s` before it recorded any pair, so `[]` there does
not mean no device matched.

Rows are sorted by the reference device and then the layout device, each by
`(circuit, name, class)`, so repeating a request gives identical output. The
field is additive: `schema_version` is unchanged, a report made before it
existed has no such key, and `klt lvs --check <report> --rerun` does not compare
it for such a report.

### `net_correspondence[]` entries

`klt lvs` computes a full layout-net ↔ reference-net correspondence
internally (that is what makes `counts.nets.matched` meaningful), but until
this field existed the report never surfaced it — a caller could not attach
anything to a *named* schematic node without re-deriving the pairing itself.
An extracted netlist's net names are mostly not the schematic's: extraction
names a net after a drawn label if there is one and positionally (KLayout's
own `$5`, `$12`, … placeholder, reported here backslash-escaped to `\$5`,
`\$12`, … — issue #1162, see `klt extract`'s docs, "Anonymous nets are
backslash-escaped") otherwise, so for every internal node the schematic name
exists only on the reference side and the extracted name only on the layout
side.
`net_correspondence` closes that gap directly from the comparer's own
`match_nets`/`match_ambiguous_nets` callbacks — no re-derivation, no graph
isomorphism reimplemented downstream.

| Field | Type | Description |
| ----- | ---- | ----------- |
| `layout` | string \| `null` | The layout net's name — the same helper `mismatches[].net` uses, so a net two drawn labels merged carries both aliases `\|`-joined, e.g. `"VPWR\|VDD"`, and an anonymous net's KLayout-synthesized placeholder is backslash-escaped, e.g. `"\$5"` (issue #1162), byte-identical to `klt extract`'s `nets[].name`/`merged_net_labels[].net` and the written netlist's own node spelling for that net (issue #696), not KLayout's own un-escaped, comma-joined `Net.expanded_name()`. `null` in the symmetric case to `reference` below (the comparer's `match_nets`/`match_ambiguous_nets` event carried no layout-side net object) — not observed in practice as of this writing, but not structurally ruled out either, so it is typed nullable here too. **`klt signoff`'s T1 item 11** (`docs/cli/signoff.md`) reads this alias-joined form to prove a declared supply net was part of an LVS compare: it splits `layout` on `\|` and treats the declared name as proven when it is any one alias, not only when it equals the row's entire joined string (issue #2405) — full-string equality would reject exactly the shape a routed, label-merged supply grid ordinarily extracts as. |
| `reference` | string \| `null` | The paired reference net's name, same convention. **`null`** when the comparer's `match_nets`/`match_ambiguous_nets` event fired with no reference-side net object at all — observed today for a `reference.form: "gate-level-verilog"` run's layout-only supply pins (`VGND`/`VPWR`; see "No power/ground pins" above): the reference has nothing to pair them with, yet the comparer still logs a successful pairing for the layout side rather than a `net_mismatch`. This is a real entry with a `null` counterpart, not a missing one — see the paragraph below. |
| `pin` | boolean | Whether this net is one of the compared circuit's declared pins (`Net.pin_count() > 0`), read from the layout side. `same_circuits` pins the layout/reference top circuits together before the compare runs, so a matched pair's declared-pin status agrees on both sides by construction. |
| `layout_id` | integer \| `null` | The layout net's per-report stable id (issue #5833): a 0-based ordinal assigned per side by the compare logger, enumerating each compared circuit pair's nets in `each_net()` order as the compare visits them (subcircuits before their parent, the comparer's own deterministic order) and numbering consecutively across circuits — so the id is unique per side across the whole report, and two distinct layout nets that share a display string because the name restarts per circuit (every anonymous `\$0`) get distinct ids. The one exception is two nets of the **same** circuit sharing a display string (#1540's flattened siblings — every copy of an instanced sub-circuit's `y` pin): the ordinal is keyed on the name, so those collapse onto one id; read `layout_structural_id` for them. Same inputs → same compare visit order → same ids, so repeated runs against the same inputs stay diff-clean. **Unique within one report and side only** — not stable across re-extractions or runs against changed inputs (cross-extraction structural net identity is a separate, unshipped capability), so join on ids only inside one report. `null` when the event carried no layout-side net object. Absent from the `"klayout-runset"` engine's rows, which this engine builds from its own cross-reference rather than the compare logger (`"netgen"` never populates the array at all). |
| `reference_id` | integer \| `null` | The reference net's per-report stable id, same assignment rule and scope as `layout_id` but numbered over the reference side's nets. `null` when the event carried no reference-side net object (e.g. a `reference.form: "gate-level-verilog"` run's layout-only supply pins). Two entries can share an id *across* sides (layout net 2 and reference net 2 are unrelated nets) — the side prefixes the identity. |
| `layout_structural_id` | string \| `null` | The layout net's **attachment-list identity** (issue #9342): its own device terminals as a sorted `<device>.<terminal>` list, comma-joined — e.g. `"$1.d,$7.d"` for an inverter's output, `"$3.g,$8.g"` for the net driving two gates; terminal names are lower-cased. It is read off the net object, not looked up by name, so it distinguishes same-named nets of one circuit with differing displayed attachments (the flattened-sibling case above). It does not change when KLayout renumbers anonymous `\$N` names — the list names devices, not nets. It is the same derivation `klt extract`'s `nets[].structural_id` wraps as `$anon<...>` for unnamed nets, computed here for named and unnamed nets alike. **Scope:** device names can recur across circuits and can collide within a circuit (for example, the SPICE reader calls both `R1` and `C1` `1`). `(layout_id, layout_structural_id)` distinguishes nets whose names or displayed attachments differ within one report; identical values are possible for distinct nets. Device names are KLayout's per-extraction numbering, so this is not a cross-extraction identity either (issue #5735's scope): join it to `klt extract`'s own netlist only when both commands ran on the same layout with the same options, which is what `klt extract --net-names-from-lvs` already requires. The numbering is also allocated per *run*, so the `--check --rerun` comparison and `klt evidence canonicalize --kind lvs` read each anonymous device name here as one derived from the device's wiring instead (issue #10819 — see "Full mode (`--rerun`)"); the report itself keeps the handle. `null` when the event carried no layout-side net object or the net has no device terminal (a pin-only net; a reference-side net wired only to sub-circuit calls). Same engine caveats as `layout_id`. |
| `reference_structural_id` | string \| `null` | The reference net's attachment-list identity, same derivation and scope as `layout_structural_id` but read off the reference side's own devices — so it spells the reference netlist's device names, which need not match the layout side's. `null` when the event carried no reference-side net object or that net has no device terminal. |
| `layout_circuit` | string \| `null` | Issue #9810: the name of the circuit the layout net belongs to — the layout circuit of the compare scope the pairing was logged in, spelled as `mismatches[].circuit` spells a circuit. An inline extraction is flat, so every row names the one top circuit (the extracted top cell); a hierarchical compare (a pre-extracted `layout.netlist`) names the subcircuit definition the net lives in, which tells two same-named nets of different circuits apart. For same-named nets of one circuit, `layout_structural_id` and `layout_anchor` provide additional distinctions where available. `null` when the event carried no layout-side net object. |
| `layout_anchor` | object \| `null` | Issue #9810: where the layout net is drawn, as one shape — `{"cell": <string>, "layer": <integer>, "datatype": <integer>, "bbox_um": {"left", "bottom", "right", "top": <float>}}`, the **same payload** a `layout_locations` item carries without its `net` name (and the same first-shape rule: the first of the deck's interconnect layers in stack order that the net has a shape on, and on it the box that sorts first by `(left, bottom, right, top)`). **Frame:** top-cell coordinates, micrometres, rounded to six decimals — the frame `klt extract` and `--markers` use, so a row can be opened on the layout directly. It is the shape of *that very net*, read off the net object: same-named siblings that share a name, a `layout_id` and a circuit (the six `y` outputs of six identical inverters) each carry a different box. **Scope:** a position in *this* run's extraction of *this* layout, not an identity that survives re-extraction (that is issue #5735's scope); join it to `klt extract` output only when both ran on the same layout with the same options. `null` when the layout net could not be resolved to a conductor shape (a substrate net, a net drawn on no conductor layer, a missing layout net), and for **every** row of a run whose layout was not extracted inline — a pre-extracted `layout.netlist` reads no layout — or whose extraction could not be bound. Never omitted on the `"klayout"` engine. |
| `reference_circuit` | string \| `null` | Issue #9810: the name of the circuit the reference net belongs to, same rule as `layout_circuit`, read off the reference side of the compare scope. `null` when the event carried no reference-side net object. |
| `reference_anchor` | `null` | Issue #9810: always `null`. The reference input is a netlist and supplies no geometry; the key exists so the two sides stay symmetric and the day a reference carries one is not a shape change. |
| `heuristic` | boolean *(present only for a `reference.form: "gate-level-verilog"` run — see "Supply correspondences are not validated supply connectivity" below)* | `true` when this pairing puts a layout **supply** net opposite a reference net that is not itself a supply pin — a fallback the comparer had to guess at, not a correspondence it verified. `false` for every other pairing in such a run. The key is **omitted entirely** when no supply universe could be derived (every other `reference.form`, and any `gate-level-verilog` run whose `reference.library` pin orders did not resolve), so "checked, and this pairing is genuine" (`false`) stays distinguishable from "never checked" (absent). Read it with `entry.get("heuristic")`, not `entry["heuristic"]`. |

Populated for every successful pairing the comparer made — both an
unambiguous `match_nets` event and an ambiguously-resolved
`match_ambiguous_nets` event (the same events that also produce the
`topology`/`"warning"` entry in `mismatches[]` — see "Ambiguous net
pairing" below; a pairing can appear in both places at once, since one
documents *that* an ambiguity was resolved and the other documents *what*
it resolved to). Emitted whenever the comparer produced at least one net
pairing, regardless of `status` — on a partial/failed compare, the pairs
that *did* match are still useful for localising the ones that did not.
The `layout_id`/`reference_id` fields are additive (issue #5833) in
`docs/json-contract.md`'s sense — new keys on existing objects, every
pre-existing key's value byte-unchanged — so they earn **no
`schema_version` bump** for `klt lvs`; a consumer reading an older
report simply finds no id keys, and one reading `mismatches[].net` finds
them present-and-null exactly where this table says `null`. The
`layout_structural_id`/`reference_structural_id` fields (issue #9342) are
additive the same way and under the same rule: no `schema_version` bump, a
consumer reading a pre-#9342 report finds no such keys, and
`klt extract --net-names-from-lvs` is the one consumer that reads them —
resolving a shared display name by `layout_structural_id` and refusing
the report (`lvs_report_net_ambiguous`) when an older report has none.
The `layout_circuit`/`layout_anchor`/`reference_circuit`/`reference_anchor`
fields (issue #9810) are additive the same way: four **optional** keys in the
shipped schema, `schema_version` unchanged, present on every `"klayout"`-engine
`mismatches[].net` and `net_correspondence[]` row (null where a side has no net
or no geometry, never omitted) and **absent** from the `"klayout-runset"` and
`"netgen"` engines, whose rows keep their own shapes. `klt lvs --check
<report> --rerun` replays a version-3 report from before them clean — a key the
committed row lacks is not compared — while a key it does carry is compared
like any other field, so a changed anchor or circuit is drift. The anchors cost
one scan of the deck's conductor stack per distinct layout cluster, shared
between `mismatches[].net`, `layout_locations` and `net_correspondence[]`, so a
net named by several rows is looked up once.

**A net the comparer never matched at all has no entry here** — e.g. one
side dropped a device entirely, so the comparer reports a `net_mismatch`
event instead of a pairing; look for it in `mismatches[]` instead. That is
a genuinely different case from a *successful* pairing whose counterpart
is `null` (see the `layout`/`reference` rows above): such a pairing **does**
get an entry — the comparer logged a real `match_nets`/`match_ambiguous_nets`
event for it — it just names no net on one side. In practice this shows up
as `reference: null` for a `reference.form: "gate-level-verilog"` run's
layout-only supply pins; do not read a `null` counterpart as "no entry" or
skip it when consuming this field. The same pairing for devices is
[`device_correspondence[]`](#device_correspondence-entries).

Sorted by `(reference, layout)`, so repeated runs against the same inputs
produce identical, diff-clean output — the same ordering guarantee
`mismatches[]` makes; a `null` `reference` (or `layout`) sorts as the empty
string in this ordering, so every `reference: null` entry sorts *before*
every entry naming a reference net, not after. Deduplication is scoped
**per circuit** (by the comparer's circuit scope, not by net name alone): a
hierarchical netlist routinely reuses a local net name — `MID`, `OUT`, `A`
— across unrelated subcircuits, and each such net is a distinct
correspondence with its own `pin` flag. Two entries can therefore share the
same `layout`/`reference` name (one per circuit) — that is expected.

On `"engine": "klayout"`, the comparer's `match_nets`/`match_ambiguous_nets`
callback increments `counts.nets.matched` on every invocation, with no
exemption for a missing net object on either side, so a `reference: null` (or
`layout: null`) entry is counted like an ordinary two-sided pairing. Within
one circuit, however, distinct pairings whose `layout` and `reference` names
both print the same (repeated labels, or reference names that serialize
alike) share one row. So `len(net_correspondence) <= counts.nets.matched`,
with equality when no rows merge, and the list is empty only when the tally is
`0`. In a report compacted by `--omit-net-correspondence` the list is `[]`,
and `net_correspondence_count` stands in for its length.

#### Supply correspondences are not validated supply connectivity

**A `net_correspondence` entry naming a supply net is not, on its own,
evidence that the layout's power grid is correct** (issue #2136). A
`reference.form: "gate-level-verilog"` reference carries no power/ground
pins at all (see "No power/ground pins" above), so the comparer never has a
same-named candidate for the layout's `VGND`/`VPWR` and pairs it with
whatever its graph heuristics reach first — routinely an unrelated signal
net (a spare `oen`-style port is a common one), or with nothing at all.
Before this was disclosed, the two readings below produced identical
output:

- "this design's power grid is fine and the two happened to line up", and
- "this design has no power grid the reference could describe, and the
  comparer had nothing better to guess with".

The `heuristic` field separates them. For a `gate-level-verilog` run whose
`reference.library` pin orders resolve, every entry carries it:

- `heuristic: true` — the layout side is demonstrably a supply net (some
  pin the *library* declares to be a power/ground pin lands on it) and the
  reference side is not a supply pin. The pairing is a fallback; do not
  read it as verified.
- `heuristic: false` — an ordinary pairing the compare stands behind.

Like every other power/ground-aware behaviour here, "is this a supply net?"
is derived structurally from `reference.library`'s own `.subckt` pin orders
— never a hardcoded PDK power-pin table (sky130's
`VPWR`/`VGND`/`VPB`/`VNB` vs. gf180mcu's `VDD`/`VSS`/`VNW`/`VPW`) and never
a `V*` name glob. A rail named after nothing in particular (`VSS_RAIL`) is
recognised because a cell's `VGND` pin lands on it; a signal net named
`VGND_MONITOR` is not, because none does.

The key is **absent** for every other `reference.form`. Those references
carry their own power nets and pins, which take part in the ordinary
compare, so there is no fallback to disclose — and nothing there licenses
calling any pin name a power pin (the same restriction that scopes the
power-only prune and the `power_connectivity` check). It is also absent for
a `gate-level-verilog` run whose library pin orders did not resolve: that
run checked nothing, and says so by omission rather than by a misleading
`false`.

**`heuristic` never changes `status`.** It is a disclosure about what the
signal compare did and did not verify, exactly like
`power_connectivity`'s separate verdict — and `power_connectivity` (see
below) remains the check that actually validates the layout's supply
connectivity, keyed on the library's own declared supply pins rather than
on the reference.

#### Supply fragmentation: `net.supply_fragmented`

Two or more disconnected layout nets bearing one supply name produce a
`net.supply_fragmented` finding in `mismatches[]`, naming the supply and the
exact `details.fragment_count`. For example, three isolated metal islands
labelled `VPWR` produce `details: {"supply": "VPWR", "fragment_count": 3}`.
The finding's `circuit.layout` names their circuit, `net.layout` names the
supply, and `side` is `"layout"`.

The check uses **actual distinct layout nets**, before flattening, device
combining or power-only-cell pruning. Counts are scoped to each reachable
circuit definition under the selected layout top: repeated instances of
one definition are visited once, and the same local supply name in two
different definitions is not fragmentation. A connected grid carrying many
copies of a label is one net. For inline extraction, the check reads the
original labels associated with each physical net, including a supply
label joined with other aliases, and counts that net once per supply.
It does not count repeated `net_correspondence[]` rows: that list can both
repeat names across hierarchy scopes and collapse same-named pairings.

Supply names come from `options.supply_nets`, independently of the
gate-level power-pin check. The default exact, case-insensitive names are
`GND`, `VCC`, `VDD`, `VGND`, `VPWR`, and `VSS`. A caller-supplied list
replaces these defaults, for example `{"supply_nets": ["AVDD", "AVSS"]}`;
`[]` disables this finding for a design whose domains make the naming
convention inappropriate. Arbitrary repeated signal names are not inferred
to be supplies. Names are echoed as a sorted, deduplicated, upper-case list
and preserved by report replay.

The severity is **`"warning"`**, and the comparator remains authoritative
for `status`. Thus `status: "match"` can coexist with this supply-grid
defect; it does **not** mean power delivery was verified. The warning
appears in `category_counts`, but not `category_error_counts`. Consumers
requiring a continuous supply grid should inspect this finding as well as
the separate `power_connectivity` result. This check does not prove the
absence of unlabeled supply islands or verify current capacity.

Pre-extracted SPICE provides only its literal net names, not the original
drawn-label geometry. If a writer renamed disconnected islands to unique
names such as `VPWR$1`, that provenance cannot be reconstructed from the
suffix: it may be an intentional user name. No suffix is stripped or
guessed. Use inline extraction to retain original labels, or explicitly
list a literal suffixed name when that exact name denotes a supply.

#### `device.class_arity`: same device-class name, different terminal count on each side

A curated deck can extract a device flavour through a device extractor that
declares an extra terminal beyond the plain two/three-node element a
schematic-derived reference netlist states it as — e.g. a `bulk_to_substrate`
resistor flavour extracted via `DeviceExtractorResistorWithBulk` writes a
three-node (`A`/`B`/`W`) `R` card, which `NetlistSpiceReader` reads back as
`DeviceClassResistorWithBulk`; a schematic reference's plain two-node `R` card
for the *same model name* reads back as the two-terminal `DeviceClassResistor`
instead (issue #504). Both sides register a device class of the same name,
but with a different terminal list — `NetlistComparer` cannot pair any
instance of that class at all, and since the class *names* agree it does not
report this as `device.class` (a matched-but-differently-classed pair) or as
a `topology` device-class-mismatch (a class registered on only one side)
either. Left unclassified, it degrades into an unattributable
`device.unmatched`/`net.unmatched` cascade with no entry naming the actual
cause — the "silent 0/0" this issue describes on a circuit small enough that
nothing else anchors the compare.

`klt lvs` detects this case directly from the `NetlistComparer` event that
carries **both** device instances (unlike an ordinary one-sided
`device.unmatched`, where only one side has a device at all) and reports one
`category: "device.class_arity"`, `severity: "error"`, `side: "both"` entry
per affected device pair, naming both classes' terminal lists:

```json
{
  "category": "device.class_arity",
  "severity": "error",
  "description": "device class 'RES_X' is declared with a different terminal list on each side (layout: ['A', 'B', 'W'], reference: ['A', 'B']) -- the comparer cannot pair devices of this class at all; see docs/cli/lvs.md, 'device.class_arity'",
  "side": "both",
  "net": null,
  "device": {"layout": "1", "reference": "R1", "class": "RES_X"},
  "property": null,
  "details": {"layout_terminals": ["A", "B", "W"], "reference_terminals": ["A", "B"]}
}
```

This entry is **diagnostic**: it turns the unattributable cascade into a
one-line diagnosis naming both terminal lists, but does not itself let the two
sides' devices match — `status` still reports `"mismatch"` when this entry
appears, and the collateral `net.unmatched`/`device.unmatched` entries the
comparer's own event stream produces for the same device pair are still
reported alongside it (unlike the issue #282 minimal-cell parameter recovery,
which suppresses genuinely collateral entries — there is no such suppression
here, since the affected nets/devices are not necessarily otherwise accounted
for). Only implemented for `"engine": "klayout"`; the `"netgen"` engine's
report parser does not produce this category (its own report format does not
distinguish this case from an ordinary unmatched device/net).

To *reconcile* the two classes rather than only diagnose them — so the compare
can legitimately reach `status: "match"` — declare the reference side's
implicit bulk terminal with **`reference.device_bulk`** (issue #506, issue
#504's option 1); see "`device.bulk_reconciled`" immediately below. A class the
request reconciles that way no longer emits `device.class_arity` at all (the
two classes are the same arity by the time `compare()` sees them); a
bulk-terminal class the request does *not* name still does, so a remaining
arity gap is never turned into a silent pass.

#### `device.unmatched` naming both devices: `details.terminal_nets` / `details.differing_terminals` (issue #11889)

An ordinary `device.unmatched` entry names a device on one side only and
says it has no counterpart on the other. `NetlistComparer` also reports
`device_mismatch` with a device **on each side**: the layout device and the
same-class candidate whose terminals it could not all reconcile -- the device
the schematic most plausibly meant. Until issue #11889 such an entry read
"device has no counterpart on the other side", about a pair it named on both
sides, with nothing to say which terminal kept them apart, so a miswired
terminal read exactly like a comparer pairing failure. Only implemented for
the `"klayout"` engine.

Such an entry now says the comparer did not pair the two devices, naming
each differing terminal and its net on each side in the `description` itself
(the text renderer prints that alone), and its `details` carries:

| `details` key | Meaning |
|---|---|
| `terminal_nets` | `{"layout": {...}, "reference": {...}}`: each side's terminals, in its own device class's order, mapped to the net the terminal sits on **as compared** -- after `options.combine_devices` and every other pre-compare transform -- spelled the way `mismatches[].net.layout` / `net.reference` spell a net (`\$5`, `vsubs`), so a net here joins the `topology` entry that names it; `null` for a terminal left unconnected. |
| `differing_terminals` | `[<string>, ...]`: the terminals whose nets do not correspond, in the layout class's terminal order -- the ones that kept the devices apart. Present only where **every** terminal's correspondence could be decided and at least one does not correspond; omitted otherwise (see below). |

A layout terminal's net **corresponds** to the reference terminal's net when
the comparer paired the two nets -- cleanly, or "despite a name/identity
conflict": the `vsubs` / `VSUBS` pairing the `topology` entry of that name
reports is still an association, so a renamed bulk is not a differing
terminal -- or when neither side connects the terminal. It does **not**
correspond when the layout net is paired with some other reference net (the
miswire: layout `A` sits on `\$5`, which the comparer paired with `G0`, while
the reference's `A` sits on `D0`), when the reference net is paired with some
other layout net, or when just one side leaves the terminal unconnected. A
terminal whose nets the comparer paired with nothing on either side is
**undecidable** -- nothing establishes whether they correspond -- and so is a
layout terminal whose class has no terminal of that name on the reference
side. Any undecidable terminal keeps the entry from naming any differing
terminal, rather than naming a partial list: `terminal_nets` and the
`topology` entries beside it are then what the report offers.

Terminals the device class declares interchangeable are read both ways round,
because the comparer pairs a device either way: `A`/`B` of a resistor,
capacitor or inductor, `S`/`D` of a MOS transistor. The reading with fewer
differing terminals is the one reported, so a counterpart whose `A`/`B` stand
swapped against the layout device is held apart by what still differs (its
bulk `W`), never by the swap.

Both keys merge with whatever else the entry's `details` carries
(`constituents` / `combined_parameters` under a fold, above); an entry that
names one device only is written as before, with neither key. Nothing else
about the entry moves: it is still an `"error"`, still reports
`side: "reference"` -- the value it carried before this issue; an emitted
value and a sort key, deliberately not changed to `"both"` here -- and
`status`, `error_count` and `category_counts` are what they were. The verdict
was already the comparer's.

**Replay.** `--check --rerun` compares both keys like any other field, so a
changed terminal net or differing terminal in a committed report is
`drifted`. A report committed before this issue carries neither key; its
rerun skips them, and the entry's new `description`, instead of reporting the
current build's richer entry as drift -- the rule every additive field
follows.

#### `device.unmerged_fingers`, `device.flavour_mismatch` and folded `w_um` parameters (issue #4729)

Three additive diagnostics that make a correct layout's default-settings
report readable. None changes a verdict: errors stay errors.

- **`device.unmerged_fingers`** (`severity: "error"`, `side: "both"`). With
  `options.combine_devices` unset, two or more layout devices of one class with
  the same length and the same terminal nets (source/drain interchangeable)
  whose widths sum to the width of one reference device are reported as a
  single entry naming the group (`details.fingers`, `finger_count`,
  `summed_w_um`, `reference_w_um`, `l_um`) in place of the per-finger
  `device.unmatched`/`device.property` entries. Unequal summed width, differing
  length or differing terminals leave the ordinary entries untouched.
  The entry names a reference instance (`device.reference`) only when the
  fingers can be tied to exactly one reference candidate. A flatten
  (`options.flatten_layout` or `options.flatten_reference`) or several fitting
  candidates leave `device.reference` as `null` (issue #10817). The description
  explains the ambiguity, and `details.reference_w_um` is the first fitting
  candidate's width. Each unattributed reference retains its own finding.
  Candidates with one-sided reference events keep their `device.unmatched`
  entries, and parameter-mismatched pairs outside the grouped fingers retain
  their property entries. If a grouped layout finger was paired with an
  unattributed reference, a separate reference-side `device.unmatched` entry
  records that pairing in its description. Net
  `net.unmatched`/`topology` entries the unmerged group drags in are still
  reported. Setting `options.combine_devices: true` removes the entry (output
  otherwise unchanged). On a FinFET deck (e.g. `asap7`) `options.combine_devices`
  is refused, so the entry never names it: `details.suggested_option` is `null`
  and the description states that the extractor merges only exactly-parallel
  fingers (same gate/bulk/source-drain nets and L). With `options.flatten_layout`
  the extractor's finger combiner is re-run on the flattened layout, so
  exactly-parallel fingers from different cells are merged before the compare
  (issue #4954).
- **`device.flavour_mismatch`** (`severity: "warning"`). The reference
  instantiates exactly one class of an option-selected family (e.g. gf180mcu
  `PPOLYF_U_3K`) that is not the class this run's `layout.deck_options`
  selected (`ppolyf_u_1k` by default). The class is a whole-run deck option and
  is not read from the layout (the marker layer is identical for `1k`/`2k`/
  `3k`), so the entry names both classes and `details.suggested_value`
  (`layout.deck_options.poly_res: "3k"`). It never changes `status`.
- **Folded derived parameters.** A matched pair that differs in `w_um` yields
  one `device.property` entry for `w_um`; the geometry-derived `as`/`ad`/`ps`/
  `pd` differences ride along in its `details.derived` instead of being four
  more errors. A pair whose `w_um` agrees keeps its own entries.

#### `device.class_family_unsatisfiable`: the reference mixes classes one deck option selects between

Some PDKs extract several *named* device classes from **one drawn layer**, and
a whole-run deck option picks which name (and sheet resistance / capacitance
density) that layer extracts as. gf180mcu's high-sheet-rho poly resistors are
the worked example: `ppolyf_u_1k`, `ppolyf_u_2k` and `ppolyf_u_3k` are the
*identical* drawn `Resistor`-marked poly segment, and the deck's `poly_res`
option — set by the wafer's implant option, not by anything drawn per instance
— decides which single one every instance on that layer extracts as (see
`--deck-option` / `layout.deck_options` above, and issue #595). Its siblings
are gf180mcu's `mim_cap` (MiM density) and `metal_top` (top-metal thickness)
families; the check below is derived from the deck's own data
(`ResistorDevice.flavour_option`/`CapacitorDevice.flavour_option` plus
`flavours`), so any PDK family of that shape is covered with no further code.

A reference netlist that instantiates **two or more** classes of such a family
therefore cannot pass LVS under *any* option value: whichever one is selected,
the instances of the other class(es) are compared against a device class the
extraction never produces. Before issue #2421 that surfaced only as an ordinary
`device.class`/`device.unmatched` mismatch, identical for every option value —
so the obvious next step ("try the other value") reproduced the same failure,
and only reading the PDK deck's own derivation rules revealed that the classes
share one drawn layer.

`klt lvs` now runs this as a **pre-flight** check — on the reference netlist as
given, against the deck's family table, independent of which `deck_options`
value the run itself selected — and reports one `category:
"device.class_family_unsatisfiable"`, `severity: "error"`, `side: "reference"`
entry per affected family:

```json
{
  "category": "device.class_family_unsatisfiable",
  "severity": "error",
  "description": "the reference netlist instantiates 2 device classes of the deck's 'poly_res' resistor family (PPOLYF_U_1K, PPOLYF_U_3K) -- that family's members (ppolyf_u_1k, ppolyf_u_2k, ppolyf_u_3k) are all extracted from the same drawn geometry, and the deck option 'poly_res' selects which single one every instance on that layer extracts as, for the whole run. No value of that option can therefore match this reference: whichever is selected, the instances of the other class(es) are compared against a device class the extraction never produces. The design has to commit to one class (one process option) for the whole run (see docs/cli/lvs.md, 'device.class_family_unsatisfiable')",
  "side": "reference",
  "net": null,
  "device": null,
  "property": null,
  "details": {
    "option": "poly_res",
    "device_kind": "resistor",
    "family": ["ppolyf_u_1k", "ppolyf_u_2k", "ppolyf_u_3k"],
    "reference_classes": ["PPOLYF_U_1K", "PPOLYF_U_3K"]
  }
}
```

Like `device.class_arity` above, the entry is **diagnostic**: it explains the
mismatch the compare already reported and never moves `status` on its own, and
the collateral `device.unmatched`/`net.unmatched`/`topology` entries the
comparer produced for the same devices are still reported alongside it. The
fix is on the design/reference side, not in the request: the design has to
commit to **one** class of the family (one process option) for the whole run,
and select it with `layout.deck_options` (`--deck-option poly_res=3k`).

Scope and non-triggers:

- Requires a resolved `layout.deck` — the deck is where the family table lives.
  The pre-extracted `layout.netlist` shape with no `layout.deck` reports
  nothing. Both engines and both layout shapes are otherwise covered, since the
  check reads only the reference netlist and the deck.
- Counts only classes with at least one **instantiated** reference-side device,
  so a class a reader or deck merely registers cannot raise a false positive.
- Matched case-insensitively (`NetlistSpiceReader` reads `ppolyf_u_1k` back as
  `PPOLYF_U_1K`); `details.reference_classes` echoes the reference's own
  spelling, `details.family` the deck's.
- A reference naming exactly **one** class of a family is the normal, supported
  case and reports nothing — that is precisely what `deck_options` is for.
- Geometrically distinguishable siblings are unaffected: the base `ppolyf_u`
  and the `Resistor`-marked `ppolyf_u_1k` are separate deck entries told apart
  by drawn layers, not by an option, so a reference naming both is satisfiable
  and silent here.
- Voltage area is one of those drawn layers (issue #8351). Like the foundry
  runset, the deck splits the `Resistor`-marked body on Dualgate (55/0): outside
  Dualgate it extracts as `ppolyf_u_{1k,2k,3k}`, inside as the 6.0 V-area
  `ppolyf_u_{1k,2k,3k}_6p0`, each set its own `poly_res` family. A reference
  naming `ppolyf_u_2k` and `ppolyf_u_2k_6p0` is therefore satisfiable. A 6 V
  name against a 3.3 V body (or the reverse) is an ordinary class mismatch,
  never a match. The `subckt-call` converter (`reference.deck: "gf180mcu"`)
  accepts all six names with no `device_map`.
- The two name inventories differ. LVS follows the foundry runset, which names
  all three `_6p0` classes; the installed `sm141064.ngspice` declares
  `ppolyf_u_1k_6p0` and `ppolyf_u_2k_6p0` but no `ppolyf_u_3k_6p0`, so a
  simulation-derived reference can only name those two.
- DNWELL (12/0) is another (issue #8355). A body wholly inside DNWELL
  extracts as `ppolyf_u_{1k,2k,3k}_dw`, or `ppolyf_u_{1k,2k,3k}_6p0_dw` inside
  Dualgate, with no SAB required. These are the runset's
  `consider_dn_dw_features=true` names, and each is its own `poly_res` family.
  Their third pin `W` is the DNWELL net, named by a contacted n-tap, not the
  substrate. A correct reference card is `XR1 A B <dnwell-net>
  ppolyf_u_1k_dw r_width=4e-6 r_length=4e-6`. The `subckt-call` converter
  accepts all six names with no `device_map` and computes `R` from `r_length`
  and `r_width`. The names are ingestion-only: `sm141064.ngspice` has no model
  for them, so the simulation writer binds none of them. A reference mixing
  a base class and a `_dw` class at the same sheet rho is satisfiable. Swapping
  inside/outside or voltage classes, in either direction, is a class
  mismatch. With `options.anchor_top_level_pins`, so is a `W` on the
  substrate, a head shorted to the well, or an open head. A body crossing the
  DNWELL edge extracts no resistor, as in the runset; see `docs/cli/extract.md`,
  "Drawn resistors inside an isolation well".

#### `device.bulk_ignored`: `options.ignore_mos_bulk` disconnected MOS bulks before comparing

Issue #5125. A planar layout with no well/substrate tap shapes extracts MOS
bulks onto deck-synthesized or anonymous nets, so a reference whose bulks sit
on the rails never matches and every net and device is reported unmatched --
hiding whether the signal topology is right. `options.finfet_bulk` covers only
FinFET decks and `reference.device_bulk` can only add a missing terminal.

With `options.ignore_mos_bulk: true` the `B` terminal of every MOS device
(a class with `S`, `G`, `D` and `B` terminals) is disconnected on both the layout
and reference netlists, after `combine_devices` and before the comparer is
built. Bipolar and resistor body terminals are untouched. One
`severity: "warning"` `device.bulk_ignored` entry is added per MOS device class
and side; `details` carries `device_class` and `device_count`. A `match`
reached this way verifies G/D/S topology only: bulk connectivity was not
checked, and `body_verification` still reports `unverified`.

#### `device.ignored_in_cells`: `layout.ignore_devices_in_cells` dropped devices inside matched cells

Issue #9874. Emitted once as a `severity: "warning"` entry whenever
`layout.ignore_devices_in_cells` drops at least one extracted layout device
inside a matched cell (for example decap transistors inside fill cells). Those
cells' wiring, power rails, wells, and taps are preserved, so a short between a
signal and a rail inside a matched cell is still reported, and internal nets
that only connected to dropped devices are purged before comparison. `details`
carries `patterns`, `cells` (`[{"cell", "instance_count", "devices_dropped"},
...]`), and `total_devices_dropped`, mirroring the top-level
`ignored_device_cells` field so an over-broad pattern is immediately visible.
Never changes `status`.

#### `device.bulk_reconciled`: `reference.device_bulk` normalised a reference class before comparing

Only possible when `request.reference.device_bulk` is given (issue #506,
`"engine": "klayout"` only). For each `{"<model>": "<reference net>"}` entry,
`klt lvs` gives the reference-side device class of that name the one terminal
its layout-side namesake declares and it does not — the deck's bulk/well/
collector terminal (e.g. the `W` of a `bulk_to_substrate` resistor flavour's
three-terminal `RES_X`) — and ties that terminal to the named reference net on
every reference-side instance of the class, *before* `NetlistComparer` is
constructed. Without it, no request whose layout side uses a bulk-terminal
device flavour against a schematic reference that does not model that terminal
can ever report `status: "match"`; `device.class_arity` above is that
situation's diagnosis, and this is its resolution.

The added terminal's connectivity is a **caller assertion**, not something read
off the reference netlist, so every reconciled class is disclosed in-band as
one `severity: "warning"`, `category: "device.bulk_reconciled"`,
`side: "reference"` entry — the same discipline `device.body_unverified`
applies to an unverified MOS body. A `"match"` reached through this hook is
therefore never silently indistinguishable from a fully independent one:

```json
{
  "category": "device.bulk_reconciled",
  "severity": "warning",
  "description": "request.reference.device_bulk reconciled reference device class 'RES_X' with the layout side: a 'W' terminal was added to the reference class (layout: ['A', 'B', 'W'], reference was: ['A', 'B']) and tied to reference net 'BULK' on 1 device instance(s), a net created for this compare -- that terminal's connectivity was asserted by the request, not read from the reference netlist, so this dimension of the compare is not independently verified (see docs/cli/lvs.md, 'device.bulk_reconciled')",
  "side": "reference",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "RES_X"},
  "property": null,
  "details": {
    "terminal": "W",
    "reference_net": "BULK",
    "reference_net_created": true,
    "devices": 1,
    "layout_terminals": ["A", "B", "W"],
    "reference_terminals": ["A", "B"]
  }
}
```

Notes on the semantics:

- **The named net is resolved per circuit that instantiates the class**
  (matched exactly, then case-insensitively) and **created** there when the
  reference netlist does not model that node at all —
  `details.reference_net_created` says which happened. Binding to an
  already-modelled reference net (`false`) is the stronger case: the compare
  then checks the bulk terminal against real reference connectivity, and only
  the *claim that the class carries the terminal* is asserted.
- **It composes with `hints.same_nets`.** When the layout-side bulk net is the
  deck's synthesized substrate net (`vsubs`) and the reference models it as a
  real rail (`VSS`), point `device_bulk` at `VSS` and pair the two names with a
  `hints.same_nets` entry. The hint's job here is to *pin down* which reference
  net the synthesized substrate net corresponds to, not to reconcile the name
  difference on its own — the comparer already matches differently-named nets
  that are topologically identical. If the pair comes back as a
  `hints.rejected` entry saying the two nets are "not identical
  topologically", the substrate/rail connectivity genuinely differs and the
  hint cannot bridge it; see "`hints.rejected`" below.
- **It never changes `status`.** The entry is always `severity: "warning"`, so
  a request whose only finding is this one reports `status: "match"` with a
  nonzero `mismatch_count` (the same relationship `device.body_unverified` has
  to a clean compare).
- **The map is echoed and replayed.** `reference_conversion.device_bulk`
  carries the map as given, on any reference form, and `--check --rerun`
  re-applies it (issue #9362), so a reconciled report replays as the same
  compare instead of reporting this entry as drift. A report that carries
  this entry but predates the echo fails the rerun naming the missing field —
  see "Full mode (`--rerun`)".
- **Malformed or inapplicable entries are application errors (exit 1)**, never
  silent no-ops — a model name that resolves on neither side, a reference class
  that is not actually missing a terminal, a class two or more terminals apart
  (this hook reconciles exactly one extra terminal per class, since the entry
  names exactly one net), and use with `"engine": "netgen"` all raise, matching
  `hints.same_nets`'s own "a typo'd hint should be visible" convention.
- **The reference side may still declare fewer top-level pins** than the layout
  when the created net corresponds to a layout port (a `bulk`/`vsubs` pin the
  schematic never had); that shows up in `counts.pins.*`, not as a mismatch
  entry. Declare the port in the reference netlist if you want pin parity too.
- **It runs after `options.combine_devices`**, so combining still sees each
  side's own, unmodified device classes (today's behaviour, unchanged) — a
  reference-side class is combined as the two-terminal element the reference
  netlist actually declares, then reconciled up to the layout's arity for the
  compare.

#### `device.placeholder_value`: a converted resistor/capacitor class's value was excluded from the compare

Only possible with `reference.form: "subckt-call"` (issue #1907; both
engines since issue #2673 — see "Engine parity" below), or with `layout.form:
"subckt-call"` for a placeholder the *layout* conversion wrote (issue #9361 —
see "The layout side" below). The conversion writes a literal `0` into a
converted `R`/`C` card's positional *value* slot — `klt lvs` has no PDK
sheet-resistance / capacitance-per-area table to compute a real resistance or
capacitance from a call's `l`/`w` geometry (that data lives in the extraction
decks, deliberately not a dependency of the converter). Geometry is still
carried (`L=`/`W=` for a resistor, a derived `A=`/`P=` for a capacitor); only
the value is a placeholder.

**Resistor `R` from the deck (issue #2905).** For a resistor class whose
extraction deck declares a sheet resistance, the placeholder can be replaced
by a real value: list `R` for that class in `options.compare_parameters`
(e.g. `{"res_high_po": ["R", "L", "W"]}`, `"engine": "klayout"`). The
conversion then fills each such card's `R` from the call's `L`/`W` through the
very function `klt extract` uses for `devices[].params.r_ohm`
(`L / W * sheet_rho_ohm_sq` plus the deck's `fixed_offset_ohm`,
`end_term_ohm_um` and `width_offset_um`, so sky130's `res_high_po` offset is
included), honouring `layout.deck_options` flavours. `layout.deck_options` is
applied to the reference conversion only when `reference.deck` names the same
deck as `layout.deck`; a request has no `reference.deck_options`, so a
`reference.deck` that differs from `layout.deck` is resolved with that deck's
default options (no flavour). For that class there is
no `device.placeholder_value` warning, `R` is listed under `compared` in
`device_parameter_coverage[]`, and a drawn `R` that differs from the
reference's beyond `options.parameter_tolerance` is a `device.property`
error (`status: "mismatch"`). It is opt-in by design: without `R` named in
`compare_parameters`, behaviour is exactly as described below. Classes the
deck has no sheet resistance for, a call stating no `L`/`W`, and every
capacitor keep the placeholder and the disclosure; this additive behaviour
changes no JSON field.

That placeholder is not a cosmetic difference: `R` and `C` are the **primary**
(compared) parameters of KLayout's `DeviceClassResistor` /
`DeviceClassCapacitor`, and `NetlistComparer` uses primary-parameter equality
to seed device correspondence. Left in the compare, a reference class whose
every instance reads `0` against a layout side carrying real,
geometry-computed values does not produce a per-device parameter finding — it
fails to pair the class *at all*, collapsing into a wholesale
`device.unmatched` / `topology` cascade over every instance and every net that
touches one, even when each instance sits on its own distinct, unambiguous net
pair. So `klt lvs` excludes that one parameter from the compare (on **both**
sides' class — the comparer consults each side's own class) before
`NetlistComparer` is constructed, letting topology pair the devices exactly as
an equivalent hand-written `form: "plain-element"` reference carrying real
values already does.

Every excluded class is disclosed in-band as one `severity: "warning"`,
`category: "device.placeholder_value"`, `side: "reference"` entry — the same
discipline `device.bulk_reconciled` applies to a reconciled bulk terminal. A
`"match"` reached this way is never silently indistinguishable from one where
the two sides' values actually agreed:

```json
{
  "category": "device.placeholder_value",
  "severity": "warning",
  "description": "reference device class 'RES_XHIGH_PO' was converted from a subcircuit call (request.reference.form: \"subckt-call\"), so its 'R' value is the literal 0 placeholder on all 4 reference instance(s) -- klt lvs has no PDK sheet-resistance/capacitance-per-area data to compute a real one. 'R' was therefore excluded from this compare on both sides (layout: 4 instance(s), R 15000..120000) and the two sides were paired on topology alone -- that dimension of the compare is not independently verified. Supply a reference in the plain-element form carrying real 'R' values to compare it (see docs/cli/lvs.md, 'device.placeholder_value')",
  "side": "reference",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "RES_XHIGH_PO"},
  "property": null,
  "details": {
    "parameter": "R",
    "device_kind": "resistor",
    "reference_devices": 4,
    "layout_devices": 4,
    "layout_values": [15000.0, 30000.0, 60000.0, 120000.0]
  }
}
```

Notes on the semantics:

- **It never changes `status`.** The entry is always `severity: "warning"`, so
  a request whose only finding is this one reports `status: "match"` with a
  nonzero `mismatch_count` — the same relationship `device.bulk_reconciled`
  and `device.parameter_tolerated` have to a clean compare.
- **It is scoped to the provable placeholder, never to a coincidental zero.**
  Only a class the `"subckt-call"` conversion actually emitted is considered
  (a `"plain-element"` reference never goes through the conversion, so a
  genuine `0` it carries is still compared and still an error), and only when
  *every* reference-side instance of that class reads exactly `0` — the
  invariant the conversion guarantees by construction. A reference that mixes
  a converted card with a hand-written one carrying a real value on the same
  class is left completely alone, so a genuine value defect there is still
  compared and still reported as `device.property`.
- **Only the value parameter is excluded**, not the class's geometry. `L`/`W`
  (resistor) and `A`/`P` (capacitor) are *secondary* parameters KLayout does
  not compare by default either way, so nothing else about the compare
  changes: terminal count, device class, and full net topology are all still
  checked exactly as before. **Note what that means, though**: because those
  geometry parameters are never compared *and* the value is excluded here,
  no dimension of the device is compared at all and the two sides are paired
  on topology alone. Issue #2461 added a companion
  `device.geometry_not_compared` warning (and the `device_parameter_coverage`
  block) that says so in as many words — reading this entry on its own used
  to suggest that only the value had gone unchecked.
- **It does not create matches out of ambiguity.** Excluding the value only
  removes a parameter from the equivalence test; a group the two sides
  genuinely cannot distinguish (e.g. three layout resistors against two
  reference ones on the same net pair) still reports `device.unmatched` and
  `status: "mismatch"`, with this disclosure alongside rather than instead.
- **Deck-derived `R` and engine parity (issue #2905).** The deck-derived
  `R` above is reached through `options.compare_parameters`, which is
  `"engine": "klayout"` only (a `netgen` request carrying it is an
  application error). The `netgen` engine therefore always keeps the
  placeholder-and-`property delete` behaviour described in the next item for
  `subckt-call` resistors; to verify a resistor's value on netgen, supply a
  plain-element reference with explicit `R` values.
- **Engine parity (issue #2673).** `"engine": "netgen"` applies the same
  proof (conversion provenance **and** every reference instance of the class
  reading `0`) and emits the same warning, so one request returns `match`
  with this disclosure on both engines. The `klayout` engine excludes the
  parameter through `equal_parameters`; the `netgen` engine has no such hook,
  so `klt lvs` writes a temporary netgen setup file that first `source`s the
  caller's `options.netgen_setup` (when given — it stays fully effective) and
  then runs `property [list -circuit1 <class>] delete value` and the
  `-circuit2` twin (netgen reports a property present on only one side as an
  error, so both are deleted). Class names are Tcl-quoted; the file lives in
  the run's temporary directory and is removed on success and on failure.
  The exclusion is decided from the proven class/parameter, never inferred
  from netgen's `value circuit1: … circuit2: 0` text, so a real value
  difference, a mixed real/placeholder class, a plain-element zero, or any
  topology/pin/count defect still yields `mismatch`, and a property-error
  declaration netgen makes that klt cannot parse remains fail-closed.
  `device_parameter_coverage` stays `null` for the netgen engine (it
  describes KLayout device classes and this engine claims no full parameter
  coverage); the `device.placeholder_value` entry is the netgen-side record.
  **A topology match does not verify the excluded resistance/capacitance.**
  `--check` is unaffected (the generated setup is not an input and is rebuilt
  on every run); `--rerun` replays the `subckt-call` reference on either engine
  from the report's `reference_conversion` echo, rebuilding the same
  exclusions and replaying the caller's `options.netgen_setup` as usual.
- **The layout side (issue #9361).** A `layout.form: "subckt-call"`
  conversion writes the same `0` placeholder into every resistor/capacitor
  card it emits, and the same proof runs over the *layout* instances of the
  class: when every one reads exactly `0`, the value parameter leaves the
  compare on both sides and the class is disclosed with `side: "layout"`,
  naming `request.layout.form`. That is what lets a deck-typed layout
  resistor — a Magic-style `X` card that `layout.device_map` converts to the
  schematic's own class name, its third terminal reconciled with
  `reference.device_bulk` — reach `match` against an ideal `R1 a b 300k`
  card: the layout's `r` is the conversion's placeholder, not a measurement,
  and left in the compare it reported `device.property` on `r` for every
  paired instance. The entry carries the same keys as the reference-side one
  plus `"placeholder_side": "layout"` and `reference_values` (the reference's
  own, uncompared values), since its `layout_values` are the placeholders:

  ```json
  {
    "category": "device.placeholder_value",
    "severity": "warning",
    "description": "layout device class 'RES' was converted from a subcircuit call (request.layout.form: \"subckt-call\"), so its 'R' value is the literal 0 placeholder on all 1 layout instance(s) -- klt lvs has no PDK sheet-resistance/capacitance-per-area data to compute a real one. 'R' was therefore excluded from this compare on both sides (layout: 1 instance(s), R 0) and the two sides were paired on topology alone -- that dimension of the compare is not independently verified. Supply a layout in the plain-element form carrying real 'R' values to compare it (see docs/cli/lvs.md, 'device.placeholder_value')",
    "side": "layout",
    "net": null,
    "device": {"layout": null, "reference": null, "class": "RES"},
    "property": null,
    "details": {
      "parameter": "R",
      "device_kind": "resistor",
      "reference_devices": 1,
      "layout_devices": 1,
      "layout_values": [0.0],
      "placeholder_side": "layout",
      "reference_values": [300000.0]
    }
  }
  ```

  The all-zero proof and every guardrail above apply unchanged (a converted
  `0` beside a hand-written card of the same class carrying a real value is
  not the conversion's placeholder, so the class is left alone). The drawn
  geometry is a separate matter: the ideal card carries no `L`/`W`, so
  `l_um`/`w_um` still differ, and no relative tolerance can call that equal.
  Name the class in `options.compare_parameters` with an **empty list** to
  compare no parameters at all (topology only, see
  "`device.parameter_excluded`" below), or name `L`/`W` to compare them. On
  the `netgen` engine the exclusion is carried into the generated setup the
  same way as a reference-side one, except on the direct-source route, where
  Netgen reads the original `X` cards and a converted class never appears.
- **To verify the value dimension**, supply the reference in the plain-element
  form with real `R`/`C` values (`details.layout_values` reports what the
  layout side measured, so a reference can be written against it), or compare
  the extracted values separately with `klt extract`. Pair a rounded
  design-level reference value with `options.parameter_tolerance` — see
  "`device.parameter_tolerated`" immediately below. Note that
  `options.parameter_tolerance` cannot substitute for this exclusion: it is a
  *relative* tolerance and is rejected at `>= 1.0` by design, so no value ever
  reconciles against zero.

#### `device.parameter_tolerated`: `options.parameter_tolerance` absorbed a numeric difference

Only possible when `options.parameter_tolerance` is given (issue #589,
`"engine": "klayout"` only). Extraction is geometrically exact against the
curated deck's *own* device model, while a schematic reference's values
routinely come from a rounded design-level model — a datasheet-style
`R ≈ A + B·L` carried to three figures, a hand-computed `W/L`, a rounded cap
value. The two then differ by well under 0.1%, far inside any real
manufacturing tolerance and not a design error, but with no request-level knob
that difference is a hard `device.property` error per device and a physically
clean compare can never read `match`.

`options.parameter_tolerance` is that knob: a single relative tolerance,
expressed as a fraction (`0.001` is 0.1%), applied to every numeric parameter
of every device class.

```json
{
  "category": "device.parameter_tolerated",
  "severity": "warning",
  "description": "matched device parameter 'w_um' differs by 0.08992%, within the requested options.parameter_tolerance -- the reference value was snapped to the layout value for the comparison, so this dimension of the compare was verified only to that tolerance, not exactly (see docs/cli/lvs.md, 'device.parameter_tolerated')",
  "side": "both",
  "net": null,
  "device": {"layout": "2", "reference": "2", "class": "PFET"},
  "property": {"name": "w_um", "layout": 1.0, "reference": 1.0009},
  "details": {"relative_delta": 0.0008991907283446126, "tolerance": 0.001}
}
```

Notes on the semantics:

- **It is not a widened comparison epsilon.** `status` is always
  `NetlistComparer.compare()`'s own boolean (see the field table above), and
  `compare()` decides parameter equality with its own, tighter,
  non-configurable tolerance *before* `klt lvs` classifies anything — so
  loosening this command's own float-noise epsilon could only ever suppress a
  `device.property` *entry* for a pair the engine had already called
  mismatched, never move the verdict. Instead, `klt lvs` snaps the
  reference-side value of every in-tolerance parameter to its layout-side
  counterpart and runs a **second, real `compare()`** on the resulting
  netlists. A tolerance-assisted `"match"` is therefore still a genuine
  engine verdict, on inputs the caller declared equivalent.
- **It is all-or-nothing per device pair, across the parameters the engine
  compares.** A pair whose `W` is in tolerance but whose `L` is not is left
  completely alone and reports both parameters exactly as it would with the
  option omitted — dropping the in-tolerance one from a report that still
  says `mismatch` would be strictly less information about a pair the
  tolerance cannot rescue anyway.
- **A secondary parameter out of tolerance does not veto a snap** (issue
  #11239). `kdb.NetlistComparer` compares a device pair's *primary*
  parameters only (`DeviceClassParameterDefinition.is_primary`), so a
  secondary one — a MOS class's `AS`/`AD`/`PS`/`PD`, a resistor's
  `L`/`W`/`A`/`P` — is neither snapped nor allowed to decide the pair when
  it differs by more than the tolerance. Before, it vetoed the whole pair: an
  inline extraction whose reference `M` card omitted `AS`/`AD`/`PS`/`PD` read
  `0` against the measured values, a relative delta no tolerance can absorb,
  and reported a false `mismatch` on a `W` inside the tolerance. The rule
  keys on the *flag*, not on "the reference reads `0`": a device cannot tell
  an unstated parameter from a stated zero, and a stated-but-wrong secondary
  value is not compared either. Such a value gets no
  `device.parameter_tolerated` entry; a secondary parameter *inside* the
  tolerance is still snapped and disclosed, as before. Naming the parameter
  in `options.compare_parameters` makes it primary again, which restores
  both the compare and the veto. Because the engine never compared it, a
  resistor's secondary `L`/`W` left unverified by a snap are still disclosed
  — by the `device.geometry_not_compared` warning and the
  `device_parameter_coverage` block — neither of which this option affects.
- **Nothing is absorbed silently.** Every snapped parameter emits one
  `severity: "warning"` entry naming the device, the parameter, **both
  original values** (`property.reference` is always the reference netlist's
  pre-snap number) and the observed relative delta, and the effective
  tolerance is echoed at the top level as `parameter_tolerance`. A
  tolerance-assisted match is never indistinguishable from one where the
  numbers actually agreed.
- **The default is unchanged.** Omitting the option (or passing `null`) skips
  the whole mechanism — the same single `compare()` call, the same verdict,
  the same `mismatches[]` as before this option existed.
- **It covers three parameter-difference shapes.** The clean case, where
  `NetlistComparer` pairs the devices from surrounding connectivity and then
  reports differing parameters; the minimal-cell case (issue #282, see
  "Negative controls") where the comparer never pairs them at all and
  `klt lvs` reconstructs *one* pair from the resulting `device.unmatched`/
  `net.unmatched` cascade; and (issue #11339) that same cascade with **two or
  more** devices on each side, or with another unmatched device in the way.
  The comparer pairs a device only once its parameters are exactly equal, so
  an off-value passive never carries a net pairing through itself. When it is
  the only route to a net — a resistor whose far end also touches a device
  the layout never extracted — that net stays unpaired, and because the
  interchangeable terminals of a two-terminal passive join both its nets into
  one cluster the comparer cannot split without the device, every other device
  on the cluster fails verification as well. Before #11339 such a request
  reported `devices.matched: 0` — eight `device.unmatched` and fourteen
  `net.unmatched` over a 0.05 % residual — however wide the tolerance, while
  a reference card set exactly equal paired everything. When the clean and
  the single-pair routes leave nothing to snap, `klt lvs` now proposes the
  device pairs behind the cascade, from the devices each compare scope left
  unmatched on both sides, in two ways. **By value:** within one device class,
  a layout device and a reference device that are each other's only
  in-tolerance counterpart among the unmatched devices — which finds an
  off-value resistor that is one of a hundred identical blocks, where
  everything else pairs and the cascade is a handful of devices. **By
  structure:** the joint connectivity refinement of `options.derive_net_anchors`
  run over the *devices* of the scope's circuit pair, a device class it leaves
  with exactly one member on each side being a pair, whatever the nets are
  called — which recovers a whole compare that collapsed. Each proposed pair
  whose every differing parameter is within the tolerance is snapped and a
  real `compare()` runs, and **the comparer confirms the recovery**: a pair it
  matched, on corresponding nets, in a compare that matched strictly more
  devices than the one before, is disclosed as `device.parameter_tolerated`
  like any other snap; anything else is restored to its original value and the
  compare re-run, until every pair still snapped is confirmed by the compare
  the report is built from. **Corresponding nets:** a match of the two devices
  is not enough, since the comparer can match them across nets it reports as
  conflicting. Each terminal's nets must have been matched with each other, or
  else be matched with no other net, carry the same shared pin names and
  connect the same paired devices (in the same terminal roles) and subcircuit
  pins. A confirming compare that exceeds `compare_timeout_s` restores every
  proposal and reports `inconclusive` with `compare.timeout`.
  Nothing is asserted on the comparer (no `hints.rejected`, no
  `topology.net_anchors_derived` entry), and a rewired passive with an
  in-tolerance value is not presented as a parameter difference. Where the two
  netlists leave open *which* device is miswired (no pin name tells the nets
  apart), the comparer's choice stands, as it would with the values equal.
  **Known limit:** devices that share all their nets. Several passives across
  the same pins are interchangeable, so the comparer would pair them
  arbitrarily once their values agree, and the value route leaves such a
  class alone; unless the refinement can tell them apart, such a cell still
  reports `mismatch` regardless of the tolerance — the same verdict it
  reports today. **Workaround (issue #3023):** also set
  `options.anchor_top_level_pins: true` (and `hints.same_nets` for any internal
  net that is not a declared pin). Anchoring ties the shared pin nets, which
  gives the comparer enough structure to pair the devices and report the
  parameter differences, so each in-tolerance device is snapped and disclosed
  as `device.parameter_tolerated`; an out-of-tolerance device still reports
  `mismatch`. Circuits large enough for the comparer to pair devices
  structurally (the ordinary case) go through the clean path, which handles
  any number of pairs. The recovery runs at most once per report, and only
  once nothing else is left to snap. The refinement is charged to the
  `compare_timeout_s` budget of the re-pass it prepares (one that outlives it
  reports the same `compare.timeout` outcome a `derive_net_anchors`
  refinement does); it does not propose a class paired through
  `options.device_class_pairs`, whose two names it reads as different
  devices, although the value route does; and a class with more than 4096
  unmatched-device pairs to probe by value is left to the refinement.
- **It never masks a connectivity defect.** Only numeric parameters of an
  otherwise-corresponding device pair are ever snapped; a rewired device, a
  device-class swap, a merged/split net and every other structural finding are
  untouched and still report `mismatch`.
- **Malformed values are application errors (exit 1)**, never a silent
  fallback to the default: a string, a per-parameter object, a negative value,
  and `1.0` or above (a relative tolerance of 1 would call almost any two
  values equal) all raise, matching `hints.same_nets`'s own "a typo'd hint
  should be visible" convention. `"engine": "netgen"` also raises — see
  "Engine" → `"netgen"` above for why a relative tolerance has no faithful
  translation into netgen's absolute per-device-class setup syntax.

#### `device.parameter_tile_matched`: a `cap_cmomi` size was compared by tile count

Only on `"engine": "klayout"` (issue #11832). One `severity: "warning"` entry
per matched device pair and axis whose two values differ but draw the same
number of PCell tiles — see
["`cap_cmomi` size is compared by PCell tile count"](#cap_cmomi-size-is-compared-by-pcell-tile-count-issues-11789-11832).
It never changes `status`. A reference carrying the extracted extents produces
none.

```json
{
  "category": "device.parameter_tile_matched",
  "severity": "warning",
  "side": "both",
  "device": {"layout": "\\$1", "reference": "C1", "class": "cap_cmomi"},
  "property": {"name": "l_um", "layout": 31.2, "reference": 30.0},
  "details": {
    "marker_extent": {
      "feed": "double",
      "pcell_parameter": "l",
      "tile_um": 0.84,
      "overhang_um": 1.8,
      "layout_tiles": 35
    }
  }
}
```

#### `device.class_paired`: `options.device_class_pairs` declared two device classes the same device

Possible when `options.device_class_pairs` is given (issue #9361,
`"engine": "klayout"` only). `NetlistComparer` pairs device classes **by name
and nothing else**, so an ideal schematic passive — a plain `R1 a b 300k` or
`C1 a vss 100f` card, which KLayout's reader files under its generic
`RES`/`CAP` class — could never reach `match` against a deck-typed layout
passive whose extracted class is the PDK's own name, whatever else the
request reconciled. The option lets the caller assert the equivalence:

```json
{
  "options": {
    "device_class_pairs": {"sky130_fd_pr__cap_mim_m3_1": "CAP"},
    "compare_parameters": {"sky130_fd_pr__cap_mim_m3_1": []}
  }
}
```

Each `{"<layout device class>": "<reference device class>"}` entry is applied
through `klayout.db.NetlistComparer.same_device_classes(layout, reference)`
before every `compare()` pass — the first, a `parameter_tolerance` re-pass and
the repeated-label retry alike — and disclosed as one `severity: "warning"`,
`category: "device.class_paired"` entry:

```json
{
  "category": "device.class_paired",
  "severity": "warning",
  "description": "options.device_class_pairs declared layout device class 'sky130_fd_pr__cap_mim_m3_1' and reference device class 'CAP' to be the same device (layout: 1 instance(s), reference: 1 instance(s)) -- NetlistComparer paired them on that assertion rather than on a shared class name, so a 'match' does not confirm the two netlists name the device alike. The pair's parameters are still compared; scope them with options.compare_parameters to leave any of them out (see docs/cli/lvs.md, 'device.class_paired')",
  "side": "both",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "sky130_fd_pr__cap_mim_m3_1"},
  "property": null,
  "details": {
    "layout_class": "sky130_fd_pr__cap_mim_m3_1",
    "reference_class": "CAP",
    "layout_devices": 1,
    "reference_devices": 1
  }
}
```

Notes on the semantics:

- **It never changes `status`.** The entry is always `severity: "warning"`:
  the pairing is a caller assertion, not something the compare verified, so a
  `"match"` reached through it is never silently indistinguishable from one
  where both sides named the device alike — the same discipline
  `device.bulk_reconciled` applies to a reconciled terminal.
- **The pair's parameters are still compared.** The declaration changes which
  classes can pair, nothing else: the two classes' primary parameters are
  compared as usual, so a reference carrying a real value still has it
  checked (a genuine difference is a `device.property` error, a small one
  within `options.parameter_tolerance` a `device.parameter_tolerated` snap).
  That holds on a minimal cell too, where the comparer pairs nothing on its
  own: the issue #282 recovery (see "Negative controls") and the tolerance
  snap both read the declared pair the way the comparer does, so the report
  is the one a same-named class gets. Leave a parameter out with
  `options.compare_parameters`, which follows the pair (see
  "`device.parameter_excluded`" above).
- **The declaration cannot force a match.** It only lets the comparer
  *consider* the two classes; devices whose terminals or connectivity do not
  correspond are still unmatched, and a structural defect on the pair is
  still `status: "mismatch"`.
- **Both names must resolve on their own side**, case-insensitively (the key
  on the layout netlist, the value on the reference netlist). A name that
  does not is an application error (exit 1) naming every missing class with
  the classes each side actually registers — a silently-ignored typo would
  leave the classes pairing by name and report a class mismatch that reads
  like a design defect.
- **The resolved mapping is echoed** under `options.device_class_pairs` in the
  response and replayed verbatim by `--check --rerun`. The key is present only
  when the option was given, so a request without it produces a report
  byte-identical to before this issue.
- **`"engine": "netgen"` raises** (application error, exit 1) rather than
  silently ignoring the option: netgen compares SPICE through its own device
  model and has no class-pairing hook. The `klayout-runset` engine refuses
  every option it does not understand, this one included.

#### `device.parameter_excluded`: `options.compare_parameters` scoped a device class's parameter set

Possible when `options.compare_parameters` is given (issue #1928,
`"engine": "klayout"` only), and, since issue #4312, when the layout deck itself
leaves a parameter out of the compare (see "Deck-ignored parameters" below). Every numeric parameter a device class declares
is compared by default — `options.parameter_tolerance` above can absorb a
small *numeric* disagreement, but it cannot help when the disagreement is
structural: a parameter one side derives from geometry that the other side's
device cards never carry at all is a zero-vs-nonzero difference, and a
*relative* tolerance can never call that equal (`_relative_delta()` returns
`1.0` whenever exactly one side is zero, and the tolerance is rejected once it
gets anywhere near that). With no request-level way to reach
`klayout.db.DeviceClass.enable_parameter`, that one always-compared parameter
made `status: "match"` unreachable regardless of how clean every other
dimension of the compare was.

`options.compare_parameters` names, per device class, exactly the parameters
to compare; every other parameter that class declares is disabled via
`enable_parameter(name, false)` on both sides before the comparer runs:

```json
{
  "options": { "compare_parameters": { "NFET_01V8": ["W"] } }
}
```

An **empty list** (issue #9361) scopes its class to *no* parameters at all —
topology only. Every parameter the class declares is then disabled and each
one that was primary is disclosed like any other the option narrowed away,
with the description saying the class was scoped "to compare no parameters"
and `details.compared_parameters: []`:

```json
{
  "options": { "compare_parameters": { "sky130_fd_pr__cap_mim_m3_1": [] } }
}
```

That is the route to `status: "match"` for a deck-typed layout passive
against a schematic's ideal card, whose geometry-derived parameters
(`l_um`/`w_um` against the ideal card's `0`) no named subset can state
identically. A `C`/`R` value compare stays available to a caller whose
reference carries a real value: name it instead. A class one side of a
declared `options.device_class_pairs` pair names is scoped on **both** sides
of that pair (see "`device.class_paired`" below), so `{"<deck cap class>": []}`
also scopes the schematic's generic `CAP` — the two sides' primary parameter
sets cannot disagree the way `NetlistComparer` would otherwise read them.

```json
{
  "category": "device.parameter_excluded",
  "severity": "warning",
  "description": "options.compare_parameters scoped device class 'NFET_01V8' to compare only ['W'] -- 'L' was excluded from this compare and is NOT verified; a 'match' does not confirm the two sides agree on it (see docs/cli/lvs.md, 'device.parameter_excluded')",
  "side": "both",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "NFET_01V8"},
  "property": null,
  "details": {"parameter": "L", "compared_parameters": ["W"]}
}
```

Notes on the semantics:

- **One entry per parameter the option *narrowed away*, not per parameter it
  merely left unnamed** (issue #2654). The option can only narrow, so naming
  one parameter necessarily disables every sibling the class declares — but a
  sibling the device class itself declares *secondary* (`is_primary ==
  false`: a resistor's `L`/`W`/`A`/`P`, a MOS class's `AS`/`AD`/`PS`/`PD`)
  was never part of any default compare either, so the option changed
  nothing about it and no entry is emitted for it. Only a parameter that was
  **primary — actually being compared — immediately before the option ran**
  gets one, which is why the example above (scoping `NFET_01V8` to `["W"]`)
  discloses `L` and says nothing about `AS`/`AD`/`PS`/`PD`. This matters most
  to the caller *adding* coverage: scoping a resistor to `["R", "L", "W"]` to
  verify its geometry used to answer with two `device.parameter_excluded`
  warnings for the derived `A`/`P` it had to drop along the way, blaming the
  caller's option for an exclusion that was KLayout's own class default.
  Those parameters are still disclosed — as `reason: "secondary"` in
  `device_parameter_coverage` and in the `device.geometry_not_compared`
  warning, the two disclosures that are accurate about them.
- **Deck-ignored parameters (issue #4312).** A PDK's own LVS deck can leave a
  parameter out of its compare for good (`ignore_parameter`); the extraction
  deck carries that as `ResistorDevice.ignored_parameters`, and `klt lvs`
  applies it by default, with no request option. gf180mcu's `efuse` ignores `R`,
  so `klt lvs` of the PDK's own `efuse.gds` against its shipped `efuse.cdl`
  (`rfuse in out efuse r=200`) reaches `match` whatever `r` says, and a
  `reference.form: "subckt-call"` schematic calling the PDK's `.subckt efuse in
  out pblow=0` pairs with the same class. The entry is the same category, with
  `details.source: "deck"` and a corresponding `reason: "deck"` in
  `device_parameter_coverage[].not_compared`. Naming the class
  in `options.compare_parameters` hands every parameter of it back to that
  option: `{"efuse": ["R"]}` compares the resistance, and no deck entry is
  emitted for it. A parameter an earlier hook already disclosed (the `subckt-call`
  placeholder `R`, `device.placeholder_value`) is not disclosed a second time.
- **Disabled is still disabled.** Losing its `device.parameter_excluded`
  entry does not put a secondary parameter back into the compare, or back in
  front of the report: it is disabled on both sides for the run exactly as
  before, so it still cannot produce a `device.property` error finding or
  veto an `options.parameter_tolerance` snap (issue #2462).
- **One entry per excluded parameter, not per device instance.** Unlike
  `device.parameter_tolerated` (one entry per snapped device *pair*), this is
  a request-side compare-scoping decision applied once per named class — the
  entry's `device` block names the class, not an instance pair (`layout`/
  `reference` are both `null`, matching `device.placeholder_value`'s own
  class-level disclosure shape), and `side` is always `"both"` since the
  parameter is disabled on both netlists' own class object.
- **It removes the parameter from the compare — it does not reconcile a
  value for it.** Unlike `reference.device_bulk`'s terminal reconciliation
  (which supplies a caller-asserted net for a missing terminal), this option
  does not compute or synthesize anything: the excluded parameter simply does
  not participate in `NetlistComparer.compare()` on either side, for the
  named class, at all. Teaching one side to state the missing parameter
  correctly — the narrower, per-case fix — is explicitly out of scope; this
  is the generic escape hatch for when that narrower fix is not available.
- **Typos are never a silent no-op.** A device-class name that resolves on
  **neither** netlist, or a parameter name not declared by that class on
  either side it does resolve on, is an application error (exit 1) naming the
  typo and what is actually available — the same "typo must be visible"
  discipline `hints.same_nets` and `options.combine_devices`'s array form
  already apply. A silently-ignored typo here would be worse than usual: it
  would look exactly like a device class whose every parameter happens to
  agree.
- **A class present on only one side is accepted**, scoped on that side
  alone — mirrors `options.combine_devices`'s own "present on just one side
  is not an error" rule (a layout-only parasitic flavour or a reference-only
  lumped model is legitimate).
- **The default is unchanged.** Omitting the option (or passing `null`) skips
  the mechanism entirely — every parameter every device class declares is
  compared exactly as before this option existed.
- **`"engine": "netgen"` raises** (application error, exit 1) rather than
  silently ignoring the option — the `netgen` engine has no equivalent
  per-parameter compare-scoping hook, the same boundary
  `options.parameter_tolerance`/`hints`/`reference.device_bulk` already draw.

#### Metre-scale device dimensions

`device.implausible_dimensions` identifies a device whose parsed width or
length reaches 100,000 µm (10 cm, above any reticle or die). Check the SPICE
units on the named instance. For example, an SG13 MoM capacitor with `W=40`
reads as 40 metres. Write `W=40U` for a 40 µm capacitor.

A reference-side entry also says where a 1e6x mis-scale usually comes from: a
suffixed literal is read as absolute SI, so `w=420000u` is 420000 µm and not
0.42 µm, and a library written for an ambient `scale=1.0u` needs its own
`.option scale` line in the reference (see "A declared `.option scale` is
honoured" above). The threshold was 1,000,000 µm (one metre) until issue
#9069: the smallest device dimension mis-scaled by 1e6 (0.13 µm → 130000 µm)
passed under it silently, as an ordinary topology mismatch.

The check runs on the input hierarchy before device combining or flattening.
Each affected device definition has one warning per side, with its circuit in
`details.circuit` and its oversized W/L values in `details.dimensions_um`.
The warning contributes to `mismatch_count` and `category_counts`. The
comparer determines the verdict and error count as usual.

#### `device.geometry_not_compared`: a resistor/capacitor/diode class's geometry took no part in the compare

The *warning* is deliberately resistor/capacitor/diode-only (issue #2461, reaffirmed in #5653; the diode added by issue #12000): a MOS class's `L`/`W` are primary and compared, so it would only add noise. MOS classes are reported in the `device_parameter_coverage` block alone, never as a warning — and since issue #11267 a MOS entry with `"secondary"` parameters carries that warning's prose itself, as `warning_absent_reason` (see "The same condition, machine-checkable" below).

Issue #2461, `"engine": "klayout"` only. KLayout's `DeviceClassResistor`
declares `R`, `L`, `W`, `A`, `P` and marks **only `R`** primary;
`DeviceClassCapacitor` declares `C`, `A`, `P` and marks **only `C`** primary.
`NetlistComparer` compares primary parameters, so for either class the drawn
device's *entire geometry* sits outside every default compare — a reference
resistor whose `W` is an order of magnitude off the layout's still reports
`status: "match"` with `error_count: 0`. This is correct behaviour for what
was checked; the problem this entry fixes is that nothing in the report used
to say so.

Issue #12000 adds the widest case, the diode: `DeviceClassDiode` declares
`A`, `P` and marks **neither** primary, so unlike a resistor or capacitor
there is no primary parameter at all and *nothing* about the device is
compared under the default scope, on every `reference.form`. A reference
card `D1 vsubs c dantenna A=1P P=6U` against a layout whose extracted
junction is `A=2P P=6U` used to report `status: "match"`, `error_count: 0`
and an empty `device_parameter_coverage`, with no finding about the diode
class anywhere. It now raises this entry like a resistor or capacitor does.
Every deck's diode classes (sg13g2's `dantenna`/`dpantenna`, gf180mcu's
`diode_nd2ps_06v0`/`diode_pd2nw_06v0`, sky130's) go through the same path.

It is a **disclosure, not a finding**: one `severity: "warning"`,
`side: "both"` entry per participating class per run (never per instance),
emitted for every `reference.form` — it is a property of the device class's
own parameter definitions, not of these two netlists.

```json
{
  "category": "device.geometry_not_compared",
  "severity": "warning",
  "description": "device class 'RES_XHIGH_PO' is a resistor class, whose ['A', 'L', 'P', 'W'] parameter(s) KLayout declares *secondary*: kdb.NetlistComparer compares primary parameters only, so none of them took part in this compare and each is NOT verified -- this resistor's geometry could differ between the two sides by any amount and this run would still report 'match'. The compared parameter(s) were ['R']. Name them in options.compare_parameters to compare them (see docs/cli/lvs.md, 'device.geometry_not_compared')",
  "side": "both",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "RES_XHIGH_PO"},
  "property": null,
  "details": {
    "device_kind": "resistor",
    "compared_parameters": ["R"],
    "not_compared_parameters": ["A", "L", "P", "W"],
    "layout_devices": 4,
    "reference_devices": 4
  }
}
```

Notes on the semantics:

- **It never changes `status`.** Always `severity: "warning"`, like every
  other disclosure in this family — a run whose only finding is this entry
  reports `status: "match"` with a nonzero `mismatch_count`.
- **Under `reference.form: "subckt-call"` it is the other half of
  `device.placeholder_value`.** There the primary `R`/`C` is *also* excluded
  (a literal `0` placeholder — see above), so **no** parameter of the class
  is compared at all and the two sides are paired on topology alone. The
  description says so explicitly in that case (`compared_parameters: []`),
  which is the gap the issue was filed from: a reader seeing only
  `device.placeholder_value` could reasonably conclude that the *value* had
  gone unchecked but the geometry had been compared.
- **A default diode has no enabled parameters.** Its warning names `A` and
  `P` and explains that every parameter is secondary in this comparison
  scope. This applies even when topology prevents any diode from matching.
  An excluded primary parameter on a resistor has its own
  `device.placeholder_value` or `device.parameter_excluded` finding.
- **Declared diode pairs use the layout's scope.** For
  `device_class_pairs: {"DA": "DB"}`, the reference `DB` row reports the
  parameters enabled on the layout diode `DA`. Layout diode classes declared
  against the same reference class form a group (`{"DA": "DB", "DC": "DB"}`
  is one group). KLayout applies **one** member's flags to the whole group and
  does not guarantee which one, even when that member is outside the selected
  top. So the group's rows list under `compared` only the parameters enabled
  on **all** of its layout classes. A name declared on both sides
  (`{"DA": "DB", "DB": "DA"}`) reaches two groups, and its row covers both.
  Where the configured scopes differ, the `not_compared` entry reads
  `reason: "varies_by_layout_class"`: the parameter is **not guaranteed to
  have been compared for any device of the group**. `by_layout_class`, for
  example `{"DA": "compared", "DC": "secondary"}`, is each class's configured
  scope. A `device.property` entry can still appear for such a parameter.
  The report includes every parameter declared by any layout class in the
  group. For example, if only `DC` declares a secondary `PERIM2`, every row
  lists `PERIM2` with `by_layout_class: {"DA": "not_declared", "DC": "secondary"}`.
  Group-wide comparison requires every member to declare the parameter
  and enable it in its comparison scope. Instance counts belong to the row's
  own class name. Check
  `counts.devices.matched` to see how many devices actually paired.
- **It reads the compare that is actually about to run, not the class's
  defaults.** `options.compare_parameters`' `enable_parameter()` flips
  `is_primary` in place, so a class scoped to include `W` reports `W` under
  `compared` and never claims it went uncompared.
- **It never duplicates another disclosure.** A parameter *narrowed away* by
  the layout deck or `options.compare_parameters` (`device.parameter_excluded`), or excluded by
  the `subckt-call` placeholder path (`device.placeholder_value`) is reported
  by *that* entry, and appears here only in the `device_parameter_coverage`
  block with the matching `reason`. A class-default-secondary parameter the
  same option disabled while scoping the class to a different subset gets no
  entry of its own (issue #2654 — the option did not take it out of
  anything), so it is reported *here*, like any other secondary parameter:
  scoping a resistor to `["R", "L", "W"]` leaves this warning naming the
  derived `A`/`P` it could not include, with `compared_parameters: ["R", "L",
  "W"]`.
- **Only resistors, capacitors and diodes.** A MOS class's `L`/`W` are primary and
  compared; its secondary `AS`/`AD`/`PS`/`PD` diffusion parameters are a much
  narrower gap, and disclosing them would put a warning on essentially every
  `klt lvs` run without telling a reader anything new about whether the
  device was *sized* correctly. A custom device class whose geometry
  parameters are primary (e.g. the MoM capacitor's `W`/`L`, see
  `extract.mom_capacitor_device_class`) is likewise not reported *as a
  warning* — its
  geometry really is compared. A bipolar (`AE` primary) or an inductor (`L`
  primary) is in the same position and is not reported. Since issue #11267
  the report says so itself, one level deeper: such a MOS entry carries
  `warning_absent_reason` in `device_parameter_coverage`, the prose this
  warning would have carried — see "The same condition, machine-checkable"
  below.
- **To actually compare the geometry**, name the parameters in
  `options.compare_parameters` for that class — e.g.
  `{"RES_XHIGH_PO": ["R", "L", "W"]}`. Both sides must state them for that to
  be meaningful; under `subckt-call` the reference's `R` is a placeholder, so
  scope to the geometry alone (`["L", "W"]`) rather than including `R`. The
  option can only narrow, so the derived `A`/`P` a hand-written reference's
  `R` cards do not carry are necessarily dropped on the way in — since issue
  #2654 that is disclosed as what it is (`reason: "secondary"`, named by this
  warning) instead of as two `device.parameter_excluded` entries blaming the
  caller's own option. For a diode the same option is the remedy for the
  whole class: `{"dantenna": ["A", "P"]}` compares the junction's area and
  perimeter and raises no warning for them, turning the issue #12000
  reproduction into a `device.property` error on `a`. A value-less plain
  `D` card (`D1 A K dantenna`) states `A=0`/`P=0`, so naming both against a
  reference that omits them will report a real zero-vs-nonzero difference —
  scope to what the reference actually states.

##### The same condition, machine-checkable: `device_parameter_coverage`

A `mismatches[]` warning is not gradeable — a downstream consumer had to
string-match a category inside an array of ordinary compare findings to ask
"was this class's sizing verified?", so in practice nothing asked. The
top-level **`device_parameter_coverage`** block (always present; `null` only
for `"engine": "netgen"`) answers it directly, built from the same
per-parameter determination as the warning, so the two cannot disagree about
a class they both cover — a MOS class appears in the block only, never as a
warning (see "Only resistors, capacitors and diodes" above) — the same
one-source-of-truth discipline `body_verification` (issue #1983) and
`power_connectivity` (issue #1952) already apply:

```json
"device_parameter_coverage": [
  {
    "class": "RES_XHIGH_PO",
    "device_kind": "resistor",
    "layout_devices": 4,
    "reference_devices": 4,
    "compared": [],
    "not_compared": [
      {"parameter": "R", "reason": "placeholder_value"},
      {"parameter": "L", "reason": "secondary"},
      {"parameter": "W", "reason": "secondary"},
      {"parameter": "A", "reason": "secondary"},
      {"parameter": "P", "reason": "secondary"}
    ]
  }
]
```

A consumer grading an `lvs` envelope as signoff evidence can assert
`compared` contains the dimensions it cares about — `all(c["compared"] for c
in report["device_parameter_coverage"])` rejects exactly the
`subckt-call`-placeholder shape above, where nothing about the device was
compared at all.

**A MOS entry says its own "not verified" (issue #11267).** A MOS class
gets no warning, so for it the block was the only place its secondary
parameters were named — one level deeper than where a reader scans, and
with nothing in the report saying why the MOS entry is treated differently
from the resistor's. An entry that has `"secondary"` parameters and no
warning therefore carries `warning_absent_reason`: the prose the warning
would have carried, built from the same `compared` list, so a class
`options.compare_parameters` narrowed is described as it *was* compared:

```json
"device_parameter_coverage": [
  {
    "class": "nfet",
    "device_kind": "mos",
    "layout_devices": 5,
    "reference_devices": 5,
    "compared": ["L", "W"],
    "not_compared": [
      {"parameter": "AS", "reason": "secondary"},
      {"parameter": "AD", "reason": "secondary"},
      {"parameter": "PS", "reason": "secondary"},
      {"parameter": "PD", "reason": "secondary"}
    ],
    "warning_absent_reason": "The ['AD', 'AS', 'PD', 'PS'] parameter(s) of this mos class are *secondary* -- KLayout declares them non-primary and kdb.NetlistComparer compares primary parameters only -- so none of them took part in this compare and each is NOT verified: they could differ between the two sides by any amount and this run would still report 'match'. No device.geometry_not_compared entry is raised for them. That warning is reserved for resistor, capacitor and diode classes, whose whole geometry sits outside a default compare; a MOS class's L/W are primary and compared by default, so a warning here would land on essentially every klt lvs run. The compared parameter(s) in this run were ['L', 'W']. Only this block names these secondary parameters: mismatches[] and category_counts carry nothing about them, so a gate that must reject an unverified parameter has to read not_compared (see docs/cli/lvs.md, 'device.geometry_not_compared')."
  }
]
```

- With `options.compare_parameters: {"nfet": ["W"]}` the same entry reads
  `compared: ["W"]`, `L` as `"compare_parameters"`, and the text closes with
  `The compared parameter(s) in this run were ['W'].` — it never claims `L`
  took part. With an empty scope it says `No parameter of this class was
  compared in this run.`
- The field is absent from a resistor/capacitor/diode entry (it carries the
  warning itself) and from a MOS entry with no `"secondary"` parameter — all
  six named in `options.compare_parameters` leaves `not_compared: []` and
  nothing to explain.
- The text does not offer the warning's remedy. Naming `AS`/`AD`/`PS`/`PD`
  in `options.compare_parameters` does compare them, but under
  `reference.form: "subckt-call"` the conversion never carries a MOS card's
  `ad`/`as`/`pd`/`ps` ("Conversion (opt-in)" above; they are
  `reference_parameter_coverage[].ignored`), so the compare runs against a
  reference that does not state them and cannot verify them against the
  schematic's cards.
- `status`, `mismatch_count`, `error_count`, `category_counts` and
  `category_error_counts` are unchanged: the field is prose on an entry that
  already existed, not a finding.

**Gating on "what was not verified".** The limit of this shape is
deliberate: a gate that reads only `mismatches[]` or `category_counts` sees
a resistor's `L`/`W`/`A`/`P` and a diode's `A`/`P` (the warning names them)
but never a MOS
class's `AS`/`AD`/`PS`/`PD`, on this or any earlier version. Such a gate
must read `device_parameter_coverage[].not_compared` — for example
`[p for c in report["device_parameter_coverage"] for p in c["not_compared"]
if p["reason"] in ("secondary", "varies_by_layout_class")]` names every
unverified secondary parameter of every kind. Keep the second reason: a diode
parameter that grouped layout classes scope differently is reported only under
it, whatever its `by_layout_class` values say.

#### `device.body_unverified`: MOS body terminals compared against a deck-synthesized net

The curated extraction decks can give some MOS body terminals a net that does
not come from any drawn/derived tap or well-label geometry
(`docs/cli/extract.md` → "Coverage"). On **sky130**, `tap.drawing` does
double duty: a shape drawn outside every `nwell` is a genuine, drawable
P-substrate tie, so a layout that draws one and contacts it up to a named
net gives the NMOS body terminal (and the identically-modelled
`bulk_to_substrate` resistor bulk and collector-less bipolar collector) a
real net (issue #490) — only a layout with **no** such ring falls back to
the deck's global substrate net (`connect_global`, e.g. `vsubs`).
**gf180mcu** has no distinct drawn tap layer at all (`Comp` is shared with
ordinary transistor active), but (issue #1084) declares `tap_nplus`/
`tap_pplus` so `klt extract` can *derive* an equivalent tap region from a
drawn `Nplus`/`Pplus`-over-`Comp` tie — a layout that draws one gets the
same real-net resolution as sky130's drawn tap; a layout that draws neither
still lands its NMOS/PMOS bodies on an anonymous, deck-synthesized net
unconditionally, exactly as before #1084. **sg13g2** derives its ties the
same way from `nSD`/`pSD` over `Activ` and — since issue #2591 — also
accepts the upstream IHP convention of an *unimplanted* `Activ` well tie
inside `NWell` (`ExtractionDeck.tap_nplus_complement`), so a layout drawn
to the foundry deck's own convention no longer reports
`device.body_unverified` for its tied PMOS bodies. Comparing a synthesized net
against a schematic reference's real ground/rail net still produces a
genuine `NetlistComparer` finding if they disagree, but a *clean* compare on
that dimension does not mean the well/substrate tie was actually verified
against the schematic — it means both sides were forced onto the same
synthetic net.

`klt lvs` surfaces this as one or two `severity: "warning"` entries
(`category: "device.body_unverified"`, `side: "layout"`) whenever
`layout.file` + `layout.deck` (inline extraction) is used — never for the
pre-extracted `layout.netlist` form given without `layout.deck`, since no
deck (and therefore no known synthetic-net behaviour) is involved there:

- An NMOS entry fires when the layout has one or more NMOS devices whose
  body terminal **still** resolved to the deck's synthesized `substrate_net`
  (`device.class` is the deck's `nfet_class`, e.g. `"nfet"`) — a device whose
  body terminal resolved to a real, drawn- or derived-tap net (only where a
  layout actually draws one) is not counted.
- A PMOS entry fires when the layout has one or more PMOS devices
  (`device.class` is the deck's `pfet_class`, e.g. `"pfet"`) whose body
  terminal landed on an **anonymous, KLayout-synthesized net** — the `"$<n>"`
  placeholder `Net.expanded_name()` returns for a net no label reached — or
  on no net at all. A device whose body resolved to a real, named net from a
  drawn `tap`/`well_label` or a derived `tap_nplus`/`tap_pplus` tie is not
  counted.

  This arm used to be **deck-structural** (issue #2048 corrected it): it
  fired only when the deck declared no tap mechanism at all
  (`ExtractionDeck.tap`/`tap_nplus`/`tap_pplus` all `None`; gf180mcu before
  issue #1084), which treated *declaring* a mechanism as proof that every
  PMOS in every layout used it. It is not — a gf180mcu layout that draws no
  well tie still leaves each PMOS body on an anonymous net with no DC bias
  path, and `klt extract`/`klt pex` have always reported exactly that case
  (`unbiased_pmos_body_nets[]`, `body_bias.status: "unbiased"`; issue #555).
  The two commands now agree on the same layout. sky130 still emits no PMOS
  entry on an ordinary standard cell, but because its `well_label` (64/5)
  demonstrably names every PMOS body (e.g. `VPB`), not because the deck
  declares a mechanism.

A body counts as "resolved" only when it lands on a **named** net. The check
sees the extracted netlist, not tap geometry, so it cannot tell a layout with
no tap drawn from one whose drawn, contacted tap ties to a supply conductor
that carries no name label — both leave the body on the synthesized /
anonymous net. The warning text therefore names both causes; if taps are
already drawn, labeling the tap-connected conductor (e.g. `VSS`/`VDD` text on
the label layer of the metal the taps connect to) resolves it and flips
`body_verification` to `verified`.

Both entries reflect real device-level extraction outcomes (per-device for
NMOS since #490, for PMOS since #2048 — a property of what the layout
actually drew, not of which deck ran extraction, nor of any individual
device pairing or `hints`), always `severity: "warning"`, and never change
`status` or break `mismatch_count`'s error semantics — they only make it
visible, in-band, that this dimension of the compare was not fully verified
against the schematic.

##### The same condition, machine-checkable: `body_verification` (issue #1983)

A `mismatches[]` warning is not *gradeable*. Answering "were this layout's
device bodies verifiably tied?" from a committed report meant string-matching
a `category` inside an array whose other entries are ordinary compare
findings — so in practice nothing downstream asked, and a record carrying
the warning was indistinguishable, at every consumer that reads only
`status`, from one that did not.

The top-level **`body_verification`** block (always present) states it as a
field:

```json
"body_verification": {
  "status": "unverified",
  "reason": null,
  "device_classes": ["nfet"],
  "device_count": 2,
  "inspected_count": 4,
  "findings": [{"class": "nfet", "device_count": 2}],
  "finding_count": 1
}
```

| Field | Type | Meaning |
|---|---|---|
| `status` | string | `"verified"` — a deck was given, at least one MOS device was eligible for the check, and every inspected MOS body terminal under the layout's selected top circuit resolved to a real drawn/derived net (`inspected_count` states how many were examined, so a `"verified"` is self-evidencing rather than inferred from the absence of findings). `"unverified"` — at least one inspected terminal did not (the `device.body_unverified` condition above). `"unchecked"` — this run verified nothing about the bodies: either no `request.layout.deck` was given (the pre-extracted `request.layout.netlist` form, so nothing establishes this layout's tap convention), or neither the layout's selected top circuit nor any subcircuit it instantiates holds a MOS device eligible for the check (issue #5749 — e.g. a passives-only layout, or a `compare_mos_flavour` run whose flavoured classes are the only ones present is now inspected rather than skipped, so this arm fires mainly for genuinely device-less layouts); the `reason` names which. |
| `reason` | string \| `null` | Why the question could not be answered, for `status: "unchecked"`; `null` otherwise. |
| `device_classes` | array\<string\> | The extracted device-class names with unverified bodies (e.g. `["nfet"]`, a flavoured class such as `"nfet__nvt"` when `options.compare_mos_flavour` is on), sorted. Empty for `"verified"`/`"unchecked"`. |
| `device_count` | integer | Total unverified device count across those classes, one per device placement (see below). `0` for `"verified"`/`"unchecked"`. |
| `inspected_count` | integer | Issue #5749. How many MOS device placements the body check actually examined, across all eligible classes (generic and flavoured). Present in every branch — `0` for `"unchecked"` — so `"verified"` states its own coverage instead of a consumer inferring it from the absence of findings. |
| `findings` | array\<object\> | One `{"class", "device_count"}` entry per affected device class, class-sorted. |
| `finding_count` | integer | `len(findings)`. |

It is rendered from the *same* determination as the `device.body_unverified`
warnings above, so the two can never disagree.

**Which devices are counted (issue #12083).** The selected top circuit's own
devices and the devices of every subcircuit it instantiates, at any depth, in
the layout netlist as prepared for the compare. A device is counted once per
*placement*: a cell holding two MOS devices and instantiated three times
contributes six. A circuit definition the top does not reach contributes
nothing. Each placement's body is judged by the net it reaches after following
pins up the hierarchy, so a leaf net wired to the parent's substrate global is
the substrate global, whatever the leaf calls it. A net that never leaves its
subcircuit is judged by its own label. The tallies therefore match what
`options.flatten_layout` gives when both modes retain the same devices and body
connectivity. These counts are independent of `counts.devices`, which stays a
count of the top circuit's own devices.

**It also agrees with `klt pex`'s `body_bias` block** (issue #2048). Both
now apply the same per-device test to the same layout — a PMOS body on an
anonymous, KLayout-synthesized net — so a floating well tie that shows up as
`body_bias.status: "unbiased"` on the post-layout artifact
([`pex.md`](pex.md)) can no longer be reported as
`body_verification.status: "verified"` here. The two spell the same
anonymous net differently (`klt extract`/`klt pex` report the
backslash-escaped `\$<n>` that matches the written netlist's node spelling,
issue #1162; `klt lvs` works from KLayout's raw in-memory `$<n>`), but they
describe the same devices.

**`"unchecked"` never means "verified".** Before this block existed, the
*absence* of a `device.body_unverified` warning meant "checked and clean" on
an inline extraction and "not checked at all" on a pre-extracted netlist,
and nothing in the report told those apart. Issue #5749 closed the second
way the same ambiguity arose *within* the inline-extraction form itself: the
determination counted only the devices that **failed**, so a run in which
zero devices were eligible (no MOS device extracted at all, or — before the
same issue — every flavoured device under `options.compare_mos_flavour: true`,
which the check then did not see) rendered byte-identically to a genuine
`"verified"`: `status: "verified"`, `device_count: 0`. Zero eligible devices
now reads `"unchecked"` with a `reason`, and `inspected_count` makes a
`"verified"` self-evidencing in every branch.

**This changes no verdict.** `status`, `error_count` and
`category_error_counts` are exactly what they were — a layout with
unverified bodies still reports `status: "match"` when the compare
matched, and the warnings are still `severity: "warning"`, so the block
does not feed grading. But the warning is now emitted for flavoured
classes it previously skipped: on a `compare_mos_flavour: true` run over
a layout with untied flavoured bodies, `mismatch_count` increases by one
per newly-seen class and `category_counts` gains a
`device.body_unverified` key. `klt signoff` surfaces
`body_verification.status` on an `lvs` check (`detail.body_verification_
status`) but does not grade on it; see [`signoff.md`](signoff.md) and
[`../design-evidence-tiers.md`](../design-evidence-tiers.md) item 7 for why
disclosure rather than hard-fail, and for the downstream consequence an
untied body has for a post-layout `klt pex` citation.

#### `device.combine_incomplete`: `options.combine_devices` could not fully combine a partial-match device group

Only possible when `options.combine_devices: true` (issue #466). KLayout's
own `klayout.db.Netlist.combine_devices()` can raise an unhandled internal-
consistency `RuntimeError` on a *partial-match* device group: N real
(matching-relevant) instances plus M dummy instances that all share two of
three terminals (e.g. a bipolar device's base and collector, tied to a
matched array's common well and substrate), but only the N real instances
additionally share the third (e.g. an emitter bussed to one signal net) —
each of the M dummy instances has its own, mutually distinct, third
terminal. That is a `klayout.db` behavior this command merely surfaces, not
a defect in `klt lvs` itself.

`klt lvs` catches this specific error per netlist (narrowly — only a
`RuntimeError` carrying KLayout's own `"...in Netlist.combine_devices"`
marker text; any other `RuntimeError` still propagates as an application
error) instead of letting it abort the whole run: whatever `combine_devices()`
had already merged before hitting the error stays merged, the rest of that
netlist's devices are left as individual devices (the same state they would
be in with `options.combine_devices: false`), and a `severity: "warning"`,
`side: "layout"` or `side: "reference"` entry is added recording that combine
did not fully apply on that side. The entry itself is always a `"warning"` and
never contributes to `error_count` — but see "Symmetric degrade" below for
what its *presence* does to `status`.

**Identifiers (issue #1370).** The entry carries the failing attempt's own
machine-readable identifiers, not just prose:

| Field | Value |
| --- | --- |
| `circuit` | `{"<side>": "<circuit name>", "<other side>": null}` — the circuit KLayout named in its own error text. |
| `device` | `{"<side>": "<device name>", "<other side>": null, "class": "<device-class name>"}` when KLayout printed a device name *and* that device is still resolvable in the named circuit. KLayout frequently reports an **empty** device name (the device is mid-removal when the invariant trips), in which case the instance name is unrecoverable but the class often is not: when exactly one device class present in that circuit declares a terminal with the reported name, the entry reports `{"<side>": null, "<other side>": null, "class": "<that class>"}`. When even that is ambiguous, `device` stays `null` — never guessed. |
| `net` | `{"<side>": "<net name>", "<other side>": null}` — the net wired to the reported terminal of the named device. `null` when the device itself could not be resolved. |
| `details` | `{"terminal": "<terminal name>", "klayout_error": "<KLayout's raw message>"}` — the terminal KLayout said was still connected, plus the unparsed original for anything this table does not structure. |

**Symmetric degrade and `status: "inconclusive"` (issue #1370).** When the
retry budget below is exhausted on a side, that side is left partially folded
while the other may be fully folded — comparing those two directly is not an
apples-to-apples comparison, and every resulting `device.property` /
`device.unmatched` finding is cascade rather than a real design difference (the
failure mode issue #1370 was filed against: 362 mismatches against a reference
that had not changed). So `klt lvs` rolls **both** netlists back to snapshots
taken before any combining ran, and compares those instead — the exact state
`options.combine_devices: false` would have produced on both sides, including
`counts.nets.*` (the post-combine interior-net purge is skipped too, since
nothing was folded). This covers the asymmetric case as well: if the layout
combined cleanly and the reference did not, the layout's fold is rolled back
too.

Because the compare the caller asked for never ran, an engine verdict of
`"mismatch"` on that degraded compare is reported as `status: "inconclusive"`
(exit `4`) rather than as a design mismatch — a folded layout compared
uncombined against a lumped reference differs *by construction*, so that
verdict says nothing about the design. A `"match"` is deliberately **not**
downgraded: an uncombined compare that still matched is strictly stronger
evidence than a combined one would have been (the fold turned out to be
unnecessary), and this command never re-derives a verdict the engine did not
reach. Either way the `device.combine_incomplete` warning stays in
`mismatches[]`, so a caller can always see that combining did not apply.

A caller who hits this repeatedly on the same design should reach for the
array form of `options.combine_devices` (see its field-table row above) to
scope combining away from the device class whose partial-match group trips the
error.

**Run-to-run nondeterminism (issue #1185):** whether this error fires at all
is not a property of the layout GDS + reference netlist content — the exact
same byte-identical input pair can combine cleanly on one `klt lvs`
invocation and hit this error on the next. The root cause is internal to
KLayout's C++ implementation: `combine_devices()` groups combination
candidates in a `std::map` keyed on each net's raw process heap address
(not on anything about the netlist's content), and repeats its parallel/
serial combination passes to a fixed point in an order that is not provably
confluent — so a process-to-process difference in heap layout (e.g. ASLR)
can walk a partial-match device group in a different order and land on a
different outcome. Neither that ordering nor the underlying merge
primitives are exposed to, or overridable from, Python, so `klt lvs` cannot
force this to be deterministic. What it does instead: `_combine_devices_
safely` retries the combine, per side, against up to
`options.combine_devices_max_attempts` (issue #1412, default `25`) independent
`klayout.db.Netlist.dup()` copies of the not-yet-combined netlist before
giving up and reporting `device.combine_incomplete` — each retry is a fresh,
uncorrelated sample of KLayout's internal ordering. No attempt count makes
the outcome certain, and the default is not a derived rate: `25` is the value
that combined on 6 of 6 fresh-process runs of one reported ~3,600-device
block on which the former default of `5` exhausted on 6 of 9 runs
(issue #8977) — one input, so it is not a predictor for another design (see
the exhaustion-rate note below). This does not make a
`status: "match"` result on a `combine_devices`-eligible design provably
deterministic — it cannot be, for the reason above — but it cuts the
caller-visible flake rate enough that a single committed LVS report is once
again a practical signoff artifact. A `device.combine_incomplete` entry's
`description` field discloses the number of attempts that were made
(`"...after 25 attempts against independent netlist copies (issue #1185)..."`)
and, when more than one was tried, closes by naming the remedy:
`"Raise options.combine_devices_max_attempts (was 25) and re-run ..."`.

**Cross-class folds (issues #3019, #9451).** The same entry is also emitted when
`Netlist.combine_devices()` returns *normally* but has folded the devices of
one device class into another class's survivor — seen with two capacitor
classes in parallel on one net pair (sky130's stacked `sky130_fd_pr__model__cap_mim`
over `..._cap_mim_m4`), where one class showed `layout_devices: 0` after
combining under `layout.file` while `layout.netlist` of the same extraction
matched. KLayout runs one combination pass per device class of the netlist and
selects each pass's devices by an internal id (`DeviceClass.id()`) that copied
classes (the extractor's, and every `Netlist.dup()` clone) carry uninitialised,
so whether two classes share one — and one pass then folds the other's devices
with its own combiner — depends on heap state. A class without devices is as
much a candidate as a populated one: on the gf180mcu Schottky fixture the
empty `nfet` class's MOS combiner folded four parallel `sc_diode` devices to
`A=12.4, P=164.96` on about one run in ten, which `klt lvs` then reported as
a `device.property` mismatch (#9451). Before every combine, on the netlist
that call runs against, `klt lvs` therefore switches off the combination
passes of the classes without devices and rebuilds all but one of the device
classes that carry devices and share an id on freshly constructed classes
that take over the original's own state (terminals and parameters added to
it, its combiner and combination switches),
and it checks the combined result for a class that vanished
from nets another class still occupies. A rebuilt class's emptied original is
renamed `<class>__renewed` and stays in the netlist (KLayout refuses to
remove a class from a copied netlist); it has no devices and is not reported.
A series fold can empty the folded
class's own nets, leaving no such signature (issue #9223: on a retry copy an
inductor was folded through a series capacitor, and the result was adopted as
a clean combine), so each attempt's devices-per-class totals are also compared
before and after the combine — every surviving device plus one per device it
absorbed, which a same-class series or parallel fold always conserves. A
circuit whose totals moved is treated the same way: the attempt is discarded
and resampled. If every attempt still folds, the side is reported here (the
`description` names the folded class, or the circuit and the before/after
counts) rather than compared. An exchange between two classes that keeps
every total unchanged is not detected. No JSON field changes.

**Exhaustion rate scales with netlist size and shape — no retry budget
generalizes (issues #1412, #8977).** A compound-probability figure for a
retry budget can only come from a single fixture: the former default of 5
was justified from one multi-finger NMOS device (~200 gate fingers), one
device class. A caller re-running the shipped mitigation 7
times against an *identical* ~8,600-device, 8-device-class merged netlist
(no code/manifest change between runs — layout composed from several
independently-authored sub-blocks plus a PDK-shipped pad-ring library with
many structurally-interchangeable ESD/protection device instances) reported
`device.combine_incomplete` firing in 2 of 7 runs (~29%) at what was then
the default, `combine_devices_max_attempts: 5` — nowhere near what the
small-fixture derivation would predict even generously extrapolated.
The 7 runs also did
not converge on one outcome: 4 landed on one reproducible `mismatch_count`, 2
landed on a second, and a 7th matched neither cluster. This is a **reported
observation from a caller's own design**, not a measurement this repository's
own test fixtures reproduce — it has not been independently re-measured
here, and is documented as reported rather than verified. A second caller
(issue #8977) reported the same shape on a flat ~3,600-device block, where
6 of 9 fresh-process runs at the default of `5` ended
`status: "inconclusive"` with `device.combine_incomplete` and the outcome
followed the process rather than the input — over otherwise identical runs it
flipped with the extension of the `-o` report path (`.json.gz`: 25 of 25
combined; `.json`: 3 of 9). With `combine_devices_max_attempts: 25` the same
`.json` path combined on 6 of 6 runs; 0.9.2, at `5`, had combined on 3 of 3.
That report is the whole basis of the current default; like the first, it is
one design and a handful of runs, documented as reported rather than
reproduced here. Two candidate
explanations, not distinguished by that observation alone: a design with
more/larger partial-match device groups (e.g. many structurally-identical
pad-ring cells) may have a materially higher single-attempt failure rate than
the ~20% the former default of 5 was tuned against, so a fixed retry count
leaves a much higher compound failure probability for that class of design
than that rate implies; or repeated `Netlist.dup()` calls made in the
same process may be less independent samples of the heap-address-dependent
ordering than the derivation assumed (e.g. allocator arena reuse across
same-shaped allocations) — neither is confirmed. **Practical guidance:**
there is no retry-budget value this document can recommend generically —
the exhaustion rate is netlist-size/shape-dependent, and a budget that
sufficed on one design (the small fixture behind 5, the ~3,600-device block
behind 25) is not a reliable predictor for a large,
multi-class, structurally-repetitive design. A caller building an automated
gate around a large/complex netlist whose runs still end
`device.combine_incomplete` at the default should raise
`options.combine_devices_max_attempts` and expect to tune it empirically
against their own design rather than trust any single value — the warning's
`description` names the option and the budget that was spent — and should
treat a `status: "inconclusive"` result as requiring
investigation (or a re-run) rather than as a rare, safely-ignorable edge
case.

**Every `category_counts` key can be volatile under `options.combine_devices`,
not only `device.unmatched` (issue #1412).** The same 7-run comparison found
every `category_counts` key varying across runs, not just the
`device.unmatched`/`device.property` cascade `device.combine_incomplete`'s
own "Symmetric degrade" section above calls out. A caller building an
automated `klt lvs` gate around a large/complex netlist with
`options.combine_devices: true` should treat **every** `category_counts`
entry as potentially volatile run-to-run, not only the categories this
document happens to call out by name elsewhere — gate on `status` (and, for a
`status: "inconclusive"` result, on the presence of `device.combine_incomplete`
in `mismatches[]`), not on an exact `category_counts`/`mismatch_count` value
matching a previously-committed report.

#### `device.combine_parameter_corrected`: `options.combine_devices` produced a combined device with wrong parameters and they were corrected

Only possible when `options.combine_devices: true` (issues #1497, #2374). This
is a **distinct failure mode** from `device.combine_incomplete` above: that
category covers KLayout's own `Netlist.combine_devices()` raising an
unhandled `RuntimeError` on a partial-match device group (issue #466/#1185) —
an exception `klt lvs` can catch and retry against. This category covers the
opposite shape: `combine_devices()` returns **normally** and the device
topology folds correctly (exactly one device remains per parallel group, with
the expected terminal connectivity), but the surviving device's *parameters*
are inconsistent with the group it absorbed. No exception is raised, so the
existing `device.combine_incomplete` retry mitigation
(`options.combine_devices_max_attempts`) has no signal to act on: the call
simply "succeeds" with wrong numbers.

Two shapes have been reported:

- **Capacitor `C` (issue #1497)** — the group's secondary `A` (area) and `P`
  (perimeter) parameters are correctly summed, but the primary `C`
  (capacitance) parameter is sometimes left at a single pre-combine
  instance's own value instead of the group's summed total.
- **Bipolar array inversion (issue #2374)** — a parallel
  `DeviceClassBJT3Transistor`/`DeviceClassBJT4Transistor` array's whole
  accumulation comes back *inverted*: `AE` and `NE` (which the correct fold
  sums across the array) left at a single instance's value, and `AB`/`PB`/
  `AC`/`PC` (which the correct fold leaves at the array's shared value,
  because they describe the base and collector regions the instances have in
  common) summed instead. The device *count* is correct either way, so
  `counts.devices` looks right and only `device.property` findings expose it
  — which is exactly what made it a false `status: "mismatch"` rather than a
  visible failure.

Both are caught by the same **post-combine parameter-conservation check**.
Every group of parallel devices sharing one (circuit, device class,
terminal-connectivity) identity has a known post-combine parameter set given
only its pre-combine members: a *summed* parameter (a capacitor's `C`; a
bipolar's `AE`/`PE`/`NE`) is a total `combine_devices()` can only redistribute
across fewer surviving devices, never change, and a *preserved* parameter (a
bipolar's `AB`/`PB`/`AC`/`PC`) stays at the group's single shared value. `klt
lvs` checks those invariants directly: it snapshots each side's netlist before
`combine_devices()` runs (the same snapshot issue #1370's symmetric degrade
already takes), and after a successful combine compares every resulting
device's governed parameters against its own pre-combine group. Wherever they
disagree beyond floating-point tolerance, `klt lvs` overwrites the parameter
**in place** with the group's correct value and records one
`severity: "warning"` `device.combine_parameter_corrected` entry per affected
side, naming every corrected `(device, parameter)` pair and its before/after
values — so a caller relying on the combined value can see that a correction
happened rather than silently trusting a value KLayout itself got wrong.

The check is deliberately narrow in two directions. It covers only device
classes whose every combination is a parallel fold with a known accumulation
rule — capacitors and bipolars; MOS transistors (which also fold in *series*,
producing a surviving device with connectivity no pre-combine group shares)
and resistors (whose parallel combination is `1/R = 1/R1 + 1/R2`, not a sum)
are never inspected. And within those classes it only asserts against a group
that actually folded to a **single** surviving device: a group left uncombined
— e.g. because a list-valued `options.combine_devices` restricted combining
away from its class — keeps every member under the same key, and asserting a
group *total* against each member individually would corrupt correct values
rather than repair wrong ones. A preserved parameter whose pre-combine group
members do not all agree on one value is likewise skipped: nothing is known
about the folded device's value for it.

This never changes `status`: the value is corrected before comparison
proceeds, so a run whose only finding is this entry still reports
`status: "match"` with a nonzero `mismatch_count`, exactly like
`device.bulk_reconciled`, `device.parameter_tolerated`, and
`topology.flattened` above. It also never triggers the `device.combine_
incomplete` symmetric-degrade rollback (issue #1370): that check runs, and
`status: "inconclusive"` is decided, before this correction pass — a
correction is a successful combine that needed a follow-up fix, not a failed
one.

**Reproducing the underlying KLayout behavior is not required for this
mitigation to apply.** The invariant check above is unconditional — it runs
on every `options.combine_devices: true` request with capacitor or bipolar
devices,
correcting a mismatch whenever KLayout's own combine produces one, regardless
of whether the specific failure shape can be forced on demand. In practice it
was observed reliably (10/10 repeat calls) against one real ~1000-device/
~20-group `DeviceExtractorCapacitor`-produced netlist, but neither that
report's own reduction attempt nor this project's own investigation could
force it from a from-scratch synthetic netlist built directly via the
`klayout.db` device/circuit API at a comparable scale — consistent with
`options.combine_devices_max_attempts`'s documented root cause for
`device.combine_incomplete` above (KLayout's internal grouping keyed on raw,
process-heap-address-dependent `db::Net*` pointer values, not on netlist
content, and therefore not reliably reproducible from a fresh Python
process). A caller should not read the absence of a live reproduction as
evidence the underlying KLayout behavior does not exist — only this
mitigation's own presence protects against it either way.

**The `dup()`-copy exposure behind the #2374 shape, and why it is no longer on
the common path.** Issue #2374 measured the bipolar inversion on ~24% of
`Netlist.dup()` copies of one array and on 0/1000 combines run against the
netlist itself — consistent with the same heap-address-ordered candidate
grouping documented for `device.combine_incomplete` above: a freshly allocated
copy walks its nets in an order unrelated to the order they were built in.
Because issue #1185's retry mitigation originally ran its *first* attempt
against a copy, the exposed ordering had become the normal one, and a
`combine_devices: true` request could report `status: "match"` on ~76% of runs
and a false `status: "mismatch"` (a dozen `device.property` findings) on the
rest, against byte-identical inputs. Since issue #2374 the adopted combine
runs against the netlist itself and only the retries — reached solely when
that first attempt raised the `RuntimeError` above — resample against
independent copies of a pre-combine snapshot. The conservation check applies
to every successful combine either way, so a retry-path result is covered too.
`options.combine_devices_max_attempts: 1` (which disables retrying altogether)
is therefore no longer needed as a workaround for this shape.

#### `device.series_fold_offset_absorbed`: a series fold charged `fixed_offset_ohm` once for N drawn primitives

Only possible when `options.combine_devices` is on **and** a `layout.deck` is
supplied (issue #3017), and not emitted when `options.apply_resistor_fixed_offset`
is `false` (issue #9923: no correction ran, so no head term was charged). `klt
lvs` charges a deck resistor row's `fixed_offset_ohm` head/end term once per
post-combine device (issue #559), where a term is `fixed_offset_ohm +
end_term_ohm_um / W` (the width-normalized part, issue #3049, is included).
The warning reports the folded device's final layout resistance. Let `S` be the
sum of the primitive resistances as written. The correction first multiplies
`S` by `W / (W + width_offset_um)` using the folded device's width, then adds
one head term. The multiplier is 1 when the deck has no width offset, `W` is
missing or zero, or the effective width is zero.

- With **deferred extraction** (`klt extract --defer-resistor-fixed-offset`),
  `S` contains the body resistances. The correction charges one head term for
  the folded device. A uniform-width chain of N separately contacted
  primitives would carry N head terms.
- With **default extraction**, the width and head corrections are already in
  each written resistance. The post-fold width factor applies to their entire
  sum, including the embedded head terms. For two 1 µm-wide sg13g2 `rsil`
  cards totalling 1998.198 Ω, the layout resistance becomes
  `1998.198 / 1.01 + 9 ≈ 1987.414 Ω`. Setting
  `options.apply_resistor_fixed_offset` to `false` compares 1998.198 Ω.

The report cannot infer which extraction produced the written values. It emits
one warning per folded layout device.

| `details` key | Meaning |
|---|---|
| `circuit`, `device`, `class` | The surviving device. |
| `folded_primitives` | N, the number of series primitives folded into it. |
| `fixed_offset_ohm` | The deck row's constant offset, charged once. |
| `end_term_ohm` | `end_term_ohm_um / W` for the folded device, charged once (`0` when the row has none). |
| `absorbed_offset_ohm` | `(N-1) * (fixed_offset_ohm + end_term_ohm)`: additional head resistance for N separately contacted primitives at the folded width, relative to charging one head. This quantity counts head terms only. The width factor applies separately to the folded resistance. |
| `fraction_of_r` | `absorbed_offset_ohm` divided by the folded device's final `R`. |

N comes from the fold lineage that also fills `details.constituents` (issue
#9208): the primitives KLayout folded into the survivor, reported only for a
fold the lineage verified (issue #12456). The lineage tells nets apart by
position, not by name, so a labelled cell placed several times is reported
once per chain. Only a **pure series chain** is reported: every fold in the
survivor's group joined two primitives end to end. One entry is emitted per
chain, so two chains in one circuit give two entries. That includes a chain
whose two end nets are also joined by another resistor or chain of the class
on a different bulk net: KLayout folds only resistors that share a bulk net,
so each chain keeps its own N. No entry is emitted, rather than a guessed
one, when:

- nothing folded in series: a single primitive, `combine_devices` off or
  given as a list that leaves the class out, or a combine that was rolled
  back (`device.combine_incomplete`);
- no head term was charged: no `layout.deck`, a deck row with neither
  `fixed_offset_ohm` nor `end_term_ohm_um`, or
  `options.apply_resistor_fixed_offset: false`;
- the survivor is not a pure series chain: KLayout also folded a parallel
  primitive into it, or a second chain between the same two end nets on the
  same bulk net. The survivor then stands for a series-parallel group, and no
  single N describes its head terms;
- the lineage could not verify the circuit's folds (see "How the membership is
  established" under `details.constituents`). This one is not a statement that
  nothing folded: every series fold in that circuit goes unreported. The one
  known cause is two devices of one class and one name in the same circuit.
  Nets that share a name do not cause it.

Covers `options.combine_devices` only, not
`options.combine_devices_per_circuit`.

#### `device.parallel_fold_offset_absorbed`: a parallel fold applied `width_offset_um` once at the combined width

`severity: "warning"`, `side: "layout"` (issue #12413). Only possible when
`options.combine_devices` is on (`true`, or a list that names the resistor's
class) **and** a `layout.deck` is supplied, and not emitted when
`options.apply_resistor_fixed_offset` is `false` (no correction ran). The
warning changes nothing about the compare: the compared values, `status`, the
exit code, `error_count` and `category_error_counts` are what they were
without it. It is counted in `mismatch_count` and `category_counts`.

`combine_devices()` folds N identical parallel resistors of width `w` into one
device of width `N·w` and resistance `R_unit / N`. `klt lvs` then applies the
deck row's correction once to that device (issue #559), so the row's signed
`width_offset_um` is applied at the combined width. All resistances are in
ohms and all widths in micrometres:

```text
R_layout     = (R_unit / N) · N·w / (N·w + width_offset_um)
               + end_term_ohm_um / (N·w) + fixed_offset_ohm
R_unit_model = [R_unit · w / (w + width_offset_um)
               + end_term_ohm_um / w + fixed_offset_ohm] / N
```

`R_layout` is what the compare uses. `R_unit_model` is the same correction
applied to each primitive at its own width, with the N results combined in
parallel. The end term is equal in the two. The body term is not, and a
nonzero `fixed_offset_ohm` is added once by the fold and contributes
`fixed_offset_ohm / N` in the unit model. A one-element reference closes
against `R_layout` only, so without the warning a `match` says nothing about
`R_unit_model`, and a reference that states `R_unit_model` reports a
`device.property` error on `r` with no explanation.

For sg13g2 units of `L = 10 µm`, `w = 2 µm` written body-only:

| Class | N | `width_offset_um` | `layout_r_ohm` | `unit_model_r_ohm` | Difference |
|---|---:|---:|---:|---:|---:|
| `rhigh` | 2 | −0.04 | 3474.343434 | 3509.387755 | −1.00 % |
| `rhigh` | 20 | −0.04 | 344.340340 | 350.938776 | −1.88 % |
| `rsil` | 2 | +0.01 | 19.706359 | 19.662935 | +0.22 % |

A negative offset folds low and a positive one folds high.

**Which `R_unit` the unit model takes.** `unit_model_r_ohm` treats each
primitive's resistance, as it entered the fold, as body-only. That holds for:

- `layout.file`: inline extraction under `options.combine_devices` leaves the
  correction to the post-combine step, so `unit_model_r_ohm` is the parallel
  combination of what `klt extract` reports for each drawn unit.
- a `layout.netlist` written by `klt extract --defer-resistor-fixed-offset`.

It does not hold for a `layout.netlist` written by a default extraction, where
each `r` already includes the correction. The post-fold correction is then
applied to corrected values (the double count `options.combine_devices` above
describes) and the unit model applies it to them once more. `layout_r_ohm` is
still exactly the value the compare used: for the 20-unit `rhigh` group above,
written `r = 7018.775510` gives `layout_r_ohm = 355.290066`, not 344.340340.
The report cannot infer which extraction produced the written values, so
`unit_r_ohm` states the value that entered the fold and
`unit_model_assumption` names the assumption.

| `details` key | Meaning |
|---|---|
| `circuit`, `device`, `class` | The surviving device. `device` is the id this entry's `device.layout` carries, the same id a `device.property` entry on that survivor names. |
| `folded_primitives` | N, the number of parallel primitives folded into it. |
| `unit_w_um` | `W` of each primitive, in µm. |
| `combined_w_um` | `W` of the surviving device, in µm (`N · unit_w_um`). |
| `width_offset_um` | The deck row's signed width offset, in µm. |
| `unit_r_ohm` | `R` of each primitive as it entered the fold, in Ω: as written in a `layout.netlist`, or as extracted inline before any correction. |
| `layout_r_ohm` | The surviving device's final `R` in Ω, after the correction: the value the compare used. |
| `unit_model_r_ohm` | `R_unit_model` above, in Ω, computed from `unit_r_ohm` and `unit_w_um`. |
| `unit_model_assumption` | Always `"unit_r_is_body_only"`: what `unit_model_r_ohm` assumed about `unit_r_ohm`. |

One entry is emitted per folded group, so two independent groups in one
circuit give two entries. Membership comes from the fold lineage that also
fills `details.constituents` (issue #9208), and only a fold the lineage
verified is reported. No entry is emitted, rather than a guessed one, when:

- nothing folded: a single primitive, `combine_devices` off or given as a
  list that leaves the class out, or a combine that was rolled back
  (`device.combine_incomplete`);
- no correction applied a width offset: no `layout.deck`, a deck row whose
  `width_offset_um` is zero, a primitive with no `W`, or
  `options.apply_resistor_fixed_offset: false`;
- the fold is not a pure parallel group of identical units: a primitive
  reached the survivor's nets through a series leg, the primitives differ in
  `R`, `L` or `W`, or the unit resistance is zero;
- the lineage could not verify the circuit's folds (see "How the membership is
  established" under `details.constituents`). This one is not a statement that
  nothing folded: every parallel fold in that circuit goes unreported. The one
  known cause is two devices of one class and one name in the same circuit.
  Nets that share a name do not cause it: a labelled cell placed several times
  is reported once per folded group.

Covers `options.combine_devices` only, not
`options.combine_devices_per_circuit`. `device.series_fold_offset_absorbed`
remains the series-chain entry; a chain never raises this one.

To compare each unit at its own width instead, leave the resistor class out of
a list-valued `options.combine_devices` and give the reference one card per
unit: the units then stay separate devices and each is corrected at
`unit_w_um`.

#### `device.deck_missing`: a pre-extracted layout netlist names a deck's device class, but no deck was given

`severity: "warning"`, `side: "layout"` (issue #9923). Only on the pre-extracted
`layout.netlist` shape, only when no `layout.deck` was supplied. Since issue
#1157 `klt extract` writes a bulk-bearing drawn resistor as an `X` card (an
inductor since #6726, a MoM capacitor since #1942), and `klt lvs` reads such a
card back as a device only through a deck's own class tables — which is the
same `layout.deck` field that switches the resistor `fixed_offset_ohm`
correction on (issue #585). Without the deck the card degrades to KLayout's
abstract circuit. It contributes no layout device or device parameters to
the comparison. This can produce topology errors against a device-level
reference. Two deckless sides can also match with zero recovered devices.
The warning preserves the comparison's status and exit code. The existing
request error for a reference-only deck still takes precedence when it applies
(issue #3078).

The scan reads plain or gzip-compressed SPICE and follows active includes
and selected `.lib` sections, spelled as the reader opens them: a relative
path, a `~/` path, a local `file:` URI (`file:///p`, `file:/p` or
`file://localhost/p`), or an inline `data:<base64>` source, which may itself
include further files (relative to the working directory, as the reader reads
them) or `data:` sources. A subcircuit an inline source defines counts as
defined. It recognizes a resistor with three nets and an `r=`
parameter, an inductor with as many nets as its class has terminals (three, or
four for `inductor3`; the reader ignores its parameters), or
a MoM capacitor with two nets. Each card must name a class declared by a
curated deck. Calls to subcircuits defined in the active input are excluded.
A `;` ends a card as it does for the reader, but a `$` does not: it stays on
the card, so a card that carries one is not reported, because no deck would
recover it.

| `details` key | Meaning |
|---|---|
| `cards` | One instance name as written per card, with `X$<n>` names in numeric order. |
| `occurrences` | One `{card, circuit}` per entry in `cards`, in the same order. The enclosing subcircuit distinguishes repeated instance names. File-scope cards have `circuit: null`. |
| `classes` | The deck device classes they name, sorted. |
| `decks` | Every curated deck that declares one of those classes, sorted. |

The description gives a `layout.deck` example that can recover every reported
card when such a deck exists. If the candidate decks cover different subsets
of the cards, the warning explains that no single deck recovers all of them.
For a resistor card it also points at `options.apply_resistor_fixed_offset: false`,
which preserves the written resistances through the series fold.
The deck's reader takes a stated parameter as written, so an expression or
`.param` reference (`r={value}`) reaches it as a name rather than a number, and
reading the card with `layout.deck` fails for the parameters it must use as
numbers: `r`, `L` and `W` of a resistor, `W`, `L`, `MMIN` and `MMAX` of a MoM
capacitor. An inductor, and parameters such as `FEED` or `B`, are not affected.
Where the deck would fail on a card, the description names that card and asks
for a number before it advises adding the deck; the card is still reported,
since it is read as an abstract circuit without the deck either way.
Not emitted for `layout.file` (a deck is required there), for a
`layout.netlist` with a `layout.deck`, or for a card KLayout would not have
recovered even with one.

#### `details.constituents` / `details.combined_parameters`: tracing a finding back to the devices a fold absorbed (issue #9208)

Only on the `"klayout"` engine, only under whole-netlist
`options.combine_devices`, and only on a `device.unmatched` /
`device.property` entry that names a device a fold produced.
`device.layout` / `device.reference` always name a device by its
**post-combine** id: the surviving device of a
`klayout.db.Netlist.combine_devices()` fold, which keeps its own pre-combine
name while every device folded into it is deleted. That id is one of the
folded devices' own names only by coincidence — `\$6` may stand for `\$6`
and `\$48` as drawn, and `\$48` names a different device in `klt extract`'s
netlist for the same layout or in the netlist `options.keep_extracted`
retained. Such an entry carries:

| `details` key | Meaning |
|---|---|
| `constituents` | `{"layout": [...], "reference": [...]}`, one list per side the entry names. Each member is `{"circuit": <string>, "class": <string>, "device": <string>}`: one device of that side's combine input, in the circuit it was drawn in. The surviving device is first; the absorbed devices follow, sorted by name. A side whose device did not fold is its own one-member list, but only where that circuit's fold was verified (see "How the membership is established"); a side whose circuit was not has no entry here, so a missing side means "not known", never "did not fold". |
| `combined_parameters` | `{"layout": {...}, "reference": {...}}` for the same sides: each device's class parameters **as compared** — after the fold and after every post-combine correction (`device.combine_parameter_corrected`, the `fixed_offset_ohm` correction). Keys are spelled exactly as `property.name` spells them (`w_um`, `l_um`, every other parameter lower-cased) and carry the same units, so `property.layout` / `property.reference` of a `device.property` entry always equal the matching value here. |

Both keys merge with whatever else the entry's `details` carries (a
`w_um` finding's `derived` list, issue #4729; issue #11889's terminal
evidence on an entry that names both devices, above). Neither key is written
for an entry that names no fold -- `details` is then `null` unless something
else populates it: a device that did not fold, an entry naming only the
unfolded counterpart, a run with combining off or restricted away from the
device's class (array-valued `options.combine_devices`), and every
finding after a `device.combine_incomplete` rollback restored both netlists.

**Reading the names.** A member's `device` is KLayout's own name for the
device, with a leading `$` or `\` backslash-escaped (`\$6`); removing one
leading backslash gives the name back. It is **not** spelled the way
`device.layout` / `device.reference` spell a name, which rewrites `.` to `_`
and `,` to `|` as it does for a net: the cards `Mfoo.bar` and `Mfoo_bar` are
the members `FOO.BAR` and `FOO_BAR`, though both read `FOO_BAR` in
`device.layout`. A nameless device is named for the order KLayout numbered it
in the netlist the combine started from — the one `options.keep_extracted`
retained — so a member may read `\$2` where the compared netlist numbers
the same device `$4`. KLayout's SPICE reader drops the element
prefix, so a reference card `MMIRROR` is named `MIRROR`, and `M1` and `R1`
of one circuit are both named `1` — which is why every member also carries
its `class`. To find a member in the netlist `options.keep_extracted`
retained (written before the combine), or in `klt extract`'s netlist of an
unflattened layout: inside `.SUBCKT <circuit>`, the card whose instance name
is the class's SPICE prefix followed by the device name with the escape
removed — `\$6` of a MOS class is the card `M$6`; a resistor is `R$1`, a
capacitor `C$1`, an inductor `L$1`, a diode `D$1`, a bipolar `Q$1`. Names are
scoped to this run's combine inputs: a `reference.form: "subckt-call"` conversion (an
`nf=2` call becomes `M1_F0`/`M1_F1`),
`options.flatten_layout`/`options.flatten_reference` and every other
earlier transform leave the names of the netlist they produced, not of the
source file.

**How the membership is established.** KLayout records on each survivor how
many devices it absorbed but not their names, and drops the record when a
retry's result is adopted. `klt lvs` therefore snapshots every circuit
before the fold, replays the fold's structure on the snapshot, and reports a
fold's membership only where the replay reproduces KLayout's own result —
the same surviving devices, each with the same absorbed count and the same
connectivity. A device may already carry fold history when the combine starts
(devices absorbed by an earlier `combine_devices()`): KLayout counts them
without naming them, so the count is taken from the snapshot, and only the
devices present at the snapshot are members. Nets are told apart by position,
not by name, so the several nets of one name that a repeated labelled cell
leaves in a flattened layout stay distinct. A circuit where the replay does
not reproduce KLayout's result, or that holds two devices of one class and one
name, reports no lineage rather than a guess: neither its folds nor a
one-member list for an unfolded device, because an unverified circuit may hide
a fold. `options.combine_devices_per_circuit` does not carry the evidence.

**Replay.** `--check --rerun` compares both keys like any other field, so a
changed constituent or combined parameter in a committed report is
`drifted`. A report committed before this section existed carries neither
key; its rerun skips them instead of reporting the current build's richer
`details` as drift — the rule every additive field follows.

#### `net.merged` caused by case-colliding net names (issue #4200)

On an inline-extraction layout (`layout.file`), a flat extraction can contain
nets whose names differ only by case (`pb` / `PB`). The SPICE read-back is
case-insensitive, so they merge and surface as `net.merged` / `device.unmatched`.
When the extracted nets contain such a collision, each `net.merged` entry's
`description` gains a note naming the cause; `status`, `severity` and counts
are unchanged. Fix: extract the composed layout hierarchically with
`klt extract --hierarchical-cells <block id>__<cell name>,...` (the placed-cell
name `klt gen-compose` gives each cell) and compare that netlist with
`options.flatten_layout: true`, so each cell keeps its own namespace.

#### `net.merged` / `net.split`: layout locations and `--markers` (issue #9502)

A merge or a split is a layout-side connection the report used to name only
by net ids — and a `net.merged` entry names no layout net at all, since its
`net` object is the reference net that lost its counterpart. On an
inline-extraction run (`layout.file`) each such entry now carries
`layout_locations`: where in the layout the nets the entry's own compare
events tie it to are drawn. For a merge (two reference nets collapsed into
one layout net) that is the absorbing layout net; for a split (one reference
net's role divided across several layout nets) the entry's own leftover
fragment first, then the fragment the comparer still paired, so the open
lies between the two boxes.

The repro from the issue: a standalone cell of marked resistors whose
terminal nets a strap wider than the resistor body merges, where it reaches
into the marked segment. The report says

```json
{
  "category": "net.merged",
  "side": "reference",
  "net": {"layout": null, "reference": "SENSE", "...": "..."},
  "layout_locations": [
    {
      "net": "\\$1",
      "cell": "RES",
      "layer": 66,
      "datatype": 20,
      "bbox_um": {"left": 0.0, "bottom": 0.0, "right": 3.0, "top": 1.0}
    }
  ]
}
```

— the reference net `SENSE` was merged into the anonymous layout net `\$1`,
whose first conductor shape is the 3 µm poly head at the origin, inside the
strap. Which shape is "first" is fixed by the `layout_locations` row above:
the deck's interconnect layers in stack order, then the smallest box.

**`--markers PATH`** writes the same locations as a KLayout report database
(`.lyrdb`): open it beside the layout (Markers browser) to jump to each
entry. One item per located `net.merged` / `net.split` entry, in the
report's top cell, under a category named after the entry's own; each item
carries one polygon per location (its `bbox_um`) and one label per location
naming the located layout net, and its comment spells the entry out in the
report's own net names (`reference net SENSE merged into layout net \$1`).
The file is read off the report alone, so a committed `klt lvs --format
json` report can be turned into markers later, and a run with nothing to
locate (a clean compare, a pre-extracted `layout.netlist` compare,
`--omit-mismatches`) still writes it, empty. `--markers` never changes the
report, the exit code, or `--check --rerun`'s diff, and is rejected with
`--check`. `--omit-mismatches` and `--markers` together therefore write an
empty database: the locations ride on the omitted entries.

Not located, by design: the netgen and `klayout-runset` engines, which read
no layout netlist extractor this can query, and the pre-extracted
`layout.netlist` shape — their merge/split entries omit the key exactly as
before. No `schema_version` bump: the field is additive and optional. See
[`../json-contract.md`](../json-contract.md).

#### `topology.flattened`: `options.flatten_reference`/`options.flatten_layout` collapsed a side's hierarchy before comparing

Only possible when `options.flatten_reference: true` and/or
`options.flatten_layout: true` (issue #1085), and only emitted for a side
whose circuit count actually changed — a netlist that already had only its
top circuit(s) (nothing to flatten) adds no entry.

`klt lvs` calls KLayout's own `klayout.db.Netlist.flatten()` on the opted-in
side, in-process, right after that netlist is read/resolved and before
`reference.top`/`layout.top` circuit selection runs — every subcircuit-call
instance is substituted in place, leaving only the netlist's top-level
circuit(s). This is the fix for the flat-vs-hierarchical seam `klt extract`'s
always-flat extraction creates: a hierarchical reference (one leaf `.subckt`
plus N instance calls of it) can never structurally match a flat layout-side
netlist without one side being flattened first — see `options.flatten_reference`
above for the full mechanism and rationale.

`severity` is always `"warning"` — flattening a side is a request-side
transform this command applies before the compare runs, not a
`NetlistComparer` finding, so it never changes `status` on its own. `side` is
`"layout"` or `"reference"`, matching which option fired. `description`
reports the before/after circuit count (e.g. "2 circuit(s) were collapsed
into 1 top-level circuit(s)"), so a caller can tell how much hierarchy was
actually removed. Circuits left un-flattened -- by a keep-list
`options.flatten_reference`, or by the abstracted-cell stubs a boolean `true`
spares on a `gate-level-verilog` reference (issue #9935; see
`options.flatten_reference` for which stubs qualify), or by the layout and
reference black-box rules (issues #12209, #12238 and #12245; see
`options.flatten_layout`) -- are excluded from
both counts and named in a `kept un-flattened: A, B` suffix (issue #9935 made
the counts exclude them; previously the kept circuits were counted, and read
as "top-level circuit(s)" although they are still called). Present so a `"match"` reached after an opted-in flatten is
never silently indistinguishable from one reached against the netlist's
original hierarchy — the same transparency precedent
`device.parameter_tolerated`/`device.bulk_reconciled` establish for their own
opt-in normalisations.

A flatten removes only what something instantiates, so circuits nothing calls
can be left beside the top (issue #10816). One shape is a device-less cell
the inline extraction kept for its nets or pin text but wrote no instance
call for — the fill and tap cells of a routed block; another is an unrelated
circuit of a SPICE file, pre-extracted layout or reference alike, with or
without devices. Each is removed when the compared circuit is selected, so
none is a second top. When `layout.top`/`reference.top` names the circuit the
compare selects, they are left out of the `top-level circuit(s)` count and
named instead: `5 circuit(s) were collapsed into 1 top-level circuit(s),
substituting every subcircuit-call instance in place; 3 circuit(s) that
nothing instantiates are pruned before the compare: DECAP, FILL, TAP (no
devices) -- this compare verified ...`. Device-less circuits are named
first, then any that carry devices, as `(with devices)`. Without a `top` to
tell the selected circuit from the rest, or when nothing was flattened, the
description is unchanged. `status`, every other `mismatches[]` entry and the
circuits compared are the same with or without the clause.

#### Black boxes against a SPICE reference (issues #12238, #12245)

This applies when `options.flatten_layout` or `options.flatten_reference`
(`true` or a nonempty keep-list) is set and the reference is `plain-element` or
`subckt-call` (with no `reference.gate_level_verilog`). The two forms follow
the same rules here.

A *black box* is an instantiated circuit with pins on distinct nets and
no devices or subcircuit calls. `klt extract --abstract-cells` writes
one per abstracted cell. Flattening it adds nothing to its caller and only
deletes the instance, so a flatten leaves black boxes in place and collapses
only the hierarchy around them:

| Flags set | What is compared |
|---|---|
| neither | both hierarchies as written |
| `flatten_layout` | the layout, flattened around its black boxes, against the reference as written |
| `flatten_reference` | the layout as written against the reference, flattened around the stubs of cells the layout does not call |
| both | both sides, each flattened around those cells |

- The layout's black boxes stay. A circuit with no pins, or with two pins on
  one net (a feed-through), is flattened.
- With both flags, the reference keeps the pin-only stubs whose names the
  layout declares, so a missing, extra or miswired instance gives
  `status: "mismatch"` with `topology` (or `pin.open`) errors, as without the
  flags. A keep-list keeps these stubs whether or not it names them.
- With `flatten_reference` alone, a stub the selected layout hierarchy calls is
  flattened unless a keep-list names it. The unflattened layout still has its
  calls, so the run reports a mismatch. A signal stub the layout declares and
  never calls is kept.
- A feed-through stub is not kept automatically, even when the layout
  declares its name.
- For a `layout.netlist`, the reference keeps a signal stub when the selected
  layout top and its descendants contain no call to that cell. Only calls
  inside this hierarchy count. Selecting a top named `CELL` does not supply
  an instance for a reference call to `CELL`.
- For a `layout.file`, an absent signal stub is kept when
  `layout.abstract_cells` selects its cell. For example, `["sram_*"]` lets the
  comparison detect a missing `sram_bank` instance. Other cell types can still
  be flattened and listed in `uncompared_cells`, even if that glob selected
  other cell types in the same layout.
  - The glob is case-sensitive on GDS cell names. The case of the SPICE
    `.subckt` header makes no difference, as SPICE names are case-insensitive.
  - Cells placed under the layout top decide first. A cell with no such
    placement is selected if any master of its name matches.
  - A cell the GDS has no master for has no physical spelling, so the glob
    matches its name in any case.
  - A parameterized call (`X1 n sram_bank words=2`) counts as a call to its
    declared cell.
- A stub with only rail pins (`VDD`, `VSS`, `VNW`, `VPW`, `GND` or an
  `options.supply_nets` entry), such as a fill or tap cell, is kept automatically
  only when the selected layout hierarchy instantiates a black box of that name
  and both sides are flattened. A user keep-list can also name it explicitly.
- A layout black box the reference lacks (a fill or tap cell listed in
  `layout.abstract_cells`, an antenna diode) is a mismatch. Declare and
  instantiate it in the reference, or do not abstract it.

The kept names appear in the `kept un-flattened: A, B` suffix of a
[`topology.flattened`](#topologyflattened-optionsflatten_referenceoptionsflatten_layout-collapsed-a-sides-hierarchy-before-comparing)
warning. A side with nothing else to flatten has no warning.

**Which instances were not verified.** A kept instance takes part in the
compare, so a difference is reported by the comparer's own error entries. When
a reference flatten does remove a black box's calls, the reference's
`topology.flattened` warning names the cells, both in its `description`
(`... instances are NOT verified: LEAF`) and in `details.uncompared_cells`. The
warning alone does not change `status`.

**Device-level layout with empty reference stubs.** A `layout.file` extraction
without `abstract_cells` describes devices and nets, not calls, so there is
nothing to compare an empty stub's instances with. Unless the extraction
declares the name or a keep-list names it, the stub is flattened and the run
can be a `match` that verified the devices and nets but not those instances.
Check `details.uncompared_cells`. When the stubs stand for cells the layout
should hold, abstract them (`layout.abstract_cells`) or compare without
`options.flatten_reference`. The same devices given as a `layout.netlist` with
no calls report a mismatch for a signal stub.

#### `topology.known_limitation`: a pinned unsupported ASAP7 RVT cell participated in the compare (issues #4819, #6931, #8084)

Two shapes, both `severity: "warning"` and both emitted only on a
**mismatching FinFET compare** (`layout.deck` is a FinFET deck and `status`
is `"mismatch"` — never on a `"match"`, an inconclusive/timeout compare, or a
planar deck):

- **Single cell (issue #4819):** the compared top itself is one of the 28
  pinned cells. `side` is `"layout"`; `details` is `{"cell", "limitation"}`
  with no count keys. See "Pinned ASAP7 RVT corpus" above for the limitation
  kinds. The 11 `"series-order-port-swap"` cells (issue #8084) emit the
  warning on any mismatching FinFET compare involving them, even if the
  comparer successfully swaps the ports. For example, an unanchored `AO21x1`
  with an incorrect reference fin count still pairs `A1↔A2` and reports
  both the `device.property` error and the library warning.
- **Block level (issue #6931):** one entry per pinned master *instantiated*
  beneath either selected top, in canonical master-name order. `side` is
  `"both"`; `details` adds `layout_count`/`reference_count` — the per-side
  instance counts taken beneath each selected top while the hierarchy was
  still available (before either side's optional flatten), multiplying
  through wrapper placements. A master only declared (never called or placed)
  emits nothing.

The block-level entry identifies a **possible contributor**. The report
retains its original `status` and errors. Use the cell-level bisect to
locate the source of a block mismatch. `category_counts["topology.known_limitation"]`
equals the number of emitted entries of either shape.

#### `topology.stack_normalised`: `options.normalize_stacks` rewrote this side's stack before comparing (issue #8191)

`severity: "warning"`, never changing `status`, one entry per (side,
circuit, kind) the opt-in FinFET normalisation actually changed (see "Stack
normalisation" above). `side` is `"layout"` or `"reference"`. `details`
carries `{"circuit", "kind", "chains", "devices_before", "devices_after"}`
with `kind` of `"series-order"` (plus `stages`: how many series-stage paths
were permuted) or `"parallel-fold"` (plus `status`: `"applied"`, or
`"combine_incomplete"` when KLayout's `combine_devices()` left some of the
joined copies unmerged, which the compare is then expected to report). A
cell that needed no normalisation emits nothing, so
`category_counts["topology.stack_normalised"]` counts exactly the rewrites
the verdict rests on.

#### `topology.hierarchy_mismatch`: the two sides sit at different hierarchy levels (issues #4548, #5756)

Emitted in exactly one of two directions, never both:

- **Flat layout against a hierarchical reference, `options.flatten_reference`
  unset** (issue #4548, `side: "reference"`): the layout netlist has exactly
  one circuit (what `klt extract` always produces) and the reference netlist
  still has more than one circuit after unrelated top circuits are pruned
  (so a library file with extra unrelated `.subckt`s does not trigger it).
  Without it, this shape reports only per-circuit `topology` "circuit could
  not be matched to a counterpart" errors (with `counts.devices.reference:
  0`), which read like a connectivity problem. The entry says the cause may
  be structural and names `options.flatten_reference: true`, which compares
  the flattened reference against the flat layout.
- **Hierarchical layout against a reference flattened to a single circuit,
  `options.flatten_reference` set** (issue #5756, `side: "layout"`): the
  layout netlist still has more than one circuit (the normal shape for a
  routed block's extracted subcircuits — `options.flatten_layout` defaults
  to false) while the reference side has exactly one. This is the direction
  the default itself produces: `options.flatten_reference` defaults to
  `true` for a `reference.form: "gate-level-verilog"` reference on a FinFET
  deck. Without it, this shape reports one generic null-detail `topology`
  error per layout circuit plus one for the top pair, with nothing naming
  the asymmetry. The entry states the layout kept N circuits while the
  reference is one and names `options.flatten_layout: true`, which compares
  both sides at the same hierarchy level.

Not emitted when both sides are flat, when both sides are hierarchical, when
`options.flatten_layout` is `true` (the only circuits it leaves beside the
top are black boxes it keeps, issues #12209 and #12238, which asking for it again would
not remove), or when a keep-list `flatten_reference` spared stub circuits (the
reference stays hierarchical).

`severity` is always `"warning"` — advisory, never changes `status`.

#### `topology.dangling_output_ambiguous`: interchangeable instances on unconnected outputs (issue #4296)

Identical cell instances whose outputs connect to nothing (CTS dummy loads,
unused flop outputs) have no distinguishing topology: the reference side names
each such pin `__NC_<instance>_<pin>__` (a one-terminal net), the layout side
has an anonymous one-terminal net, and `NetlistComparer` cannot pair the
instances. Rather than `topology` ("subcircuit instance could not be matched")
and `net.split`/`net.merged` errors, `klt lvs` reports one `severity:
"warning"` entry per `(circuit, cell type)` group, with `details`
`{cell_type, instance_count, layout_instances, reference_instances}` and
`circuit`/`subcircuit` naming the group, plus one aggregate entry
(`details.net_event_count`) for the dangling nets themselves.

It applies only when every unmatched instance has a dangling pin, each cell
type has as many unmatched layout as reference instances, and every net
mismatch is dangling-only on each side it appears on. A one-sided dangling net
(connected on the other side), differing cell types, an unbalanced count, or
any real mismatch beside them leaves the ordinary `error` findings in place.

For a gate-level Verilog reference and pre-extracted abstract cells, trace
both ends of each reported net through the routed Verilog, the extracted
SPICE, and the routed DEF. A dangling net has zero declared pins and
exactly one device terminal or instance pin. A net named `__NC_…` can
meet that rule while a different finding names a connected clock, supply
rail, or top-level output. A mismatch that names an instance on both sides
also falls outside the one-sided instance groups this warning describes.

Start with any `hints.rejected` entry naming a top-level pin. Compare the
driver and loads on that pin on each side. Where the extracted net stops at
a standard cell, check the cell's LEF pin shapes against the GDS, including
connections between disjoint metal pads inside the abstracted cell.
Correct the extracted connectivity or the routed design according to
those measurements, then rerun LVS against the matching routed Verilog.
For example, when a driver's fanout was split, reconnecting all its loads
to that driver can restore `status: "match"` while a spare buffer's
output stays open on both sides.

`status` is still `NetlistComparer.compare()`'s own verdict, so such a run
reports `status: "mismatch"` with no `error`-severity entries; gate on
`error_count` to distinguish it from a real defect. This is a report-side
reclassification: the comparer is unchanged.

#### `topology.power_only_pruned`: a power-only circuit was removed before comparing

Only possible when `reference.form: "gate-level-verilog"` (issue #1622), and
only emitted when at least one circuit — layout-side, reference-side, or
both (issue #2244) — declares nothing but power/ground pins.

Never emitted on the Netgen source-reading route (see "Netgen source-reading
route"): Netgen compares the original files, so nothing was pruned from what it
saw.

A `klt place-and-route` `verilog_path` reference conversion never
instantiates a cell with no logic function — a filler cell
(`sky130_fd_sc_hd__fill_*`, inserted unconditionally whenever issue #1442's
row-rail fallback fires) or a tap cell (`sky130_fd_sc_hd__tapvpwrvgnd_1`,
inserted unconditionally by `klt place-and-route`'s `tapcell` stage) has
nothing on that reference to describe it, so it only ever needs pruning from
the layout side. But not every `reference.form: "gate-level-verilog"`
reference comes from that writer: a gate-level netlist produced by reading a
routed DEF back through `write_verilog` (any other DEF-derived netlist
writer) instantiates a filler/tap/endcap master too, with an **empty**
connection list per instance (`library__fill_4 FILLER_0_10 ();`, since the
cell has no signal pins to connect) — which converts to a reference-side
`.SUBCKT` stub declaring **zero** pins. Left unpruned, that stub and its
instances have no counterpart on the layout side once the layout-side prune
removes its own copy of the same master, and each surfaces as a `topology`
"circuit could not be matched to a counterpart" error — one per reference
type, one per reference instance — stranded around an otherwise-clean
`power_connectivity: "match"` verdict, because the power/ground half of the
compare runs (and passes) before this prune (see "Checked before
filler/tap pruning, not after" above).

`klt lvs` removes every power-only circuit, along with every subcircuit
instance of it, from **every side that instantiates it** before the compare
runs — the layout side alone (the common case, e.g. against a `klt
place-and-route` `verilog_path` reference), the reference side alone (a
DEF-derived reference whose layout counterpart was already abstracted
without that master), or both. A circuit with even one pin not established
as power/ground is never pruned, even if it also has power pins (see
"Negative controls" above for this module's general discipline on not
masking a real defect).

**How "power/ground pin" is decided.** Not by cell name, and not from a
hardcoded PDK power-pin table (`VPWR`/`VGND`/`VPB`/`VNB` for sky130 vs.
gf180mcu's `VDD`/`VSS`/`VNW`/`VPW`) — it is derived, per run, from two
things `klt lvs` has already read:

1. `reference.library`'s own `.subckt` declarations give each standard
   cell's **full** pin order, signal and power/ground alike.
2. The Verilog conversion emits, for each cell the reference instantiates,
   only the pins the Verilog connects — structurally never a power/ground
   pin.

So for a cell the reference *does* instantiate, every pin the library
declares but the reference does not carry is a power/ground pin. The
power-pin set is that difference, taken over exactly the cells the
reference instantiates, minus every pin name the reference carries anywhere.

**Restricting it to cells the reference instantiates is what keeps it
sound.** A cell the reference never mentions tells you nothing about its own
pins: a stray `sky130_fd_sc_hd__dfxtp_1` in the layout has pins
`CLK`/`D`/`Q` that appear nowhere in a reference built only from inverters
and buffers, yet they are plainly signal pins and that stray flip-flop is a
real missing-cell defect. Pins are therefore only ever admitted as
power/ground on the evidence of a cell the reference actually instantiates.

**The reference-side check is structural in a different way than the
layout-side one, and that difference is load-bearing.** A layout circuit is
classified by its own declared pins (the real PDK pin order a `klt extract
--abstract-cells` abstraction carries). A reference circuit cannot be
classified that way: its own declared pin list is only whichever pins some
instance actually connects, which for a DEF-derived filler/tap/endcap
instance is **empty** — zero declared pins is exactly what this module
treats elsewhere as "no evidence, do not prune" (the same discipline that
protects a genuinely unresolvable circuit from being masked). So the
reference-side check instead looks up the *library's* full declared pin
order for the matching cell name and asks whether that (non-empty) set is
entirely power/ground pins — independent of what the reference itself
happened to connect for that particular instance.

**A tap cell that declares fewer supply pins does not keep the fillers in the
reference** (issue #10160). gf180mcu's `filltie` declares `VDD VSS` and its
`fill_*` and `endcap` cells declare `VDD VNW VPW VSS`; sky130's
`tapvpwrvgnd_1` and `fill_*`/`decap_*` differ the same way. A reference that
instantiates the tap cell beside the fillers used to derive only the tap
cell's two pins as power/ground. The four-pin masters were then kept on the
reference side. A layout whose abstract cells declare only `VDD VSS` still
pruned them, and each surfaced as a `topology` error. The fillers and tap
cells a reference instantiates now count as one cell when the power-pin set
is derived, so all of them are pruned from the reference. See "How the
power-pin universe is derived" above for the rule and its limits.

**Scope and limits.** The pruning also covers, deliberately, other purely
physical cells a P&R flow inserts without the logic netlist knowing —
decoupling capacitors, whose PDK pin list is supplies and well ties only —
which are equally invisible to a signal-only compare and equally not a
topology defect. It stops where the evidence stops: a physical-only cell
that declares any pin not established as power/ground (sky130's antenna
diode, whose pin list includes `DIODE`, is the usual example) is **not**
pruned and still reports a `topology` mismatch. That is the intended
direction of error — an un-pruned cell costs you a reported mismatch, a
wrongly-pruned one would hide a real defect. It is applied **only** when
`reference.form: "gate-level-verilog"`, whose conversion is known never to
carry a power pin's *connection* (whether or not it emits the pin itself)
and which is the only form with a resolved `reference.library` behind it; a
`"plain-element"`/`"subckt-call"` reference is arbitrary SPICE with no
library to derive anything from, so the same inference is never made there.
Every removal is named in this entry's `description`, so a `"match"` that
depended on one is always auditable from the report alone.

`severity` is always `"warning"` — this is a request-side transform applied
before the compare, not a `NetlistComparer` finding, so it never changes
`status` on its own (a request whose only finding is this entry reports
`status: "match"` with a nonzero `mismatch_count`). `side` is `"layout"`
when only layout-side circuits were removed, `"reference"` when only
reference-side circuits were removed, and `"both"` when a run removed
circuits from each side — always exactly **one** entry per run regardless of
how many circuits were removed or from which side(s). `description` names
every circuit removed, grouped by side when both sides contributed. Present
for the same reason `topology.flattened` is: a `"match"` reached after this
pruning is never silently indistinguishable from one reached against either
netlist's original, unpruned shape.

Removing the instance — not just leaving it in place and filtering its own
finding out of `mismatches[]` — is what makes this work at all. `status` is
always derived from the comparer's own boolean result, never re-derived from
`mismatches[]` (see the module's docstring), so a report-level filter would
leave `status: "mismatch"` regardless. And it is not the only finding: left
in place, a power-only circuit's *parent* fails to verify too —
`NetlistComparer` cannot pair the parent's subcircuit-instance list against
the other side's while one side has an extra instance the other cannot
describe, and reports a second, consequential `topology` "circuit could not
be matched to a counterpart" finding for the *parent*.

This mirrors the known-safe downstream workaround issue #1622 cites
(2AMLogic/sky130-fpga issue #20: stripping a layout-side `.SUBCKT` whose pin
list is a non-empty subset of `{VPWR, VGND, VPB, VNB}`, plus its instance
lines, from the extracted SPICE netlist before calling `klt lvs`) —
implemented natively here, and derived from the library rather than from a
fixed pin-name set, instead of requiring a caller to pre-filter their
netlist.

#### `topology.reference_port_alias_joined`: a reference port declared only via `assign` was joined onto its target's net

Only possible when `reference.form: "gate-level-verilog"` (issue #2021), and
only emitted when the reference declares a port whose only Verilog-level
connection is a plain `assign <port> = <net>;` alias — routine output of
synthesis whenever a module port is driven directly by another net or port,
e.g. `assign dbg_uart_byte[i] = rx_byte[i];` (a debug/monitor tap port
carrying the same node as a "real" signal port).

Never emitted on the Netgen source-reading route (see "Netgen source-reading
route"): Netgen reads the original Verilog, so no join was applied to it.

**The gap this closes.** The gate-level-Verilog-to-SPICE conversion resolves
an `assign` alias transparently for every *instance* connection — a net
used as `.PORT(<aliased net>)` reads back as its ultimate target — but never
for a module's own declared port list. An aliased port is therefore emitted
as its own `.SUBCKT` pin, with nothing inside the body ever referencing it
(every instance that would have used it was rewritten to the alias's target
instead), which reads back as an isolated, disconnected reference net even
though the layout has exactly one physical net serving both names. Before
this fix, that could surface as a false `pin.unmatched`/`net.unmatched`
finding on a design that is electrically correct — the same "making the
layout more correct makes the report worse" failure shape issue #1994
describes, one layer up in the comparison rather than in extraction (that
issue's own tie-cell/VPWR half of the same investigation).

**The fix.** `klt lvs` joins the alias port's net onto its canonical
target's net (following a multi-hop `assign` chain to its ultimate target,
same as the instance-connection resolution above) before the compare runs —
both port names stay individually declared, now pointing at the same net,
matching a correctly-wired layout's own "one net, two named pins" shape.
Only a port whose value comes purely from an `assign` is ever joined; a
genuinely unconnected or differently-wired reference port is untouched and
still reports as a real mismatch.

`severity` is always `"warning"` — this is a request-side transform applied
to the reference before the compare, not a `NetlistComparer` finding, so it
never changes `status` on its own (a request whose only finding is this
entry reports `status: "match"` with a nonzero `mismatch_count`). `side` is
always `"reference"`. `circuit.reference` names the module the alias was
declared in; `description` and `details.canonical_net`/
`details.aliased_ports` name the target net and every alias port folded
into it. Present for the same reason `topology.power_only_pruned` is: a
`"match"` reached this way is never silently indistinguishable from one
reached against the reference's original, unresolved port list.

#### `reference.gate_level_pin_case_folded`: a gate-level-verilog pin was bound case-insensitively

Only possible when `reference.form: "gate-level-verilog"` (issue #4815).
Synthesis emits library cell pins in the Liberty file's spelling, while the
pin order comes from a vendor CDL (`reference.pin_order_files`) that may spell
the same pin differently (ASAP7 RVT: Liberty `RESETN`/`SETN`, CDL
`RESETn`/`SETn`). A scalar port connection that is not an exact pin name of
the library cell binds to the one pin differing from it only by letter case.

An exact match always wins. When the cell's pin list holds two or more pins
differing from the port only by case, the fold is ambiguous and the port is
refused as an unknown pin, exactly as before; a fold that lands on an already
connected pin keeps the "connects pin twice" error. Only library cells' scalar
ports are folded — never hierarchical sub-module ports, multi-bit ports,
instance or net names.

One entry per distinct (cell, port, pin), `severity: "warning"` (never changes
`status`), `side: "reference"`, with `details`: `cell`, `from` (the Verilog
spelling), `to` (the resolved pin) and `instance_count`.

#### `topology.top_level_pins_anchored`: top-level pin names were used as compare anchors

Emitted whenever `options.anchor_top_level_pins` anchored at least one pin
(issue #2692) — by default, on every `reference.form:
"gate-level-verilog"` compare whose two sides share at least one top-level
pin name, and on any other form that opts in. See "Top-level pin anchoring"
above for the soundness gap it closes and the exact default.

One entry per run, never one per pin: `side` is always `"both"`,
`severity` is always `"warning"`, and `details` carries `pins` (the
anchored pin names, upper-cased and sorted, truncated to 20 with
`pins_truncated: true` — a bus-heavy block anchors hundreds), `pin_count`
(always the exact, untruncated total) and `pins_truncated`.

```json
{
  "category": "topology.top_level_pins_anchored",
  "severity": "warning",
  "side": "both",
  "details": {
    "pins": ["DIN[0]", "DIN[1]", "DIN[2]", "DIN[3]", "DOUT"],
    "pin_count": 5,
    "pins_truncated": false
  }
}
```

When the layout declares top-level pins the reference has no same-named pin
for (issue #5396) — typically the DEF-named internal nets that
`klt extract --abstract-cells --def-net-names` lists as pins of the top
subcircuit, against a gate-level Verilog reference that lists only its ports
(power rails are also layout-only against such a reference) — `details` also
carries `layout_only_pins` (sorted, upper-cased, truncated to 20),
`layout_only_pin_count` (exact total) and `layout_only_pins_truncated`.
These keys are additive and **omitted when there are no such pins**, so
`counts.pins` differences are explained by this list rather than hidden. They
never change the verdict.

It never changes `status` on its own: anchoring only ever *removes* a degree
of freedom from the comparer, so a verdict reached with it is strictly
stronger than one reached without. A request whose only finding is this
entry reports `status: "match"` with `error_count: 0` and a nonzero
`mismatch_count` — the same convention `topology.power_only_pruned` and
`topology.reference_port_alias_joined` follow. A pin pairing the comparer
actually **refuses** is reported separately, as `hints.rejected` (see
below); an open layout pin is reported as `pin.open` whether or not
anchoring ran (issue #9194, see "Top-level pin anchoring" above).

For a sign-off gate on *whether* anchoring ran, read the named
`top_level_pin_anchoring` block (issue #8197) rather than this entry's
presence or shape: its `anchored_pin_count` is this entry's `pin_count`, and
its `enabled` says whether anchoring was on even when no entry was emitted
(anchoring enabled, no pin name declared on both sides).

#### `topology.net_anchors_derived`: net pairs were derived from connectivity

Emitted whenever `options.derive_net_anchors` asserted at least one pair
(issue #9146) — see "Derived net anchors" above for the method, the
precedence over the request's own declarations, and why a defective layout
asserts fewer pairs or none. One entry per run, never one per pair: `side`
is always `"both"`, `severity` is always `"warning"`, and `details` carries
`method`, `pairs` (the asserted pairs, sorted by reference net, truncated to
20 with `pairs_truncated: true` — a large array asserts thousands),
`pair_count` (always the exact, untruncated total), `skipped_occupied_count`
(pairs skipped because a declaration, binding or pin anchor already named an
endpoint), `ambiguous_class_count` and `unmatched_class_count` (the net
classes left to KLayout) and `rounds` (refinement rounds run).

```json
{
  "category": "topology.net_anchors_derived",
  "severity": "warning",
  "side": "both",
  "details": {
    "method": "connectivity_refinement",
    "pairs": [["$1", "WIRE"], ["IN", "IN"], ["OUT", "OUT"]],
    "pair_count": 3,
    "pairs_truncated": false,
    "skipped_occupied_count": 0,
    "ambiguous_class_count": 0,
    "unmatched_class_count": 0,
    "rounds": 2
  }
}
```

Always a warning: the derived anchors only remove degrees of freedom from
the comparer, so a verdict reached with them is strictly stronger than one
reached without, and a request whose only finding is this entry reports
`status: "match"` with `error_count: 0` and a nonzero `mismatch_count`. A
derived pair the comparer actually **refuses** is reported separately, as
`hints.rejected` carrying `details.derived_net_anchor` (see below). The
top-level `derived_net_anchors` block lists every pair where this entry
truncates its sample.

#### `topology.anonymous_net_names_ignored`: anonymous net numbers did not decide the match

Emitted when the first compare mismatched and a second one, with the
anonymous nets renamed, matched (issue #10604, `"engine": "klayout"` only). It
mostly concerns comparing one extracted layout with another.

A net no label reached is written `$1`, `$2`, ... (`1.$3` once flattened). The
number is extraction order, but KLayout's comparer takes equal names as a
tie-break between symmetric nets and does not go back when that choice is
wrong. Two copies of a circuit with several identical, unlabelled units could
therefore report `mismatch` only because their nets were numbered differently.
When an anonymous name occurs on both sides of a mismatched compare, `klt lvs`
compares once more with every anonymous net, in every circuit, renamed to a
unique neutral name. If there are [repeated pin
labels](#top-level-pin-anchoring-issue-2692) too, their own retry runs first,
and this one only if that did not match; it then renames both kinds of net.
Topology, real net names, hints and anchors still decide. If that compare also
mismatches, the first result is reported unchanged, with no entry. If no anonymous name occurs on both sides, as with an ordinary
schematic reference, there is no second compare for them.

**Time limit.** KLayout's comparer is slow on symmetric circuits that really
differ once names give it no help: an array of 512 transistors with one wrong
width took 0.04 s in the first compare and 37 s in the second. The second
compare therefore has a limit:

- By default it is five times what the run has already spent comparing, and at
  least 30 s. A second compare that matches can take much longer than the
  first: when only a few numbers differ, the first fails early, while the
  second gets no help from any `$n` name. With 12 of the 6,144 net numbers
  shuffled in an array of 4,096 transistors, the first took under 0.2 s and
  the whole run 17 s on one machine and 38 s on another.
- `options.compare_timeout_s`, when set, is the limit instead. Raise it if a
  large design runs out of time here.
- When the limit runs out, the first compare's `mismatch` and findings are
  reported with an added [`compare.retry_inconclusive`](#compareretry_inconclusive-the-second-compare-reached-no-verdict)
  warning. Such a `mismatch` may be caused by the numbering alone. The same
  happens if KLayout fails during the retry or the host cannot start the
  timed compare, for example because it has run out of file descriptors.
- A second compare that finishes within the limit is run once more to collect
  its details, as with `compare_timeout_s`, so it adds at most about twice the
  limit.

The retry for repeated pin labels has no default limit.
`options.compare_timeout_s` limits each retry separately.

One entry per run: `severity` is always `"warning"`, `side` is always
`"both"`, and `details` counts the anonymous nets on each side and the
distinct names the two sides had in common. Everywhere else the report uses
the nets' original names.

```json
{
  "category": "topology.anonymous_net_names_ignored",
  "severity": "warning",
  "side": "both",
  "details": {
    "layout_net_count": 6,
    "reference_net_count": 6,
    "shared_name_count": 6
  }
}
```

An anonymous net that is a top-level **pin** is still asserted by name when
`options.anchor_top_level_pins` is on, so differently numbered `$n` pins
report `mismatch` there; leave anchoring off for such a compare.

#### `compare.retry_inconclusive`: the second compare reached no verdict

Emitted with `status: "mismatch"` when `klt lvs` compared again, for repeated
pin labels or for anonymous net names, and that compare neither matched nor
mismatched (issue #10604, `"engine": "klayout"` only). There is one entry even
if both retries ended that way. All other findings are the first compare's. **The mismatch may come from the numbering of those nets
alone**, so do not read it as a confirmed difference.

`severity` is always `"warning"`, `side` is always `"both"`, and
`details.reason` says why:

| `reason` | Meaning | What to do |
|----------|---------|------------|
| `"time_limit"` | The second compare, or the `options.derive_net_anchors` refinement before it, ran out of time. | Set or raise `options.compare_timeout_s`. |
| `"compare_failed"` | KLayout raised an error during the retry, or the host could not start the timed compare. `description` has the error. | For a startup error, check the host's file descriptor and process limits, `fork` support, and whether the caller is a daemonic `multiprocessing` worker. |

If the native process exits without returning a result during either the
retry preflight or the compare that builds the report, the CLI exits 1 with
empty stdout. Its diagnostic names the compare stage and the effective
top-level pin anchoring setting.

The entry does not state the limit or the time spent, because both depend on
the machine and `--check --rerun` would report them as drift. A
`klt: warning:` line on stderr has them. Whether the entry appears can itself
depend on the machine when the second compare needs about as long as the
limit; setting `options.compare_timeout_s` well above that avoids it.

```json
{
  "category": "compare.retry_inconclusive",
  "severity": "warning",
  "side": "both",
  "details": {"reason": "time_limit"}
}
```

#### `pin.open`: a top-level pin is open on the layout side while its reference pin is wired

Issue #9194. `NetlistComparer` pairs nets by topology and leaves a layout net
that touches nothing unmatched *without a finding*. A cut in a top-level
wire leaves exactly that shape: the labelled stub keeps the top-level pin and
drives nothing, the reference's same-named pin net pairs with the other
fragment of the wire, and the rest of the circuit still matches — so the run
reported `status: "match"`, and the open pin showed only as a
`net_correspondence` row with `"reference": null`. After the compare, `klt
lvs` reads the two compared top circuits itself (the circuits `flatten_layout`
/ `flatten_reference` left, whatever `combine_devices` did) and reports the
open pin, whatever `options.anchor_top_level_pins` was.

One `severity: "error"` entry per top-level pin name that **both** sides
declare exactly once, whose layout net touches no device terminal and no
subcircuit pin while the reference pin's net touches at least one. `side` is
always `"layout"`, `net` names the layout pin's net and the reference pin's
net (the two name keys only — no `layout_id`/`reference_id` or
`layout_structural_id`/`reference_structural_id`, since the nets are read
off the circuits after the compare rather than from the compare logger), and `details.pin` carries the pin name as the reference spells it.

```json
{
  "category": "pin.open",
  "severity": "error",
  "side": "layout",
  "net": {"layout": "CLK", "reference": "CLK"},
  "details": {"pin": "CLK"}
}
```

Names pair by the rule top-level pin anchoring uses (see "Top-level pin
anchoring" above): case-insensitively, never for a name declared by more
than one pin on either side, a pin without a net, or a repeated-label family
(`PAD`, `PAD$1`, ...). Deliberately **not** reported:

- a pin open on **both** sides — an input left unconnected in the schematic
  and in the layout — which stays a `match`;
- a reference pin open where the layout pin is wired, which stays with
  `options.anchor_top_level_pins` (whose `same_nets` assertion that case
  refuses);
- a pin net reached by any other route (a short, a wrong via, a missing
  device): only the open layout pin is measured.

A layout flattened by `options.flatten_layout` is read with that in mind
(issue #9246). The flatten inlines every subcircuit, taking its pins off the
top's nets, so a pin wired only through an abstracted (pin-only) cell would
read as open while the reference — which `flatten_reference`'s keep list
left hierarchical — is wired by that cell's stub pins, and the entry blamed
a cut wire that was not there. Before the flatten, `klt lvs` records which
top-level pin names have a subcircuit pin on their layout net, and such a
pin is **not** reported when the reference pin is wired the same way, by
subcircuit pins alone. The reference side decides: a reference pin with a
device terminal on its net holds the layout pin to that standard, so a
layout flattened against a flat reference is reported as before. A cut
wire's labelled stub touches no subcircuit pin before the flatten either,
and is reported with or without `flatten_layout`.

LVS skips this exemption for gate-level and composite references with both
flags enabled (#12209), and for a SPICE reference whenever the selected layout
hierarchy keeps black boxes, with or without `flatten_reference` (#12238,
#12245). A pin whose net is bare after flattening
is then reported, including one wired only to a wrapper pin that is cut inside
the wrapper.

With `options.anchor_top_level_pins` on, the comparer refuses that pin's
anchor on its own, and both entries are reported (issue #9928): this
`pin.open` entry, and the [`hints.rejected`](#hintsrejected-a-declared-hintssame_nets-pairing-the-comparer-refused)
entry carrying `details.anchored_top_level_pin` beside it — marked
`details.pin_open: true` and worded for the open pin, since the refusal
follows from it (see `hints.rejected` below). An anchor that was merely
applied changes nothing.

Like `reference.unresolved_subckt_call` this entry **does** move `status`: a
run carrying one is always `"mismatch"` (exit 3) and never downgraded to
`"inconclusive"`, so a layout that compared `match` on such an input before
issue #9194 now fails. `"engine": "klayout"` only; the netgen and
`klayout-runset` engines emit no `pin.open`. A compare that ran out of
`options.compare_timeout_s` reports the `compare.timeout` entry alone and
stays `"inconclusive"`.

#### `pin.short`: one layout net connects two reference ports

Issue #11759. `NetlistComparer` pairs nets by topology. Where no device tells
two nets apart — a routing-only cell against a reference subcircuit with ports
and no devices — a layout that straps two ports together compared
`status: "match"`: the one layout net paired with one port's net. So the labels
drawn on each layout net are read against the reference's ports. No request
option is needed, and `options.supply_nets` does not affect it.

One entry per piece of drawn routing that carries, drawn **directly in the top
cell**, the labels of pins the reference top circuit holds on two or more
separate nets. A piece of drawn routing is the deck's poly, contact, metals and
vias where they connect, as extraction left them: the body of a recognised
resistor or inductor winding is cut out, so it is not a wire. Each label counts
on the conductor its own label layer names, so labels at the same point on
another metal stay with that metal.

| field | value |
| ----- | ----- |
| `category` | `"pin.short"` |
| `severity` | `"error"` |
| `side` | `"layout"` |
| `net.layout` | the layout net carrying the short, in the written netlist's `\|`-joined spelling; the other `net` keys are `null` |
| `details.ports` | the sorted reference pin names on that net |
| `details.labels` | one drawn label per port: `{"text", "x_um", "y_um"}`, in top-cell coordinates, sorted by upper-cased text |

```json
{
  "category": "pin.short",
  "severity": "error",
  "side": "layout",
  "net": {"layout": "A|B", "reference": null},
  "details": {
    "ports": ["A", "B"],
    "labels": [
      {"text": "A", "x_um": 3.0, "y_um": 4.0},
      {"text": "B", "x_um": 15.0, "y_um": 4.0}
    ]
  }
}
```

Like `pin.open` it moves `status`: a run carrying one is `"mismatch"` (exit 3)
and `options.combine_devices` running out of retries never downgrades it to
`"inconclusive"`, so a layout that compared `match` on such an input before
issue #11759 now fails. A compare that hits `options.compare_timeout_s` is the
exception, as for `pin.open`: it reached no verdict, so it stays
`"inconclusive"` (exit 4) with the `compare.timeout` entry alone. Label text and
pin names compare case-insensitively. **Not** reported:

- one port name drawn more than once on a net;
- a single literal `A|B` text (it is one label, whatever the net's name looks
  like);
- a label naming no reference pin;
- ports extraction puts on one net without a wire between them: through the
  deck's synthesized substrate (the grounds of separately tapped cells), a
  well or a diffusion. Also not checked: a label on a well label layer;
- ports the compared reference itself holds on one net (a
  `hints.short_nets.nets` join, a gate-level `assign` alias) — which is how to
  declare an intentional tie;
- a label drawn inside a sub-cell. Extraction is flat, so a sub-cell's own
  port names land on the parent's nets (what `layout.label_scope: "top"`
  keeps out of the netlist) and say nothing about the top cell's ports — which
  also means a port labelled **only** inside a sub-cell is not checked;
- nets joined by `hints.layout_short_nets`: the drawn connectivity is read
  before any request transform.

It applies to inline extraction (`layout.file` + `layout.deck`) under
`"engine": "klayout"` only. A pre-extracted `layout.netlist` carries no drawn
labels, a FinFET deck reports none, and the netgen and `klayout-runset` engines
emit no `pin.short`. With `layout.rename_declared_pins` the diagnostic
`pin.declared_short` below is reported beside it.

#### `pin.declared_short`: one conductor carries two declared interface pins

Only possible when `layout.rename_declared_pins` is given (issue #2854), and
inline extraction only. One entry per promoted pin net whose comma-joined
component labels contain **2+** `layout.declared_pins` names — the layout
side's own boundary conductor shorting two declared interface pins, a
layout defect the rename pass reports and never repairs (the net keeps its
joined name; `klt extract`'s own report carries the same condition as an
`error`-severity `declared_pin_short` finding in its `pin_renames` block).

`side` is always `"layout"`, `severity` is always `"error"`, and `details`
carries `net` (the joined name, in the same `|`-joined spelling the written
netlist uses) and `declared_pins` (the sorted declared names the net
carries).

```json
{
  "category": "pin.declared_short",
  "severity": "error",
  "side": "layout",
  "details": {
    "net": "A|Y",
    "declared_pins": ["A", "Y"]
  }
}
```

It never changes `status` on its own — it is *diagnostic*: the compare that
already ran usually reports the mismatch this entry explains (the layout's
one joined boundary net against a reference's two separate pins), exactly
the `device.class_family_unsatisfiable` convention. A reference that models
the same short can still report `status: "match"` while carrying this
entry, which is the one way a `"match"` report has a nonzero `error_count`.

#### `reference.unresolved_subckt_call`: a reference `X` card the reader could not resolve

Issue #2952. `NetlistSpiceReader` does not raise on an `X` card naming an
undefined subcircuit: it synthesises an empty placeholder circuit (no
devices, pins named `1`..`N`, parameters baked into its name, e.g.
`NPN13G2(NX=1)`). Whatever device(s) that call stood for are never compared,
and with `options.flatten_reference` the placeholder flattens away to
nothing — so a zero-device layout used to report `status: "match"` against a
reference such as `XQ1 c b e sub npn13G2 Nx=1` whose only device was
discarded.

One entry per such instance reachable from the compared reference top
(scanned right after the reference is read, before any flatten/prune, so the
containing circuit is still known). An instance is **not** reported when:

- the reference file itself defines a `.subckt` of that name
  (case-insensitive) — an intentionally empty definition is the author's
  choice. Only the reference file itself is read for this check: `.include`d
  files are **not** followed, so an empty `.subckt stub 1 2` / `.ends`
  definition that lives in an included file (pins named `1`..`N`, no
  devices) has exactly the reader placeholder's shape and *is* reported —
  move it into the top file or give its pins real names;
- the layout netlist has a circuit of the same name (as named before
  `options.flatten_layout` runs, so a flattened layout keeps this
  exemption) — the comparer then pairs the two by name (a
  black-box/`--abstract-cells` macro, or a custom device class written as an
  `X` card on both sides without a `deck`), so it is compared rather than
  dropped;
- `reference.form` is `"gate-level-verilog"`, whose library-cell instances
  are pin-only by design.

A curated device subcircuit (converted by `reference.form: "subckt-call"` —
in the reference file or, since issue #9542, in a file it `.include`s — or
rejected up front by the default form's detection error) and a deck's
custom device class written as `X ... PARAMS:` with `reference.deck` (issue
#1942/#2327) both become real devices, so neither can produce this entry.

`side` is always `"reference"` and `severity` always `"error"`. `circuit`,
`instance` and `subcircuit` name the containing circuit, the instance (as the
reader names it — the leading `X` stripped) and the callee (upper-cased,
parameter suffix removed). `details` carries `callee` (same as
`subcircuit.reference`), `reader_circuit` (the placeholder's own mangled
name) and `pin_count`.

```json
{
  "category": "reference.unresolved_subckt_call",
  "severity": "error",
  "side": "reference",
  "circuit": {"layout": null, "reference": "TOP"},
  "instance": {"layout": null, "reference": "Q1"},
  "subcircuit": {"layout": null, "reference": "NPN13G2"},
  "details": {"callee": "NPN13G2", "reader_circuit": "NPN13G2(NX=1)", "pin_count": 4}
}
```

Unlike `pin.declared_short`/`device.class_family_unsatisfiable`, this entry
**does** move `status`: it is always `"mismatch"` when one is present, and
never downgraded to `"inconclusive"`. To clear it, define the subcircuit,
map it to a device class (`reference.form: "subckt-call"` plus
`reference.device_map`), or write the device as a plain-element card.

#### `combine_devices_per_circuit.unmatched`: an `options.combine_devices_per_circuit` glob matched no circuit

Only possible when `options.combine_devices_per_circuit` is given (issue
#1552). One entry per glob pattern that matched zero circuits on a given
side — most commonly a typo, or a pattern written in the request's own
source-file case instead of the upper-cased form `NetlistSpiceReader` reads
circuit names back as (a `.subckt macroa` declaration reads back as circuit
`"MACROA"`; see `options.combine_devices_per_circuit` above).

`severity` is always `"warning"`, never `"error"` — unlike
`options.combine_devices`'s list-shape validation (which rejects a class
name absent from *both* sides outright, since there is no legitimate reason
to name one), a pattern here can legitimately name a circuit that exists on
only *one* side (e.g. a reference-only lumped macro with no layout-side
counterpart yet), so this only warns. `side` is `"layout"` or `"reference"`
(matched independently per side — a pattern can be unmatched on one side and
matched on the other), and `details.pattern` carries the offending glob
verbatim.

#### `topology`: catch-all for circuit-, device-class-, and net-identity-level mismatches

`topology` is the category for structural findings that don't fit any of the
narrower `net.*`/`device.*`/`pin.unmatched` categories: a whole circuit or
subcircuit instance with no counterpart, a device class with no counterpart,
an ambiguous net pairing the comparer resolved on its own, or two nets paired
despite a name/identity conflict. Six classification sites inside
`_build_mismatches`/`_classify_net_mismatch_pool`
(`src/klayout_tools/lvs.py`) each map one `NetlistComparer` event kind to a
`topology` entry:

- **Circuit mismatch** (`lvs.py:3726-3740`, from `logger.circuit_mismatches`)
  — a circuit (module) on one side has no counterpart on the other. Always
  `severity: "error"`. Names the circuit in `circuit` (issue #1132) —
  `instance`/`subcircuit` stay `null` (there is no instance; the whole
  circuit definition has no counterpart).
- **Subcircuit mismatch** (`lvs.py:3742-3768`, from
  `logger.subcircuit_mismatches`) — a subcircuit instance has no
  counterpart. Always `"error"`. Names the containing circuit (`circuit`),
  the instance itself (`instance`), and the circuit it instantiates
  (`subcircuit`) (issue #1132), so a macro-scale report attributes *which*
  instance failed to pair without a side-channel netlist diff.
- **Device-class mismatch** (`lvs_mismatch.py`, from
  `logger.device_class_mismatches`) — a device class (e.g. `nfet`)
  registered on one side has no counterpart class on the other side.
  The class is named in `device.class` (`device.layout`/`device.reference`
  stay `null`, as for `device.unmatched`) and appended to `description`
  (`... counterpart: 'nfet'`), so several unmapped classes are
  distinguishable — and, within a side, ordered by class name (issue
  #10234); `device.class` is `null` if the class has no name.
  Downgraded to `"warning"` when that side's netlist has zero actual
  instances of the class (`klt extract` always registers both
  `nfet`/`pfet` device classes even when a layout only instantiates one
  polarity, so an all-`nfet` layout compared against an all-`nfet`
  reference is not a real defect); `"error"` when the class has one or
  more real instances.
- **Ambiguous net pairing** (`lvs.py:3810-3855`, from
  `logger.ambiguous_net_matches`) — nets were paired ambiguously and the
  comparer resolved it structurally on its own (consider adding a
  `hints.same_nets` entry to pin the pairing down explicitly). Always
  `"warning"`; never changes `status`. **Issue #596:** when the paired net
  on *both* sides has exactly one device terminal (`Net.terminal_count() ==
  1`) and no declared pin (`Net.pin_count() == 0`), the `description` is
  distinct — it reads as a real connectivity finding ("there is no DC path
  through this node on either side... not a routine ambiguous-pairing/
  hints.same_nets nit") rather than the generic "resolved it structurally"
  wording, since a net with only one device terminal on each side is almost
  always an undriven device input reproduced identically on the layout and
  the reference (see `klt extract`'s "Single-device-terminal nets" for the
  layout-side detail, `docs/cli/extract.md`). Both cases stay
  `category: "topology"`, `severity: "warning"` — only `description`
  differs; a caller that needs to filter on this distinction programmatically
  should match the `description` text rather than `category`.
- **Net identity conflict with no leftover** (`lvs.py:4738-4753`, inside
  `_classify_net_mismatch_pool`) — two nets were paired despite a name/identity
  conflict, and neither side has an accompanying one-sided leftover net
  (the merge/split case documented below, which absorbs the same
  underlying event when a leftover is present). Always `"error"`. The
  differing names are the *label* on this entry, not its cause:
  `NetlistComparer` pairs differently-named but topologically identical nets
  with no finding at all, so this entry always means the two nets are not
  topologically identical, and the real difference is reported by another
  entry in the same `mismatches[]`. A `hints.same_nets` entry cannot clear it
  — see "`hints.rejected`" below. Suppressed for a pair the caller declared
  via `hints.same_nets` (issue #1484), because that declaration already
  produces a narrower `hints.rejected` entry for the same comparer event.

A one-sided subcircuit-instance mismatch (issue #1132) — the layout's `top`
circuit instantiates a `fill_1` cell the reference does not:

```json
{
  "category": "topology",
  "severity": "error",
  "description": "subcircuit instance could not be matched to a counterpart",
  "side": "layout",
  "net": null,
  "device": null,
  "property": null,
  "details": null,
  "circuit": { "layout": "top", "reference": null },
  "instance": { "layout": "Xfill_1_0", "reference": null },
  "subcircuit": { "layout": "sky130_fd_sc_hd__fill_1", "reference": null }
}
```

A seventh entry (`lvs.py:1053-1061`) is a safety net, not a classification site: if
`NetlistComparer.compare()` reports a mismatch but none of the sources above
produced any structured entry (a gap in this module's own event coverage,
not a clean run), `klt lvs` reports one generic `severity: "error"`,
`side: "both"` `topology` entry rather than silently reporting
`status: "match"` — see this module's docstring on the "`compare()` is
always authoritative" invariant. It is built through the same entry
constructor as every classification site above, so it carries the full field
set in the table — `net`/`device`/`property`/`details` and
`circuit`/`instance`/`subcircuit` all present and `null`, never omitted.

#### `hints.same_nets` position selectors: nets that share a name (issue #11197)

A block placed N times repeats its pin labels, so inline extraction
(`layout.file`) yields N separate nets that are all named, say, `D[0]`. They
are not anchored by name ([Top-level pin anchoring](#top-level-pin-anchoring-issue-2692)
skips a name that several pins carry), and a string entry `["D[0]", ...]`
binds only the first of them. The `D[0]$1`, `D[0]$2` spellings exist only in
a *written* SPICE netlist, where the `$k` numbering follows extractor order,
so they name nothing under inline extraction.

The layout side of an entry can instead select a net by where its label is
drawn, which a caller knows from instance placement without extracting first:

```json
"hints": {
  "same_nets": [
    [{"net": "D[0]", "at_um": [1.8, 0.5]}, "D0"],
    [{"net": "D[0]", "at_um": [6.8, 0.5]}, "D1"]
  ]
}
```

- `net` is the net's name, as a string entry would spell it.
- `at_um` is the anchor point of one of that net's drawn labels, in
  micrometres in the top cell's coordinate frame — the same points
  `klt extract` reports as `nets[].label_positions_um`. A label inside a
  placed cell is at its placed position. Each coordinate may differ from the
  label's by at most 0.0005 um.
- The selector binds the one net of that name with a drawn label there. No
  such net, or more than one (labels stacked at one point on two unconnected
  layers), is an application error (exit 1) naming the net and the point.
- It needs `layout.file`: a pre-extracted `layout.netlist` carries no label
  positions, so a selector there is an application error.
- Only the layout side takes a selector. The reference net is a string.
- Two entries that pair *different* layout nets of one name with the same
  reference net are an application error: a reference net matches only one.
- `same_nets_applied` records a selector as written, so `--check --rerun`
  rebinds the same net. A string entry is still recorded by resolved name.

A refused selector pairing is a `hints.rejected` entry like any other. Its
`net.layout` is the shared name, so read `net.reference` to see which entry it
was; `layout_id` is shared by same-named nets, and `layout_anchor` or
`layout_structural_id` in `net_correspondence` tells them apart.

A selector pairs nets, not instances. If one block's nets are hinted to
reference nets belonging to two different blocks, the result is
`status: "mismatch"`, which KLayout may report as `device.unmatched` rather
than as `hints.rejected`.

#### `hints.rejected`: a declared `hints.same_nets` pairing the comparer refused

Every `hints.same_nets` entry is passed to `NetlistComparer.same_nets(...,
must_match=True)` — a hard assertion, not a suggestion. If the comparer does
not end up confirming a declared pair as an actual net match, the caller's
assertion was refused, and `klt lvs` reports that refusal as one
`category: "hints.rejected"`, `severity: "error"`, `side: "both"` entry per
unhonored pair, `net: {"layout": <layout net name>, "reference": <reference
net name>}` naming both sides exactly as declared in the request. This is
detected structurally — after `compare()` runs, each declared pair is checked
against the comparer's own record of every net pairing it actually confirmed
— not by parsing `NetlistComparer`'s own log text (which is version-dependent
and, per this repo's own testing, sometimes empty; see the `description`
field's own contract above). A run with every declared `hints.same_nets` pair
honored produces zero `hints.rejected` entries. `hints.equivalent_pins` has no
comparable "rejected" outcome (it declares swappable pins, not an assertion
about a specific pairing) and never produces this category.

**Two refusal shapes, two `description` texts (issue #1484).** A declared pair
can be refused in either of two ways, and the `description` says which:

- *The comparer never associated the two nets at all* — "…the comparer did not
  confirm it as a topological match". The declared correspondence is simply not
  one the comparer can make.
- *The comparer associated the pair and then flagged it* — "…the comparer
  associated the two nets and found them not identical topologically". The two
  nets **are** each other's counterparts, but something structural about them
  differs, so the `must_match=True` assertion still fails. **The real
  difference is reported separately in the same `mismatches[]`** (a
  `device.property`, `device.unmatched`, `net.*` entry elsewhere in the same
  circuit); fix that and the hint becomes unnecessary. Re-declaring the hint,
  or restating it differently, cannot resolve this shape.

**A `hints.same_nets` entry cannot clear a `topology` "name/identity conflict"
entry — and it does not need to.** `NetlistComparer` pairs two *topologically
identical* nets whose names differ on each side with **no finding at all**: it
does not compare net names. The composition pattern where a flattened
hierarchical reference calls a node `fb` and the flat layout calls it `out`
therefore needs no hint. It follows that a `topology` "nets were paired despite
a name/identity conflict" entry only ever arises for a pair that is *not*
topologically identical — the second refusal shape above — so the fix is always
the underlying structural difference, never the hint. Declaring the hint for
such a pair does not make the report worse (the narrower `hints.rejected` entry
*replaces* the `topology` duplicate rather than being added alongside it, since
both describe the one comparer event), but it does not make it better either.

Where `hints.same_nets` *does* pay off is the ambiguous-pairing case: a
symmetric structure the comparer resolves on its own and reports as a
`topology`/`"warning"` entry (see "Ambiguous net pairing" above). Declaring the
correspondence there removes the ambiguity — and the warning — outright.

**Automatic top-level pin anchors use this same category (issue #2692).**
`options.anchor_top_level_pins` declares the identical assertion for every
top-level pin name present on both sides (see "Top-level pin anchoring"
above), so a boundary pin whose two sides disagree is reported here too —
one entry per refused pin, with `details.anchored_top_level_pin` naming the
pin that licensed the assertion (`details` stays `null` for a hand-written
`hints.same_nets` refusal, so the two are always distinguishable) and a
`description` that points at the option rather than at a request hint. Such
an entry is **not** a malformed request: it is the finding the anchoring
exists to produce — most often a permuted bus on a black-box macro, where
every bit is topologically interchangeable and only the pin names can tell
the two wirings apart. Set `options.anchor_top_level_pins: false` to go back
to comparing those nets on topology alone.

**A refused anchor whose pin is open (issue #9928).** The anchor of a
top-level pin that is open on the layout side (see `pin.open` above) is
refused too, since its layout net touches nothing. That entry stays, but it
carries `details.pin_open: true` beside `anchored_top_level_pin`, and its
`description` names the open pin as the reason the pairing failed and points
at the `pin.open` entry for that pin in the same `mismatches[]`: it blames no
permuted bus and does not advise switching anchoring off, which would not
wire the pin. `pin_open` is what tells an open pin from a swapped one; an
entry without it keeps the permuted-bus text above.

**Connectivity-derived anchors use this same category (issue #9146).** A
pair `options.derive_net_anchors` asserted and the comparer did not confirm
is reported the same way — one entry per refused pair, with
`details.derived_net_anchor` naming the derivation method and a
`description` that points at the option rather than at a request hint. The
two refusal shapes above apply unchanged: when the comparer associated the
two nets and found them not topologically identical, the structural
difference is reported separately in the same `mismatches[]` and is what to
resolve. See "Derived net anchors" above.

#### `hints.constant_nets`: explicit constant-net binding (issue #3014)

`hints.constant_nets` is the first-class form of the tie-net declaration
described under "Top-level pin anchoring": it states which layout node carries
each reference constant, so a swapped pair of tie bits is caught.

```json
{ "hints": { "constant_nets": { "__CONST0__": "LO", "__CONST1__": "HI" } } }
```

With the layout's `LO`/`HI` wired to the macro pins the reference ties to
`1'b0`/`1'b1`, the run reports `match`; with the two tie nodes swapped it
reports `mismatch`. **Opt-in boundary:** nothing here is inferred, and
`options.anchor_top_level_pins` does not reach interior constant nets, so a
request that omits the hint compares those nets on topology alone, exactly as
before.

Two entries make a bound run attributable:

- A binding the comparer refuses is a `hints.rejected` entry whose
  `details` is `{"declared_constant_net": "<constant>"}` — distinct from a
  hand-written `hints.same_nets` refusal (`details: null`) and from an
  automatic anchor's (`details.anchored_top_level_pin`).
- A run that applied any binding emits one `severity: "warning"`
  `hints.constant_nets_declared` entry naming the bindings in
  `details.constant_nets`. It never changes `status`, and is separate from
  `topology.top_level_pins_anchored`.

The applied bindings are echoed as the top-level `constant_nets_applied` field
and replayed by `--check --rerun`.

#### `hints.short_nets_applied`: a mask-option reference was resolved to one concrete code before comparing

Only possible when `request.hints.short_nets` is given (issue #2653,
`"engine": "klayout"` only).

**The gap this closes.** A mask-option (metal-option/probe-pad/e-fuse trim)
block's schematic states every option *behaviourally* in one netlist: each
link is a resistor whose value is an expression over a code parameter (e.g.
`{1e-3 + 1e12*(floor(code/1)-2*floor(code/2))}`), evaluating to a near-zero
"drawn/shorted" sentinel or a near-infinite "cut/absent" sentinel. The drawn
layout realizes exactly one code — a shorted link is real metal with **no
fabricated device at all**, and a cut link is simply absent, never a
resistor either way. Without this hook, every link resistor the reference
declares is an unmatched `device.unmatched` device (the layout has none of
them), and a shorted link's two reference nodes stay distinct while the
layout has them tied into one net, so net correspondence fails too — there
is no way to tell `klt lvs` "compare against option code 128" at all.

`hints.short_nets` resolves this *before* `NetlistComparer` is constructed:
every reference net group named under `"nets"` is merged into one net
(`klayout.db.Circuit.join_nets()`), and every reference device named or
matched by a glob under `"devices"` is removed
(`klayout.db.Circuit.remove_device()`) — both "drawn" and "cut" link
devices, since neither has a fabricated counterpart in a correctly drawn
layout. Every application is disclosed as one `severity: "warning"`,
`category: "hints.short_nets_applied"`, `side: "reference"` entry naming
every merged net group and every dropped device, the same discipline
`device.bulk_reconciled` applies to its own reference-side normalisation — a
`"match"` reached through this hook is never silently indistinguishable from
a fully independent one:

```json
{
  "category": "hints.short_nets_applied",
  "severity": "warning",
  "description": "request.hints.short_nets resolved the reference to one concrete mask-option state before comparing: merged 1 reference net group(s) (['OUT', 'P0'] -> 'OUT|P0') and dropped 3 reference device(s) ('S0', 'S1', 'S2') -- this resolution was asserted by the request, not read from the reference netlist's own device values, so this dimension of the compare is not independently verified (see docs/cli/lvs.md, 'hints.short_nets_applied')",
  "side": "reference",
  "net": null,
  "device": null,
  "property": null,
  "details": {
    "merged_nets": [{"members": ["OUT", "P0"], "merged_net": "OUT|P0"}],
    "dropped_devices": [
      {"name": "S0", "class": "RES"},
      {"name": "S1", "class": "RES"},
      {"name": "S2", "class": "RES"}
    ]
  }
}
```

**Worked example.** A 3-pad mask-option mux — `OUT` is wired by drawn metal
to exactly one of `P0`/`P1`/`P2` — stated behaviourally as:

```
.SUBCKT opt_mux OUT P0 P1 P2
RS0 OUT P0 1e-3
RS1 OUT P1 1e12
RS2 OUT P2 1e12
.ENDS opt_mux
```

A layout correctly drawn for code 0 (`P0` selected) never instantiates a
resistor for either link state — it simply declares `OUT` and `P0` the same
net, with `P1`/`P2` left unconnected:

```
.SUBCKT opt_mux OUT P1 P2
.ENDS opt_mux
```

Comparing the two directly fails: three unmatched reference devices, plus a
net-count mismatch (`OUT` and `P0` are two reference nets but one layout
net). Resolving the reference to code 0 first makes the compare clean:

```json
{
  "layout": { "netlist": "layout.spice", "top": "opt_mux" },
  "reference": { "netlist": "reference.spice", "top": "opt_mux" },
  "hints": {
    "short_nets": {
      "nets": [["OUT", "P0"]],
      "devices": ["S0", "S1", "S2"]
    }
  }
}
```

`status: "match"`, with the one `hints.short_nets_applied` disclosure above
as the only `mismatches[]` entry (beyond the usual, unrelated
`device.geometry_not_compared`/zero-instance-class housekeeping entries —
see "Negative controls" and `device.geometry_not_compared` above).

Notes on the semantics:

- **Scoped to the selected top circuit only.** Both `"nets"` and
  `"devices"` resolve against `reference_circuit` — the same circuit
  `hints.same_nets`/`hints.equivalent_pins` scope their own net/pin lookups
  to — not every circuit in the reference netlist. A hierarchical reference
  whose option construct lives inside a called subcircuit is out of scope
  for this hook as written.
- **`"nets"` entries merge two or more reference net names into one.** Net
  names are matched exactly (a mask-option block's own node names are
  caller-authored, unlike a device-class/model name, so there is no
  SPICE-reader-upper-casing ambiguity to paper over here). The merged net's
  own name becomes KLayout's own comma-joined label (`"OUT,P0"`), which this
  report normalises to the same pipe-joined spelling (`"OUT\|P0"`) `klt
  extract`'s own `merged_net_labels[].net` already uses for a physically
  shorted net with two drawn labels — reused rather than re-derived.
  `join_nets()` also folds the two nets' own top-level pins (when present)
  into one, comma-named pin — exactly the "one net, two names" shape a
  correctly-drawn, physically-shorted layout's own extracted netlist already
  has, so the two sides' pin counts agree without any further adjustment.
- **`"devices"` entries drop reference device instances**, by exact name or
  `fnmatch.fnmatchcase` glob pattern (matched case-insensitively). Names are
  matched against the reference netlist's own `expanded_name()` spelling —
  `NetlistSpiceReader` strips a SPICE element-type prefix letter and
  upper-cases the rest, so a card written `rs1 ...` reads back as device
  `"S1"`, the same spelling every other `mismatches[].device.reference`
  field in this report already uses, not the raw `"RS1"` written in the
  source SPICE. A single glob (e.g. `"S*"`) can name every link device in
  one entry instead of one per bit.
- **Interior nodes a dropped device emptied are purged**, the same
  `options.combine_devices`-style cleanup that keeps `counts.nets.reference`
  and `mismatches[]` from being inflated by nets with nothing attached —
  except a genuinely-unused top-level pin's net, which is always kept (the
  same scoping `_purge_emptied_nets` applies everywhere else in this
  module).
- **Looked up by key presence, not truthiness** (matching
  `options.combine_devices_per_circuit`'s own convention): an absent
  `hints.short_nets` key is a clean no-op, while a *present* key that is not
  a non-empty JSON object naming at least one of `"nets"`/`"devices"` is a
  request error — an empty `{}` almost always means the caller forgot to
  fill in the hint, not that they meant nothing to apply.
- **Malformed or unresolvable entries are application errors (exit 1)**,
  never silent no-ops — a reference net name that does not resolve, a net
  group with fewer than two names, a device pattern that matches nothing, a
  non-list/non-string entry, and use with `"engine": "netgen"` all raise,
  matching `hints.same_nets`'s own "a typo'd hint should be visible"
  convention.
- **It runs first, before every other reference-side normalisation in this
  module** (`reference.device_bulk`, the `subckt-call` placeholder-value
  exclusion, `options.compare_parameters`) — those hooks, and the
  `device_parameter_coverage` summary, all see the already-resolved
  device/net set, exactly as they would for a reference hand-authored at
  that one option code to begin with.
- **It never changes `status`.** The entry is always `severity: "warning"`,
  so a request whose only finding is this one reports `status: "match"`
  with a nonzero `mismatch_count` — the same relationship
  `device.bulk_reconciled` has to a clean compare.
- **Opt-in only.** A reference with no option construct present, or a
  request that simply omits `hints.short_nets`, is completely unaffected —
  this hook changes nothing about any existing reference path.

**The series trim-ladder case.** The `opt_mux` example above has nothing
*but* links, which makes it easy to read but hides the common shape: a
precision trim ladder (voltage reference, ADC ladder, oscillator tuning
array) whose schematic carries `N` series **unit devices** plus one
behavioural link per unit that shorts it out when its code bit is set:

```
.SUBCKT ladder IN OUT
RU0 IN   N001 1k
RU1 N001 N002 1k
RU2 N002 N003 1k
...                       (N unit devices)
RS0 IN   N001 1e-3        {code bit 0 set   -> link drawn, RU0 shorted out}
RS1 N001 N002 1e12        {code bit 1 clear -> link cut}
RS2 N002 N003 1e-3        {code bit 2 set   -> link drawn, RU2 shorted out}
...                       (one link per option bit)
.ENDS ladder
```

A shorted-out unit device is **still fabricated** — real silicon with drawn
metal across it — so it still appears in the extracted layout netlist, with
both of its terminals on the merged net. Only the links are never devices.
So the request drops every link and merges each drawn link's node pair:

```json
{
  "hints": {
    "short_nets": {
      "nets": [["IN", "N001"], ["N002", "N003"]],
      "devices": ["S*"]
    }
  }
}
```

All `N` unit devices then match 1:1 — including the shorted-out ones, whose
terminals both land on a merged net on *both* sides — and the ladder's
`N + 1` nodes collapse to `N + 1 − (drawn links)` nets on both sides. The
caller decodes the option code and states the resulting short/drop set;
`klt lvs` does not evaluate the `{…}` expressions itself (see "Scoped to the
selected top circuit only" above for the other deliberate limit).

#### `hints.layout_short_nets_applied`: layout nets the request merged before comparing

Only possible when `request.hints.layout_short_nets` is given (issue #5632,
`"engine": "klayout"` only; issue #11557 extends the category to
`"engine": "klayout-runset"`, where it discloses each tap-device tie the
comparison wrapper applied -- see "Layout ties: `hints.layout_short_nets`"
under "klayout-runset" above and the last note below).

**The gap this closes.** With `klt extract --abstract-cells
--abstract-cell-lef`, a std cell's substrate pin (sky130 `VNB`) is merged
into the cell's black box and bound — without probing (#4571) — to the
deck's synthesized substrate global (`vsubs` by default). Nothing in the
emitted netlist ties `vsubs` to a rail: the well/substrate tap cell is
itself abstracted, and its PDK LEF declares only `VGND`/`VPWR`. A
`gate-level-verilog` reference that connects each instance's body pin to the
rails therefore cannot match — one `net.unmatched` for the substrate global
plus a `topology` error on essentially every body-pinned instance — and
`hints.same_nets` cannot fix it (that asserts a *pairing*; the layout
genuinely has two nets where the reference has one, so it reports
`net.split`). The caller must be able to say "the layout's substrate global
and its ground rail are the same net", the same way `hints.short_nets` says
it for a mask-option reference.

`hints.layout_short_nets` merges this *before* `NetlistComparer` is
constructed — and before `options.flatten_layout`, the
`options.combine_devices*` steps and the gate-level power-only prune (which
would otherwise remove the one instance that could carry the tie), so the
merged net survives every one of them. Every applied group is disclosed as
one `severity: "warning"`, `category: "hints.layout_short_nets_applied"`,
`side: "layout"` entry — the disclosure is the point: the tie was asserted
by the request, not read from the layout, so a `"match"` reached through it
does not prove the layout connects these nets on its own:

```json
{
  "category": "hints.layout_short_nets_applied",
  "severity": "warning",
  "description": "hints.layout_short_nets merged 2 layout net(s) (vsubs, VGND) into one net 'VGND|VSUBS' on layout circuit 'bodytie_probe' before comparing -- this tie was asserted by the request, not read from the layout, so a 'match' reached through it does not prove the layout connects these nets on its own (see docs/cli/lvs.md, 'hints.layout_short_nets_applied')",
  "side": "layout",
  "net": null,
  "device": null,
  "property": null,
  "details": {
    "members": ["vsubs", "VGND"],
    "merged_net": "VGND|VSUBS",
    "circuit": "bodytie_probe"
  }
}
```

**Worked example.** The abstract-cell probe above — one inverter and one
tap cell abutted in a row, rails drawn and labelled, every std cell
abstracted through its PDK LEF — emits:

```
.SUBCKT bodytie_probe A VGND VPWR vsubs
Xsky130_fd_sc_hd__inv_1_0 A VGND vsubs VPWR VPWR \$4 sky130_fd_sc_hd__inv_1
Xsky130_fd_sc_hd__tapvpwrvgnd_1_0 VGND VPWR sky130_fd_sc_hd__tapvpwrvgnd_1
.ENDS bodytie_probe
```

`vsubs` reaches the inverter instances' `VNB` pins and nothing else. Against
a PG-pin reference whose instances tie `VNB` to `VGND`, the compare fails on
topology. Asserting the tie makes it clean:

```json
{
  "layout": { "netlist": "layout.spice", "top": "bodytie_probe" },
  "reference": { "netlist": "reference.spice", "top": "bodytie_probe",
                 "form": "gate-level-verilog" },
  "hints": { "layout_short_nets": { "nets": [["vsubs", "VGND"]] } }
}
```

`status: "match"`, with the one `hints.layout_short_nets_applied` disclosure
above as the only `mismatches[]` entry — a request whose only finding is
this entry reports `status: "match"` with a nonzero `mismatch_count`, the
same relationship `device.bulk_reconciled` has to a clean compare.

Notes on the semantics:

- **Scoped to the layout's selected top circuit only**, mirroring
  `hints.short_nets`' reference-side scoping (the same circuit
  `hints.same_nets`/`hints.equivalent_pins` scope their own lookups to, on
  the layout side). A layout net that lives only inside a called subcircuit
  is out of scope for this hook as written.
- **Names match exactly** (`Circuit.net_by_name()`), mirroring
  `hints.short_nets`: layout node names are caller-authored, so there is no
  SPICE-reader-upper-casing ambiguity to paper over. The merged net's
  reported name is the pipe-joined `merged_net_labels` spelling
  (`"VGND|VSUBS"`).
- **`join_nets()` folds the two nets' own top-level pins** into one,
  comma-named pin, exactly as the reference-side hook documents — the same
  "one net, two names" shape a correctly-tied layout's own extraction would
  have.
- **A group naming the same net object twice is a no-op** (e.g. a third
  entry repeating a name already folded by its own group's first join); a
  *later group* re-naming an already-joined net is an application error,
  because the folded name no longer resolves — a real request typo, not a
  harmless repeat.
- **Malformed or unresolvable entries are application errors (exit 1)**,
  never silent no-ops — a layout net name that does not resolve, a group
  with fewer than two names, a non-string entry, a non-object value, an
  object naming no `nets` key, and use with `"engine": "netgen"` all raise,
  matching `hints.short_nets`'s own convention.
- **It runs early — before flatten, combine and the power-only prune** (the
  constraint `options.finfet_bulk`'s hierarchy walk already records for a
  layout-side `join_nets`), so the merged net is what every later stage
  sees, and the tie survives `options.flatten_layout: true`.
- **It never changes `status`.** The entry is always `severity: "warning"`.
- **Opt-in only.** A request that omits the key is byte-identical to before
  this hook existed; `klt lvs` never infers the tie. The extract-side
  `warnings[]` entry for an isolated substrate global (see
  `docs/cli/extract.md`, "Cell-level (black-box + pins) abstraction") is
  what points a caller at this hint in the first place.
- **On `"klayout-runset"` (issue #11557) the entry discloses a tap-device
  tie, not an unconditional merge.** One entry per `[rail, body_net]` tie
  the comparison wrapper applied in a circuit of the extracted layout
  netlist: per circuit, the `nets` pairs in request order, then the bodies
  each `taps` selector resolved (issue #12166; `members` then holds the rail
  and the resolved body, `$<n>` when unlabelled). The runset then compared. The
  `description` names the circuit, the nets and the tap classes removed;
  `details` adds `taps` (`{<tap class>: <devices removed>}`) beside the
  `klayout`-engine keys:

  ```json
  {
    "category": "hints.layout_short_nets_applied",
    "severity": "warning",
    "description": "hints.layout_short_nets asserted a drawn tie on layout circuit 'TOP': removed 1 tap device(s) ({'ptap1': 1}) bridging 'vss' and 'sub' and joined the body net into the rail before the runset compared -- this tie was asserted by the request, not read from the layout, so a 'match' reached through it does not prove the tap is drawn (see docs/cli/lvs.md, 'hints.layout_short_nets_applied')",
    "side": "layout",
    "details": {
      "circuit": "TOP",
      "members": ["vss", "sub"],
      "taps": {"ptap1": 1},
      "merged_net": "vss"
    }
  }
  ```

  Nothing is joined that a tap device (a two-terminal resistor-class
  device) does not already bridge; a pair or selector no tap answers, or a
  name no circuit resolves, is an application error (exit 1), and a tap no
  asserted tie covers is left for the compare to report.

#### `reference.source_card_applied`: an independent source card was removed from the reference before it was read

Only possible when `request.reference.source_cards` is given (issue #9183,
`"engine": "klayout"`; and since issue #9316 the `"klayout-runset"` engine,
where every entry is an `"open"` — the card was removed from the staged copy
the runset read, `joined` is always `false`, and the entry never touches
`status` or `coverage` there either). See "Independent source cards (opt-in):
`reference.source_cards`" above for the request field and its semantics.

One `severity: "warning"`, `category: "reference.source_card_applied"`,
`side: "reference"` entry per removed card — the disclosure is the point: the
treatment was asserted by the request, not read from the reference netlist,
so the source's own connection is a dimension of the compare that was **not**
verified:

```json
{
  "category": "reference.source_card_applied",
  "severity": "warning",
  "description": "request.reference.source_cards removed source card 'I1' (I) on nodes 'p' and 'a' of reference circuit 'dut' (line 4) before the reference was read and applied the requested treatment \"open\" to its nodes: the two nets stay distinct unless something else joins them -- this treatment was asserted by the request, not read from the reference netlist, so the source's own connection was not compared (see docs/cli/lvs.md, 'reference.source_card_applied')",
  "side": "reference",
  "net": null,
  "device": null,
  "property": null,
  "details": {
    "element": "I",
    "instance": "I1",
    "nodes": ["p", "a"],
    "circuit": "dut",
    "line": 4,
    "action": "open",
    "joined": false
  }
}
```

| `details` key | Meaning |
| ----- | ----- |
| `element` | The card's element letter, upper case (`I` or `V`). |
| `instance` | The card's instance name as the file spells it (`I1`). |
| `nodes` | The card's two node names in card order, as the file spells them. |
| `circuit` | The `.subckt` that encloses the card, as the file spells it; `null` for a card outside every `.subckt`. |
| `line` | The one-based line of the card's first physical line in the reference file. |
| `action` | The treatment applied: `"open"` or `"short"`. |
| `joined` | Whether the entry joined two nets. Always `false` for `"open"`. For `"short"`, `true` when the two nodes were two nets and are now one; `false` when there was nothing to join — a node only the source touched is not a net once the card is gone — and the description says which node. |

For the issue's `V1 p a 1.2` under `{"V": "short"}`, `details` is
`{"element": "V", "instance": "V1", "nodes": ["p", "a"], "circuit": "dut",
"line": 4, "action": "short", "joined": true}` and the description reads
`… applied the requested treatment "short" to its nodes: nets 'p' and 'a' are
joined in that circuit …`. The joined net's reported name is KLayout's own
comma-joined label (for example `"A,P"`).

`category_counts` counts one entry per removed card, and the category never
appears in `category_error_counts`. A request whose only finding is this
entry reports `status: "match"` with a nonzero `mismatch_count`, the same
relationship `device.bulk_reconciled` has to a clean compare.

#### `reference.ideal_passive_dropped`: an ideal passive card was dropped from the reference before the runset read it

Only possible when `request.reference.ideal_passives` holds a drop entry,
`{"drop": "open" | "short"}` (issue #11087), on the `"klayout-runset"`
engine with `sg13g2.lvs` or `sg13cmos5l.lvs`. See "Value-only passives on
the IHP runsets" above for the request field and its semantics.

One `severity: "warning"`, `category: "reference.ideal_passive_dropped"`,
`side: "reference"` entry per dropped card, with the `details` keys of
`reference.source_card_applied` — the disclosure is the point: the removal
and its treatment were asserted by the request, not read from the reference
netlist, so the passive's own connection is a dimension of the compare that
was **not** verified:

```json
{
  "category": "reference.ideal_passive_dropped",
  "severity": "warning",
  "description": "request.reference.ideal_passives removed passive card 'Rs' (R) on nodes 'coil' and 'out' of reference circuit 'dut' (line 4) before the reference was read and applied the requested treatment \"short\" to its nodes: node 'out' is rewritten to 'coil' on every other card of that circuit -- this treatment was asserted by the request, not read from the reference netlist, so the passive's own connection was not compared (see docs/cli/lvs.md, 'reference.ideal_passive_dropped')",
  "side": "reference",
  "net": null,
  "device": null,
  "property": null,
  "details": {
    "element": "R",
    "instance": "Rs",
    "nodes": ["coil", "out"],
    "circuit": "dut",
    "line": 4,
    "action": "short",
    "joined": true
  }
}
```

`element` is `R`, `C` or `L`; `nodes` are the card's two node names as the
file spells them, whatever an earlier drop's join made of them; `action` is
the drop's `"open"` or `"short"`. `joined` is `false` for `"open"`, and for
`"short"` is `true` only when another card of that circuit named the
rewritten node — the description then says which node was rewritten to which,
or that nothing was joined because the node had no other connection or the
two nodes were already one net.

`category_counts` counts one entry per dropped card, and the category never
appears in `category_error_counts`. A request whose only findings are these
entries reports `status: "match"` with a nonzero `mismatch_count`, the same
relationship `reference.source_card_applied` has to a clean compare. The
entries are echoed through `reference_conversion.ideal_passives` and
recomputed by `--check --rerun`.

#### `reference.parameter_dropped`: the conversion dropped an instance parameter of a reference card

Only possible with `reference.form: "subckt-call"` (issue #10538,
`"engine": "klayout"` and `"netgen"`). The conversion to the plain-element
form carries a device card's geometry, and expands or checks a multiplier.
A short stated list of MOS parameters is ignored (below); every other
instance parameter is dropped, because the plain-element card has nowhere to
put it. The compare then runs as if the card did not state the parameter. A
simulator reading the same card does not: gf180mcu's `ppolyf_u_1k`
subcircuit computes its body length as `s*(r_length-2*r_dl)`, so a card with
`s=2` simulates with twice the resistance of the layout it matched.

One `category: "reference.parameter_dropped"`, `side: "reference"` entry per
device class that dropped any parameter. It is `severity: "warning"` unless
`options.strict_reference_parameters` is set:

```json
{
  "category": "reference.parameter_dropped",
  "severity": "warning",
  "description": "reference device class 'ppolyf_u_1k' was converted from 1 subcircuit-call card(s) (request.reference.form: \"subckt-call\") and the conversion did not carry instance parameter(s) 's' on X1 in 'r' -- each was dropped before the compare, which ran as if the card did not state it: a 'match' does not confirm the layout agrees with it, and a simulator reading the same card may see a different device. Parameters the conversion read for this class: 'r_length', 'r_width'. Take a parameter the card should not state out of the reference, or set options.strict_reference_parameters to fail the run on it (see docs/cli/lvs.md, 'reference.parameter_dropped')",
  "side": "reference",
  "net": null,
  "device": {"layout": null, "reference": null, "class": "ppolyf_u_1k"},
  "property": null,
  "details": {
    "device_kind": "resistor",
    "cards": 1,
    "read_parameters": ["r_length", "r_width"],
    "ignored_parameters": [],
    "dropped_parameters": [
      {
        "parameter": "s",
        "instance_count": 1,
        "instances": [{"instance": "X1", "circuit": "r"}],
        "instances_truncated": false
      }
    ]
  }
}
```

| `details` key | Meaning |
| ----- | ----- |
| `device_kind` | The converted device family: `"mos"`, `"resistor"`, `"capacitor"`, `"bipolar"`, `"diode"`, `"inductor"` or `"varactor"`. |
| `cards` | How many reference cards of this class were converted. A card with `m=2` counts once. |
| `read_parameters` | Sorted names of the parameters the conversion used on at least one card of the class. |
| `ignored_parameters` | Sorted names, stated on at least one card of the class, that are on the conversion's ignored list for the device kind. `[]` for every kind but `"mos"`. They are not what the entry is about and never raise one. |
| `dropped_parameters` | One object per dropped parameter, sorted by name. |
| `dropped_parameters[].parameter` | The parameter name, lower-cased. |
| `dropped_parameters[].instance_count` | How many cards of the class state the parameter and had it dropped. |
| `dropped_parameters[].instances` | The first 20 of those cards in conversion order: `instance` is the card's instance name as the file spells it (`X1`, `XM3`, `C7`), `circuit` the `.subckt` that encloses it, lower-cased, or `null` for a card outside every `.subckt`. |
| `dropped_parameters[].instances_truncated` | `true` when `instance_count` is more than 20. `instance_count` always carries the full number. |

**Read, ignored and dropped.** Each parameter a card states is one of three:

- *Read*. The parameter shapes the converted card (for example, capacitor
  dimensions), states a unit count (`m`, `nf`, `mf`, `mult` or `ng`), or repeats
  a count the card already carries. On a sky130 bipolar, xschem writes both
  `m=8` and `mult=8` for the eight emitters represented by `NE=8`. A bipolar
  `m=8` alone and a MOS `ng=2` are both reported as dropped.
- *Ignored*: it is on the conversion's stated not-carried list for the
  device kind. The list has entries for MOS only: `ad`, `as`, `pd`, `ps`,
  `nrd`, `nrs`, `sa`, `sb` and `sd`, the schematic's estimates of
  layout-dependent parasitics, which `klt extract` does not carry either;
  and non-unit `mult`, which is only checked to be numeric (see "Conversion (opt-in)"
  above). They are listed and raise no entry.
- *Dropped*: anything else, and the entry names it. Either the conversion
  never looked at it, or it checked the value and left it off the card. There
  are two of the second kind. A multiplier the conversion does not expand
  (`nf`/`m`/`mult`/`mf` on a resistor or a diode, `nf`/`mult`/`mf` on a
  capacitor, `mf` on a MOS card) is refused only above 1, so `m=0.5` or `m=0`
  converts as if it were not stated, while a simulator halves the current of
  a resistor card with `m=0.5`. And a diode's `pj` has no effect when the
  card also states `perim`.

Each card is judged on its own, so one name can be in both `read` and
`dropped`: a resistor class with `m=1` on one card and `m=0.5` on another
lists `m` in both, and the entry names the second card only. The ignored list
depends on device kind. A resistor card with `ad=1p` lists `ad` as dropped.

A parameter the PDK's subcircuit declares and a name no model defines are
reported alike: the conversion does not read the PDK's model files, so it
cannot tell them apart. An unmapped parameter is reported even when the
schematic spells out the model default, for example `par=1`.

The ignored list exists because a schematic exporter writes those parameters
on every MOS card. An xschem sky130 card such as

```
XM1 y a vss vss sky130_fd_pr__nfet_01v8 L=0.15 W=1 nf=1 ad=0.29 as=0.29 pd=2.58 ps=2.58 nrd=0.29 nrs=0.29 sa=0 sb=0 sd=0 mult=1 m=1
```

reports `read: ["l", "m", "mult", "nf", "w"]`, `ignored: ["ad", "as", "nrd",
"nrs", "pd", "ps", "sa", "sb", "sd"]`, `dropped: []` and no entry, so a clean
compare of such a reference keeps `mismatch_count: 0`, also under the strict
option. Ignored is not verified: the compare says nothing about those values
either. A MOS parameter off the list, `dtemp=5` for one, is dropped and
raises the entry.

**Reading the result.** `reference_parameter_coverage` carries the same
listing for every converted class, including the classes that dropped
nothing, so the baseline `X1 a b cap_mim_2f0_m4m5_noshield c_length=10u
c_width=20u` reports `read: ["c_length", "c_width"]`, `ignored: []`,
`dropped: []` and no entry. Adding `par=2` reports `dropped: ["par"]` and one
entry naming `X1`. Three ways to act on it:

- Take the parameter out of the reference when the card should not state it.
- Set `options.strict_reference_parameters: true` to fail the run on any
  dropped parameter: every entry becomes `severity: "error"`, `status` is
  forced to `"mismatch"` and the CLI exits 3, also when the compare itself
  paired every device and net.
- Leave the option off and apply your own list of acceptable parameters to
  `reference_parameter_coverage[].dropped`, when the reference states a
  dropped parameter you accept: the strict option takes no allow-list.

`category_counts` counts one entry per device class. Under the default
warning the category never appears in `category_error_counts`; under the
strict option it counts every entry.

**Not covered.** A plain-element card is not converted: it keeps its own
parameters for KLayout's reader, and nothing here reports one the reader
drops. That is every plain `M` card, and a plain `R` or `C` card that states a
value: `R1 a b sub 10000 ppolyf_u_1k L=10u W=1u s=2` raises no entry, also
under the strict option, while the same card without the `10000` takes the
conversion and does. `layout.form: "subckt-call"` converts a layout netlist
the same way and is not reported here. The `"klayout-runset"` engine stages
its own reference and carries neither the block nor the entry.

**Cells outside `reference.top`.** The conversion covers the whole reference
file and every file it includes, so a dropped parameter in a `.subckt` that
`reference.top` never instantiates is listed too, raises the entry and fails a
strict run. `dropped_parameters[].instances[].circuit` names the cell.

#### Net-merge/net-split classification (a documented simplification)

`NetlistComparer`'s own event stream does not label a net mismatch as
"merged" or "split" — it only reports individual net-pairing events. This
command distinguishes the three net categories from the *pattern* of
co-occurring events: an isolated, one-sided unmatched net (no counterpart on
the other side, and nothing else nearby) is `net.unmatched`. When a
one-sided leftover net on the **layout** side co-occurs with a differently-
named net pairing, it is classified `net.split`; the mirror case (a leftover
on the **reference** side) is `net.merged`. This heuristic is verified
against synthetic single-defect merge/split fixtures in `tests/test_lvs.py`,
but — like `klt extract`'s documented curated-deck connectivity limits — is
not a formal proof for every possible multi-defect input; a compare run with
several independent net defects at once may classify some of them
generically (`topology`) rather than precisely.

**A `net.split` / `net.merged` entry is a classification of an unmatched
object, not proof that a net was split or merged** (issue #10817). The
comparer reports a net it could not pair and the pairings it made anyway;
the label follows from their co-occurrence, and the entry's `description`
says so. Read the two categories as "unmatched nets in a component that also
holds a renamed pairing". KLayout's comparer does not backtrack, so on a
flat block one cell's difference can leave unmatched nets in cells that
compare clean on their own: before reading these entries as layout
differences of a named cell, compare that cell by itself.
Equal net totals on the two sides do not rule a merge or a split out (one
merge plus one split leaves the totals equal), so totals never confirm or
suppress the label. There is at most one entry per category per distinct
net: the compare scope and raw net name together with its circuit-local
terminal and pin identifiers identify the net. Two nets of one circuit
that share a name — which is what a flattened compare produces for every
copy of a cell's internal nets — keep an entry each, even when their
displayed attachment strings (`net.*_structural_id`) coincide. KLayout's
comparer reports a net once per compare (checked on `klayout` 0.30.14), so a
name repeated across many entries of a real report refers to many nets.
Their circuit, structural id and `layout_anchor` fields provide additional
context where available.

**"Co-occurring" means *in the same weakly-connected component*, not
"anywhere in the same compare run"** (issue #1533). Composing a second,
electrically unrelated block into the same top circuit — via `klt
gen-compose` or otherwise — does not change how the first block's own nets
are classified, as long as the two share no connectivity and no net the
comparer pairs across them: each block's events are pooled and matched
separately. Before this scoping, one unrelated block contributing a single
renamed net pairing was enough to rewrite every isolated `net.unmatched`
elsewhere in the run as `net.split` — and, since the merge/split branch does
not apply the `device.property` collateral downgrade (see "Negative
controls"), to promote an already-tolerated `severity: "warning"` finding to
`"error"` with no change to that block's own geometry or connectivity.

The components are taken over the layout and reference netlists' own
device/subcircuit connectivity, *glued together along the pairings the
comparer itself made*. That gluing is what keeps a genuine split classified
as `net.split`: splitting a net severs its fragments' layout-side connection
by construction (a broken series chain leaves two disconnected layout
pieces), but both fragments still reach the single reference net they came
from through the surrounding matched nets, so they stay in one pool.

## `--check` / `--rerun`

A `klt lvs --format json` report is often committed as evidence alongside a
design (e.g. as a `klt signoff` manifest citation), but nothing previously
let a consumer *verify* that a committed report still reproduces against the
current layout/reference/deck/tool version without hand-rolling a
normalize-and-diff (issue #1106). `klt lvs --check <report.json>` closes
that gap:

```
klt lvs --check design.lvs.json                  # cheap mode (default)
klt lvs --check design.lvs.json --rerun           # full mode
```

`--check` is mutually exclusive with the positional `<request>` argument —
the layout/reference paths, engine, and (when used) extraction deck are all
read from `<report.json>` itself, not given again on the command line.

**Explicit inputs (issues #2699, #5845).** When the report cannot locate its own
input — a `scope: "external"` run, a committed nested-repo report whose
recorded relative path is ambiguous, or a grading clone laid out differently
from the producing one — supply the input yourself alongside `--check`:
`klt lvs --check design.lvs.json --layout design.spice --reference ref.spice [--rerun]`. The explicit input **always overrides** the report's recorded
one (not only when that one is unresolvable), the same rule on `klt drc`,
`klt extract` and `klt lvs`; its hash is compared against the report's
recorded `environment.layout_sha256`/`environment.reference_sha256`, and the
deck hashes are unaffected, so a file that disagrees reports
`status: "drifted"` rather than being silently accepted. A relative path
resolves against the current directory. Without an override nothing changes:
the recorded field is resolved exactly as described above, and an
external-scope side still reports `actual: null` / the clean "no field to
rerun" error.
`--layout`/`--reference` without `--check` are clean errors (exit 1). Note
`--deck-file` applies to a fresh run (a runset, or a deck module under
`"klayout"`), never to `--check`.
An override replaces its side's whole include closure too, not only the
top-level hash: the includes are re-walked from the given file ("Cheap
mode" below). The pin-order digests of a `gate-level-verilog` report have
their own override and waiver, `--pin-order-file` and
`--skip-external-pin-order` (issue #9886, "Cheap mode" below).

When Git ignores `reference.netlist` in the checkout used by a standard
LVS report, text mode warns before inline extraction. The report stores
`reference` as `{"path": null, "scope": "external"}` and records
`environment.reference_sha256`. Keep the reference netlist and supply its
path when checking the report, for example
`klt lvs --check design.lvs.json --reference scratch/ref.spice`. With
`--format json`, the warning goes to stderr when a report is emitted. An
application error produces only the JSON error document on stderr.

Git is asked again when the report is built. A reference that becomes ignored
during the run is warned about then, and under `--format json` the warning
always agrees with the saved `reference`.

### Cheap mode (default)

Reconciles all three hashes an LVS report can carry (unlike `klt drc`'s
single input hash — see the `provenance`/`environment` fields
[`docs/json-contract.md`](../json-contract.md) documents): re-hashes
`layout`/`reference` (the paths exactly as the report echoes them back) via
`klayout_tools._provenance.sha256_file` and compares against
`environment.layout_sha256`/`environment.reference_sha256`; when the report
used an extraction deck (`provenance.deck` is non-`null`), also re-hashes
that deck's source and compares against `provenance.deck.content_hash` —
for a deck module (issue #11060) the recorded `deck_file` itself, resolved
from the checkout containing the report and never imported.
`provenance.input.content_hash` (issue #1969) gets no `checks[]` entry of its
own: it is by construction the `sha256:`-prefixed form of the very digest
`environment.layout_sha256` records for the very same file, so a moved layout
is already a hash-integrity **failure** via that entry — it is never silently
ignored, and a second entry would only report the same drift twice.
**No compare engine re-run.** Response shape:

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "design.lvs.json",
  "status": "match",
  "report_status": "mismatch",
  "report_error_count": 3,
  "checks": [
    {
      "field": "environment.layout_sha256",
      "expected": "<hex>",
      "actual": "<hex>",
      "match": true
    },
    {
      "field": "environment.reference_sha256",
      "expected": "<hex>",
      "actual": "<hex>",
      "match": true
    }
  ],
  "advisories": []
}
```

(A `provenance.deck.content_hash` entry is appended to `checks[]` only when
the original run used an extraction deck, and a
`provenance.extraction_deck.content_hash` entry when the report inherited the
deck that extracted its `layout.netlist` — `layout.extract_report`, issue
#11045 — compared the same way, against the installed deck it names.)
`status` is `"match"` only when
every `checks[]` entry's `match` is `true` — a report with no recorded hash
to compare against always renders that check `match: false`, never a false
pass.

**`status` is the check's verdict, not the LVS verdict (issue #11112).**
`"match"` above means *the recorded input digests still match*; it says
nothing about what that report concluded. The example is a committed
`mismatch` report whose inputs re-hash cleanly, and it verifies as
`status: "match"`, exit 0. So `status` reuses the token a fresh `klt lvs` uses for its **LVS**
verdict, where `match` means the layout matches the reference. Committed
mismatch reports are normal — negative controls and diagnosis probes are
recorded precisely so that `--check` can attest to them later — so
the report's own verdict is echoed beside the check's: `report_status` and
`report_error_count` are copied from the committed report's top-level
`status` and `error_count`, and each key is omitted when the report lacks
that field. A script gating a build on the LVS verdict must read
`report_status`, never `status`. Text output prints both lines directly
under `status:` in both modes (the shorter snippets below omit them):

```text
$ klt lvs --check control-report.json
report: control-report.json
status: match
report_status: mismatch
report_error_count: 3
  [OK] environment.layout_sha256
  [OK] environment.reference_sha256
```

A drifted report shows its committed verdict the same way (`status: drifted`
beside `report_status: match`): the echo is what the record said, not what the
check concluded about it.

**What cheap mode verifies.** It checks the recorded digests against the
files. It runs no compare, so `report_status` and `report_error_count` are
the stored values, copied as they stand: exit 0 does not show that those
inputs produce that verdict, and a report whose `status` field was edited by
hand still exits 0. Only a completed [`--rerun`](#full-mode---rerun) (its
result carries `fresh`) compares a fresh LVS result with the committed one.

**Deck drift alone (issue #11456).** Cheap mode includes
`"deck_only_drift": true` when one or more curated-deck hashes changed and
every check that ran produced a match or a verified curated-deck mismatch.
The key is **additive** (`schema_version` stays the same).

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "design.lvs.json",
  "status": "drifted",
  "report_status": "match",
  "report_error_count": 0,
  "checks": [
    {
      "field": "environment.layout_sha256",
      "expected": "<hex>",
      "actual": "<hex>",
      "match": true
    },
    {
      "field": "environment.reference_sha256",
      "expected": "<hex>",
      "actual": "<hex>",
      "match": true
    },
    {
      "field": "provenance.deck.content_hash",
      "expected": "sha256:c3f2cce4…",
      "actual": "sha256:51626a28…",
      "match": false
    }
  ],
  "advisories": [
    {
      "field": "provenance.klt_version",
      "report": "0.10.14.dev503+gd9a84cf545e8",
      "current": "0.10.12"
    }
  ],
  "deck_only_drift": true
}
```

- Every row with `match: false` must be a `provenance.deck.content_hash`
  or `provenance.extraction_deck.content_hash` comparison. Both its
  `expected` and `actual` must be valid `sha256:<64 lowercase hex>`
  digests with different values. The result stays `"drifted"` with exit
  code `3` and those rows retain both hashes. When the report names a
  `deck_file`, `provenance.deck.content_hash` checks that input file.
  A change to it rules out `deck_only_drift`, even if the inherited
  curated extraction deck also changed.
- The flag covers only inputs that were checked. A waived pin-order digest
  still appears under `skipped`, and its bytes may have changed. For
  `klayout-runset`, `provenance.runset.content_hash` is an input check and
  the deck-only classification is unavailable.
- Verifying the verdict under the installed extraction deck requires a
  fresh extraction and comparison. For `layout.file`, `--check --rerun`
  performs both. For `layout.netlist`, `--rerun` reuses the supplied
  netlist and its recorded extract report. Run `klt extract --deck` on the
  source layout, then run LVS with the new `layout.netlist` and
  `layout.extract_report` against the same reference.

To re-create the earlier verdict from the report alone, re-obtain the
producing build and run it in a throwaway environment on the same inputs
("A verdict that flipped after a toolchain bump" above): `klt deck resolve
--content-hash <hash>` names the release that shipped a released deck hash,
and `provenance.klt_reinstall_spec` names the producing build when it was
unreleased.

**Included files of a pre-extracted `layout.netlist` (issue #8424).**
`environment.layout_sha256` pins only the top-level file, but the reader
follows its `.include`/`.inc` directives, so on its own it cannot see an edit
inside an included file. When the report records
`environment.layout_netlist_closure`, `--check` also re-hashes every include
in it (entry 0, the top-level file, is already the `layout_sha256` check):
one `environment.layout_netlist_closure[<i>].sha256` entry per include,
appended to `checks[]`, carrying the include's recorded `file` path. A moved
include drifts the report (exit 3) and the text output names it:

```text
status: drifted
  [OK] environment.layout_sha256
  [OK] environment.reference_sha256
  [OK] environment.layout_netlist_closure[1].sha256
  [DRIFTED] environment.layout_netlist_closure[2].sha256
      file:     tech library/leaf.spice
      expected: d786…
      actual:   9595…
```

A missing include is `unverifiable` (exit 4), like any other missing input.
So is an include the report hashed but recorded `scope: "external"` with no
path (issue #8547) -- one outside the report's git repository, for which no
repo-relative path can be written. Its content *was* pinned, so `--check`
does not file it under `skipped` as never covered: its `checks[]` entry has
`actual: null`, `status: "unverifiable"` and a `reason`, and unless another
check drifted the report is `unverifiable` (exit 4), whether or not that
include changed. The trade-off is deliberate: a report whose layout netlist
includes a file outside the repository exits 4 under plain `--check` even
when untouched. To verify such a report, re-anchor the walk with
`--layout <netlist>`, and add `--reference <ref>` when the top-level inputs
are outside the repository too (their recorded paths are equally
unresolvable).
Without `--layout`, recorded includes are checked at their recorded paths.
With `--layout <B>`, the include directives are re-walked from `<B>` by the
same resolver the report was produced with (relative includes resolve from
`<B>`'s own directory, absolute ones as written), and the walked includes are
compared to the recorded ones by position: a changed include moves the hash, a
different include count drifts (`environment.layout_netlist_closure.count`),
and an include that cannot be read leaves the report `unverifiable`. Coverage the report never pinned is listed under an
additive `skipped` list (`{"field", "reason"}` entries, the shape `klt sim
--check` uses) and does not change `status`, which is decided by the checks
that ran, exactly the top-level-only check such a report always had. That
covers a recorded `layout_netlist_closure_error` and an include recorded
unhashed (a `$VAR` or `$PDK_ROOT` target): no hash was ever recorded for
those. A report with neither key (a `layout.file` report, or
one written before #8424) checks exactly as before and has no `skipped` key.
`--rerun` does not count a fresh report's added closure as drift against such
a report.

**Included files of the reference netlist (issue #9551).**
`environment.reference_sha256` pins only the top-level file, and the reader
follows the reference's `.include`/`.inc` directives exactly as it follows the
layout's (under `reference.form: "subckt-call"` the conversion reads that same
closure), so on its own it could not see an edit inside an included file. When
the report records `environment.reference_netlist_closure`, `--check` re-hashes
every include in it by the same rules: one
`environment.reference_netlist_closure[<i>].sha256` entry per include, after the
layout's own. The issue's repro — `top.spice` is `.include leaf.spice` plus a
`.subckt top ...` instantiating `leaf`, and a device size in `leaf.spice` is
edited — used to leave the saved report answering `match` forever; it is now
`drifted` (exit 3), naming the file:

```text
status: drifted
  [OK] environment.layout_sha256
  [OK] environment.reference_sha256
  [DRIFTED] environment.reference_netlist_closure[1].sha256
      file:     leaf.spice
      expected: d786…
      actual:   9595…
```

A missing include, or one recorded `scope: "external"`, is `unverifiable`
(exit 4); a recorded `reference_netlist_closure_error` and an unhashed
(`$VAR`/`$PDK_ROOT`) include are listed under `skipped` — each exactly as for
the layout. With `--reference <ref>`, the reference's includes are re-walked
from `<ref>` (relative from it, absolute as written), as `--layout <B>` does
for the layout's. A report written before #9551 carries no reference key: it
checks exactly as before, the include edit stays invisible to it, and
`--rerun` does not count a fresh report's added reference closure as drift
against it.

**Pin-order / cell-library files of a `gate-level-verilog` reference (issue
#8306).** Each `provenance.pin_order_sources[<i>]` entry records `sha256` (raw
64-hex digest of the `.spice`/`.cdl` file read), and `--check` appends one
`provenance.pin_order_sources[<i>].sha256` check per entry carrying its `file`
path (`$PDK_ROOT/<relative>` tokens resolve against `reference_conversion.pdk_root`
first, then `$PDK_ROOT` and the host's PDK stores; a repo-scoped
`{path, scope}` entry resolves against the repository holding the report, so a
checkout moved or cloned elsewhere verifies, issue #9778). An edited library reports
`drifted` (exit 3) naming the changed library; a missing or unresolvable
(`scope: "external"`) library reports `unverifiable` (exit 4); restoring the
library restores `match` (exit 0). Each file a library includes is checked the
same way (`provenance.pin_order_sources[<i>].includes[<j>].sha256`, naming the
file; see "Netgen source-reading route" for which directives and targets are
followed), and an include recorded unhashed is listed under `skipped`. Reports
written before `sha256` was recorded omit those checks and exclude the added
keys on `--rerun`, which replays them on the serialized-SPICE route that wrote
them.

**External pin-order files of a portable report (issue #9886).** Under
`portable_paths: true`, a pin-order file outside the resolved PDK root and the
checkout (git decides the latter, as for every other input) — for example a
library unpacked to a scratch directory under `$PDK_ROOT` on the producing
host — is recorded as
`{"path": null, "scope": "external"}` beside its `sha256`. Its content was
pinned, so plain `--check` reports that digest `unverifiable` (exit 4) even
where the external library is absent by design and every other input matches.
Two cheap-mode options handle this without relaxing the default:

- `--pin-order-file INDEX=PATH` (repeatable) supplies the file for one
  recorded digest. `INDEX` is the zero-based position of the source in
  `provenance.pin_order_sources`; the file at `PATH` is hashed against that
  entry's `sha256` in place of its recorded path, redacted or not, the way
  `--layout`/`--reference` stand in for their inputs. A relative `PATH`
  resolves against the current directory. Identical bytes leave the report
  `match` (exit 0), changed bytes report `drifted` (exit 3) naming the field
  and the supplied file, and a missing or unreadable file is `unverifiable`
  (exit 4). A value that is not `INDEX=PATH`, an `INDEX` given twice, or an
  `INDEX` naming no source with a recorded digest is a clean error (exit 1).
  The source's recorded includes are still checked at their own recorded
  paths.
- `--skip-external-pin-order` waives every pin-order source and include
  digest whose recorded path is exactly `{"path": null, "scope": "external"}`.
  Each waived digest moves from `checks[]` to the additive `skipped` list
  (`{"field", "reason"}` entries), so the output says which digests did not
  run and a `match` under the flag means every check that ran matched:

  ```text
  status: match
    [OK] environment.layout_sha256
    [OK] environment.reference_sha256
    [SKIPPED] provenance.pin_order_sources[0].sha256: recorded path is {"path": null, "scope": "external"}: the report names no location for this pin-order source, so its digest is waived by --skip-external-pin-order
  ```

  Nothing else is waived: the layout, the reference, the deck, repo-local
  pin-order files and resolvable `$PDK_ROOT` inputs still drift the report
  (exit 3), and a path that is unresolvable for any other reason — a token no
  root places, a `scope: "absent"` entry, a recorded file that has gone —
  stays `unverifiable`. A source named by `--pin-order-file` is still checked
  when both options are given.

Both are clean errors (exit 1) without `--check` and with `--rerun`, which
re-reads the pin-order files instead of hashing them.

**`advisories` (issue #1373):** a list, always present (possibly empty), of
non-fatal notices that the *engine itself* differs between the committed
report and the one currently running `--check` — the input hashes above can
all still be `[OK]` while a fresh compare against the same inputs would now
use a different `klt`/KLayout build. Each entry names one differing
`provenance.klt_version`/`provenance.klayout_version`. A binary-backed
report (`engine: "klayout-runset"`, issue #9670: it carries
`provenance.klayout_module_version`) records the standalone application in
`klayout_version`, which the running wheel says nothing about, so the advisory
compares its `provenance.klayout_module_version` with the wheel instead --
`klt env-provenance check-engine` compares the application:

```json
"advisories": [
  {
    "field": "provenance.klt_version",
    "report": "0.3.0+g634e074ff484",
    "current": "0.3.1+gabc1234"
  }
]
```

This is purely informational — it **never** affects `status` or the exit
code, and is never folded into `checks[]`'s `[OK]`/`[DRIFTED]` list, so a
scripted gate that greps that list for a failure marker does not start
matching on it. `provenance.pdk.version` is deliberately excluded from this
check: unlike the tool build, a PDK release routinely differs by design
across machines/CI runners, so including it here would make the advisory
noisy rather than informative (`pdk` is always `null` for LVS reports in
practice regardless). A version missing from either side — an older report
predating these fields, or an unresolvable current version — is treated as
"unknown", not "drift", and is silently omitted rather than reported. Text
output (`--format text`, the default) prints one `[DRIFT]` line per
advisory after the hash checks. For example, a changed `klt` build prints `[DRIFT]
provenance.klt_version: 0.3.0+g634e074ff484 (report) vs 0.3.1+gabc1234
(current)`. If a verdict changes while the deck hash stays the same,
check all version advisories for a change in `klt` or KLayout, as described
in "A verdict that flipped after a toolchain bump" above.

**`layout` resolves from any checkout (issue #2659).** Since
`schema_version` 2 it is the `{path, scope}` envelope built from the
*resolved* layout path, and `--check`/`--rerun` join a `scope: "repo"` entry
to the repo root discovered from **the committed report's own directory** —
the same resolution `klt signoff`'s `input_verified` gate applies to the
same shape, and the same treatment `klt drc --check`'s own `file` field got
in the same issue, so the two verbs still agree. A report committed beside
its layout therefore re-hashes correctly from any clone and from any working
directory. A `scope: "external"`/`"absent"` entry names no path by
construction and re-hashes to `null`, exactly as an absent field always did;
`--rerun` reports it as the same clean "no `'layout'`/`'reference'` field to
rerun" error.

**`reference` resolves the same way (issue #4984).** Since `schema_version`
3 it is also the `{path, scope}` envelope, so `--check` from any working
directory re-hashes it. **Known limitation, older reports only**: a report
predating #4984 (or a `klayout-runset` report) echoes `reference` exactly as
given in the original request, possibly relative to that request *file's own
directory*; it is re-hashed relative to the current working directory of the
`--check` invocation, so invoke `--check` from that directory. A report
predating #2659, whose `layout` is a bare string, has the same limitation on
that field too.

**Reports outside every checkout.** A `scope: "repo"` `layout` or `reference`
records a path, but a report in a source export or tarball has no checkout
root to resolve it against. Cheap mode reports it as the missing input
described below (issue #10218). For an unresolved input, `--rerun` exits
`1` with the usual error envelope (issue #12427). The message reads
`cannot resolve the 'layout' input '<path>' recorded by committed report
<report>: the recorded path is repo-scoped (scope: "repo")
and resolves against the checkout containing the report, but no git checkout
contains the report's directory (<dir>); run --rerun on a report kept inside
the checkout`, with `'reference'` in place of `'layout'` for that side.
Only an entry that names no path gets the missing-field error.

Each override applies to its own input. When both recorded paths are
repo-scoped, `--layout` alone leaves the reference unresolved and
`--reference` alone leaves the layout unresolved. With both flags, the
rerun compares the reports. The input locations determine the fresh paths
and scopes. If both files are exported copies outside every checkout, both
have scope `external`. Even identical copies give `drifted` (exit `3`) on
`layout.path`/`layout.scope`, `reference.path`/`reference.scope` and any
`environment.*_netlist_closure` entry that echoes the same path. Pointing
both flags at the original files in their checkout can give `match` (exit
`0`) without moving the report or changing the working directory.

**`input_not_found` (issue #2595): hitting that limitation says so.** The
anchoring above is deliberate and unchanged for the fields it still covers.
What *did* change in #2595 is legibility: re-hashing a path that
names no existing file yields `actual: null`, which on its own is
indistinguishable from "the recorded hash no longer matches". So a
`checks[]` entry for `layout`/`reference` now carries an **additional,
optional** `input_not_found` block whenever the echoed path could not be
found. A recorded digest gives the unavailable field its own status, and the
path hint identifies where the verifier looked. In this example, `/work` is
the checkout root and the current working directory.

```json
{
  "field": "environment.layout_sha256",
  "expected": "<hex>",
  "actual": null,
  "match": false,
  "status": "unverifiable",
  "input_not_found": {
    "path": "design.gds",
    "resolved": "/work/design.gds",
    "found_relative_to_report": "/work/pair/design.gds",
    "resolved_against": "/work",
    "resolved_repo_root": null,
    "hint": "run --check from the report's directory, or pass --layout/an absolute path; request-file-relative paths resolve against /work/pair; a plain path resolves against the current working directory (/work), not the report's directory; a repo-scoped echo ({path, scope: \"repo\"}) resolves against the checkout containing the report (/work)"
  }
}
```

- `path` — the echoed path verbatim, as the committed report recorded it.
- `resolved` — the absolute path that was actually looked for (the echoed
  path anchored to the current working directory). For a repo-scoped echo
  whose report sits outside every checkout nothing was looked for (#10218),
  and the recorded path itself is given.
- `found_relative_to_report` — the absolute path the input *does* occupy
  relative to the committed report's own directory, when it is there;
  `null` otherwise (always `null` for an echoed absolute path, which has no
  report-relative candidate to try). A non-`null` value is the tell for the
  directory-portability trap above: the committed request/report pair is
  intact, `--check` was just invoked from somewhere else.
- `resolved_against` — the directory a relative recorded path was anchored
  to (the current working directory); `null` for an absolute path, which
  has no anchor, and for a repo-scoped echo no checkout placed.
- `hint` — when the input exists alongside the report, names the report
  directory and the override for the missing input, then both roots
  (#10218): the current working directory for a plain path and the report's
  checkout root for a repo-scoped echo. If no checkout contains the report,
  the hint says so and names the report directory. A plain relative path
  missing everywhere gets the anchor explanation alone. A repo-scoped echo
  whose report sits outside every checkout gets the advice to run `--check`
  on a report kept inside the checkout. The value is `null` for an absolute
  path not beside the report, for a `$PDK_ROOT/` token no root could place,
  and for a repo-scoped echo whose checkout exists but does not hold the recorded
  file (`path` and `resolved` are then the absolute path looked for under
  that checkout).
- `resolved_repo_root` (issue #5845) — when `--check` resolves a repo-scoped
  input, this names the repo root it discovered from the committed report's
  directory. On a nested-repo report, use this field to check which tree
  supplied the anchor for the recorded path. The value is `null` for a bare
  path or an explicit `--layout` or `--reference` override.

Text output (`--format text`, the default) renders the same information in
place of the bare `actual: None`:

```
  [UNVERIFIABLE] environment.layout_sha256
      expected: 1ab7…
      actual:   None (input not found: /work/design.gds)
      note:     it exists relative to the report's own directory
                (/work/pair/design.gds); --check resolves relative paths
                against the current working directory -- re-run from there
```

A repo-scoped echo additionally renders its anchor (issue #5845), only
when present:

```
  [UNVERIFIABLE] environment.reference_sha256
      expected: 9c2d…
      actual:   None (input not found: /work/outer/repo/ref.spice)
      repo root: /work/outer/repo
```

`klt drc --check` and `klt erc --check` use the shared missing-input
diagnostic. Their remediation text reflects the inputs each command accepts.

### Full mode (`--rerun`)

Best-effort re-run of the compare the committed report describes,
reconstructed from the fields the response actually echoes (`engine`,
`layout`/`reference`, each side's own top — `top` and `reference_top` — the
deck name/options under `provenance.deck`, and the whole `options` block),
then diffs the fresh report against the committed one field by field — same
volatile-field exclusions as `klt drc --rerun`
(`provenance.klt_version`/`klayout_version`/`klayout_module_version`/`pdk.version`;
`pdk` is `null` for most LVS runs, populated only for a `"gate-level-verilog"`
reference — see the `provenance` row above), plus two LVS-only exclusions, both
host-local paths:

- `environment.extracted_netlist` (issue #1223). That
  field is populated only when the *original* request set
  `options.keep_extracted: true` (on either engine), and its value is a path
  anchored to the
  original request document's own directory — `--rerun` never re-asserts
  `keep_extracted` (an output-side flag that cannot change a verdict, and
  re-running it would write files as a side effect), so a fresh rerun always
  reports it as `null` even when nothing else about the compare changed.
- `environment.netgen_binary` (issue #2373). Which netgen executable the
  *verifying* host resolves — `/usr/local/bin/netgen` on a from-source host,
  `/usr/bin/netgen-lvs` on Debian/Ubuntu — is a fact about that host, not
  about what was compared, and re-verifying a committed report on a second
  host is the whole point of this mode. The comparator's *semantic* identity
  is still diffed: `environment.engine_version` is netgen's own reported
  version and is **not** excluded, so an actually-different netgen build
  still surfaces as drift. This exclusion also covers every report committed
  before #2373, which carries no `netgen_binary` key at all.

Both exclusions are scoped to `klt lvs --rerun` only; `klt drc --rerun` has
no analogous host-local path field.

`timing` (issue #11432) is excluded the same way it is for `klt extract
--rerun`: wall seconds differ between every two runs of one request and say
nothing about what was compared. A committed report's timings are never
compared against the rerun's, and a report committed before the field existed
verifies exactly as before.

**A report that inherited its extraction deck replays the extract report**
(issue #11045). `provenance.extraction_deck.report` names, as a `{path,
scope}` envelope, the `klt extract` report the original run bound its layout
netlist to. `--rerun` resolves it from the committed report's own checkout
and names it again as `layout.extract_report`, so the block is rebuilt from
that report rather than copied: a changed deck hash in it surfaces as drift
on `provenance.extraction_deck.content_hash`, and an unchanged one leaves
`status: "match"`. A report whose extract report was recorded
`scope: "external"` names no location a rerun can read and is refused with a
message that points at cheap mode, which needs no extract report. `--layout`
naming a netlist the extract report did not produce is refused the same way a
fresh request is, since the inherited deck must be the one that extracted the
compared netlist.

For reports with `provenance.input.role` set to `layout`, KLayout can assign
a different anonymous device handle on each extraction (issue #8736).
In `device.parameter_tolerated` and `device.parameter_excluded` entries,
the comparison reads these `device.layout` handles (`\$70`, `$4`) as the JSON
object `{"anonymous": true}`. Within each category, the comparison orders
anonymous disclosures by their remaining content and retains duplicates.
Renumbering devices from `$1` and `$2` to `$9` and `$10` therefore compares
equal even when the writer reverses their order. Names such as `$01` and
`$２` compare literally, as do all SPICE netlist names, including `\$17`
from a resistor named `R$17`. The saved and embedded `fresh` reports keep
their original order and handles for diagnosis. `klt evidence
canonicalize --kind lvs` applies the same normalization. (A report committed
before issue #1205 also has `reference_top`/`options` excluded — see below.)

The same per-run handles reach `layout_structural_id` of
`net_correspondence[]` and `mismatches[].net`, because a layout net's
attachment list is spelled `<device>.<terminal>` and an unnamed layout
device is `$9` (issue #10819). There the comparison replaces each anonymous
handle with a name derived from the device's own wiring: `$anon<` followed by
its sorted `<terminal>@<net>` list, `<net>` being the row's `layout_id`. With
`$9` wired `d` to net 0, `g` to net 1 and `s` to net 2, and `$2` wired `g` to
net 0, the output row `"$2.g,$9.d"` reads as
`"$anon<d@0+g@1+s@2>.d,$anon<g@0>.g"`. Both lists are read together, so a
device has one name in every row it is in, and each list is sorted again
after the renaming. Renumbering `$2`/`$9` to `$3`/`$10` therefore compares
equal even though `$10.d` sorts before `$3.g`, while a terminal that moves
to another device changes that device's name in every row it is in and
reports `drifted`. A row with no `layout_id` has its display name, as a JSON
string, for `<net>`.

Same-named nets of one circuit share a `layout_id` (see that field), so where
the rows under one `<net>` name different attachment lists, each such row's
`reference` follows it as a JSON string: the drains of two `y` outputs paired
with `Y0` and `Y1` read `d@5="Y0"` and `d@5="Y1"`, and a terminal moved from
one to the other reports `drifted`. One limit remains: same-named nets with
no `reference` (unpaired ones, in a mismatching report) are not told apart,
so a terminal exchanged between two of them, by devices otherwise wired
alike, is not reported.

Devices wired exactly alike, as far as the report says, share one name.
Explicit device names and `reference_structural_id` are compared as written,
and the raw report keeps its handles, which `klt extract
--net-names-from-lvs` reads. Response shape mirrors `klt drc --rerun`'s:

```json
{
  "schema_version": 1,
  "mode": "rerun",
  "report": "design.lvs.json",
  "status": "drifted",
  "report_status": "match",
  "report_error_count": 0,
  "drift": [
    { "field": "status", "committed": "match", "fresh": "mismatch" },
    { "field": "mismatch_count", "committed": 0, "fresh": 1 }
  ],
  "fresh": { "...": "the freshly produced klt lvs report, full shape" }
}
```

`report_status`/`report_error_count` are the **committed** report's own
`status`/`error_count` (issue #11112), exactly as in cheap mode: the echo is
the record's verdict, not the fresh run's and not the check's. The fresh
run's verdict is in `fresh.status`. So when the re-run of a committed
`mismatch` report reproduces every compared field, the result is
`status: "match"` (exit 0) with `report_status: "mismatch"` and
`fresh.status: "mismatch"` — three fields, and only `report_status` and
`fresh.status` are LVS verdicts. `status` and the exit code answer one
question: did the committed report reproduce? Mismatching again is not
enough: if a compared field differs (an input digest, a device property in
`mismatches[]`), the result is `status: "drifted"` (exit 3) even though both
verdicts read `mismatch`.
A changed deck module stops the re-run before any compare: `status: "drifted"`
(exit 3) with a `not_rerun` reason and no `fresh`, the committed verdict still
echoed.

For a pre-extracted SPICE layout with a deck, `--rerun` reopens the
recorded netlist and reapplies the deck. The report identifies this input
through `environment.layout_netlist_closure` or
`environment.layout_netlist_closure_error`. A `--layout` override uses
the same input form. A deck-qualified plain netlist report written before
these fields were recorded (#8424) falls back to the layout stream reader.
Regenerate that report from the original request to enable full replay.

A `"subckt-call"`
reference **is** replayed (issue #2673): the report's `reference_conversion`
echo carries `form`, `deck` and `device_map`, so `--rerun` re-converts the
reference and rebuilds the proven placeholder-value exclusions on both
engines, with `options.netgen_setup` still composed ahead of them. A
`subckt-call` report committed before that echo existed has no
`reference_conversion` (excluded from its drift diff) and stays best-effort.
A `"gate-level-verilog"` reference **is** replayed too (issue #4353): its
`reference_conversion` echo carries `form`, `library`, `pdk`, `pdk_root` and
the resolved `pin_order_files`, so `--rerun` re-reads the Verilog with the
same pin-order sources. For a report whose pin-order files are `$PDK_ROOT` tokens or
repo-scoped envelopes (the default spelling since #9778, and every portable report's),
the verifier locates the recorded PDK variant on its host and resolves repo-scoped
files relative to the report’s repository. A report an earlier build wrote with absolute
pin-order paths replays where they resolve; the new spelling is not drift.
An external portable pin-order file has no recorded location and cannot be replayed
(`--pin-order-file`/`--skip-external-pin-order` verify digests in cheap mode only,
issue #9886).
Reports predating the conversion echo retain best-effort replay.
A `layout.label_layers` override **is** replayed (issue #2686) from the
report's top-level `label_layers` echo, `null` roles included; a report
without that field (no override, or committed before it existed) replays
with none, so it cannot acquire drift from the echo alone.
`layout.abstract_cells`/`abstract_cell_lef` **are** replayed (issue #2853)
from the report's top-level `abstract_cells`/`abstract_cell_lef` echo, under
the same rule, and so is `layout.abstract_cell_pins` (issue #9145) from its
own echo. A report an earlier `klt` wrote for a declared cell carries
`in_cell_labels` in `abstracted_cells[].resolution_source`; rerun reports
that path as its only drift, to the corrected `request` or
`in_cell_labels+request` (issue #9929): the committed report named a label
source the file did not carry.
`layout.def_net_names`/`def_pins` **are** replayed (issue #4347) from the
top-level `def_net_names`/`def_pins` echo, under the same rule.
`layout.label_scope` **is** replayed too (issue #9298) from the report's
top-level `label_scope` echo, under the same rule, on the `klayout-runset`
engine as well (issue #10608).
`layout.top_cell_pins`/`declared_pins`/`pin_source_cells`/`rename_declared_pins`
**are** replayed too (issue #8203) from their own top-level echoes, under the
same rule: a report whose pins depended on one of them no longer reports its
own pin-count difference as drift. A report committed before those echoes
existed (or produced by a request that set none of them) carries none and
replays unrestricted, exactly as it was produced — for such a historical
report that *did* use one, use cheap mode.
A `--omit-mismatches` / `request.omit_mismatches` compaction **is**
replayed (issue #5610) from the report's top-level `mismatches_omitted`
echo — a committed report with `mismatches: []` reruns compacted the same
way instead of diffing its blanked list against a fresh uncompacted one and
reporting false drift (the false-drift shape issue #1205 produced for
`combine_devices`); for `engine: "klayout-runset"` the replay rides
`_reconstruct_runset_request` the same way. A report committed before the
`mismatches_omitted` echo existed has that field excluded from its drift
diff (a field it never carried cannot itself have drifted) and reruns
uncompacted, exactly as it was produced. The `--omit-net-correspondence` /
`request.omit_net_correspondence` compaction **is** replayed the same way
(issue #11147) from the top-level `net_correspondence_omitted` echo, on both
engines that record a correspondence; a report committed before that echo
(and `net_correspondence_count`) existed has both fields excluded from its
drift diff and reruns uncompacted, exactly as it was produced. When either field
is present, both participate in the drift diff. Supplied fields must have their
declared boolean and nonnegative integer types; full replay rejects malformed
values with exit `1`. The legacy-field exclusion also covers the
`net.merged`/`net.split` `layout_locations` of issue #9502: a report that
carries the key on no entry has those paths excluded, since a fresh rerun of
an inline `layout.file` compare now attaches them, while a report that does
carry them compares every location like any other field.
`hints.same_nets` **is** replayed (issue #8670) from the report's top-level
`same_nets_applied` echo — the declared pairs, whether the comparer confirmed
or refused each one, position selectors included — and `hints.constant_nets` likewise from
`constant_nets_applied` (issue #3014), both into one `hints` block. Without
the former, a `"match"` that leaned on internal net anchors (for example to
pair rounded series resistors under `options.parameter_tolerance`) reran
hint-less and reported its own `mismatch` as drift. A report committed
before the echo existed carries no `same_nets_applied` and replays without
the hints, exactly as it did before. `hints.equivalent_pins`, `short_nets`
and `layout_short_nets` are not echoed and stay best-effort on the
`"klayout"` engine; a `"klayout-runset"` report echoes its
`short_nets.nets` groups and `layout_short_nets` groups and selectors as its
top-level `hints` (issues #9731, #11557, #12166) and replays both. The
`reference.source_cards` policy **is** replayed too (issue #9183), from
`reference_conversion.source_cards` on either SPICE form, so a reference that
only parses because its source cards were filtered re-reads the same way
instead of failing the plain re-read; a `klayout-runset` report replays it
from the same echo (issue #9316), so the rerun stages the same filtered copy.
`reference.device_bulk` **is** replayed too (issue #9362), from
`reference_conversion.device_bulk` on any reference form, so a compare that
reconciled a reference class rebuilds the same reconciliation instead of
reporting its own `device.bulk_reconciled` entry as drift. A report that
reconciled a class before that echo existed (it carries a
`device.bulk_reconciled` count but no `reference_conversion.device_bulk`)
cannot be rebuilt faithfully, so `--rerun` exits `1` naming the missing field
rather than silently comparing without the reconciliation; verify such a
report with cheap mode, or re-commit it with a current `klt`. When the omitted `reference.form` makes the default
`"plain-element"` re-read of the reference fail to parse (e.g. a
gate-level Verilog `.v` reference committed before issue #4353), `--rerun` exits `1` with the usual
"could not parse reference netlist" error followed by a note that the
original request may have used a non-default `reference.form` and pointing
to cheap mode (issue #2250).

A **report committed before issue #1205** added `reference_top` and the
`options` echo is reconstructed the way it always was: the single recorded
`top` is applied to both sides, and `options` is rebuilt from the top-level
`parameter_tolerance` alone. Both newly-added fields are excluded from the
drift diff for such a report (a field the committed report never carried
cannot itself have drifted), so re-running one is exactly as accurate — and
exactly as best-effort — as it was before. If that older report came from a
request with an asymmetric `reference.top` or any `options` entry, full mode
still cannot reconstruct it; use cheap mode, or re-commit the report with a
current `klt`.

### Exit codes for `--check` / `--rerun`

Both modes return 0 for `match` and 3 for `drifted`. In cheap mode, a
recorded digest whose input is unavailable on this checkout gives its
`checks[]` entry `status: "unverifiable"`, `actual: null`, and `match: false`.
Text output marks that field `[UNVERIFIABLE]`. If every other input matches
or is also unavailable, the overall status is `unverifiable` (exit 4).
A changed digest takes precedence (exit 3), with both field results visible.
Curated-deck drift alone (`deck_only_drift`, issue #11456) is `drifted`
under that rule: exit 3, the same as any other moved hash.
A missing or unparseable report is a command error (exit 1).
`--pin-order-file` and `--skip-external-pin-order` (issue #9886) decide which
pin-order digests are checked (see "Cheap mode" above); an invalid
`--pin-order-file` selector is a command error (exit 1).

The exit code, like `status`, is about the *check*, never the LVS verdict:
exit 0 does not depend on whether the report recorded `match` or `mismatch`
(issue #11112). The verdict the report recorded is `report_status` — in JSON,
or the `report_status:` line in text. What exit 0 vouches for depends on the
mode:

- **Cheap mode:** the recorded inputs are unchanged. `report_status` is the
  stored verdict and was not recomputed.
- **`--rerun`:** a fresh compare reproduced the committed report (apart from
  the fields full mode excludes from its diff), `report_status` included.

Neither means "the layout is clean". `report_status: "match"` says only that
the *stored* verdict is a match. A gate that requires a reproduced clean
result needs both a successful `--rerun` (`status: "match"`, exit 0) and a
stored `report_status: "match"`.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | LVS clean — layout matches reference (`status: "match"`). Under `--check`: the committed report still holds (`status: "match"`), whatever its own verdict was — read `report_status` for that (issue #11112). |
| `1` | Failed to run — bad request, unresolvable layout/reference input, unknown `--deck`, unparseable reference netlist, unsupported engine, or an engine error (including a KLayout comparer-internal failure such as a `bt_count != failed_match` assertion — an application error with no verdict, never reported as `mismatch`). Under `--check`: a missing/unparseable committed report. |
| `2` | Usage error (missing argument, bad `--format` value, or combining `<request>` with `--check`) — from argparse. |
| `3` | Ran successfully; mismatches found (`status: "mismatch"`); the documented payload is on stdout. Under `--check`: drifted (`status: "drifted"`) — see "`--check` / `--rerun`" above. |
| `4` | Ran, but the compare the request asked for could not be performed, so no verdict about the design was reached (`status: "inconclusive"`, issue #1370). Under cheap `--check`, recorded inputs are unavailable and every comparable hash matches (`status: "unverifiable"`). The documented payload is on stdout. |

A run that `SIGTERM` or `SIGINT` ends has none of these codes: it writes the
`error.code: "interrupted"` envelope and then ends by the signal (issue
#12536; see [Output file](#output-file--o-issue-4984)).

`0`/`1`/`2`/`3` are `klt lvs`'s direct analogue of `klt drc`'s split — LVS is
a clean/dirty verdict like DRC, so a normal run has the same two success
outcomes DRC has, and `3` is DRC's "ran clean but found findings".

The table is the same under [`--backend batch`](#batch-backend): the exit
code is recomputed on this host from the collected report's `status`, and
every batch failure — the job, the transport, a report whose input digests
disagree with the uploaded bytes, a refused request field — is `1`.

`4` (issue #1370) is `klt equiv`'s `EXIT_INCONCLUSIVE` reused verbatim — the
same numeric value, for the same reason: a run that could not reach a verdict
must not be reported under one of the two verdict codes a gate keys on. It has
exactly one cause, `options.combine_devices` exhausting its retry budget (see
that option's field-table row and "`device.combine_incomplete`" above); a
request that does not set `options.combine_devices` can never produce it, so
every previously-shipped `klt lvs` invocation keeps its original `0`/`3`
behaviour. `klt equiv`'s own version of this outcome is documented in
[`docs/cli/equiv.md`](equiv.md)'s "Timeout and the inconclusive verdict".

**The `0`→`4` table above is additive, and a caller must treat it that way**
(issue #2172): `4` was added in a later release than `0`/`1`/`2`/`3`, and a
future release may add a `5` the same way. A downstream consumer that
allowlists a fixed set of codes (e.g. `returncode not in (0, 3)`) breaks the
moment a new one ships — `4` did exactly that to a real pipeline, which read
it as a crash and aborted mid-run with no report saved. Two rules keep a
caller stable across future codes:

- **`3` and above is the "a report was emitted" class.** `3` and `4` both
  mean the run completed and the documented JSON payload — with `status`
  set to `"mismatch"` or `"inconclusive"` respectively — is on stdout.
  Only `1` means no report was written (`2` is argparse's usage-error code
  and also writes no report). Branch on "`1`: no report" vs. "anything
  else: parse the report," not on an enumerated list of codes.
- **Gate on `status`, not the exit code.** `status` (`"match"` /
  `"mismatch"` / `"inconclusive"`) in the JSON payload is the verdict of
  record; the exit code is a convenience shortcut derived from it for shell
  scripting. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
  "Exit codes" section for the shared additive-contract statement every
  `klt` verb follows.

**The exit code reflects the *signal* verdict only — `power_connectivity`
never changes it** (issue #1952). A run whose signal compare matched but
whose power/ground check found a defect exits `0` with `status: "match"` and
`power_connectivity.status: "mismatch"`. This is deliberate and is the same
additive discipline the field itself follows: the check is on by default, so
folding it into the exit code would silently turn a previously-green CI gate
red on a design the tool has never checked before (including on a genuinely
multi-domain design, where the consistency invariant does not hold — see
"Power/ground connectivity" above). **An automation gate that wants full LVS
on a digital block must read the JSON and assert both:**

```bash
klt lvs req.json --format json > report.json || exit 1
jq -e '.status == "match" and .power_connectivity.status == "match"' report.json
```

On error (exit `1`), a concise message is written to **stderr** and nothing
is written to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt lvs:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "lvs", "message": "reference netlist not found: missing.spice" } }
  ```

## Out of scope

`matched_group_id` (a geometric-matching check, deferred to a follow-up
epic per the phase 1 spike's section 4), any layout-vs-layout geometric
diffing, and loop closure through `klt sim` (Epic #153 phase 4) are all
explicitly out of scope for this command. A `magic` extraction backend for
the `"netgen"` engine (issue #343) is likewise out of scope — that engine is
netlist-vs-netlist only (comparator/contract independence, not extraction
independence — see "Engine" -> `"netgen"` above).
