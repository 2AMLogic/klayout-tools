# `klt extract`

Extract a **schematic-equivalent** netlist (devices + connectivity) from a
GDSII or OASIS layout stream, headless, and write it as a SPICE circuit body
plus a structured summary. An opt-in `--parasitics` flag additionally extracts
first-order lumped RC interconnect parasitics (see "Parasitic (RC)
extraction" below).

```
klt extract <file> [--engine klayout|klayout-runset] [--deck sky130|gf180mcu|sg13g2|sg13cmos5l|asap7 | --deck-file <deck.py|runset.lvs>] [--deck-var <name>=<value> ...] [--runset-timeout <s>] [-o|--output <netlist.spice>] [--top <cell>] [--pdk <variant>] [--pdk-root <root>] [--parasitics] [--parasitics-file <coeff.json>] [--resistance-temperature-c <c> --resistance-tempco-file <tempco.json>] [--load-solve <case.json>] [--substrate-tie-ohms <ohms>] [--top-cell-pins] [--pins <A,B,VDD,VSS>] [--rename-declared-pins] [--tie-declared-pins] [--safe-spice-names] [--deck-option <key>=<value> ...] [--label-layer <role>=<layer>/<datatype> ...] [--label-scope top] [--device-model <class>=<subckt> ...] [--device-param <class>:<param>=<name>[:<suffix>] ...] [--defer-resistor-fixed-offset] [--omit-dead-metal] [--omit-nets] [--abstract-cells <glob> ...] [--abstract-cell-lef <path> ...] [--subcircuit <cell>] [--subcircuit-output <path>] [--hierarchical-cells <cell>[,<cell>...]] [--progress|--no-progress] [--backend local|batch] [--timeout-s <s>] [--batch-root <dir>] [--batch-include <glob> ...] [--batch-exclude <glob> ...] [--format text|json]
klt extract <request.json>|-|'{...}' [--backend local|batch] [--timeout-s <s>] [--format text|json]
klt extract [<file>] --check <report.json> [--netlist <file> | --rerun] [--format text|json]
```

This is phase 2 of Epic #153 (`klt lvs`/`klt extract`), the build carried by
the accepted spike,
[`docs/design/lvs-extraction-spike.md`](../design/lvs-extraction-spike.md)
(section 2a) — read it first for the engine survey and the reasoning behind
the contract shape below. This document is the shipped contract; where the
two disagree, this document (and the code) win.

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read (same as `klt drc`); the extension
  is not authoritative.
- `<request>` — a **request document** carrying every flag below as a field,
  in the same positional slot as `<file>` (issue #1867): a path to a JSON
  file, `-` to read the document from stdin, or an inline JSON object string.
  Mutually exclusive with the flags it replaces — see "Request document"
  below.
- `--engine` — which extractor runs: `klayout` (default, the curated
  `--deck`) or `klayout-runset` (the PDK's own LVS runset, `--deck-file`).
  See "Engine" below. Every flag and report of the default engine is unchanged
  by this flag's existence.
- `--deck-file` — a deck file, read per `--engine`. Under the default
  `klayout` engine it is a **deck module** (issue #11060): a Python file
  defining `EXTRACTION_DECK` in the built-in decks' own form, run on the pip
  engine under its file stem in place of `--deck` — see "Deck modules"
  below. Under `klayout-runset` it is the PDK's own KLayout LVS runset
  (required there; a clean error under any other engine).
- `--deck-var <name>=<value>` — repeatable; an extra `-rd name=value` global
  passed to that runset. `--engine klayout-runset` only.
- `--runset-timeout <seconds>` — wall-clock budget for the runset subprocess
  (default 600). `--engine klayout-runset` only.
- `--device-param <class>:<param>=<name>[:<suffix>]` — repeatable; carries the
  measured KLayout parameter `<param>` of device class `<class>` onto every `X`
  call of that class as `<name>=<value><suffix>` (issue #5513), e.g.
  `--device-param sg13_hv_nmos:W=w:u`. Without it the call is parameter-free
  and the PDK subcircuit's defaults apply. `--engine klayout-runset` only (a
  clean error elsewhere). See "Carrying measured parameters" under "Engine".
- `--deck` selects the connectivity and device-extraction deck for the
  default `klayout` engine. It can be omitted when `--deck-file` supplies
  a Python module, or when `--parasitics --parasitics-file` supplies a
  coefficient file with its own `layers` (see "Parasitic coefficients
  from a file" below). A deck module and `--deck` are mutually exclusive.
  The `klayout-runset` engine refuses `--deck`.
  Currently: `sky130`, `gf180mcu`, `sg13g2`, `sg13cmos5l`. `sg13g2`'s device
  coverage is MOS (thin-oxide `sg13_lv_*` plus, as of issue #1231, the
  thick-oxide `sg13_hv_*` flavour scoped to `ThickGateOx` 44/0), three drawn
  poly resistors (`rsil`, `rppd`, and — as of issue #1235, its upstream
  sheet-rho ambiguity resolved against a third citable source — `rhigh`),
  two drawn metal resistors (`res_metal1`, `res_metal2`, also issue #1235),
  two antenna diodes (`dantenna`, `dpantenna`, issue #1234), two MIM
  capacitors (issue #1454 — `cap_cmim`, `rfcmim`: a `MIM` 36/0 top plate over
  a `Metal5` 67/0 bottom plate, with the `Vmim` 129/0 via up to `TopMetal1`
  126/0) and — as of issue #1466 — two MoM (Metal-oxide-Metal) capacitors
  (`cap_cmomi`, `cap_cmomf`: a single marker layer, `Recog.mom` 99/39 /
  `Recog.momf` 99/40, covering the whole device footprint, with exactly two
  per-metal port shapes on `Metal1.pin`..`Metal5.pin` told apart by
  *position* rather than declared layer — see "MoM capacitor devices" below
  for the resulting `devices[].params` shape); it has **no** curated bipolar
  (HBT) entries yet, and deliberately omits the remaining metal resistors
  (`res_metal3`..`res_topmetal2`, whose own recognition is a standalone
  follow-on now that issue #1243 has extended this deck's stack to
  TopMetal2) — see `src/klayout_tools/decks/sg13g2.py`'s own docstring for
  each gap and why. `sg13cmos5l`'s device coverage is MOS (both the thin-oxide
  `sg13_lv_*` flavour and, as of issue #1416, the thick-oxide `sg13_hv_*`
  flavour scoped to the same `ThickGateOx` 44/0) plus the same three drawn
  poly resistors (`rsil`, `rppd`, `rhigh`, added by issue #1415); it has
  **no** curated bipolar or diode entries yet, and — although issue #1417
  has since extended this deck's metal stack to the full `Metal1`-
  `TopMetal1` stack those bodies sit on — the `res_metal1`..`res_topmetal1`
  metal-resistor family is not transcribed by this deck yet. As of issue
  #1466 it also declares the same two MoM capacitors sg13g2 gained above
  (`cap_cmomi`, `cap_cmomf`) — genuinely cmos5l's own devices, confirmed by
  issue #1463 against the live upstream commits this deck's docstring pins
  rather than this repo's older vendored PDK snapshot, with one difference:
  cmos5l tops out at `TopMetal1` (no `Metal5`), so its port layers stop at
  `Metal4.pin` and an instance can only ever populate `m1p`..`m4p`. It has
  **no** MiM capacitor entry — cmos5l's own forbidden-layer rule blocks that
  stack outright. It also recognises the labelled MOS capacitors
  `sg13_moscap_n` and `sg13_moscap_p` (see “CMOS5L MOS capacitors” below). See
  `src/klayout_tools/decks/sg13cmos5l.py`'s own docstring for the full
  investigation and each other gap and why. `asap7` (issue #2761) is a
  **FinFET** deck — NMOS/PMOS only, with geometry-counted fin counts
  (`params.nfin`) and threshold-voltage model classes — run by its own
  recogniser; see "ASAP7 FinFET extraction" below for its contract and the
  options it does not support.
- `--output` / `-o` — path to write the extracted SPICE netlist. Defaults to
  `<file>` with its extension replaced by `.spice`, next to the input (the
  "next to the input" convention `klt render`/`klt sim` already use). The
  output path's parent directory is created automatically if it does not
  already exist (including any missing intermediate directories), matching
  `klt render`/`klt lvs`. For a read-only census that must not drop a
  `<block>.spice` into the source tree, use `--no-netlist` instead.
- `--no-netlist` writes the full SPICE deck in a private temporary directory
  and discards it. Allow temporary disk space for the deck. The default
  engine records narrow-width model substitutions in `warnings[]` while
  writing device cards. Pin ties and pin ordering still apply to the
  temporary deck when requested. With `--parasitics`, a separate writer
  probe supplies the SPICE spellings in `parasitics.nets[]`.
  Device and net counts are preserved. The census skips the checks that
  refuse a persistent deck for case collisions in node names or parasitic
  card names, so the same layout can yield a report here and exit 1 with
  `-o`. The report carries `null` for `netlist_path`, `netlist_sha256`
  and `netlist_normalized_sha256`. The flag is incompatible with `-o/--output`,
  `--subcircuit`/`--subcircuit-output` and `--safe-spice-names`. A requested
  `--spef` file is still written. `--check --rerun` replays the census mode.
- `--progress` / `--no-progress` — stderr liveness for long runs (issue
  #3181). `--progress` writes a `klt extract: <stage> started|finished …`
  line per stage and a `<stage> still running (…)` heartbeat every 30 s; a
  stage that holds the interpreter lock until it returns says so on its
  `started` line (issue #8469), and the `--abstract-cells` wiring stage
  carries `-- done/total instances` on its heartbeat and `finished` line
  (issue #10075), and while `--resistance-graph` is on a net the heartbeat
  ends with that net's name and terminal count, plus its node count once the
  graph is built (issue #11175), and a `parasitics_compute` heartbeat names the
  [phase](#phases-inside-parasitics_compute-issue-12168) running, with a
  completed/total count where the phase has one (issue #12168) and, inside
  `vertical_coupling`, the net being checked and
  [how many of its candidates are done](#one-vertical_coupling-item-on-the-heartbeat-issue-12521)
  (issue #12521);
  `--no-progress` writes nothing. Unset (the
  default) is heartbeat-only and only when stderr is not a TTY, so a short run
  leaves stderr empty (the error envelope lives there) while an agent or CI
  log still shows life on a long one. stdout is never touched. See "Progress
  and timing" below.
- `--top` — top cell to extract when the stream has more than one (required
  in that case; optional otherwise, and must name the sole top cell if
  given).
- `--pdk` / `--pdk-root` — optional. See "PDK resolution" below.
- `--parasitics` — optional, off by default. Additionally extract first-order
  lumped RC interconnect parasitics (one series R + one ground C per net) as
  extra `R`/`C` cards in the written netlist and a `parasitics` block in the
  JSON. When omitted, the output is byte-identical to a schematic-equivalent
  extraction. See "Parasitic (RC) extraction" below.
- `--parasitics-file` — optional, unset by default; requires `--parasitics`
  (a usage error, exit `2`, otherwise), except beside `--deck` when the file
  declares `sub_metals`, which changes connectivity; refused by name under
  `--backend batch` and `--engine klayout-runset`. A JSON file whose R/C
  coefficient tables replace the deck's curated ones, so a process with no
  curated deck here extracts with its own numbers (issue #11236). Unknown or
  missing keys, wrong list lengths and negative or non-numeric values are
  errors naming the key. The report's `parasitics.coefficient_file` names
  the file and its SHA-256, and `--check` verifies it. See "Parasitic
  coefficients from a file" below.
- `--resistance-temperature-c` / `--resistance-tempco-file` — optional, unset
  by default, given together; require `--parasitics`. Evaluate every parasitic
  resistance at one temperature from caller-supplied per-layer coefficients
  (issue #12122). See "Parasitic resistance at a temperature" below.
- `--top-cell-pins` — optional, off by default. Promote **only** labels drawn
  directly in the top cell to top-level pins. Because extraction is flat
  (`begin_shapes_rec`), the default behaviour promotes *every* named net to a
  pin — including nets that are named only because a label sits inside an
  instanced sub-cell, which are ordinary internal nodes once instanced (issue
  #291). With this flag such a below-top label keeps its net *name* but is not
  forced to a pin, so instancing a verified sub-cell no longer leaks its port
  labels out as spurious parent pins. A disconnected island stays internal
  even when its label spells the name of a top-cell port (issue #8236). A `warnings`
  entry names any net whose promotion came from a label found below the top
  cell — so the promotion is always visible rather than silently inferred from
  an unexpected pin count. A flat layout (no instances), or any layout whose
  pin labels all live in the top cell, is byte-for-byte unchanged. See
  "Top-cell-only pin promotion" below.
- `--pins` — optional, unset by default. Comma-separated declared pin set
  (e.g. `A,B,VDD,VSS`) — a per-*net* interface declaration, orthogonal to
  `--top-cell-pins`'s per-*cell* one (issue #514). A promoted net matches
  the declared set when *any* of its comma-joined component labels is in
  it (issue #1687 — not a whole-string match); every net that matches none
  of its labels keeps its name but is demoted to an internal node instead
  of being promoted to a top-level pin — use this to name an internal node
  of a lumped schematic device (e.g. one tap of a metal-option ladder) for
  documentation without blocking `klt lvs`'s `options.combine_devices` from
  folding the series chain. When unset, every named net still promotes to a
  pin, byte-for-byte unchanged. See "Declared pin set" below. The order
  given is also the order of the top `.SUBCKT` header (issue #5255): declared
  pins come first, in the given order, and any remaining ports follow in the
  existing deterministic order — so `klt pex --pins` can match a schematic
  header without a wrapper subcircuit. A port with two distinct drawn labels,
  `Y` and `ybar`, is promoted by declaring either label. Its header token `Y|ybar`
  occupies the earliest matching slot and appears once (#5534). Declaring
  only the joined spelling `Y|ybar` leaves that two-label net internal.
  For a single drawn label whose text is literally `Y|ybar`, declare
  `Y|ybar`. KLayout emits the token `Y\x7cybar`, and the extractor places
  that token in the declared slot (#6021). Header ordering also accepts a
  whole-token match for a port already promoted when no remaining drawn
  label matches. Because a net none of whose labels is declared is demoted, a header written *with* `--pins` is fully determined by
  `--pins` — with one exception (issue #2000): a declared name matching
  2+ physically disconnected nets that share the identical drawn label
  keeps every matching net promoted, and the ordering hoists them all at
  that name's slot in their existing header order, so `pin_count` can
  exceed the declared set's size. Without `--pins` the top-level port
  order is the extractor's own and is **not** a cross-build contract — see
  "[Top-level `.SUBCKT` port order without `--pins`](#top-level-subckt-port-order-without---pins-is-not-a-cross-build-contract-issue-5534)"
  below.
- `--rename-declared-pins` — optional, off by default, requires `--pins` or
  `--def-pins`. Renames each surviving promoted pin net whose comma-joined
  component labels contain *exactly one* declared name to that name (issue
  #2854) — so the written `.SUBCKT` header and `nets[]` carry the declared
  name (`vss`) instead of KLayout's joined multi-label form
  (`VGND|g_vss_m1|...|vss`), which is what lets `klt lvs`'s
  `options.anchor_top_level_pins` pair the pin with a same-named reference
  pin. A net matching 2+ declared names is reported (a short between two
  interface pins), never renamed; a rename colliding with an existing net
  name is skipped and reported. Off (or without a declared set: a clean
  error) the output is byte-for-byte unchanged. See "Renaming promoted pins
  to their declared name" below.
- `--tie-declared-pins` — optional, off by default, requires `--pins` or
  `--def-pins`; implies `--rename-declared-pins` (issue #4383). For a net
  matching 2+ declared names (e.g. a ground and a body pin joined through the
  substrate, extracted as `A|B`), the net is renamed to its first declared name
  (sorted) and every other declared name is appended to the `.SUBCKT` header as
  a port tied to it by a `Rtie_<pin> <pin> <canonical> 1u` resistor (1 µΩ
  rather than a literal `0`, which ngspice warns about and clamps). The
  extracted pin list then matches a schematic that declares both pins. Each tie
  is reported in the additive `pin_ties` array
  (`[{"net", "pin", "tied_pins"}]`, present only under this flag) and
  `pin_renames.ties`; the `declared_pin_short` finding stays visible at
  `warning` severity instead of `error`. A canonical name already carried by
  another net is not tied (the short is reported as an error as before). Off,
  output is byte-for-byte unchanged.
- `--safe-spice-names` — optional, off by default (issue #9207). A final text
  pass over the written netlist renames every node and device-instance token
  onto `[A-Za-z0-9_]` — an anonymous net `\$6` becomes `n_6`, a merged-label
  net `A|B` becomes `A_B`, the device card `M$1` becomes `M_1` — so an
  external ngspice `.control` block can `let`/`meas` an internal node voltage
  or a device current that today only parses. Model names, parameters,
  subcircuit names and comments are never touched; a rename landing on an
  existing name takes a `_dup<n>` suffix. Each `nets[]`/`devices[]` entry
  gains `spice_name` beside its unchanged `name`, and the additive
  `safe_spice_names` block lists every rename. Cannot be combined with
  `--no-netlist` or `--subcircuit`/`--subcircuit-output`, and refused by the
  `klayout-runset` engine. Off, output is byte-for-byte unchanged. See "Safe
  SPICE names" below.
- `--deck-option` — optional, unset by default, repeatable. `<key>=<value>`
  selects which caller-visible flavour of a deck's shared-geometry device
  family this run wires (issue #595) — the recognised keys are gf180mcu's
  `poly_res` (values `1k` (the PDK's own default), `2k`, `3k`) and gf180mcu's
  `metal_top` (values `6K`, `9K` (the PDK's own default), `11K`, `30K`, issue
  #1640). An unrecognised key or value is an application error, not a
  silently-kept default. Omitting the flag resolves every deck exactly as
  before it existed. See "Selecting a shared-geometry resistor flavour"
  below.
- `--device-model` — optional, unset by default, repeatable, requires
  `--pdk`/`--pdk-root`. `<class>=<subckt>` writes the bipolar device class
  `<class>` as an `X` call to the named PDK subcircuit instead of a bare `Q`
  card (issue #4234), e.g. `--device-model bjt=pnp_05p00x05p00`. It exists for
  a recognised bipolar with **no curated binding** — today gf180mcu's `bjt`
  (see "gf180mcu bipolar is deliberately left unbound" below) — whose bare
  `Q … bjt` card ngspice rejects (`could not find a valid modelname`). The
  caller supplies the cell name and polarity the tool cannot guess. The card
  is `X<name> C B E <subckt>`, the same form sky130's curated `pnp` binding
  writes; the subcircuit must take `c b e` in that order (checked by loading
  gf180mcu's `pnp_05p00x05p00` in ngspice; a four-terminal VNPN cell does not
  fit). The extractor's measured AE/PE/AB/PB/AC/PC/NE are not carried, and
  `warnings[]` names them. A class the deck does not declare as bipolar, or one
  with a curated binding (sky130's `pnp`), is a clean error (exit 1); curated
  data is never overridden. A class absent from the layout is accepted and
  echoed. Omitted by default — output is byte-identical to before this flag
  existed. The mapping is echoed as `device_models` (`null` when not given).
- `--label-layer` — optional, unset by default, repeatable.
  `<role>=<layer>/<datatype>` reads net/pin name text for one label *role* off
  the given GDS layer/datatype instead of the one this `--deck`'s curated
  default picked (issue #2656). `<role>` is `well`, `poly`, or `metal<i>`
  (0-based, index-aligned with the deck's own metal stack, so `metal0` is the
  level `contact` lands on); the value `none` reads no label layer for that
  role at all. A PDK layer map usually declares more than one text purpose per
  conductor and a deck has to pick one — so a stream whose names went on the
  other purpose names *nothing*, and extracts with an empty top-level pin
  interface. An unknown role is an application error, not a silently-kept
  default. Omitting the flag reads labels exactly as before it existed. See
  "Overriding a deck's label layers" below.
- `--label-scope` — optional, unset by default; the only value is `top`.
  Names nets from the pin labels drawn **directly in the top cell** only
  (issue #9298). Extraction is flat, so by default a label inside an
  instanced sub-cell lands on whatever parent net touches it and joins its
  string onto that net's name (`A|Y` between two labelled child pins, a
  promoted `A|Y` pin, split-label findings for `A` and `Y`); the scope keeps
  sub-cell text off the connectivity graph, so a labelled source cell can be
  instanced as committed. Conductors, vias and devices are still read
  recursively and the layout is still inlined -- a `warnings` entry says so
  and counts the ignored sub-cell labels. Echoed as the response's
  `label_scope` field and replayed by `--check --rerun`; refused by name
  under `--engine klayout-runset` and on FinFET decks. Omitting the flag
  reads labels recursively, byte-identical to before it existed. See "Top-cell
  label scope" below.
- `--defer-resistor-fixed-offset` — optional, off by default. Omit each
  opted-in resistor device class's `ResistorDevice.fixed_offset_ohm`
  head/end-resistance term from the extracted `R`, leaving only the raw
  per-primitive body resistance in both the written SPICE and the JSON
  `devices[].params.r_ohm` (issue #588). Use this when the netlist will be
  read back through `klt lvs`'s pre-extracted `layout.netlist` +
  `layout.deck` + `options.combine_devices: true` path, which applies the
  offset once per *post-combine* logical device — baking it in per drawn
  primitive here first would double-count it across a series fold. When
  omitted, the correction is applied at extraction time exactly as before,
  byte-for-byte unchanged; and for a deck with no `fixed_offset_ohm`-opted-in
  resistor class (everything except sky130's `res_high_po` today) the flag is
  a no-op either way. See "Deferring the fixed resistor offset" below.
- `--omit-dead-metal` — optional, off by default. Emit the JSON response's
  `dead_metal` as an empty list and set `dead_metal_omitted: true`, keeping
  only the always-present per-layer `dead_metal_summary` (issue #5545). Use
  this when the report is committed as a provenance record: under
  `--abstract-cells` every abstracted cell's internal wiring joins no
  extracted net, so `dead_metal[]` grows one entry per *instance* and can
  dominate the response. Detection itself is unchanged — the summary and the
  aggregate dead-metal `warnings[]` line carry the same counts either way,
  and only the per-cluster rows are dropped. When omitted, `dead_metal[]` and
  `warnings[]` are byte-for-byte what they were before the flag existed. See
  "Committing the report: `--omit-dead-metal`" below.
- `--omit-nets` — optional, off by default. Emit the JSON response's
  top-level `nets` as an empty list and set `nets_omitted: true` (issue
  #12481). Use this when the report is committed as a provenance record: on
  an `--abstract-cells` run over a routed block nearly every row is an
  anonymous `$N` net with no device, and the written netlist, which the
  report pins with `netlist_sha256`, carries the same connectivity. Every
  row is dropped, named nets and pins included. `net_count` and `pin_count`
  keep the real counts, and nothing else in the report, the netlist or the
  exit code changes. When omitted, `nets[]` is complete and `nets_omitted`
  is `false`. See "Committing the report: `--omit-nets`" below.
- `--abstract-cells` — optional, unset by default, repeatable. An `fnmatch`
  glob (e.g. `'sky130_fd_sc_hd__*'`) naming instantiated cell types to
  extract as opaque, pinned black boxes instead of flattening them to their
  own devices (issue #620); repeatable flags OR together. Pins are resolved
  per distinct cell type: from that type's own `metal_labels`/`well_label`/
  `poly_label` text drawn directly in its own definition when present, else
  from `--abstract-cell-lef`. A matched type with neither pin source is an
  application error. Everything not matched by a pattern extracts exactly as
  today. In-cell labels only define the black box's own pins (issue #5322):
  they are not promoted to top-level pins, with or without `--top-cell-pins`;
  top-level pins come from labels drawn in the top cell. See "Cell-level
  (black-box + pins) abstraction" below.
- `--abstract-cell-lef` — optional, unset by default, repeatable. A LEF file
  (or a directory of `*.lef`/`*.tlef` files) to resolve pins from for an
  `--abstract-cells`-matched cell type that draws no in-cell pin label — the
  `MACRO`/`PIN`/`PORT` block whose name matches the cell type; first match
  across repeated flags wins. Has no effect (and is an application error) if
  given without `--abstract-cells`. See "Cell-level (black-box + pins)
  abstraction" below.
- `--subcircuit` — optional, unset by default. The name of a cell,
  instantiated exactly once below the top cell, to additionally write as its
  own named `.SUBCKT <cell>` deck carrying *that sub-cell's own extracted
  devices* (issue #2245) — so a post-layout testbench can instantiate a
  routed block's sub-circuit standalone, the way a schematic-level campaign
  instantiates a named `.subckt`. The flat netlist at `--output` is written
  first and is byte-for-byte unchanged. Near-inverse of `--abstract-cells`
  (which emits an *empty* black box) and mutually exclusive with it. See
  "Sub-circuit isolation" below for the boundary-crossing parasitic
  attribution rule.
- `--subcircuit-output` — optional. Where `--subcircuit` writes its sliced
  deck (default: the `--output` path with `.<cell>` inserted before its
  extension, e.g. `build/gcd.spice` → `build/gcd.delaywin_hv.spice`).
  Requires `--subcircuit`.
- `--hierarchical-cells` — optional, unset by default (the output stays
  flat). Comma-separated cell name(s) to emit as their **own `.SUBCKT`** in
  the written deck instead of flattening them into the top circuit (issue
  #2722; nested named cells yield a nested `.SUBCKT` tree, #2916): one
  definition per named cell, one `X` instance per placement, so per-circuit `klt lvs` options such as
  `options.combine_devices_per_circuit` have layout-side circuits to key on.
  Unlike `--subcircuit` this *is* the primary deck, not a second artifact.
  See "Hierarchical output" below.
- `--backend` — where the extraction runs: `local` (this host) or `batch`
  (the batch runner). Default: `$KLT_EXTRACT_BACKEND`, else `local`. Fresh
  extractions only. See [Batch backend](#batch-backend).
- `--timeout-s` — `--backend batch` only: wall-clock bound on the runner's
  extraction (default 3000 s). Local runs are unbounded, as before.
- `--batch-root` / `--batch-include <glob>` / `--batch-exclude <glob>` —
  `--backend batch` only: choose which git-tracked files are uploaded
  (default: the layout's git checkout), exactly as for
  [`klt netlist`](netlist.md#batch-backend).
- `--format` — `text` (default, a human-readable summary) or `json`. The
  extracted **netlist** always goes to `--output`; `--format` governs only
  the summary report.

## Batch backend

`--backend batch` runs a long whole-layout extraction on the batch runner
(issue #4613) through the same S3 job contract and transport as
`klt sim --backend batch` and `klt netlist --backend batch`: the same
`KLT_BATCH_PROVISION_SCRIPT` / `KLT_BATCH_JOB_BUCKET` / `KLT_BATCH_REGION` /
`KLT_BATCH_PROFILE` / `batch-fleet.env` resolution and the same runner-version
preflight (see [`klt sim`'s "Batch backend"](sim.md)).

```bash
klt extract layout/top.gds --deck sky130 --pdk sky130A -o top.spice \
    --backend batch --timeout-s 5400
```

- **Host default.** `--backend` > `$KLT_EXTRACT_BACKEND` > `local`. A
  dedicated variable, not `$KLT_SIM_BACKEND`: a blanket sim default would
  reroute every short extraction (including ones with no `--pdk`) to the
  fleet. `--backend local` is byte-identical to a run with no backend set.
- **What is uploaded.** The git-tracked files under the layout's checkout
  (narrow with `--batch-root` / `--batch-include` / `--batch-exclude`; capped
  at 64 MiB uncompressed) plus a generated `request.json` the runner executes
  as `klt extract request.json`. The layout and any `def_pins`,
  `def_net_connections`, `net_names_from_lvs`, `load_solve` or
  `abstract_cell_lef` input
  must be tracked files under the root. `--pdk` is required (it selects the runner image and its
  PDK).
- **What is forwarded.** A [request document](#request-document) is forwarded
  whole. From the command line only the layout, `--deck`, `--top`, `--pdk`,
  `--parasitics`, `--no-netlist`, `--deck-option` and `-o` are forwarded; any
  other flag is refused (exit `1`) — put the run in a request document, which
  is how a batch run asks for a SPEF (`spef`, below). `--parasitics-file`
  (and the request field `parasitics_file`) is refused in both forms by
  name: the coefficient file would have to reach the executing host
  (issue #11236). `--resistance-tempco-file` is refused the same way
  (issue #12122).
  The batch backend refuses `pdk_root` because the runner uses its own PDK.
  It also refuses `subcircuit`, `subcircuit_output` and
  `resistance_subcircuit` because the runner does not return the extra decks.
  Use `--backend local` for these fields.
- **What comes back.** The netlist is written to `-o` (checked against the
  runner's `netlist_sha256`) and the runner's report becomes the JSON report,
  with runner scratch paths rewritten to your checkout and
  `environment.remote` added (`job_id`, `state`, instance, `timeout_s`,
  `job_ceiling`, and `stderr_tail`). The client upgrades older path fields to
  the schema-7 envelopes and reports the upgraded schema version (a newer
  runner's own version is kept). Deck slicing stays local-only (see above): no
  batch request can ask for a `subcircuit` slice. The upgrade covers a
  `subcircuit.path` only as compatibility handling of an already-collected
  runner report that carries the block, such as a schema-6 runner's plain
  string, which becomes the `{path, scope}` envelope. A schema-1 report with
  parasitics cannot be upgraded because it lacks the per-terminal resistor
  topology.
- **A SPEF comes back too.** A request document carrying `spef` (which, as
  locally, requires `parasitics`) has the runner write the SPEF to a fixed
  name beside the netlist; it is copied to the job's outputs and written to
  your `spef` path (relative paths resolve against the request document), and
  the report's `spef_path` is that local path as the same `{path, scope}`
  envelope a local run gives (issue #9586), against the checkout holding the
  layout — never the runner's scratch path or this host's absolute path. The
  file is checked against the
  runner's `spef_sha256` exactly as the netlist is: a missing or mismatching
  SPEF fails the run with `batch_job_failed`, and nothing is written. Your
  `spef` path never leaves this host, and is checked for being writable
  *before* the job is submitted, since the extraction is the long part. It
  works under `--no-netlist` (the SPEF is collected with no netlist). This is
  the route for a long `--parasitics --spef` extraction that feeds
  [`klt sta`](sta.md)'s `spef`.
- **stderr / progress.** The runner always runs with `--progress`; its stage
  lines and heartbeat are returned (`stderr.log`), echoed to this host's
  stderr on success, and quoted in the error on failure.
- **Timeout and ceiling.** The job's `timeout_seconds` is `--timeout-s` plus
  the batch overhead (120 s) and is never capped client-side; the runner wraps
  the extraction in `timeout` for `--timeout-s`. If that exceeds the fleet's
  `max_job_seconds` (default 3600 s; `$KLT_BATCH_MAX_JOB_SECONDS` / the fleet
  env), before any S3 write the client warns on stderr — naming the setting to
  raise — and still submits the job; the fleet kills a job still running at
  the ceiling. Raising the ceiling is a fleet/worker change, not this repo's.
- **No local fallback.** Every batch failure is an error (exit `1`) naming the
  job id, with the same `batch_*` `error.code` values as `klt netlist`, never
  a silent local run. `--check` re-verifies on this host only; combining it
  with an explicit `--backend batch` is refused.

## Request document

`klt extract`'s inputs can be given as argv flags (above, unchanged) **or** as
a single JSON *request document* (issue #1867) — the same convention
[`klt lvs`](lvs.md), [`klt sta`](sta.md), [`klt synthesize`](synthesize.md),
and [`klt place-and-route`](place-and-route.md) already use. This command has
27 input flags (as of issue #1867), several repeatable, and its
`--abstract-cells`/`--deck-option`
choices decide what a downstream `klt lvs` is actually comparing — exactly the
inputs an evidence record most needs pinned. A committed request document
makes them reviewable as data and hashable as a single file, instead of a
shell line inside a driver script.

```json
{
  "schema": "klt.extract.request/1",
  "file": "design.gds",
  "deck": "sky130",
  "output": "design.spice",
  "top": "design",
  "abstract_cells": "sky130_fd_sc_hd__*",
  "abstract_cell_lef": ["lib/sky130_fd_sc_hd.lef"],
  "def_net_names": true,
  "deck_options": { "poly_res": "2k" },
  "matched_groups": { "mirror_leg": ["$1", "$2"] }
}
```

A request with `"engine": "openrcx"` has a field set of its own — see
["OpenRCX engine"](#openrcx-engine-spef-from-a-routed-def-issue-12076).

A parasitics run, scoped to two nets:

```json
{
  "schema": "klt.extract.request/1",
  "file": "routed.gds",
  "deck": "sky130",
  "output": "routed.spice",
  "parasitics": true,
  "spef": "routed.spef",
  "def_net_connections": "routed.def",
  "parasitics_nets": ["clk", "rst"],
  "critical_nets": ["clk"],
  "distributed_rc": true
}
```

Every field name is the flag's own `dest`, so the mapping is one-for-one:

| Field | Type | Flag it mirrors |
| ----- | ---- | --------------- |
| `schema` | string | — (optional contract identifier; omit it, or set it to `klt.extract.request/1`. A document declaring any *other* value is rejected rather than reinterpreted.) |
| `_comment` | any | — (optional annotation, issue #10096; accepted and ignored — any JSON value, never read, validated or echoed) |
| `file` | string | `<file>` — **required**; the only required field. |
| `deck` | string | `--deck` |
| `output` | string | `-o`/`--output` |
| `top` | string | `--top` |
| `pdk` / `pdk_root` | string | `--pdk` / `--pdk-root` |
| `parasitics` | bool | `--parasitics` |
| `parasitics_file` | string | `--parasitics-file` (issue #11236); requires `parasitics`, except beside `deck` when the file declares `sub_metals` |
| `resistance_temperature_c` / `resistance_tempco_file` | number / string | `--resistance-temperature-c` / `--resistance-tempco-file` (issue #12122); given together, require `parasitics` |
| `mom_net` | string | `--mom-net` |
| `spef` | string | `--spef` |
| `report_parasitics` | string | `--report-parasitics` (issue #5816): `"full"` (the default) or `"slim"`; `"slim"` requires `spef` |
| `critical_nets` | array\<string\> \| string | repeatable `--critical-net` (a `probe:<name>` entry selects the net a `probes` entry of that name found — "Selecting a net by probe") |
| `parasitics_nets` | array\<string\> \| string | repeatable `--parasitics-net` (same `probe:<name>` selector) |
| `critical_net_patterns` / `parasitics_net_patterns` | array\<string\> \| string | repeatable `--critical-net-pattern` / `--parasitics-net-pattern` (issue #2974) |
| `critical_net_all` / `strict_net_patterns` | bool | `--critical-net-all` / `--strict-net-patterns` |
| `fail_on_unmodelled` | bool | `--fail-on-unmodelled` (issue #5388) |
| `critical_net_excludes` | array\<string\> \| string | repeatable `--critical-net-exclude` |
| `parasitic_variants` | array\<string\> \| string | repeatable `--parasitic-variant` |
| `parasitics_top_cell_only` | bool | `--parasitics-top-cell-only` |
| `parasitics_exclude_mom_cap_metal` | bool | `--parasitics-exclude-mom-cap-metal` (issue #11794); requires `parasitics` |
| `parasitics_delay` | array\<string\> \| string | repeatable `--parasitics-delay DEVICE.TERMINAL` (issue #9674); requires `parasitics` |
| `resistance_graph` | bool | `--resistance-graph` (issue #2982) |
| `resistance_graph_r_cut` | number | `--resistance-graph-r-cut` (issue #2983); finite, `>= 0`, requires `resistance_graph` |
| `resistance_graph_max_terminals` / `resistance_graph_max_cells` / `resistance_graph_max_nodes` / `resistance_graph_max_edges` | integer | `--resistance-graph-max-terminals` / `--resistance-graph-max-cells` / `--resistance-graph-max-nodes` / `--resistance-graph-max-edges` (issue #6964): positive, requires `resistance_graph`; a non-integer, including `2.5` or `true`, is rejected |
| `resistance_graph_max_net_seconds` | number | `--resistance-graph-max-net-seconds` (issue #11175): positive and finite, fractions allowed, requires `resistance_graph` |
| `resistance_ports` | array\<object\|string\> | repeatable `--resistance-port` (issue #10675): each entry is `{"name", "net", "layer", "box" or "edge"}`, or `{"name", "net", "terminals"}` (issue #10676), or the flag's own spec string; requires `resistance_graph`. See "Declared measurement ports" |
| `resistance_subcircuit` | string | `--resistance-subcircuit` (issue #10677): where the declared ports' resistor network is written as a standalone SPICE deck; relative paths resolve against the document's directory. Requires `resistance_ports`. See "Declared-port resistor network export" |
| `on_resistance_ports` | array\<object\|string\> | repeatable `--on-resistance-port` (issue #12011): exactly two, spelled like `resistance_ports` entries without `terminals`; requires `parasitics`. See "Switch on-resistance between two ports" |
| `on_resistance_channels` | array\<object\|string\> | repeatable `--on-resistance-channel`: each `{"class", "ohm_um", "contact_ohm"}` (`contact_ohm` optional), or the flag's own spec string |
| `on_resistance_current` / `on_resistance_max_nodes` | number / integer | `--on-resistance-current` (A, positive) / `--on-resistance-max-nodes` |
| `load_solve` | string | `--load-solve` (issue #12099): path of the load-case JSON file, relative to the document's directory; requires `parasitics`. See "Load-vector DC solve" |
| `distributed_rc` | bool | `--distributed-rc` |
| `substrate_tie_ohms` | number | `--substrate-tie-ohms` (issue #3089) |
| `resistance_paths` | array\<object\> | repeatable `--resistance-path NET_ID FROM TO` (issue #2765). Each entry is exactly `{"net_id": <int>, "from": <string>, "to": <string>}`; any other shape (a missing/extra key, a non-integer `net_id`, a bare array) is rejected. |
| `resistance_path_max_nodes` / `resistance_path_max_resistors` | integer | `--resistance-path-max-nodes` / `--resistance-path-max-resistors` (a non-integer, including `2.5` or `true`, is rejected) |
| `mom_rlc_net` | string | `--mom-rlc-net` |
| `mom_rlc_resistance_ohm` / `mom_rlc_capacitance_ff` / `mom_rlc_inductance_nh` | number | the matching `--mom-rlc-*` flags |
| `def_net_names` | bool | `--def-net-names` |
| `def_net_connections` | string | `--def-net-connections` |
| `net_names_from_lvs` | string | `--net-names-from-lvs` (issue #9334): a matched `klt lvs` JSON report whose `net_correspondence` renames the covered nets to their reference names; see "Reference net names from an LVS report" below |
| `top_cell_pins` | bool | `--top-cell-pins` |
| `pins` | array\<string\> \| string | `--pins` (an array is joined with commas; an entry containing a comma is rejected, since the flag encoding cannot represent it) |
| `def_pins` | string | `--def-pins` |
| `rename_declared_pins` | bool | `--rename-declared-pins` (issue #2854) |
| `safe_spice_names` | bool | `--safe-spice-names` (issue #9207): renames every node and instance token of the written deck onto `[A-Za-z0-9_]`; see "Safe SPICE names" below |
| `pin_source_cells` | array\<string\> \| string | `--pin-source-cells` (same comma-joining rule as `pins`) |
| `hierarchical_cells` | array\<string\> \| string | `--hierarchical-cells` (same comma-joining rule as `pins`) |
| `deck_options` | object\<string, string\|number\|bool\> | repeatable `--deck-option KEY=VALUE`. A key containing `=` is rejected. |
| `label_scope` | string | `--label-scope` (issue #9298): the string `"top"`, or `null`/omitted for the default recursive policy. Any other value (another string, a number, a boolean) is rejected, never read as the default. |
| `label_layers` | object\<string, [int, int] \| null\> | repeatable `--label-layer ROLE=LAYER/DATATYPE` (issue #2656), e.g. `{"metal0": [8, 25], "poly": null}`. `null` is the flag's `none` spelling. A role name containing `=`, or a value that is neither `null` nor a `[layer, datatype]` pair of non-negative integers, is rejected. |
| `device_models` | object\<string, string\> | repeatable `--device-model CLASS=SUBCKT` (issue #4234), e.g. `{"bjt": "pnp_05p00x05p00"}`. |
| `device_params` | array\<string\> | repeatable `--device-param CLASS:PARAM=NAME[:SUFFIX]` (issue #5513), e.g. `["sg13_hv_nmos:W=w:u"]`; each entry is validated exactly like the flag. `--engine klayout-runset` only. |
| `probes` | array\<object\|string\> | repeatable `--probe` (issue #2986): each entry is `{"name", "layer", "x", "y"}` or the flag's own `name=…,layer=…,x=…,y=…` string. Validated exactly like the flag. |
| `defer_resistor_fixed_offset` | bool | `--defer-resistor-fixed-offset` |
| `omit_dead_metal` | bool | `--omit-dead-metal` (issue #5545) |
| `omit_nets` | bool | `--omit-nets` (issue #12481). Like every bool field, a non-boolean value such as the string `"true"` is rejected (exit 1). |
| `abstract_cells` | array\<string\> \| string | repeatable `--abstract-cells` |
| `abstract_cell_lef` | array\<string\> \| string | repeatable `--abstract-cell-lef` |
| `matched_groups` | object\<string, array\<string\>\> | repeatable `--matched-group NAME=A,B`. A group name containing `=`, or a member containing `,`, is rejected. |

Every repeatable flag's field accepts either an array or a bare string (a
single value is the common case). An unknown top-level field is an
application error (exit `1`), not a silently ignored one — a typo'd field
would otherwise drop an input the caller believed was applied. The one
exception is the annotation key `_comment` (issue #10096): it is accepted
and ignored, so a generated request can carry its own re-run instruction.
Its value may be any JSON value and is never read, validated or echoed. A
`--backend batch` run forwards the document to the runner, whose `klt`
version the job's preflight pins to this one's, so the same rule applies
there. Nothing else is exempt — `_typo` and `_other` are unknown fields like
any other.

```json
{
  "_comment": "generated by scripts/make_extract.py; re-run: klt extract design.extract-request.json --format json",
  "schema": "klt.extract.request/1",
  "file": "design.gds"
}
```

### Which form is this positional?

`klt extract` predates the request-document convention, so the layout path and
the request document **share one positional slot** and are told apart by
*value shape*, never by position:

| Value | Read as |
| ----- | ------- |
| `-` | a request document on stdin (a layout stream is never read from stdin) |
| starts with `{` | an inline JSON request document |
| an existing file whose first non-whitespace byte is `{` | a request document file |
| anything else | a layout path |

A GDSII stream starts with the binary record header `00 06 00 02` and an
OASIS stream with `%SEMI-OASIS`, so no readable layout can be mistaken for a
request document; and a path that does not exist is still a layout path, so a
mistyped layout path keeps producing its own `file not found` error rather
than a JSON parse error.

### Precedence: mutually exclusive, not "argv wins"

**A request document may not be combined with any of this command's own input
flags.** Passing both is a clean application error (exit `1`):

```
klt extract: `klt extract` request document is mutually exclusive with this
command's own input flags, but --parasitics was also given -- move the
value(s) into the request document instead
```

This is deliberate rather than an "argv overrides the document" merge: the
document exists to *be* the stage's inputs, so a flag that silently overrode
a field would make the committed file no longer authoritative and no longer
safe to cite by hash. A flag re-passed at exactly its own default value is
indistinguishable from an omitted one and is accepted (with no effect).

`--format` is unaffected — it shapes output, not the run — and `--check` /
`--rerun` select the separate re-verification mode described below, which
reads its inputs from the committed report and never from a request document.

### Relative paths

Relative paths inside the document (`file`, `output`, `spef`, `def_pins`,
`def_net_connections`, `abstract_cell_lef`, `pdk_root`, `load_solve`) resolve against **the
document's own directory** for the file form, and against the current working
directory for the `-` (stdin) and inline-JSON forms — there is no request file
to anchor them to in those cases. `~` and `$VAR` are expanded. This is
`klt lvs`'s convention verbatim (both use the same shared helper).

## Engine

`--engine` selects which extractor runs (issue #5481):

| `--engine` | What runs | Needs |
|---|---|---|
| `klayout` (default) | the curated `--deck` (`decks/`) through the pip `klayout` module | `pip install klayout` only |
| `klayout-runset` | the PDK's **own** KLayout LVS runset (`--deck-file`) through the standalone `klayout` application | the `klayout` binary + the PDK install |

Everything in the rest of this document describes the default `klayout`
engine unless it says otherwise. `--engine klayout` is the default, so every
invocation and every report that predates the flag is unchanged by it: a
curated-deck report carries no `engine` field at all.

A third value, `"engine": "openrcx"`, exists only in a request document: it
reads a routed DEF and writes SPEF. See
["OpenRCX engine"](#openrcx-engine-spef-from-a-routed-def-issue-12076).

### `--engine klayout-runset` (issue #5481)

A curated deck can only extract a device family it declares a class for. For a
family it does not — IHP's `pnpMPA` on `sg13cmos5l` — `klt extract --deck
sg13cmos5l` reports `device_count: 0`, and there was no `klt` path to an
extracted *netlist* containing the device at all. `klt lvs` could already
reach such a family by running the PDK's own runset
([`docs/cli/lvs.md`](lvs.md) → "`klayout-runset`", issue #2849), but a verdict
is not a netlist. This engine closes exactly that gap:

```bash
klt extract "$PDK_ROOT/ihp-sg13cmos5l/libs.tech/klayout/tech/lvs/testing/testcases/unit/bjt_devices/layout/pnpMPA.gds" \
  --engine klayout-runset \
  --deck-file "$PDK_ROOT/ihp-sg13cmos5l/libs.tech/klayout/tech/lvs/sg13cmos5l.lvs" \
  --top pnpMPA_lvs -o pnpMPA.spice --format json
```

```
device_count: 2   device_counts: {"pnpMPA": 1, "ptap1": 1}
```

The same layout through the curated deck still reports `device_count: 0`
(`tests/test_extract_runset_pdk.py` measures both, rather than asserting the
contrast from memory).

**Flags.** `--deck-file PATH` is the PDK's runset, required under this engine
and refused under any other (`--engine klayout` reads it as a deck module
instead — see "Deck modules" below); `--deck-var NAME=VALUE` (repeatable) passes an
extra `-rd NAME=VALUE` global to it; `--runset-timeout SECONDS` is the
subprocess budget (default 600). All three are spelled as on `klt lvs`.
`--device-param` (below) is this engine's own. `$KLT_KLAYOUT_BINARY` picks the `klayout` application, exactly as for
`klt lvs`. The engine sets `input`, `schematic`, `report`, `top` and `topcell`
itself, so `--deck-var` may not.

**Where the netlist comes from.** The runset is launched by the *same*
launcher `klt lvs` uses — same binary resolution, same `-rd` construction,
same error text — and the netlist is read back from the `.lvsdb` it writes
(`LayoutVsSchematic.read()` + `.netlist()`), **never** from a runset's own
`<top>_extracted.cir` side file: that file's location is runset-specific
(`sg13cmos5l.lvs` derives it from the *layout's* directory, not the process
cwd), so depending on it would make the engine runset-specific too.

**The synthesized stub schematic.** A PDK runset runs a complete LVS flow and
hard-requires a schematic. This engine therefore synthesizes an empty
`.SUBCKT <top> / .ENDS <top>` stub purely to satisfy that requirement and
**discards the compare verdict entirely** — comparing is `klt lvs`'s job. The
open question of whether a stub costs devices was measured against
`sg13cmos5l.lvs` for issue #5481: it does not. The runset's own log reports
`Devices to compare: layout=2 schematic=0` after `align`, its default
`SIMPLIFY` pass keeps both, and the written `.lvsdb` carries them. (Its
`net_only=true` switch — which skips the compare and would need no stub —
was measured too and **rejected**: on that runset it writes neither the
`.lvsdb` nor a side netlist, leaving nothing to read back.)

**Every device is written as an `X` subcircuit call.** A runset's device-class
names *are* the PDK's own device names, and an open PDK's ngspice library
declares those as **subcircuits** — IHP's `sg13cmos5l_pnpMPA_mod.lib:38` is
`.subckt pnpMPA c b e`, `resistors_mod.lib:23` is `.subckt ptap1 1 2`.
KLayout's default primitive writer would emit `Q$1 … pnpMPA` / `R$2 … ptap1`,
whose trailing token ngspice reads as a `.model` reference no PDK model
library declares; neither card binds. So this engine writes every extracted
device as an `X` call onto the class's own name, in the class's own terminal
order — **KLayout's order, which is not always the subcircuit's declared pin
order**. It matches for `pnpMPA` (`C B E` against `.subckt pnpMPA c b e`) and
does not for MOS: KLayout's MOS4 class writes `S G D B` onto the PDK's
`.subckt sg13_hv_nmos d g s b`, so the net KLayout calls S lands on pin `d`.
For a symmetric model that is the same device with its source and drain
labels swapped; it only matters for what is *attached* to each side, which is
why the junction parameters need the cross-declaration shown under "Carrying
measured parameters" below.

```spice
.SUBCKT pnpMPA_lvs PAD VDD VSS
X$1 \$1 PAD VDD pnpMPA
X$2 VSS \$1 ptap1
.ENDS pnpMPA_lvs
```

`--device-model CLASS=SUBCKT` renames the target for a class whose PDK
spelling differs — the same flag the curated engine uses for its own unbound
bipolar classes (issue #4234), generalised here to any class because under a
runset there is no curated binding table to consult. A class the PDK model
library does not declare fails loudly in the simulator as an unknown
subcircuit rather than binding to something wrong.

**By default, measured parameters are not carried onto the call.** KLayout
reports a device's geometry in micron units (`A=2` µm², `P=6` µm for `pnpMPA`)
while the PDK subcircuit declares its own in SI (`.param a=2p p=6u`), and the
parameter *names* differ per class and per PDK. Guessing a per-family unit
rescale is the per-PDK workaround that disqualified
`tests/helpers/extract_klayout_oracle.py` as the basis for this engine, so by
default the `X` call is written parameter-free and the subcircuit's own
declared defaults apply. This is disclosed, never silent: every dropped
parameter is named per class in `warnings[]`, and `devices[].params` still
carries every measured value the report has a field for. A block whose MOS or
resistors are not at their subcircuit's default size therefore needs the
next section before its netlist is simulated.

**The report carries every parameter the class defines** (issue #11061).
`devices[].params` names the parameters of the built-in decks' classes by
keys of its own: `W` is `w_um`, `AS` is `as_um2`, `NFIN` is `nfin` ("devices[]
entries" below). A runset's class may define a parameter none of those names
cover — a FinFET deck's finger count `NF` beside its `NFIN` — and the report
used to skip it, so a reader saw the fin count but never the finger count. Under
this engine every other parameter is reported too, under its KLayout name in
lower case (`NF` → `nf`), with the value exactly as KLayout holds it: no unit
is inferred, so none is rescaled and none is rounded (`3e-14` stays `3e-14`, and
a count is a whole-numbered float, `nf: 2.0`). An added name never overwrites
an existing key: a class parameter spelled `W_UM` does not replace `w_um`, and
is not reported. The junction rule reads differently here. A class that
defines `NFIN` is a FinFET class ("ASAP7 FinFET extraction" below), and the
curated decks omit its `as_um2`/`ad_um2`/`ps_um`/`pd_um` rather than report
zeros; under this engine a **zero** junction value is left out and a measured
one is kept. A curated-deck report is unchanged: it names
only what its tables know. `netlist_normalized_sha256` covers
`devices[].params`, so a runset report whose classes define such a parameter
has a different digest from one produced before this change for the same
layout; a pin on it must be re-made. `--device-param NFET:NF=nf` then carries
the count onto the card like any other parameter (next section).

### Carrying measured parameters (`--device-param`, issue #5513)

`--device-param CLASS:PARAM=NAME[:SUFFIX]` (repeatable) is the caller's
statement of *how* one class's measured parameter maps onto its subcircuit:
every `X` call of `CLASS` gets `NAME=<value><SUFFIX>`, where `<value>` is the
extractor's measured `PARAM` **unscaled** (12 significant digits, in the micron
units `devices[].params` reports) and `SUFFIX` is a SPICE scale suffix
(letters only) appended verbatim, empty if omitted. `klt` carries no per-PDK
table and infers no unit: a PDK runset's own writer makes the same statement,
one name-keyed suffix per parameter and no arithmetic, and the caller reads it
off the PDK (IHP's `sg13cmos5l`: `W`/`L`/`PS`/`PD` are `u`, `AS`/`AD`/`A` are
`p`). Without the flag, output is byte-identical to before it existed.

```bash
klt extract "$PDK_ROOT/ihp-sg13cmos5l/libs.tech/klayout/tech/lvs/testing/testcases/unit/mos_devices/layout/sg13_hv_nmos.gds" \
  --engine klayout-runset \
  --deck-file "$PDK_ROOT/ihp-sg13cmos5l/libs.tech/klayout/tech/lvs/sg13cmos5l.lvs" \
  --device-param sg13_hv_nmos:W=w:u  --device-param sg13_hv_nmos:L=l:u \
  --device-param sg13_hv_nmos:AS=ad:p --device-param sg13_hv_nmos:AD=as:p \
  --device-param sg13_hv_nmos:PS=pd:u --device-param sg13_hv_nmos:PD=ps:u \
  -o hv_nmos.spice
```

```spice
* before: X$1 \$4 \$2 \$3 \$1 sg13_hv_nmos            (simulated at 0.35u / 0.34u)
X$1 \$4 \$2 \$3 \$1 sg13_hv_nmos as=0.265p ad=0.265p l=1u ps=2.56u pd=2.56u w=1u
```

The card's `w=1u l=1u` is the report's own `devices[0].params`
(`w_um: 1.0`, `l_um: 1.0`).

**MOS source/drain: cross-declare the junction parameters.** Because the call
is `S G D B` onto a subcircuit declared `d g s b` (above), the net KLayout
calls S sits on pin `d`, so the measured source-side area/perimeter belong on
`ad`/`pd` and the drain-side ones on `as`/`ps` — hence `AS=ad:p`, `AD=as:p`,
`PS=pd:u`, `PD=ps:u` in the example. This replaces any pin-reordering
option. **Declare the four junction parameters together or not at all**:
`sg13_hv_nmos`/`sg13_lv_nmos` honour `as`/`ad`/`ps`/`pd` only when `as` is
positive and otherwise recompute all four from `w`, so declaring (say) `AD`
alone has no effect on that model. The equivalence was measured once for issue
#5513, not asserted: on `ihp-sg13cmos5l`'s `sg13_hv_nmos` (PSP103, one ngspice
`.op`), a device with deliberately asymmetric junctions (`AS=0.1p`, `AD=0.5p`,
`PS=1u`, `PD=3u`) written as the cross-declared `S G D B` card and written as
a hand-reordered `D G S B` card with straight declarations gave
**terminal currents identical in all 14 printed digits at four bias points**
(forward, reversed, and both leakage polarities), while the same card
*without* the cross-declaration differed in the fourth digit of the leakage
currents — so the check does discriminate. The effect of junction asymmetry at
`.op` is small for this model (~2e-4 relative on leakage); do not read the
check as evidence for a different model family.

**Validation.** `PARAM` is the extractor's own name (case-sensitive; the names
`warnings[]` lists, from which `devices[].params` spells its key) and must be
one the class defines: an unknown one is a clean error (exit 1) listing the
class's real parameters, never a device silently left at its default size. A
`CLASS` the runset's netlist has no device class for cannot be checked and
carries nothing, so it is a warning.
Two parameters of one class may not target the same `NAME`; a later entry for
the same `CLASS:PARAM` wins, as for `--device-model`. The flag composes with
`--device-model`: the rename picks the subcircuit, the declarations its
parameters.

**What is still disclosed.** `warnings[]` and the netlist header name only what
is *still* not carried: a class with every measured parameter declared gets no
dropped-parameter warning, and the header's "device parameters are not
carried" line is written only when some card actually drops one.

**Refused flags.** Everything only the curated engine can honour is refused by
name with exit 1, never silently ignored — a caller who believes
`--parasitics` is in force would otherwise read a device-only netlist as a
parasitic-annotated one. That covers `--deck`, `--pdk`/`--pdk-root`,
`--parasitics` and everything built on it (`--critical-net*`,
`--parasitics-net*`, `--distributed-rc`, `--resistance-graph*`,
`--resistance-port`, `--resistance-subcircuit`, `--resistance-path*`, `--spef`, `--report-parasitics slim`, `--mom-net`, `--mom-rlc-*`,
`--parasitic-variant`, `--substrate-spreading`, `--substrate-tie-ohms`),
`--deck-option`, `--label-layer`, `--label-scope`, `--subcircuit`/`--subcircuit-output`,
`--hierarchical-cells`, `--abstract-cells`/`--abstract-cell-lef`, `--probe`,
`--pins`/`--def-pins`/`--pin-source-cells`, `--top-cell-pins`,
`--rename-declared-pins`/`--tie-declared-pins`, `--safe-spice-names`,
`--matched-group`,
`--def-net-names`/`--def-net-connections`, `--net-names-from-lvs`,
`--defer-resistor-fixed-offset`.
`--backend batch` is refused too: the batch runner's request cannot ship the
`klayout` application or the PDK install the runset needs on the executing
host. `-o/--output`, `--no-netlist`, `--top`, `--device-model`,
`--device-param`, `--format` and `--progress` all work as usual. The converse
holds too: `--device-param` is refused under the default `--engine klayout`
rather than silently ignored.

**No parasitics.** The result is a device-level netlist with
`parasitics: null`. Combining runset devices with curated-deck parasitics
needs a geometric net correspondence between two independent extractions
that number their unlabelled nets independently (`\$1` above; see "Anonymous
net numbering" below) — this engine stays device-only, and `klt extract
--engine klayout-runset --deck` is refused as ever.
[`klt pex --engine klayout-runset --deck <curated>`](pex.md) (issues #6559,
#6606) is where that correspondence lives: it runs this engine for devices,
a curated deck for parasitics, joins the two by measured geometric rules
([`../design/runset-pex-net-correspondence.md`](../design/runset-pex-net-correspondence.md)),
and merges the parasitic network into the leg it re-simulates. A `klt pex`
report from that route can satisfy `docs/design-evidence-tiers.md` T1 item
7's intent when its envelope says `extraction.parasitics_carried: true`;
a parasitic-free leg (either runset shape) is refused by `klt signoff`
(`no_parasitics`, issue #6606).

**Report.** The report carries a top-level `engine`, `deck_file`, `deck_vars`, `deck: null`,
`parasitics: null`, `pdk: null`, and `provenance.runset` (`deck_file`,
`deck_vars`, `content_hash`, `klayout_application_version`, `exit_status`,
`engine_error_lines`). Since schema version 8, both copies of `deck_file`
record the runset as a `{path, scope}` input. Text output displays its path
relative to the layout checkout, or `<outside repo>` for an external deck. Since
issue #9670 `provenance.klayout_version` is the standalone application's own `-v` — the value
`provenance.runset.klayout_application_version` carries, probed once per run and
`null` when the probe fails — and the pip wheel is recorded beside it as the
additive `provenance.klayout_module_version`, the rule `klt drc --engine klayout`
follows since #5660. **This changes the meaning of `provenance.klayout_version` for
this engine:** a report written earlier recorded the wheel there (and no
`klayout_module_version`); `klt env-provenance check-engine` still reads it as
wheel-backed. When
`--device-param` was given it also carries `device_params`
(`{class: {PARAM: {"name", "suffix"}}}`, sorted); the key is **absent**, not
`null`, otherwise, so a report without the flag is byte-identical to one from
before it existed. It always carries `params_not_carried` (issue #6559: `{class: [PARAM, …]}`,
sorted — the measured parameters the `X` cards do not carry, the structured form
of the per-class `warnings[]` prose; `{}` once every parameter is declared), which
`klt pex` copies into its own `extraction` block. It also always carries two
additive fields for a runset that does not flatten (issue #6559):
`instantiated_device_counts` (`{class: count}` — the devices instantiated from
the selected circuit through every circuit it calls, once per call; equal to
`device_counts` for a flat runset) and `extra_circuits` (`[circuit, …]` — the
circuits written besides the selected one, `[]` when flat). It also always
carries `device_class_kinds` (issue #11088: `{class: kind}`, sorted by class —
the KLayout device-class *type* each extracted class derives from, since a
runset's class names are the PDK's own: `mos4`, `mos3`, `bjt4`, `bjt3`,
`resistor_with_bulk`, `resistor`, `capacitor_with_bulk`, `capacitor`,
`diode`, `inductor`, or `other` for a plain `DeviceClass`; a well tap such as
IHP's `ntap1` is `resistor`, a junction diode `diode`). `klt pex` reads it to
tell a tap from a diode when it assesses device-body bias under this engine.
`device_count`,
`device_counts`, `devices[]`, `nets[]` describe the **selected circuit alone**
— `{}`/`0`/empty for a top whose devices all sit in called cells, which the
`warnings[]` entry for a multi-circuit netlist states — and the "recognised no
devices" warning keys on `instantiated_device_counts`, never on that top-only
count. `klt pex` reports `instantiated_device_counts` as its own
`extraction.device_counts`. `netlist_path`, `netlist_sha256`,
`netlist_normalized_sha256`, `status` and `metrics` mean exactly what they
mean for the curated engine. **The exit status proves nothing** about the
extraction: a runset may exit non-zero purely because its (discarded) compare
against the stub failed, so the verdict comes from the database, exactly as in
`klt lvs`. A missing `klayout` binary, a run that wrote no database, a
timeout, and an unreadable database are each a clean error envelope with exit
1.

**Tested target.** Only IHP `sg13cmos5l` is pinned by a test. The engine takes
any `--deck-file`, but a runset that aborts or prunes its devices against an
empty stub schematic (sky130's `sky130.lvs` needs `net_only`/`top_lvl_pins` to
avoid exactly that, per `tests/helpers/extract_klayout_oracle.py`) is not
supported today; try `--deck-var` for that runset's own switches first.

### The default `klayout` engine

`klt extract` runs fully headless via the pip `klayout` package's native
`klayout.db.LayoutToNetlist` (connectivity + device extraction) and
`klayout.db.NetlistSpiceWriter` (SPICE serialisation) — the same wrapped
dependency `klt drc` and `klt render` already use, verified live in the phase
1 spike. There is no dependency on the standalone `klayout` application
binary or any second geometry engine — only `pip install klayout` (already
this repo's sole runtime dependency).

Extraction is **flat**, not hierarchical: every deck layer is a single
flattened `Region`/`Texts` collection over the selected top cell (via
`Cell.begin_shapes_rec`), the same whole-layout flattening idiom `klt drc`
uses. One consequence (issue #1085): a `klt extract`-derived layout netlist
can never structurally match a **hierarchical** reference netlist (one leaf
`.subckt` plus N instance calls of it — the shape a macro built by tiling
one verified leaf cell naturally takes) in `klt lvs`, since the comparer
pairs circuits one-for-one and the flat layout side simply has no
subcircuit-call circuit to pair against the reference's — see
[`docs/cli/lvs.md`](lvs.md) → `options.flatten_reference` for the fix (an
in-process flatten of the *reference* netlist before comparing, so both
sides are flat) rather than a hierarchy-preserving extraction mode, which
this command does not have.

The *other* consequence (issue #2245) is for re-simulation: a flat deck has
no `.SUBCKT` boundary for a sub-block, so a post-layout testbench cannot
measure one named sub-cell of a routed block in isolation the way a
schematic-level campaign measures it. `--subcircuit <cell>` closes that
specific gap without making extraction hierarchical: it runs the same flat
pass, then *slices* one named sub-cell's own devices out into a second,
independent `.SUBCKT` deck — see "Sub-circuit isolation" below, including the
boundary-crossing parasitic attribution rule.

Device recognition splits NMOS (`active - nwell`) from PMOS
(`active & nwell`) and runs KLayout's native `DeviceExtractorMOS4Transistor`
for each — one generic `nfet`/`pfet` device class per deck (no
voltage-flavor distinction). A deck may additionally declare one or more
vertical-BJT device-recognition entries, run through KLayout's native
`DeviceExtractorBJT3Transistor` — see "Bipolar (BJT) device recognition"
below — one or more drawn MiM-capacitor device-recognition entries, run
through KLayout's native `DeviceExtractorCapacitor` — see "MiM capacitor
device recognition" below — and one or more drawn precision-resistor
device-recognition entries, run through KLayout's native
`DeviceExtractorResistor`/`DeviceExtractorResistorWithBulk` — see "Drawn
resistors" under Coverage.

**Because extraction is flat, it does not stop at a macro's instance
boundary.** Issue #456 (Epic #393 Phase 3) confirmed this concretely
against a real mixed layout: a `klt gen diff_pair` analog macro (2 nfet
devices when extracted standalone) placed via `klt place-and-route`'s
`request.macros` field alongside ~15 real `sky130_fd_sc_hd` standard cells.
Extracting the *merged* layout in one `klt extract` run produced **256**
devices (129 nfet + 127 pfet) — since the macro alone contributes only
`nfet`, every one of the 127 `pfet` devices (and 254 of the 256 total) must
have been pulled from the standard-cell region, in the same flat pass as
the macro's own 2 transistors. No code change was needed for this — it
follows directly from `begin_shapes_rec` flattening every instance,
regardless of which verb (or how many process boundaries) placed it. See
[`docs/cli/drc.md`](drc.md) → "Mixed sky130_fd_sc_hd + analog-macro layout"
and [`docs/cli/lvs.md`](lvs.md) → "Mixed sky130_fd_sc_hd + analog-macro
netlist" for the same artifact's DRC/LVS findings.

#### Hierarchical sky130 extraction benchmark

On a generated 0.693 mm square array with 284,089 diffusion islands, the
curated sky130 extractor used by inline `klt lvs` spent 13.55 seconds in the
native connectivity call. Region preparation and netlist post-processing
each took longer. The array approximates the dimensions and diffusion count
of the macro reported to spend over 1,100 seconds inside the native call on
klt 0.10.8. The original layout was unavailable for comparison. [Macro report](https://github.com/2AMLogic/klayout-tools/issues/11242).

The fixture has one PMOS per leaf, placed in a square GDS array on a 1.3 µm
pitch with a 1 nm DBU. Each column shares a polysilicon gate, each row
shares an n-well, and each source and drain is private. The layout has no
contacts, metal routing or labels. The first three timing columns come
from the shipped `extract_netlist_from_layout` path with dead-metal detection
disabled as in inline LVS. The last two time just KLayout’s
`extract_netlist()` on the same GDS with a prototype that recognizes the
fixture’s PMOS and connects its three populated layers. Both prototype runs
use identical rules. The flat control flattens the input layout before
deriving layers, while the hierarchical run preserves the array through
`RecursiveShapeIterator` and `make_polygon_layer`.

| Array | Curated `region_preparation` | Curated `l2n_extract_netlist` | Curated `netlist_postprocess` | Prototype native, flat | Prototype native, hierarchical |
|---|---:|---:|---:|---:|---:|
| 128 × 128 | 1.311 | 0.412 | 0.900 | 0.419 | 0.062 |
| 533 × 533 | 30.007 | 13.547 | 20.475 | 13.437 | 2.939 |

Times are median wall seconds across three fresh processes per size,
2026-12-27 UTC, on an AMD Ryzen AI Max+ 395 (Linux x86-64, Ubuntu 24.04.5),
Python 3.12.3, KLayout 0.30.14, extractor commit `75ff21b85147`.
Run the [benchmark](../../scripts/sky130_hierarchical_extract_bench.py)
from the repository root.

```sh
for run in 1 2 3; do
  for side in 128 533; do
    uv run --locked python scripts/sky130_hierarchical_extract_bench.py "$side"
  done
done
```

**Why the prototype stays out of the CLI.** Hierarchy shortened the native
call on both arrays. After flattening, all three paths yield 16,384 devices
and 33,024 nets on the smaller array, and 284,089 devices and 569,244 nets on
the larger one. Before flattening, the hierarchical top contains zero devices.
Probing the private left diffusion on two adjacent instances returns the same
leaf circuit and cluster ID with different instance paths. A rename applied to that leaf net would affect both devices.
The following passes use a single circuit in top coordinates.

- `orient_asymmetric_mos`, resistor `orient_terminals`, `apportion_shared_sd`
  and `drop_ignored_cell_devices` inspect devices in the top circuit and use
  layout geometry to identify the affected terminals or instances.
- DEF net naming probes top-level coordinates. Abstract-cell wiring binds
  those physical nets to subcircuit instances in the top circuit.
- Pin promotion and reconciliation use flat net identities to distinguish
  top labels from labels inside instances and to select declared or DEF pins.
  Label-position reporting and device instance-path attribution also walk the
  final top circuit.

The production mode is `klt lvs`'s `layout.hierarchical` opt-in (issue
#11418, see `docs/cli/lvs.md` "Hierarchical inline extraction"): it derives
the sky130 layers hierarchically, reconciles every label to its own
occurrence and flattens, so the post-processing sees the flat circuit. Its
progress timer reports `region_preparation`, `l2n_extract_netlist`,
`occurrence_resolution` and `netlist_postprocess` in each mode, so the native
saving above can be read against the post-processing it pays for
(`tests/test_lvs_hierarchical.py::test_stage_timings_recorded_in_each_mode`).
The existing `--hierarchical-cells` option is unchanged: it reconstructs
hierarchy for output after flat extraction, and is not the opt-in.

### Deck modules (issue #11060)

The pip engine can also run a deck it does not ship. Under
`--engine klayout`, `--deck-file` is a **deck module**: a Python file that
defines `EXTRACTION_DECK`, an `ExtractionDeck` or a `FinFETExtractionDeck`
built exactly as `decks/sky130.py` or `decks/asap7.py` builds theirs. It is
imported, registered under its **file stem** for the run (`my_deck.py` is
deck `my_deck`), and extracted like a built-in deck — the usual report
fields, `M` cards with the device parameters (`NFIN`, `L`, … for a FinFET
deck) — with no standalone `klayout` binary. The runset engine stays what
its docs say: the route to a PDK's own runset.

```bash
klt extract cell.gds --deck-file my_deck.py            # --deck is omitted
klt extract cell.gds --deck-file my_deck.py --deck-option poly_res=2k
```

A minimal FinFET deck module for an unlisted process:

```python
from klayout_tools.decks import FinFETExtractionDeck, FinFETFlavour

EXTRACTION_DECK = FinFETExtractionDeck(
    active=(111, 0),
    poly=(112, 0),
    nwell=(115, 0),
    contact=(117, 0),
    metals=((118, 0),),
    vias=(),
    metal_labels=((118, 1),),
    well_label=(115, 1),
    poly_label=(112, 1),
    nfet_class="nfin",
    pfet_class="pfin",
    substrate_net="vsub",
    fin=(110, 0),
    gate_cut=(113, 0),
    nselect=(119, 0),
    pselect=(114, 0),
    lisd=(120, 0),
    lig=(121, 0),
    vt_flavours=(
        FinFETFlavour(
            name="lvt", marker=(116, 0), nfet_class="nfin_lvt", pfet_class="pfin_lvt"
        ),
    ),
    nominal_dbu_um=0.00025,
    gate_lengths_um=(0.020,),
    lig_lisd_connected=True,
    sd_contact=(122, 0),
)
```

**Which classes are importable.** Everything `klayout_tools.decks`
re-exports: `ExtractionDeck`, `FinFETExtractionDeck`, `ResistorDevice`,
`ResistorFlavour`, `CapacitorDevice`, `CapacitorFlavour`, `CapacitorVariant`,
`BipolarDevice`, `DiodeDevice`, `InductorDevice`, `MomCapacitorDevice`,
`MosCapacitorDevice`, `MOSFlavour`, `FinFETFlavour`, `FinFETPassiveCapacitor`, `LayerExpr`,
`SizeFilter`, `TerminalRelation`, `UnmodelledDeviceFamily`,
`UnsupportedDeviceMarker`. Every field of every deck class may change
between releases — the dataclasses are not a frozen API; pin the
`klayout-tools` version a deck module was written against
(`provenance.klt_version` records it) and adjust the module when upgrading.
The module imports from `klayout_tools.decks` (absolute imports; it is
loaded as a single file, not a package).

**Rules.**

- The file stem is the deck name: it must be a Python identifier and may
  not be a built-in deck name (`sky130`, `gf180mcu`, `sg13g2`,
  `sg13cmos5l`, `asap7`) or the name of a `klayout_tools.decks` module —
  `sky130.py` and `extraction.py` are refused, since their stems would
  shadow a deck. Rename the file.
- `--deck` and `--deck-file` are mutually exclusive: the module supplies
  the deck.
- A missing file, a module that raises on import, a module with no
  `EXTRACTION_DECK`, and an `EXTRACTION_DECK` of the wrong type are each a
  structured error (exit 1) naming the file, never a traceback.
- `--parasitics` (including runs with `--parasitics-file`), `--pdk`/`--pdk-root`,
  `--device-model` and `--backend batch` are refused by name with exit 1: a
  deck module supplies devices and connectivity only — it has no parasitics
  table and no curated PDK model binding, and the batch runner would have to
  import the file on another host. Every other flag works as for a built-in
  deck, including `--deck-option`, `--label-layer`, `--pins`, `--probe` and
  `--subcircuit`.
- `--deck-var`/`--runset-timeout`/`--device-param` stay runset-only.

**Locating the file.** The flag, the request `deck_file` field and the MCP
argument follow one rule on both verbs: `~`/`$VAR` are expanded, a relative
path is joined to its base directory, and the OS opens the result, so a
symlink is followed before any `..` after it.

**Loading a deck module runs its Python code.** There is no sandbox and no
data format: the file is trusted the way the built-in decks are. `klt`
hashes and compiles the same source bytes. A replay verifies those bytes
against the recorded digest before running the module. Cheap `--check`
only reads the file. Under `--format json`, whatever the import writes to
stdout or stderr (compile warnings, `print`, `logging`, C stdio, a child
process) is discarded, so each stream stays one JSON document; use text
output to see it. `logging` configuration the import made is undone there.

**Report.** `deck` is the stem. For a symlink such as `current.py`,
`deck` is `current` and `deck_file` records the resolved target with the
usual path redaction. Replay uses the recorded target and deck name.
`provenance.deck.content_hash` is the
SHA-256 of the file as imported, `provenance.deck.released` is `false` (no
release ships a user file), and `provenance.deck.options`/
`options_explicit`/`options_hash` record the module's own deck options as
for a built-in deck. The additive top-level `deck_file` is the committable
`{path, scope}` of the module (the shape the runset engine records its own
deck under), so `--check` can find it; text output prints it as
`deck_file:`. `--check` re-hashes the module against
`provenance.deck.content_hash`; an edited module is `drifted` (exit 3), and
`--check --rerun` reports that drift **without importing the edited module**
and without re-running: the response carries `status: "drifted"`, the
`provenance.deck.content_hash` entry in `drift[]`, an additive `not_rerun`
reason and no `fresh` report.

**`klt lvs`.** The same file is the layout-side deck there:
`klt lvs --deck-file my_deck.py` or request `deck_file` under
`engine: klayout`, with pin anchoring and every hint accepted — see
[`lvs.md`](lvs.md), "Deck modules".

**Not supported for a deck module:** `klt pex` (`--parasitics`),
`--pdk` model binding and new MCP parameters.

### Minimum `klayout` module version (issue #10822)

`klt extract` needs the `klayout` Python module at `0.30` or later — the
floor `pyproject.toml` declares as `klayout>=0.30`. A resolver never pairs
this package with an older module, but an install made with `--no-deps`
beside one does. On `klayout==0.28.17.post1` extraction died mid-run with
`AttributeError: 'Netlist' object has no attribute 'top_circuits'`. Every
engine now checks the imported module's version before it runs, and a
below-floor version is an application error (exit 1):

```text
klt extract: the imported klayout module is version 0.28.17-1, but klayout-tools requires klayout>=0.30: this module predates API that this command is built on. Install a supported module, e.g. pip install 'klayout>=0.30' (an install that holds klayout back with --no-deps is unsupported) -- see docs/design/klayout-engine-version-pin.md, 'Engine version compatibility'
```

Under `--format json` the same message is the `error.message` of the
[error envelope](../json-contract.md#error-shape) on stderr, with empty
stdout. `--check <report> --rerun` re-runs the extraction and reports the
same error. `0.30` and every later release run as before, and an
unresolvable or unparseable version never blocks. `--check` without
`--rerun` runs no engine and is unchanged. See
[`../design/klayout-engine-version-pin.md`](../design/klayout-engine-version-pin.md)
→ "Engine version compatibility".

### Engine-version drift: `provenance.klayout_version_mismatch` (issue #7824)

The default engine's report opts into the same engine-drift comparison
`klt drc`/`klt lvs` carry (issue #1490): `provenance.klayout_version_mismatch`
is `true` when the resolved `klayout` engine differs from
`klayout_version_expected` — the version this `klayout-tools` build/commit
was tested against, from `klt version --format json` — else `false` (always
a plain boolean; an unresolvable expected version renders as `false`, "no
*confirmed* mismatch"). A `true` result also prints a one-line warning to
stderr naming both versions and the install remedy for the tested engine,
so a caller regenerating committed evidence sees the drift at run time.
Extraction is exactly the case this matters for: the measured device
parameters (`w_um`, `as_um2`, …) and parasitic R/C in the written netlist
are first-class KLayout engine outputs, so a drifted engine can change the
extraction result even though the pin, `klt --version` and the layout input
are all unchanged.

`--engine klayout-runset` reports do not carry the flag: that engine is the
standalone `klayout` application, which `--with klayout==` does not pin
(pinning it is out of scope for #7824). For the same reason their
`provenance.klayout_version` names that application, not the wheel (issue
#9670; see "`--engine klayout-runset`" above), so the `--with klayout==` replay
below applies to the default engine only.

Replaying a committed extract report needs the **recorded** engine, not the
tested one — the two are distinct choices even for the same release. Worked
example (the 0.8.0 artifact from #7824's verification): a report whose
`provenance` records `klt_version: 0.8.0` and `klayout_version: 0.30.13`
replays under the engine that wrote its bytes, even though that release was
tested with `0.30.12`:

```bash
# recorded: re-run under the engine that wrote the report
uvx --from "klayout-tools==0.8.0" --with "klayout==0.30.13" klt extract \
  <layout.gds> --deck sky130 --format json

# expected: *new* evidence under the engine this build was tested against --
# take the version from `klt version --format json`'s `klayout_version_expected`
uvx --from "klayout-tools==0.8.0" --with "klayout==0.30.12" klt extract \
  <layout.gds> --deck sky130 --format json
```

See [`version.md`](version.md) → "Pinning the KLayout engine version" for
both pinning cases and their edge cases (`klayout_version: null`,
`reinstall_spec: null`), and
[`../json-contract.md`](../json-contract.md) → "Pinning the KLayout engine
version" for the shared contract.

## OpenRCX engine: SPEF from a routed DEF (issue #12076)

`"engine": "openrcx"` in a [request document](#request-document) takes a
routed DEF, not a GDSII/OASIS stream, and writes one SPEF per interconnect
corner by running OpenROAD's OpenRCX (`extract_parasitics`) with the PDK's own
rules file. It needs `openroad` on `$PATH`. It writes no SPICE netlist.

```json
{
  "schema": "klt.extract.request/1",
  "engine": "openrcx",
  "file": "build/top_routed.def",
  "lefs": ["pdk/sky130_fd_sc_hd.lef", "macros/sram.lef"],
  "corners": {
    "min": {
      "tech_lef": "pdk/sky130_fd_sc_hd__min.tlef",
      "rules": "pdk/rules.openrcx.sky130A.min.spef_extractor"
    },
    "nom": {
      "tech_lef": "pdk/sky130_fd_sc_hd__nom.tlef",
      "rules": "pdk/rules.openrcx.sky130A.nom.spef_extractor"
    },
    "max": {
      "tech_lef": "pdk/sky130_fd_sc_hd__max.tlef",
      "rules": "pdk/rules.openrcx.sky130A.max.spef_extractor"
    }
  },
  "output_dir": "build/spef"
}
```

```bash
klt extract rcx.json --format json
```

| Field | Type | Meaning |
| ----- | ---- | ------- |
| `engine` | string | `"openrcx"` — required to select this engine. |
| `file` | string | The routed DEF (plain text). **Required.** |
| `lefs` | array\<string\> | **Required**, non-empty: the standard-cell LEF(s) and any macro LEF the DEF instantiates, read after the corner's tech LEF. |
| `corners` | object | **Required**: any non-empty subset of `min` / `nom` / `max`, each `{"tech_lef": ..., "rules": ...}`. |
| `output_dir` | string \| omitted | Where the SPEFs, the generated Tcl and `openroad-logs/` go. Default `.klt/openrcx/` next to the request (the current directory for the stdin and inline forms). |
| `merge_via_res` | boolean \| omitted | Default `true`. `false` adds `-no_merge_via_res` (LibreLane's `RCX_MERGE_VIA_WIRE_RES`). |

`schema` and `_comment` are accepted as for every request document. Paths
resolve like the other request fields ([Relative paths](#relative-paths)).
No other request field and no input flag applies; either is an error.

Each input is resolved through its links once, at the start of the run:
OpenRCX reads that file, and the report's path and digest both name it. SPEF
names still follow the DEF name the request gives.

**Nothing is inferred from a corner name.** PDKs ship several rules files per
corner (sky130: `.magic`, `.spef_extractor`, `.calibre`; gf180mcu also an
unsuffixed one), and tech LEFs per corner, so the request names both. They
live under `$PDK_ROOT/<pdk>/libs.tech/librelane/` and
`$PDK_ROOT/<pdk>/libs.ref/<library>/techlef/`; the PDK's
`libs.tech/librelane/config.tcl` says which rules flavour LibreLane selects.

### Which parasitic model this is

| | `klt extract --parasitics --spef` | `engine: "openrcx"` |
| --- | --- | --- |
| Input | GDSII/OASIS | routed DEF + LEFs |
| R and C | klt's curated per-deck tables, or `--parasitics-file` | capacitance (ground and coupling) from the OpenRCX rules file; wire and via resistance from the tech LEF (`-lef_res`) |
| Interconnect corners | one model per run | one tech LEF + rules file per corner |

The two are separate estimates of the same wires and are not expected to agree
number for number. Neither replaces the other. `klt place-and-route`'s
`post_route_spef` still uses the first.

Each corner runs in its own OpenROAD session: `read_lef` (tech LEF first),
`read_def`, `define_process_corner -ext_model_index 0 X`, `extract_parasitics
-ext_model_file <rules> -lef_res`, `write_spef` — LibreLane's `rcx.tcl`
recipe. After `read_def` the session also prints the design name and net count
from OpenROAD's database, which is where the report gets them.

### Report

```json
{
  "schema_version": 8,
  "engine": "openrcx",
  "engine_version": "26Q3-1510-g6cb3f2b704",
  "design": "top",
  "def": { "path": "build/top_routed.def", "scope": "repo", "sha256": "sha256:..." },
  "lefs": [{ "path": null, "scope": "external", "sha256": "sha256:..." }],
  "merge_via_res": true,
  "def_net_count": 10,
  "corners": {
    "nom": {
      "spef": { "path": "build/spef/top_routed.nom.spef", "scope": "repo", "sha256": "sha256:..." },
      "rules": { "path": null, "scope": "external", "sha256": "sha256:..." },
      "tech_lef": { "path": null, "scope": "external", "sha256": "sha256:..." },
      "net_count": 10,
      "engine_version": "26Q3-1510-g6cb3f2b704",
      "engine_log": { "...": "as klt sta's engine_log" }
    }
  },
  "warnings": [],
  "provenance": {
    "...": "the shared provenance block; input is the DEF",
    "engine": { "name": "openroad", "version": "26Q3-1510-g6cb3f2b704" }
  }
}
```

- Files are named `<DEF file stem>.<corner>.spef` in `output_dir`, the stem
  spelled as the DEF's own name (spaces and all).
- `design` is the DEF's `DESIGN` name as OpenROAD read it.
- Paths are the usual `{path, scope}` envelopes, never absolute. A SPEF whose
  path is withheld (`scope: "external"`, for example outside any checkout)
  also carries `request_dir_path`, relative to the request's directory, when
  it lies below it.
- Each corner's `engine_version` is the build its own run announced. When the
  corners ran different builds, the top-level `engine_version` and
  `provenance.engine.version` are `null` and `warnings` names each build.
- `net_count` is the SPEF's complete `*D_NET` ... `*END` records;
  `def_net_count` is the number of nets OpenROAD read from the DEF that are not
  special, which is the `NETS` section less any net also in `SPECIALNETS`.
- `warnings` carries OpenRCX's `[WARNING RCX-...]` lines, prefixed with the
  corner (except the notice that `-ext_model_file` is deprecated, which is
  `klt`'s own choice of option), and a line for each corner with fewer SPEF
  nets than the DEF declares. **A partly routed DEF is not an error**: OpenRCX
  leaves the unrouted nets out, so check this.
- A SPEF's `sha256` identifies that file. It does not reproduce across runs,
  because OpenRCX writes a `*DATE` header. The input digests do.

### Feeding `klt sta`

The SPEFs go into [`klt sta`](sta.md)'s `spef` unedited, one file as a string
or several as the `min`/`nom`/`max` map:

```json
"spef": {
  "min": "build/spef/top_routed.min.spef",
  "nom": "build/spef/top_routed.nom.spef",
  "max": "build/spef/top_routed.max.spef"
}
```

### Errors and limits

Each of these is exit 1 with the usual error envelope, never a report: a DEF,
LEF or rules file that is missing or unreadable; an unknown corner key; an
OpenRCX failure (including a crash on a rules file for the wrong PDK); a run
that writes no SPEF, a SPEF with no nets (OpenRCX exits 0 on an unrouted
DEF) or one with a cut-off net record; an input that changes while the run is
using it; and an `output_dir` where a SPEF, script or metrics file would be
written over one of the run's own inputs. SPEFs take their
final names only when every requested corner succeeded, and all together, so
a failed run leaves earlier SPEFs as they were. A run works in its own
`.openrcx-*` directory under `output_dir` and removes it afterwards; it remains
only if a replaced SPEF could not be put back (it is inside), or if the run was
killed. A second run on a busy `output_dir` is refused with `error.code` `outdir_locked`.

Each SPEF is replaced atomically: a reader that opens a name holding an earlier
SPEF gets the whole old file or the whole new one. The corners are replaced one
at a time, though, so a reader opening several while a run is publishing (or
undoing a failed publication) can get corners from different runs. The output
lock only keeps other extractions out. Where a consistent set matters, read
after the run has exited, or give each run its own `output_dir`.

`--backend batch` and `--check` do not support this engine; both refuse it.

## Deviation from the spike

The spike's proposed invocation is flag-only (`klt extract <file> --deck
sky130|gf180mcu`), with no PDK-resolver involvement. This command keeps
`--deck` as the required selector of the curated deck (self-contained,
exactly like `klt drc`'s decks — no PDK install is required to run it), and
additionally accepts optional `--pdk`/`--pdk-root` flags resolved through
the one shared resolver every other PDK-aware verb uses (`klt pdk find`'s
resolver, [`docs/cli/pdk.md`](pdk.md)), mirroring `klt sim`'s optional
`models.pdk`/`models.pdk_root` resolution. See "PDK resolution" below.

## Coverage

The `sky130` and `gf180mcu` decks are **curated starter subsets**, the
extraction analogue of `klt drc`'s curated rule decks (see
[`docs/cli/drc.md`](drc.md) → "Coverage"): a two-terminal-well CMOS stack
(one drawn well layer splitting NMOS/PMOS, contact/local-interconnect up
through the PDK's metal stack — sky130's `li1`/`met1`/`met2` and gf180mcu's full
`Metal1`–`Metal5` with `Via1`–`Via4` between them, so a block routed on any
declared level extracts as connected nets, not a pile of disconnected
ones), not a full PDK's device zoo. Both decks
are defined in `src/klayout_tools/decks/sky130.py` /
`src/klayout_tools/decks/gf180mcu.py` as an `ExtractionDeck` (layer roles:
`active`, `poly`, `nwell`, optional `tap` (plus the optional
`tap_nplus`/`tap_pplus` implant pair a deck with no distinct `tap` layer can
declare instead — issue #1084, see below), `contact`, an ordered `metals`
stack with matching `metal_labels`/`vias`, an optional `well_label`, and an
optional `dummy` marker layer for drawn dummy devices — see "Dummy devices:
the `dummy` marker layer") —
each field's exact layer numbers and provenance are documented in the deck
module's own docstring, verified against this repo's real corpus fixtures
(`tests/corpus/sky130/`, `tests/corpus/gf180mcu/`).

A body is "resolved" only to a **named** net: a drawn, contacted tap whose
supply conductor carries no name label still leaves the body on the
synthesized/anonymous net, indistinguishable in the netlist from a missing
tap. Label the tap-connected conductor (e.g. `VSS`/`VDD`) to resolve it.

**NMOS/PMOS body resolution**, both documented in the deck modules:

- **NMOS body.** Neither curated deck draws a separate substrate/pwell
  layer. On **sky130**, `tap.drawing` is reused for both purposes: a shape
  drawn inside an `nwell` is a PMOS well tie (see below), a shape drawn
  outside every `nwell` is a genuine, drawable P-substrate tie — when a
  layout draws one and contacts it up to a named net, the NMOS body
  terminal (and the identically-modelled `bulk_to_substrate` resistor bulk
  and collector-less bipolar collector terminals) resolve to that real net
  (issue #490). Only a layout with **no** such ring falls back to a global
  net (`vsubs` by default) via KLayout's `connect_global`. **gf180mcu** has
  no distinct tap layer at all (`Comp` is shared with transistor active),
  but declares `tap_nplus`/`tap_pplus` (issue #1084, see below) so the same
  fallback/resolution split applies there too, derived rather than drawn.
- **PMOS body.** sky130's curated deck draws well taps on a *distinct*
  layer from transistor active (`tap.drawing`), so the well body net picks
  up its real name via that tap + an `nwell` pin label (verified against
  the sky130 corpus: the PMOS body of a real inverter cell extracts to the
  correct `VPB` pin). **gf180mcu**'s curated layer set has no distinct tap
  layer (`Comp` is shared with the transistor active layer) and no
  well-label layer, but (issue #1084) derives an equivalent tap region from
  its already-declared `Nplus`/`Pplus` implant layers: a layout that draws
  an `Nplus`-covered `Comp` shape inside the `Nwell`, contacted up to a
  named net, resolves the PMOS body to that real net the same way sky130's
  drawn tap does. A layout that draws **no** such tie still leaves the
  PMOS body terminal a floating, anonymous net, exactly as before #1084 —
  strictly additive, not a behaviour change for a tie-less layout. This is
  also a **simulation** caveat when it does happen, not only an
  LVS-comparison one: an anonymous body net has no DC bias path at all,
  which corrupts a direct resimulation of the extracted netlist — see
  "Parasitic (RC) extraction" → "Known gap: an anonymous PMOS body net has
  no DC bias path" below for the full consequence and how the JSON response
  surfaces it.

### Deriving a tap region with no dedicated tap layer (issue #1084)

Some PDK families (gf180mcu) draw a well/substrate tie as ordinary `active`
diffusion covered by an implant mask rather than on a dedicated tap layer —
exactly how the PDK's own official LVS deck itself recognises a tie with no
dedicated tap mask. `ExtractionDeck.tap_nplus`/`tap_pplus` let a deck declare
that pair of implant layers instead of (or in addition to leaving) `tap`
unset; `klt extract` then derives an equivalent `tap` region:

- a **well tie** is `tap_nplus`-covered diffusion *inside* the well (n+
  diffusion tied to the n-type well — opposite doping from an ordinary PMOS
  source/drain, which is `tap_pplus`-covered there, so the two can never
  collide);
- a **substrate tie** is `tap_pplus`-covered diffusion *outside* every well
  (p+ diffusion tied to the p-type substrate — opposite doping from an
  ordinary NMOS source/drain, which is `tap_nplus`-covered there).

The derived region feeds the exact same tap/well/substrate connectivity
machinery a directly-drawn `tap` layer already uses (issue #490) — a well
tie ties the PMOS body via `nwell`, a substrate tie ties the NMOS body via
the `substrate_net` global — so `klt lvs` against a reference netlist whose
bulk terminals name the real supply rails can reach a clean match on a
layout that draws such a tie, with no caller-side netlist rewriting. Either
field left unset simply contributes nothing to the derived region (a deck
may declare only one side); both default to `None`, so a deck that declares
neither derives no tap at all — byte-for-byte the same extraction as before
these fields existed. Ignored outright when `tap` itself is set: a
genuinely distinct drawn tap layer always wins.

**Well tie from the *absence* of a p+ implant (issue #2591).** Some families'
own LVS decks treat n+ as the default doping and never require an n-implant
over a well tie — IHP SG13G2's `general_derivations.lvs` derives `ntap` as
`activ.not(psd_drw...).and(nwell_drw)...not(gatpoly)`. For those,
`ExtractionDeck.tap_nplus_complement` names the p+ implant layer (sg13g2:
`pSD`, 14/0) and `klt extract` additionally derives a well tie from
`(active & nwell) - tap_nplus_complement - poly`, unioned with the positive
`tap_nplus` form — so an sg13g2 layout drawn either the upstream way
(unimplanted `Activ` inside `NWell`) or the earlier curated way
(`nSD.drawing` over the tie) extracts the same tie. One deliberate
restriction: an unimplanted piece that touches or overlaps a gate is left as
that MOS's source/drain, never promoted to a tie, so a PMOS drawn without
its `pSD` keeps extracting as a PMOS. The substrate-tie side is unchanged.
`None` (every other deck) derives nothing from this field.

Connecting a well region to *every* contact inside it (rather than only a
genuinely distinct tap region) is deliberately **not** done — the well is a
background region spanning the whole PMOS area, so a blanket rule like that
shorts every transistor terminal inside the well together. See
`ExtractionDeck`'s docstring in `src/klayout_tools/decks/__init__.py` for
the full reasoning.

### Per-isolated-region NMOS substrate scoping (issue #1128)

Before this feature, **every** recognised NMOS body (and any substrate-tie
tap geometry, drawn or derived) in a layout shared the *one* deck-wide
`substrate_net` global (`vsubs` by default) unconditionally — even when a
layout drew two physically separate, deep-nwell/isolated-p-well NMOS
domains intended to be tied to two different real nets. The PMOS side of
this problem does not exist: a PMOS's own body ("W") terminal is the drawn
`nwell` region itself, which is already naturally scoped per physically
disjoint well island; NMOS had no equivalent mechanism (see issue #1084's
`tap_nplus`/`tap_pplus` above, which fixes tap-layer *existence* for
gf180mcu but not this per-region-scoping gap).

`ExtractionDeck.substrate_isolation` is an optional isolation/deep-well
layer (gf180mcu declares `DNWELL`, 12/0). When set, an NMOS device's
recognised active-diffusion island — or a substrate-tie tap's slice of
geometry — that overlaps a connected component of this layer resolves to a
*per-island* synthesized identity (`f"{substrate_net}_iso{n}"`, `n`
assigned in deterministic bounding-box order) instead of the single
deck-wide `substrate_net` global. Geometry that does not overlap any
component of this layer at all keeps today's single shared identity,
matching real silicon (an un-isolated p-substrate genuinely is one
continuous node) — this is a per-*isolated-region* split, not a full
per-instance one. A real, drawn/derived substrate-tie tap inside one
isolated region absorbs that region's synthesized identity exactly the way
a tap absorbs the single global identity today (issue #490/#1084) — so two
distinct, correctly-tied ties on two DNWELL islands extract as two
genuinely distinct nets, letting `klt lvs` match a reference netlist that
names them separately.

`None` (the default — every deck as of this field's introduction until
gf180mcu's own module sets it) disables this scoping entirely: a deck that
declares no `substrate_isolation` extracts exactly as it did before this
field existed, and gf180mcu's own existing (non-isolated) corpus fixtures
are unaffected either way, since none of them draw `DNWELL`. Applies to a
deck's NMOS device recognition, default class and `mos_flavours` alike (a
flavoured NMOS such as gf180mcu's `Dualgate` 6 V device gets its island's
body net since issue #8337; the `nfet_10v0_asym` N-LDMOS is never extracted
inside `DNWELL`, issue #8438), and to the `tap`/derived-tap substrate-tie
slice. A `bulk_to_substrate` resistor's `W` terminal, or a
collector-less bipolar's collector, whose own geometry happens to sit
inside an isolated region, still resolves to the single global
`substrate_net` identity: a known, documented residual gap left for a
follow-up.

#### The #8337 binding can turn a matching design into a `mismatch` (issue #10304)

The #8337 half of the sentence above changes what a `klt lvs` reference has
to say, not only what extraction reports. Before `744c6095d` a flavoured
NMOS inside `DNWELL` reported the deck-wide `substrate_net` (`vsubs`) as its
body while its own P+ tie resolved to the island net, so a reference with
those bulks on `vsubs` compared `match`. Under the binding above the same
layout extracts the island's net instead, and the same reference reports
`mismatch` with no layout change. On a reduced case (three 6 V NMOS, two in
`DNWELL` islands with labelled ties and one outside; same GDS bytes, same
reference) `0.9.2`, the last release before #8337, reports `match` and a
current build reports `mismatch`, listing **every** nfet as
`device.unmatched` — the one outside every island included, so the mismatch
list does not point at the two devices whose bulk moved.

**Reference-netlist change.** For each 5 V/6 V (`Dualgate`) NMOS inside a
`DNWELL` island, put the body terminal on the net the island's P+ tie is
actually connected to: the tie's label (`TIE0`/`TIE1` in the fixture), or
`vsubs_iso<n>` when the tie is unlabelled — not `vsubs`, and not the main
ground unless the tie is really on it. That is a reference change, not a
layout change: with only those two bulks moved, the reduced case compares
`match` again under the current build. If the tie's net is not the ground
the device was meant to sit on, that is a layout finding: the reference is
the side that was right.

The deck's `content_hash` did not move across `744c6095d` — it covers the
deck module and its rule sources, and the binding lives in the extraction
code — so `klt lvs --expect-deck-hash` does not announce this change.
[`lvs.md`](lvs.md#a-verdict-that-flipped-after-a-toolchain-bump-issue-10304)
gives the procedure that separates a toolchain-caused flip from a layout
change.

### Anonymous net numbering (`$N`) is NOT a stable cross-platform contract (issue #1063)

> **Evidence pins:** `netlist_sha256` hashes the written `.spice` bytes and so
> embeds this numbering; use `netlist_normalized_sha256` (issue #3407), which is
> numbering-independent, for a pin that must survive a `klayout` build change.

A net with no drawn label writes as `Net.expanded_name()`'s own
placeholder, `"$" + cluster_id` (e.g. `$171`) — a *device instance* name
built off it (e.g. `M$171`, or an unlabelled net's synthesized `Device`
name generally) keeps this bare spelling verbatim, but the written
`.spice` netlist's *node* syntax (an `M`/`X`/`R`/`C` card's own net
references, and the `.SUBCKT` pin list) backslash-escapes the leading `$`
(`\$171`, never bare `$171` — issue #1162, "Anonymous nets are
backslash-escaped" above) since ngspice treats a token that *starts with*
`$` as an inline-comment marker. The JSON `nets[].name` field (and
`devices[].nets[...]`, `parasitics.nets[].net`/`.hub_net`/
`.terminals[].leg_net`) carries this same escaped `\$171` node spelling,
not the bare instance-name form (`net_id` is the same underlying
`cluster_id`, as an integer — see "`nets[]` entries" below). `cluster_id`
is assigned once, internally, inside the native `l2n.extract_netlist()`
call — a single opaque KLayout/`kdb` (compiled C++) routine. This repo
only *reads* that string; it never assigns, sorts, or otherwise influences
it.

**This numbering is deterministic within one run and one environment
(re-running extraction on the same machine against the same pinned
`klayout` version reproduces the identical `$N` labels every time — see
`test_parasitics_deterministic_across_runs` in `tests/test_extract.py`),
but it is explicitly NOT a stable/guaranteed contract across different
`klayout` point releases or host platforms.** `pyproject.toml` pins only
`klayout>=0.30` (no upper bound), and KLayout documents no guarantee that
`cluster_id` assignment order survives a version bump or a differing
platform's native shape-clustering traversal. In practice, extracting the
byte-identical GDS with the byte-identical deck on two different
environments has been observed to swap which anonymous net gets which
number (e.g. `$171`/`$172` trading places) while every *named* net and
every device stays byte-identical.

**This does not affect `klt lvs`.** `klt lvs` compares with KLayout's
native `NetlistComparer`, a topological/graph-isomorphism comparator that
pairs nets and devices by connectivity structure, never by name or number
(`src/klayout_tools/lvs.py`'s `same_circuits()` call is deliberately
pinned away from `NetlistComparer`'s default name-based top-circuit
matching — see issue #231) — so an anonymous-net-label swap changes
nothing about a `klt lvs` match/mismatch verdict.

**What this means for callers**: do not diff two `klt extract` netlists
(or two JSON reports' `nets[]`/`devices[]`) *by raw text* across different
machines, CI runners, or resolved `klayout` pip versions and expect zero
diff — a byte-for-byte difference confined to swapped `$N`/`$M` anonymous
net labels, with every named net and device otherwise identical, is a
numbering artifact, not a connectivity regression. Compare with `klt lvs`
instead (see [`docs/cli/lvs.md`](lvs.md)) to verify connectivity
equivalence between two extractions — it is unaffected by this numbering
and gives a definitive match/mismatch verdict rather than a fragile text
diff. If a caller genuinely needs byte-for-byte netlist reproducibility
across environments, pin the exact resolved `klayout` version (reported in
the JSON `provenance.klayout_version` field — see "JSON schema (the
contract)" below) on every environment that produces or compares extracted
netlists.

**Evidence pins (issue #3181):** `netlist_sha256` is a stable pin only for
runs on the same pinned `klayout` build and `klt` commit; a pin recorded on a
different one can change once even when every count matches, because the
writer owns the `$N` labels (above) and `klt extract` does not renumber them.
For a pin that must survive a `klayout` build change, use
`netlist_normalized_sha256` (issue #3407), which is numbering-independent.
Two consecutive runs on the same environment produce identical
`netlist_sha256` (`test_consecutive_runs_give_identical_netlist_sha256`).

Rather than hand-rolling this normalization, `klt extract --check <report>
--rerun` (issue #1559) already applies it — see "Field classes: content,
bookkeeping, tool metadata" and "`--check` / `--rerun`" below, which also
name `net_id` and `parasitics.nets[]` ordering as the same class of
extractor-internal bookkeeping.

**Design-level names instead of `$N`: `--net-names-from-lvs` (issue #9334).**
When the names a post-LVS flow needs are the schematic's, neither a stable
number nor a normalized hash is the right tool: `klt lvs` has already proved
which layout net is which reference net, and `klt extract
--net-names-from-lvs <report.json>` replays that pairing onto the
extraction, so each internal node carries its reference name. See "Reference
net names from an LVS report" below.

**A stable handle per anonymous net: `nets[].structural_id` (issue #5735).**
The numbering-independent identity above is not only used for hashing —
every `nets[]` entry also carries it as `structural_id`, the `$anon<...>`
token built from that net's own sorted `<device>.<terminal>` attachment
list (the same equivalence `netlist_normalized_sha256` is defined by, and
the exact spelling `--check --rerun` rewrites an anonymous name to). A
testbench that measures a voltage across an unlabeled internal node — the
series stack whose middle node carries no layout label — can pin its
`meas`/`let` card to that token instead of a `$N` spelling: on a
re-extraction the probe either resolves by joining the old and new reports
on `structural_id`, or fails loudly, instead of silently landing on a
*different* node (a renumbered `$N` name still exists, so a stale probe
resolves to a plausible-but-wrong measurement). Two extractions of one GDS
differing only in numbering report the same value per corresponding net; a
genuine connectivity change reports a different one.

An external runset's LVS database can give an unnamed net a generated `$N`
name and renumber its clusters when the database is read. The runset engine
identifies numbered pins and labels attached to the individual net. It checks
retained text and, for polygon layers, the label's recorded point on its
original stream layer. An unrelated drawing note can share the same spelling.
A numeric name supplied only by a custom deck can be indistinguishable from a
generated name when the database contains no pin or label evidence.

The field is `null` when no structural identity is derivable: a **named**
net (its `name` is the label a consumer already joins on — and, per the
"Net-name collisions" caveat below, no unique per-net identity would be
sound where names collide, so none is minted) and an anonymous net with
**zero** device terminals (nothing to disambiguate by). And the stability
bound is exactly #3407's, no stronger: the token is built from device
*instance* names, which are themselves KLayout-synthesized `$<n>`
spellings — the empirical "every named net and every device stays
byte-identical" observation above is what carries it, not a contract.
`--check --rerun` strips the field alongside `net_id` before diffing — not
because it is unstable (it is **content** class in the field-class table
below, derived from the same numbering-normalized connectivity) but for
backward compatibility: a report committed before the field existed lacks
the key, so keeping it would flag every such report as drifted — so
reports committed before the field existed still verify `match`, and
`netlist_normalized_sha256` keeps its value. The field is emitted on
top-level `nets[]` entries only — `parasitics.nets[]` does not carry it.

### Top-level `.SUBCKT` port order without `--pins` is NOT a cross-build contract (issue #5534)

> **Evidence pins:** same as the `$N` caveat above — `netlist_sha256` embeds
> this order; `netlist_normalized_sha256` (issue #3407) does not.

Anonymous-net numbering is not the only part of a written netlist that can
move between two builds with no behavioural change behind it. **Without
`--pins`, the top-level `.SUBCKT` header's port order is whatever order the
native `l2n.extract_netlist()` call promoted the pins in** — the same opaque
KLayout routine that owns `cluster_id` — and this repo does not sort it.
It is deterministic within one run and one environment, but it is not
guaranteed across `klayout` point releases, host platforms, or `klt` versions
that change pin promotion.

This matters to exactly one kind of caller: a gate that byte-compares a
*committed* extracted netlist against a fresh one. Such a gate can go red on a
`klt`/`klayout` upgrade with the device and net bodies byte-identical and only
the header reordered — and, unlike a `$N` swap, nothing in the output itself
says so.

**The fix is to pass `--pins`.** With a declared pin set the header order is
fully determined by `--pins` (every non-matching net is demoted, and every
surviving port is hoisted by the any-component-label rule above — the one
exception being issue #2000's duplicate-label carve-out, which keeps every
same-label twin promoted and can leave `pin_count` above the declared set's
size), so the
header becomes a stable, caller-owned artifact rather than an extractor-owned
one. As with `$N`, `klt lvs` is unaffected either way: `NetlistComparer` pairs
by connectivity, never by pin position.

### Progress and timing (issue #3181)

A large routed block can spend tens of minutes inside one extraction call, so
two things let a caller tell a slow run from a hang and budget the step:

- **stderr progress** — see `--progress` above. Lines read
  `klt extract: device_extraction finished in 1.8s (2s total)`; the heartbeat
  reads `klt extract: device_extraction still running (30s in stage, 31s
  total)`. The request document accepts `"progress": true|false` (absent
  keeps the default). stdout stays the pure envelope either way.
- **`timing` in the response** — an additive object (no existing field
  changed): `stages` (wall seconds per named stage), `total_seconds`, and
  `unattributed_seconds` (the remainder no stage covers, so
  `sum(stages) + unattributed_seconds ≈ total_seconds`). Stage seconds are
  **exclusive**: a stage opened inside another is credited to the inner stage
  only, so the parent's value excludes it (issue #5716). The `--progress`
  `finished in Ns` line is **not** this quantity: it is wall time *inside* the
  stage, inclusive of any stage nested in it, so for a parent stage it exceeds
  that stage's `timing.stages` value by its children's time (e.g.
  `device_extraction` with `--parasitics`, whose `parasitics_compute` runs
  inside it). Use the stderr line to see how long a stage has been open, and
  `timing.stages` to see where the time went. Stages, in order:
  `read_layout`, `device_extraction` (the planar extractor's own remainder once
  every stage nested inside it is credited where it belongs; **excludes** the
  `region_preparation`, `l2n_extract_netlist`, `netlist_postprocess` and
  `abstract_cell_wiring` stages below and the `--parasitics` compute),
  `region_preparation` (flattened `Region`/`Texts` derivation, device
  recognition and the `LayoutToNetlist` layer/extractor registration and
  `connect` declarations, up to the native call; issue #10075),
  `l2n_extract_netlist` (KLayout's own C++ `LayoutToNetlist.extract_netlist()`
  call, opened inside `device_extraction`; issue #8469, see below),
  `netlist_postprocess` (everything after the native call on the live netlist:
  terminal orientation, top-level pin promotion and reconciliation, dead-metal
  and passive-region work; issue #10075) with `abstract_cell_wiring` inside it
  (probing and binding every `--abstract-cells` instance's pins; present only
  when cells were abstracted; issue #10075, see below), and inside that, once
  the last instance is wired, `abstract_cell_pin_joins` (joining the routed
  pads of one pin that resolved to several nets) and
  `abstract_cell_tied_pin_check` (the tied-pin and substrate-global warnings
  read off the wired instances; issue #11432, see below), and also inside it
  `parasitics_compute` (the per-net R/C accumulation and coupling-pair search,
  run while the `LayoutToNetlist` is still live; issue #5716; present only with
  `--parasitics`), `diagnostics` (voltage-domain and flavour-marker checks),
  `unsupported_devices` (the #2919 diagnostic re-runs the recogniser walks
  to find device markers the deck could not classify),
  `unmodeled_marker_diagnostic` (the #3858 prose-only marker scan),
  `parasitics_inject` (building the parasitics report and injecting the R/C
  elements into the netlist, issue #5716; present only with `--parasitics`),
  `netlist_spellings` (the scratch write that reads the writer's node
  spellings back before the deck is opened, issue #9279 -- once for a kept
  deck and once more with `--parasitics`, to name the report's nodes; absent
  under `--no-netlist` without `--parasitics`),
  `netlist_copy` (only when a library caller requests an independently owned
  netlist by omitting `extractor_out` from `extract_netlist_from_layout`),
  `netlist_write` (includes the temporary deck under `--no-netlist`),
  `netlist_hash` (raw-file SHA-256, or temporary deck cleanup), and
  `netlist_normalized_hash` (the numbering-independent
  `netlist_normalized_sha256` canonicalization, issue #3408; present only when a
  netlist is kept, absent under `--no-netlist`). `--progress` heartbeats name
  whichever of these is open, so the parasitics phases are no longer silent.
  `--check --rerun` ignores `timing` (a measurement, not evidence).

**Long GIL-holding calls are announced** (issue #8469). KLayout's C++
`LayoutToNetlist.extract_netlist()` holds the interpreter lock for its whole
run — about 11 minutes on the layout reported in #8453 — so the heartbeat
thread cannot print while it runs, and a caller could not tell that silence
from a hang. With `--progress`, entering the call is narrated as its own stage
whose `started` line carries a note:

```
klt extract: l2n_extract_netlist started (129s total) -- no further output until it returns
klt extract: l2n_extract_netlist finished in 662.1s (791s total)
```

No output is expected between those two lines, so the silence itself is not a
hang signal — a `finished` line that never arrives is. A previous run's
`timing.stages.l2n_extract_netlist` gives the duration to expect. The note is
on the `started` line only (the `finished in Ns` line is unchanged); the
default heartbeat-only mode and `--no-progress` emit nothing new, and stdout
is untouched. The planar and FinFET (`asap7`) extractors share the stage, and
so does `klt lvs`'s inline extraction (it runs `klt extract`'s extractor under
its own `extract_layout` stage).

**A held lock no longer silences the heartbeat** (issue #11647). The thread
that writes the heartbeat needs the interpreter lock too, so for a native
call that holds it the heartbeat used to stop with everything else — for
50 minutes at a stretch inside `device_extraction` on the 1.6 M-instance
block #11647 reports, where no stage note announced it. When stderr is an
ordinary terminal, file or pipe, as it is for a `klt` process, the timer also
forks a small child process that writes the
`<stage> still running (…s in stage, …s total)` lines. The thread asks it for
one per interval. Once the thread has been silent for 90 s (three intervals)
the child writes one on its own, and then once per interval until the thread
asks again, so the stage is named throughout. Every heartbeat comes from that
one process and says what is true as it is written, so a count never goes
backwards from one line to the next. Stage changes proceed while the child is
idle. If a heartbeat write is already in flight when a stage closes, that
write ends before the stage's `finished` line.
Two processes cannot share every stream. On these the thread writes alone, and
a held lock silences it: a library caller's in-memory, compressed or wrapping
stream, a file it opened for reading too, a pipe or terminal it opened with
block buffering, and any stderr whose encoding starts with a byte-order mark
(`PYTHONIOENCODING=utf-8-sig`).

**Abstract-cell sub-stages and the wiring count** (issue #10075). A
`--abstract-cells` run on a 470k-instance flat block spent 91 minutes inside
`device_extraction` with only the generic heartbeat to show for it: the wiring
loop probes and binds each matched instance's pins one instance at a time, and
nothing said so. The planar stage now opens `region_preparation` before the
native call and `netlist_postprocess` after it, and the wiring gets its own
stage inside the latter, carrying a count:

```
klt extract: netlist_postprocess started (791s total)
klt extract: abstract_cell_wiring started (791s total)
klt extract: abstract_cell_wiring still running (30s in stage, 821s total) -- 123456/470000 instances
klt extract: abstract_cell_pin_joins started (1121s total)
klt extract: abstract_cell_tied_pin_check started (1124s total)
klt extract: abstract_cell_tied_pin_check still running (30s in stage, 1154s total)
klt extract: abstract_cell_wiring finished in 363.0s (1154s total) -- 470000/470000 instances
```

The count is one across every matched cell type, each repeated placement
counted, and monotonic from `0/total` the moment the stage opens. It advances
per instance but is printed only on the heartbeat and on the `finished` line --
never once per instance -- so the narrated `finished` line shows the final
`total/total` even when the wiring ended before the first heartbeat. In the
default heartbeat-only mode the count rides the heartbeat and a run that
finishes before the first heartbeat prints nothing; `--no-progress` prints
nothing. `region_preparation` and `netlist_postprocess` appear whether or not
`--abstract-cells` was given (the work around the native call is the same code
either way); `abstract_cell_wiring` only when cells were abstracted. Under
exclusive accounting the planar `device_extraction` value is now the remainder
outside these stages, so the scaling table below predates the split. `klt
lvs`'s inline extraction narrates the same lines under its own `extract_layout`
stage; the FinFET (`asap7`) extractor keeps the single `device_extraction`
stage.

**The passes after the last instance are their own stages** (issue #11432).
Once every instance is wired, two more passes run before the wiring stage
closes: the routed pads of a pin whose access points resolved to several nets
are joined (`joins.read_def_names`/`apply`), and every wired instance is read
back for the tied-pin and substrate-global warnings. On a 495k-instance block
the count sat at `495098/495098` for eleven minutes while the heartbeat kept
naming `abstract_cell_wiring`, which read as finished. Both passes now open
their own stage inside it, `abstract_cell_pin_joins` and
`abstract_cell_tied_pin_check`, so the heartbeat names the pass that is
running and carries no instance count while it does; the `abstract_cell_wiring`
`finished` line, which is wall time inside the stage, still comes last and
includes them, while `timing.stages.abstract_cell_wiring` is the probing and
binding alone. On the generated block of `benchmarks/abstract-cells/README.md`
both passes are a small, linear share of the run (measured there, 2026-12-27);
the time after the count fills on a real block is attributable from these two
stages and the enclosing `netlist_postprocess` one.

#### Phases inside `parasitics_compute` (issue #12168)

`parasitics_compute` is one `timing.stages` entry but several passes, and on a
large routed block it can run for tens of minutes. Its heartbeat ends with the
phase running and, where that phase walks a list known up front, how much of it
is done:

```
klt extract: parasitics_compute still running (25s in stage, 30s total) -- phase vertical_coupling -- 2714/5515 net-levels -- level pair [1, 2], net 'clk': 3/17 candidates checked
klt extract: parasitics_compute still running (41s in stage, 46s total) -- phase unmodelled_overlaps
```

| Phase, in order | Count | What runs |
| --- | --- | --- |
| *(none named)* | — | Net selection and reading the drawn layers. |
| `ground_rc` | `nets` | Each selected net's ground R/C and per-level geometry. |
| `poly_coupling` | — | Poly sidewall and poly-to-metal overlap, on a deck with a `poly_capacitance` model (`sg13g2`). Precedes `vertical_coupling`. |
| `vertical_coupling` | `net-levels` | Each net's geometry on a metal level against the nets on the level above. One net on one lower level is one item, and the count runs over every curated level pair, so it does not restart. The line goes on to say [which item is running and how far it is](#one-vertical_coupling-item-on-the-heartbeat-issue-12521). |
| `shielded_landings` | — | Capacitor landing deductions. |
| `lateral_coupling` | — | Same-layer sidewall coupling; only `--critical-net` gives it work. |
| `coupling_merge` | — | Measuring the deducted areas and merging the coupled pairs. |
| `gate_reference_geometry` | `nets` | Geometry of the reference nets of the deck's gate-sidewall rows. |
| `cross_layer_coupling` | — | Cross-layer and gate-sidewall coupling. |
| `ground_entries` | `nets` | The per-net report rows, including `--resistance-graph` solves. |
| `unmodelled_overlaps` | — | The [non-adjacent overlap](#non-adjacent-metal-overlap-issue-10570) diagnostic. |
| `substrate_globals` | — | Tagging the nets a substrate tap joins. |

A count is a fraction of **the current phase's work items**, not of the stage or
of the extraction, and not of time: items differ in cost (a supply net is far
more work than a two-pin stub, and a `net-levels` item costs more the more nets
the level above holds, so the upper levels' items can finish many times faster
than the first ones). It never carries into a later phase, and the stage's
`finished` line states neither a phase nor a count. A phase with no work returns
at once, so a heartbeat is unlikely ever to name it. Phases are stderr only:
the response's `timing.stages`, the SPEF and every extracted value are
unchanged. `klt place-and-route`'s `post_route_spef` extraction prints the same
lines. A FinFET (`asap7`) deck has no separate `parasitics_compute` stage: the
same phases follow its `device_extraction` heartbeat. Where the time goes on a routed SG13G2 block is measured in
`docs/design/sg13g2-parasitics-compute-profile.md`.

##### One `vertical_coupling` item on the heartbeat (issue #12521)

One `net-levels` item can outlast many heartbeats: a supply net's shapes on a
level are checked against every net near them on the level above, and on a
routed block that is thousands of nets. The `net-levels` count stands still for
the whole of it, so the line goes on to say what the pass is doing inside the
item:

```
klt extract: parasitics_compute still running (95s in stage, 101s total) -- phase vertical_coupling -- 0/29676 net-levels -- level pair [0, 1]: indexing 11873 upper nets
klt extract: parasitics_compute still running (125s in stage, 131s total) -- phase vertical_coupling -- 37/29676 net-levels -- level pair [0, 1], net 'VSS': finding candidates
klt extract: parasitics_compute still running (155s in stage, 161s total) -- phase vertical_coupling -- 37/29676 net-levels -- level pair [0, 1], net 'VSS': 212/5312 candidates checked
klt extract: parasitics_compute still running (185s in stage, 191s total) -- phase vertical_coupling -- 37/29676 net-levels -- level pair [0, 1], net 'VSS': 305/5312 candidates checked
```

| After the count | What is running |
| --- | --- |
| `level pair [i, j]: indexing N upper nets` | The box index over the `N` nets with geometry on level `j` is being built. Once per level pair, before its first item. |
| `level pair [i, j], net 'NAME': finding candidates` | The index is being asked which of those nets come near `NAME`'s shapes on level `i`. How many is not known yet. |
| `level pair [i, j], net 'NAME': k/n candidates checked` | `n` nets came back and `k` of them have been checked. |

The units:

- **`[i, j]`** are the two adjacent levels as 0-based indices into the deck's
  metal stack, the pair `parasitics.coupled_pairs[].levels` lists. `i` is the
  level of the item's own shapes.
- **`NAME`** is the item's net as `parasitics.nets[].net` spells it. Two nets
  that share a label read alike. A name joins every label merged onto its net,
  so one of more than 160 characters is shortened to its first 120 and last 40
  with its full length after it, `'VDD|VDD_1|...|VDD_97' (4862 characters)`,
  and the count that follows stays on the line.
- **A candidate** is a net on level `j`, other than `NAME` itself, with a shape
  whose bounding box touches the bounding box of one of `NAME`'s shapes on
  level `i`. `n` is known as soon as the index has answered, before the first
  check.
- **Checked** means the pass is done with the candidate: its exact overlap test
  has returned, whatever it found, and any overlap is in the results. Bounding
  boxes can touch where the shapes do not overlap, so `n`
  is an upper bound on the coupling capacitors the item can add, not a count
  of them, and an item reaches `n/n` even when it adds none. An item with
  nothing near it reads `0/0`.

And the limits:

- **`k` counts finished checks only.** The check that is running is not in it,
  and the `net-levels` count includes an item only once its last check is done.
  The `net-levels` count never goes down, and `k` never does within an item.
- **A line can end at the `net-levels` count.** Between two items, and as the
  pass starts and ends, no item is running and the line names none.
- **A repeated value means that no further candidate has completed.** While a
  single index build, query or candidate runs, the line can only repeat what
  was true when it started: the same `indexing`, the same `finding candidates`
  or the same `k/n`, with the seconds moving. With `k` below `n`, candidate
  `k + 1` is not done: its overlap test — one boolean between `NAME`'s whole
  level and that candidate — may still be running, or may have returned with
  the overlap still being masked, measured or added to the results. At `n/n`
  every candidate is done and only the item itself is still to be counted. The
  line cannot say why a value repeats: slow work and stalled work read the
  same. KLayout holds the interpreter lock for the whole of
  that boolean (measured with KLayout 0.30.14), so while it runs the lines
  come from the forked heartbeat described under
  "A held lock no longer silences the heartbeat" above: nothing until 90 s
  have passed without a line, then one per interval, each repeating `k/n`.
  A `k` that has moved between two lines shows the item is advancing; one that
  has not is no proof of a hang, however long it has stood.
- **`k/n` is not a fraction of the item's time.** A check costs more the more
  geometry the two nets have, and the pass reports no estimate of what is
  left. What `n` gives early is the size of the item: a net with a few
  candidates is soon done, and one with thousands, each checked against
  die-spanning geometry, is the slow case this line exists to show. The rate
  at which `k` moves is the measure of that item; the next item starts over.
- **It ends with the pass.** It is gone when the pass returns or fails, so no
  later phase's line carries it and neither does the stage's `finished` line.
  (`--resistance-graph` names the net it is solving in the same place on the
  line, during `ground_entries`.) Like the phases it is stderr only:
  `--no-progress` prints nothing, and `timing.stages`, the netlist, the SPEF
  and every extracted value are the same with it or without.
  `klt place-and-route`'s `post_route_spef` extraction prints the same lines.

The pass itself has no budget and no opt-out: every candidate is checked, and
`--parasitic-variant drop-c-coupling` omits the coupling cards when the netlist
is written without skipping the pass. A
caller that decides from these lines not to wait can end the run; for a
`klt place-and-route` request,
[resuming without `post_route_spef`](place-and-route.md#skipping-the-post_route_spef-pass-on-resume-issue-11401)
keeps every routed stage and reports without the SPEF session, and the
[OpenRCX engine](#openrcx-engine-spef-from-a-routed-def-issue-12076) extracts
a SPEF from the routed DEF with
[a different model](#which-parasitic-model-this-is).

Before issue #5716 the `--parasitics` compute was folded into
`device_extraction` and the injection was in no stage at all, so a long
`--parasitics` run could show most of its time as `unattributed_seconds` with a
silent heartbeat. On `gcd` (`--deck sky130 --parasitics --no-netlist`, measured
2026-11-17 at the #5716 branch) the former 11.0 s `device_extraction` now reads
2.5 s plus 8.5 s `parasitics_compute`, and `parasitics_inject` is 0.4 s. The
scaling table below was measured **without** `--parasitics`, so its numbers
are unaffected.

**Measured scaling** (sky130, one shared 16-core host, `klt extract --deck
sky130`, the routed digital blocks in `tests/corpus/place_and_route/`; measured
2026-10-16 at `2c515415`). The two larger rows are **synthesized**, not a real
placed-and-routed block: the vendored `gcd.gds.gz` is instantiated side by side
(20 µm pitch, no shared nets) under a new top cell, 2× and 4×, so the tiles are
electrically independent and the device/net counts are exact multiples. Open
PDK only; nothing is vendored. Each row is one run (a second run of the 2× tile
agreed within ~10 % on `device_extraction`).

| block | devices | nets | `device_extraction` | `netlist_write` | `netlist_normalized_hash` | total |
| ----- | ------- | ---- | ------------------- | --------------- | ------------------------- | ----- |
| `mult8` | 2,274 | 1,109 | 0.81 s | 0.03 s | — (`--no-netlist`) | 1.0 s |
| `gcd` | 4,857 | 2,054 | 1.74 s | 0.07 s | 4.9 s | 7.0 s |
| 2× `gcd` | 9,714 | 4,107 | 3.96 s | 0.14 s | 20.4 s | 24.9 s |
| 4× `gcd` | 19,428 | 8,213 | 10.4 s | 0.26 s | 79.7 s | 90.9 s |

**Scaling.** On these sky130 routed digital blocks, `device_extraction` is
mildly super-linear (≈0.36 → 0.41 → 0.54 ms/device across 4.9k → 9.7k → 19.4k
devices, roughly n^1.2). The dominant stage is `netlist_normalized_hash`,
which grows ~4× per doubling (quadratic) and accounts for 70–88 % of the
whole run once a netlist is written, which is the default.
A ~8.5k-instance block (≈9–10k devices, the 2× row) spends ~20 s of a ~25 s run
there. Before issue #3408 that time was reported as `unattributed_seconds`
(5.1 s of 7.0 s on `gcd`), so the `timing` object understated the cost; it now
has its own stage. Passing `--no-netlist` skips it (the `mult8` row and the
earlier `device_extraction`-dominated numbers).

On this sky130 corpus, `device_extraction` took under 50 % of a default run
and grew close to linearly, so those measurements did not warrant splitting
the stage further at the time. The `l2n_extract_netlist` split (issue #8469)
and the #10075 sub-stages both postdate the table: on a current run its
`device_extraction` column corresponds to `device_extraction` +
`region_preparation` + `l2n_extract_netlist` + `netlist_postprocess` (+
`abstract_cell_wiring` under `--abstract-cells`). On a 1,600-cell gf180mcu
flat array, the unsupported-device diagnostic alone accounted for 123 s of
`unattributed_seconds` before #5807 rewrote the recogniser walks and timed the
diagnostic as `unsupported_devices`.

**gf180mcu flavour/marker decks** (issue #5893, measured 2026-11-17 on the
shared 8-vCPU dispatch host, one serial run per row): the Python-level
per-island scans around the L2N pass were the cliff, not the engine. On the
166 KB ttgf0p2 `tt_um_MATTHIAS_M_PAL_TOP_WRAPPER` block (33,582 devices,
19,638 nets), before the fix: 2,262.7 s total, `device_extraction` 674.9 s,
and ~1,586 s unattributed (all of it in the unstaged unsupported-device
diagnostic, py-spy attributed). After the candidate-restricted MOS-capacitor
claim scan and the per-gate flavour split's whole-island shortcut: 83.6 s
total, `device_extraction` 80.4 s (of which `l2n.extract_netlist()` — the
KLayout C++ engine — is the bulk, reported under that stage because the
measurement predates the `l2n_extract_netlist` split of issue #8469; the
remaining Python leg is
`apportion_shared_sd`'s per-device pass over mixed S/D polygons), ~1.3 s
unattributed, netlist byte-identical (same SHA-256), warnings identical.
The 2x2 `tt_um_2048_vga_game` (66,459 devices) took 112.0 s on that host.
Both layouts had previously timed out at 250–300 s. The PAL netlist is
5.2 MB, and its `netlist_normalized_hash` took less than a second.
The current extractor combines the flavour-island shortcuts with the bulk
MOS-capacitor classification from #5807 and its per-layer cache from #6527.

### Reserved annotation layer

Recording a floorplan reservation, an out-of-scope region, or a black-box
sub-cell placeholder in the GDS stream needs a layer number guaranteed to
stay outside both decks' connectivity graph as their coverage grows — not
just a layer number that happens to be unclaimed by today's deck code (both
decks are curated starter subsets, per "Coverage" above).

**GDS layers 990-999 (any datatype; `(994, 0)` as the single canonical
pair) are reserved for this purpose**, verified against each PDK's full
official layer table — not just the numeric range `ExtractionDeck`'s
`sky130`/`gf180mcu` instances currently declare. The full cross-check
against each PDK's official KLayout technology files and the rationale for
the specific range is in [`docs/cli/drc.md`](drc.md) → "Reserved annotation
layer" (the same reservation applies to both `klt drc` and `klt extract`,
since both read `(layer, datatype)` pairs out of the same PDK layer space).

The marker layer itself carries no connectivity meaning: a shape drawn on it
shows up in `ignored_layers` (see below) with its stream shape count exactly
like any other deck-unclaimed layer, and is never registered with the
connectivity graph. What geometry drawn *underneath* a marker shape does is
covered next.

### Black-box / abstract regions (issue #293)

A shape drawn on a reserved layer (see above) marks a **black-box/abstract
region**: everything drawn geometrically inside it — on any conductor or
label layer this deck's connectivity graph reads (`active`, `poly`, `nwell`,
`tap`, `contact`, `metals`, `vias`, and the `well_label`/`poly_label`/
`metal_labels` label layers) — is excluded from connectivity **before** any
device extractor runs, rather than merely left unread. This is the mechanism
for two situations that previously had no way to record themselves in the
GDS stream itself:

- **A sub-cell that will be drawn later.** Its hierarchy/area needs to exist
  now (so downstream floorplanning/DRC/placement tooling sees it), but its
  content doesn't yet — drawing a black-box marker over the reserved area
  records the placeholder instead of leaving the area undrawn (which loses
  the hierarchy/area record) or documenting the omission only in prose
  outside the GDS.
- **A drawn region deliberately out of scope for a compare.** Geometry that
  exists in the layout but should not participate in this run's `klt
  extract`/`klt lvs` connectivity (e.g. a region carrying non-functional test
  structures) can be marked out without deleting it from the layout.

Resolved *before* every other device-recognition step (drawn resistors,
bipolar, MiM capacitor, and the NMOS/PMOS split itself) — see
`extract.py`'s `_resolve_black_box_regions()` — so device-recognition
geometry that happens to sit inside a black-box region (e.g. a resistor
marker) is excluded outright, not "found" by its own extractor first and
only then short-circuited.

`klt extract`'s JSON response reports every black-box region it excluded in
a new `black_box_regions` field (see "JSON schema" below): one entry per
geometrically separate marker shape (two non-touching marker shapes are
always reported as two entries, never merged into one bbox), each carrying
its bounding box in micrometres and the count of conductor/label shapes the
exclusion actually removed. Always present as a list; empty when the layout
draws no reserved-layer geometry, in which case the rest of the response is
byte-identical to a run before this feature existed. Verifying a black-box
region works therefore needs no new tooling: draw a marker rectangle over a
device, re-run `klt extract --format json`, and confirm that device is
absent from `devices[]`/its nets from `nets[]` while `black_box_regions`
reports the rectangle's bbox with a non-zero `shapes_excluded` — and that
the marker layer itself still shows up in `ignored_layers` exactly as before
(it is never registered with the connectivity graph either way).

**Out of scope**: this mechanism is region-granular — it excludes everything
geometrically inside its bbox, indiscriminately. It is not a substitute for
marking an individual *device* (e.g. a dummy MOS device interleaved with the
functional devices it surrounds) as non-functional; that needs a
device-granular marker, tracked separately.

### Cell-level (black-box + pins) abstraction (`--abstract-cells`, issue #620)

`black_box_regions` above excludes geometry by *region*, with no concept of a
pin — the excluded area's contents simply disappear from connectivity.
`--abstract-cells` is the complementary, **cell**-granular operation: every
*instantiated cell* whose name matches a given `fnmatch` glob pattern is
extracted as an opaque black box **with pins**, wired into the parent's net
graph by name — a hierarchical SPICE subcircuit, not a flattened pile of
devices. This is the mode a gate-level LVS needs: comparing an
OpenROAD-produced, placed-and-routed GDS against its synthesized gate-level
netlist requires extracting *at* the standard-cell boundary, not the
transistor level (see
[`2AMLogic/sky130-modexp#8`](https://github.com/2AMLogic/sky130-modexp/issues/8)).

**Additive, off by default.** `--abstract-cells` unset is byte-for-byte
identical to today's behaviour; only instantiated cells matching a given
pattern are affected, and everything else in the same layout — routing
metal, vias, fill, unmatched devices — extracts exactly as it does today,
in the same run.

A terminal drawn on poly can connect through abutting leaf instances. The
extractor preserves the exact poly component that carries an in-cell pin text
when it touches another terminal, parent poly, or a contact. This conductor is
used only for connectivity. A gap between polygons keeps the two nets separate.
With `--top-cell-pins`, the generated name of a genuinely unconnected abstract
pin stays internal. Its instance connection and warning remain in the output.

**Pin resolution**, once per *distinct* matched cell type (cached across
every occurrence of that type):

1. **In-cell labels** (preferred). If the cell's own definition draws text
   directly on one of the deck's own label layers (`metal_labels[i]`,
   `well_label`, `poly_label`) — not promoted from a nested sub-cell, only
   text drawn in the cell itself — each distinct label names a pin, and its
   own footprint's centre is the pin's access point, probed on the specific
   conductor layer **that label** was drawn on. A pin labelled on more than
   one conductor (a hard macro routinely draws both an `li1.pin` text on the
   pad its interior drives and a `met2.pin` text on the stub the parent
   routes to) contributes one candidate per label, each carrying its own
   layer — the probe layer is a property of the access point, not of the pin
   (issue #2142).
2. **LEF fallback** (`--abstract-cell-lef`). When a matched cell type draws
   no such label, each `--abstract-cell-lef` path (a LEF file, or a
   directory of `*.lef`/`*.tlef` files) is searched for a `MACRO` block of
   the same name; that macro's `PIN`/`PORT` geometry supplies the pin names
   and access points (each port's bounding-box centre, in the macro's own
   local micrometre frame — the standard convention every real PDK
   standard-cell LEF follows, `ORIGIN 0 0` matching the cell's own drawn GDS
   origin). Each `PORT` box is probed on the deck metal level its own LEF
   `LAYER` names, when `--pdk`/`--pdk-root` resolves a PDK whose KLayout
   LEF/DEF map file (`libs.tech/klayout/tech/<variant>.map`) translates that
   name into one of the deck's `metals[]` levels (issue #2658) — the same
   "the probe layer is a property of the access point" rule step 1 applies
   to in-cell labels. Without a resolvable map (no `--pdk`, a PDK that ships
   no map file, or a LEF layer the map does not name) that port box carries
   no layer and is probed against the deck's **signal** conductor stack
   bottom-up (`metals[]`, then `poly`) instead, exactly as before.

   **An n-well `PORT` box is probed on the well (issue #8319).** A box whose
   LEF `LAYER` names an n-well (`nwell`/`Nwell`, not deep n-well) is a
   standard cell's n-well body pin — sky130 `VPB`, gf180mcu `VNW`. It is
   probed on the cell's restored `nwell` conductor (issues #2082/#2434) and
   nowhere else, with no `--pdk` needed and no metal fallback: the bottom-up
   fallback used to land on whatever conductor crossed the box centre (for
   gf180mcu `VNW`, the cell's own `VDD` metal1 — an answer that did not
   depend on whether the well was tied at all). The pin now reaches the net
   the merged well reaches: the tied rail, a floating `$<n>` net for an
   untied well, or the other net for a well tied elsewhere. When any cell is
   abstracted, the netlist's header carries one comment per bound pin,
   `* klt: abstract-cell n-well body pin bound to the restored well
   conductor: <MASTER> <PIN>`, which a two-step `klt lvs` reads before it
   checks those pins (see `klt lvs` `power_connectivity.well_pin_method`).
   Only a pin whose every access point is a well one (a LEF n-well box or
   text on the deck's `well_label` layer) and which landed on the `nwell`
   conductor on every instance is listed (and reported as
   `abstracted_cells[].nwell_body_pins`). A pin resolved from a label on
   metal gets no line — even when the LEF also declares it on an n-well,
   the label wins and the cross-layer fallback applies — and a listed
   master never vouches for another one. Neither step probes a LEF pin
   whose every `PORT` box is on a substrate layer (`pwell`/`psub`/`subs`);
   a pin that also declares a routing box is probed as usual, its substrate
   boxes included, though only its routing boxes decide its net: see
   "Substrate-layer LEF pins" below.

   Passing `--pdk` matters for a **hard macro** here. Its ports sit on an
   upper metal, while a routed parent's power grid runs on a lower one
   straight under the macro's footprint — and the bottom-up fallback takes
   the first conductor carrying anything at the port's coordinate, which is
   the power strap. Without the map, such a macro can resolve nearly every
   one of its separately declared pins onto that single net (the
   many-pins-one-net `warnings[]` entry below), and the resulting black box
   makes a downstream `klt lvs` compare meaningless at the macro boundary.

**`nwell`/`tap` are never a fallback answer** (issue #2142). Whichever
source resolved the pin, the probe only ever lands on the deck's
body-identity field layers when one of them is the access point's *own*
declared layer (a `well_label` pin). A well strap or a guard/substrate ring
is one electrically continuous shape spanning most of a block, so its probed
net is the same design-wide net at every coordinate it covers: used as a
"nothing else is drawn here" fallback it binds *every* pin that misses its
own conductor onto that one foreign net at once. A candidate point with
nothing but well/tap under it now resolves to nothing at all, which surfaces
as the ordinary per-instance "no conductor found at its resolved access
point" `warnings[]` entry below rather than as a silent short into a rail.
3. **Neither resolves.** A matched cell type with no in-cell label and no
   matching LEF macro is an application error naming the cell type — never a
   silently dropped pin or an unconnected instance.

When separate routes land on multiple pads of the same abstract pin, the
extractor joins their nets using the cell’s declared or discovered internal
pin connectivity. The `warnings[]` entry identifies the instance, pin and
joined nets. Two different net names, including names from `--def-net-names`,
keep the routes separate and produce a warning identifying the conflict. An
unrouted pad with no other connection adds no join warning.

**Global-net-only ports (issue #1911).** Steps 1 and 2 both resolve a pin
from *drawn geometry*. A terminal that reaches its net only through the
deck's synthesized substrate global (`ExtractionDeck.substrate_net`,
`vsubs`) has none: the canonical case is an **untapped** NMOS body, whose
`"W"` terminal `klt extract` resolves via `connect_global` against a
permanently empty placeholder region rather than any shape in the cell. Such
a port is structurally unnameable by either source — there is no conductor
in the cell for a label to sit on, and a LEF `PORT` rectangle would have
nothing to land on — so it is **dropped** from the black box's `.SUBCKT` pin
list, leaving `abstracted_cells[].pin_count` one lower than the macro's true
port count.

That drop is no longer silent: a matched cell type that draws a
substrate-formed device body but **no substrate tie of its own** gets one
`warnings[]` entry naming the cell type, the unresolved port count, the
global net (`vsubs`), and how many pins did resolve. A cell that draws its
own substrate tie is not warned about — that tie is real drawn conductor,
nameable by an ordinary in-cell label (step 1) and reachable by the parent's
routing, so it goes through the normal resolution path.

To carry such a terminal into the black box, either draw and label a
substrate tie inside the cell, or declare the port via `--abstract-cell-lef`.

**LEF merge (issue #3749).** A LEF `MACRO` of the matched cell's name is
consulted even when the cell *does* draw labels: every LEF `PIN` whose name
the labels did not supply is appended to the label-derived pin list (labels
win on any name present in both; `abstracted_cells[].lef_path` names the LEF
when at least one pin was merged, `resolution_source` stays
`in_cell_labels`). This is how a std cell's `VNB` — drawn on a label layer
the deck does not read — reaches the `.SUBCKT`.

**Substrate-layer LEF pins (issues #3749, #4571, #10972).** A LEF pin whose
every `PORT` box is on a substrate layer (`pwell`/`psub`/`subs`) is the
cell's substrate body, whatever the cell draws: a logic cell's untapped NMOS
body, a fill cell with no device at all, an antenna diode whose box sits over
its own signal pad, or a cell with a substrate tie of its own. It connects to
the deck's substrate global net (`vsubs`) on every instance, without probing
for a conductor at its access point. This holds whether the pin was merged
into the cell's labels (step 1) or is one of the LEF's pins on a cell that
draws no label (step 2, `resolution_source` `lef_abstract`). Probing is the
wrong operation for these pins: a probe lands on whatever conductor crosses
the box centre inside the cell — the fill cell's own ground rail, the diode's
own `DIODE` pad — which leaves one pin name on several nets and fails `klt
lvs` `power_connectivity` with `power.inconsistent_pin_net` on that pin. A
label of the cell's own that names the pin wins over the LEF as above. No new
flag or JSON field: `abstracted_cells[].pin_count` is unchanged, and a pin
that used to reach a rail or a signal now reaches `vsubs`. The global-net-only
warning above is not emitted for a cell that carries such a pin.

**Mixed substrate pins (issue #11003).** A pin that declares a routing box
beside its substrate box — sky130 `tap_1`'s `VNB`, on `pwell` and `li1` — is
still probed, because the routing box is the cell's tap strap and a routed
parent may wire it to a real net. Only the routing boxes decide the pin's
net: the substrate box is probed too, but only as a non-landing candidate
for the pad-join check above, never as the pin's net. When the routing
box reaches nothing routed — no conductor at all, or a net with no name, no
device terminal and no other pin, which is what an unwired tap's own strap
is — the pin is bound to `vsubs` for that instance instead. Before, each such
instance took an isolated net of its own, so a block with two or more
unwired taps kept a `power.inconsistent_pin_net` finding on `VNB` after the
binding above. The decision is per instance: of one cell type, an instance
whose strap is wired keeps that net while an unwired one is bound. A bound
instance's strap then joins no net in the emitted netlist and is reported
in `dead_metal[]` like any other in-cell wiring that carries no pin.

**Isolated substrate global (issue #5632).** If the extracted netlist connects
the substrate global only to bound substrate-role pins, `warnings[]` identifies
the net and counts the bound pins, instances and cell types — per instance, so
a mixed pin's wired instances are left out (#11003). This can happen when a
physical tap is abstracted and its LEF has only rail pins. The same
warning can arise on a layout with no tap. If you have verified the physical
tie, disclose it for comparison with `hints.layout_short_nets`
(`{"nets": [["vsubs", "VGND"]]}`, see `docs/cli/lvs.md`). To represent a tie
in extraction, draw and label it in the cells. A device terminal or another
pin on the substrate net suppresses this warning.

Dropping the port only loses *that terminal's* connectivity on *that*
instance. It must not perturb anything else, and since issue #1911 it does
not — see "Abstraction never changes net identity outside the black box"
below for the whole-design corruption that used to accompany it.

**What gets erased vs. preserved inside an abstracted cell.** Every
device-recognition layer this deck's connectivity graph reads
(`ExtractionDeck.connectivity_layers` — MOS-recognition layers, and any
declared resistor/bipolar/diode marker or capacitor plate layer) is erased
from the matched cell type's own definition (and everything it in turn
instantiates) before extraction runs — so no transistor, drawn resistor,
bipolar, or MiM capacitor inside an abstracted cell is ever recognised as a
device. `contact`/`metals`/`vias` (routing/interconnect) and the label
layers are deliberately left intact: the parent's own routing lands on and
passes through an abstracted cell's own local interconnect mesh exactly as
drawn, which is what makes the pin access point reachable at all, and the
label layers are what pin resolution itself reads. A cell type matched by
the pattern is assumed to be used **exclusively** as a black box wherever it
is instantiated in the stream — erasure applies to every instance of that
cell type, not just the ones reachable from the extraction top cell.

**Known, documented gap**: a resistor or capacitor whose recognition layer
happens to be one of the deck's own `metals` (a real but rare deck
configuration — no PDK shipped in this repo does this) is not erased, since
that layer is routing. Neither `sky130` nor `gf180mcu` declares a
resistor/capacitor body on a `metals[]` layer today.

**A black-boxed MiM capacitor does not short its own plates (issue #2396).**
The erase-vs-preserve split above cuts straight through a MiM capacitor: its
`top_plate` (sky130's `capm`) is a device-recognition layer and is erased,
while its `top_plate_via` (`via3`) is routing and is kept. But that via's
overlap with the `met3` bottom plate — which the PDK's own DRM *requires*,
and which the extraction engine has no notion of the dielectric to
contradict — is only excluded from the deck's generic `vias[]` connectivity
because a recognised top plate explains it (issues #364/#1388, "top-plate
via exclusion"). Derived after erasure, that exclusion found no top plate,
went empty, and every top-plate via inside the black box read as an ordinary
via shorting the cap's top plate to its bottom plate — merging the *parent's*
own otherwise-distinct nets wherever they each reached one plate. The
exclusion is therefore captured **before** erasure, the same way the
`nwell`/`substrate_isolation` cover below is, and unioned into the one
derived afterwards. Because the captured region is exactly what a flat
(non-abstracted) extraction of the same stream excludes, this can only
withhold connections flat extraction also lacks: an ordinary routing via on
the same physical via layer — inside or outside a black box, with no top
plate over it — is untouched, and a real short stays visible.

**Abstraction never changes net identity outside the black box (issue
#1911).** The erasure above is scoped to the matched cell's own definition,
but two of the erased layers — `nwell` and `substrate_isolation` — are
*field* layers that the extraction deck also reads as the right-hand side of
**whole-layout** body-identity classifications: `tap - nwell` (well tie vs.
substrate tie), the derived-tap split for a deck with no drawn `tap` layer
(`tap_nplus`/`tap_pplus`), and the per-isolated-region substrate identities
`substrate_isolation` mints. Those classifications decide the body identity
of geometry *anywhere* in the design, including geometry drawn outside the
abstracted cell that merely sits inside the well that cell happened to draw.

Left unhandled, that leaked badly out of proportion to the abstraction: a
well tie drawn outside the black box flipped to a *substrate* tie, and
because `connect_global` is not geometric, that single flip merged its net
with **every** other substrate-tied net in the design. KLayout comma-joins
all the drawn labels on one net, so several physically unrelated nets in
unrelated cells collapsed into one bogus composite name
(`net_a|net_b|net_c|...`, reported in `merged_net_labels[]` — see "Merged
net labels" below), purely because a *different* macro was black-boxed.

The matched instances' pre-erasure `nwell`/`substrate_isolation` cover is
unioned back into the body-identity classifications. Nwell geometry is also
retained as an electrical conductor (issue #2082): wells in abutted cells
physically join across cell boundaries, so well/body pins must see that
continuity even when the devices are black boxes. This uses the original
polygons with each instance's placement transform. Separate wells remain
separate, and wrongly tied wells and broken metal supplies still produce
power-connectivity findings. Metals retain precedence for LEF pin probing.
Device-recognition geometry, including active/poly and internal signal
ties, remains erased; retaining a well does not restore devices inside a
black box.

**A macro's own well tie is restored as a connectivity bridge (issue
#2398).** Retaining the well *conductor* is only half of what a body pin
needs. A macro that exposes its body terminal the ordinary way gives that
well exactly one external landing through a well tie drawn **inside** the
macro (`tap` → `contact` → local metal → a landing pad the parent routes
to) — and `tap` is a device-recognition layer, so erasure takes it away.
The `contact` cut then lands on nothing, the retained well becomes an
island, and a `well_label`-declared body pin binds to an isolated
single-terminal net the parent never reaches, while a flat extraction of
the same layout resolves that same pin onto the parent's supply net. A
downstream `klt lvs` then reports the macro as an unmatched subcircuit plus
an unmatched layout net, for a design that is physically correct.

The **well-tie half** of each matched instance's pre-erasure tie geometry is
therefore restored alongside the well cover, for both tap mechanisms a deck
can declare: a drawn `tap` layer (sky130), or the `tap_nplus`-inside-`nwell`
derivation used by a deck with no drawn tap layer (gf180mcu, sg13g2,
sg13cmos5l). It is a **bridge only** — registered as its own conductor
joined to `nwell` and `contact`, deliberately kept *off* `tap` itself, so it
feeds no device recognition (diode recognition, the derived-tap `active`
split) and is not a pin-probe target; `#2142`'s rule that `nwell`/`tap` are
never a cross-layer fallback probe answer is unaffected. Only the well-tie
half is restored: the substrate-tie half (tie geometry outside every well)
reaches its net through the deck's synthesized substrate global rather than
through drawn geometry, so restoring it inside a black box would merge the
design-wide substrate net through a cell whose interior is unverifiable by
construction. And because the restored geometry is a subset of what a flat
extraction already joins to `nwell`/`contact`, this can never merge two nets
a flat extraction of the same layout keeps apart — a macro whose landing pad
no parent wire actually reaches still resolves its body pin onto an island.

A newly extracted SPICE netlist therefore carries the resolved well
connectivity directly. Standalone SPICE files produced by older versions
carry no abstraction metadata and must be re-extracted to recover it; LVS
cannot safely dismiss their body-pin findings merely from a pin name.
The practical contract remains: **abstracting one cell type must preserve
the net identities of physically unrelated geometry elsewhere in the design.**

**A LEF-backed macro's isolated routing is not traced (issue #12398).**
Erasure keeps an abstracted cell's `contact`/`metals`/`vias`, and in a large
macro (a pad, an SRAM) most of that routing joins nothing once the devices are
gone. For a matched cell type with a `--abstract-cell-lef` `MACRO`,
connectivity extraction (`klt extract` and `klt lvs`) now leaves out the
conductor clusters nothing can observe. A cluster is traced when, on any
instance of the cell, it carries a pin access point, meets parent or
neighbouring-instance geometry or a label, or meets a restored well-tie,
terminal-poly or capacitor-via bridge. Device terminal layers also count,
including bipolar diffusions and capacitor ports beyond a recognition marker.
When a MiM top plate is present, even a distant bottom-plate polygon can
enable the top plate's via connections. Extraction keeps one such polygon.
A parent wire landing beyond the LEF `PORT` boxes keeps the whole connected
cluster. To decide what is in contact, every shape with a slanted or curved
edge counts as its bounding box, so a tip narrower than a database unit or a
corner touching a diagonal edge is never missed. Extraction itself still sees
the drawn shapes. A macro with long diagonal or ring-shaped octagonal routing
therefore keeps more than strictly needed.

The dropped shapes are put back before dead-metal detection, so `dead_metal[]`
reports them as before. Supply rails and any other routing joined to a pin are
still traced in full, once per instance.

Extraction silently retains all routing in the following cases.

- The cell type is placed only once, has fewer than 1000 routing shapes
  (counted flattened), lacks a LEF `MACRO`, or has a `PIN` with no readable
  `PORT` geometry.
- A placement of the macro or a cell inside it changes the database grid
  through scaling, rotation off a 90-degree step or fractional displacement.
- The padded search or probe boxes would exceed KLayout's coordinate or span
  limits in the macro or top cell. The label pass also checks its local bounds.
- The run asks for parasitics, probes, DEF net names or pin-source cells, or
  the layout draws reserved annotation layers.
- Multiple connections can answer a pin probe and no solid metal rectangle
  covers the probe and its one-database-unit margin. A narrow tip can vanish
  during device recognition. Competing connections can include a via that
  doubles as a capacitor terminal or two cuts drawn on the same layer.
  A nearby marker that can remove metal also triggers the full trace.
- The deck is FinFET, uses a routing layer for an unmodelled device role, or
  preserves polygons on a non-routing physical layer used as a label purpose
  (for example, `--label-layer poly=66/20` on sky130).

For a large labelled macro, the pre-erasure label-candidate pass traces only
clusters carrying labels seated on their own conductor. If a label is on or
near a conductor edge or off its layer, the full candidate pass preserves the
native point probe's choice of net.

A cell that qualifies on the LEF side but whose walk from those seeds does not
settle within a fixed number of layer steps also keeps all of its routing.

Nets, devices, subcircuit pin bindings and LVS verdicts are the same either
way. What follows KLayout's internal cluster numbering is not: anonymous
`$<n>` net names, `net_id`, and, without `--pins`, the order of the top-level
`.SUBCKT` ports can differ from a full trace (see "Top-level `.SUBCKT` port
order without `--pins` is NOT a cross-build contract" above). When several
unconnected nets share a label, which of them gets the bare name and which the
suffixed one (`T1`, `T1$1`) can differ too.

**Output.** Every distinct matched cell type becomes its own
`.SUBCKT <cell type> <pins...> ... .ENDS` block in the written SPICE (empty
body — a black box declares no devices), and every matched instance becomes
an `X<instance>` card in the parent's own `.SUBCKT` block, connected to the
same layout-derived net names the un-abstracted portion of the circuit
already uses. This falls directly out of KLayout's native netlist model
(`kdb.SubCircuit`/`kdb.NetlistSpiceWriter`) — every circuit, including the
flat top-level one, was already written as its own `.SUBCKT` block before
this feature existed, so hierarchy here is a purely additive extension of
the same writer, not a new SPICE-emission code path.

```
* cell TOP
.SUBCKT TOP IN NET1 OUT
* cell instance BUF_0 r0 *1 0,0
XBUF_0 NET1 OUT BUF
* cell instance BUF_1 r0 *1 0,0
XBUF_1 IN NET1 BUF
.ENDS TOP

* cell BUF
.SUBCKT BUF A Y
.ENDS BUF
```

The JSON response's `abstracted_cells` field (see "JSON schema" below)
reports one entry per distinct matched cell type: instance count, resolved
pin count, and how its pins were resolved
(`"in_cell_labels"` / `"lef_abstract"`, plus the specific LEF path for the
latter) — mirroring the audit-coverage style of `black_box_regions[]`/
`ignored_layers[]`. Always a list, empty unless `--abstract-cells` matched
at least one instantiated cell. `klt lvs` reports two further values,
`request` and `in_cell_labels+request`, for pins its
`layout.abstract_cell_pins` declared; `klt extract` takes no declared pins,
so it never emits them (issue #9929).

**A pin whose resolved access point lands on no conductor at all** (e.g. an
unrouted design, or a LEF-fallback coordinate outside the drawn footprint)
does not fail the run: that specific instance's pin gets a fresh,
unconnected net instead, and a `warnings[]` entry names the instance and
pin — the same "warn on a per-instance geometric miss, don't hard-fail the
whole extraction" convention this module already uses elsewhere (e.g.
`unbiased_pmos_body_nets`).

**A pin with several candidate access points** — a LEF `PIN` declaring more
than one disjoint `PORT` rectangle, a pin name labelled more than once, or a
label whose own metal fragment is tied to a second fragment only through the
cell's own (abstraction-erased) poly/diffusion — is probed at *every*
candidate, and the results are ranked. The ranking is deliberately narrow
(issue #1366):

- a **named** net beats an unnamed one, since by this point extraction (and
  `--def-net-names`, if given) has already named every externally-routed
  net, while an unrouted in-cell fragment is a fresh island that earns no
  name from either source;
- among unnamed candidates only, one carrying more **device terminals**
  wins — a fixed property of the drawn layout;
- **everything else ties**, and a tie is resolved in favour of the *earlier*
  candidate, which is always the pin's own primary access point (its drawn
  label, or its first-declared LEF `PORT`) rather than a fragment discovered
  by walking the cell's internal connectivity.

Library authors place the pin label before the router chooses which of the
LEF pin's disjoint `PORT` rectangles receives an external via. In the GF180
`clkload13/I` case (#1183), the labeled pad and routed pad are connected
through the master's own conductors. Discovering both before cell abstraction
preserves that access.

In particular, the ranking never counts how many abstracted-cell pins have
already been wired onto a candidate net. That count grows as the wiring pass
itself runs, so ranking on it made the outcome a function of the order pins
happened to be resolved in rather than of the drawn layout — a
rich-get-richer loop that, on a dense fully-routed block, bound ground-role
pins to the power net (`VDD` is wired before `VSS` on every instance, so the
power rail is always a pin ahead) and output pins to one of their own
instance's input nets (the input is wired first, for the same reason). Two
*named* candidates are likewise never ranked against each other by
connectivity: both are already real, externally-routed nets, and which one is
larger says nothing about which one this pin's geometry belongs to.

**Candidate discovery stops at a second declared pin** (issue #1994). The
"named beats unnamed" rule above is only as good as the candidate list it is
handed, and the walk that discovers extra candidates — the cell's own
pre-erasure poly/diffusion connectivity — is also how a real standard cell
ties one of its pins to another *inside* the black box. A tie/constant
generator is the worked example: `sky130_fd_sc_hd__conb_1` draws no diffusion
at all and produces its constants by tying `HI` to the `VPWR` rail (and `LO`
to `VGND`) through a plain poly strip, so walking out from the `HI` label
reaches the cell's own supply rail. Offered that candidate, the ranking has no
way to refuse it: a supply rail always carries a name, and a genuinely
*unused* tie output's own island never does, so every unused `HI` bound
straight onto `VPWR`. Candidate discovery therefore removes the unrelated
rail before `_abstract_pin_net_score` runs. At scoring time, a genuine
connection to that same rail has the same name and connectivity.

The practical failure that produced was backwards — a design extracted
`match` while its power grid was **missing** (no rail geometry, so no named
candidate for the pin to lose to) and turned into dozens of false `klt lvs`
errors the moment the grid was *added*, all of them pointing at cells working
exactly as intended. So candidate discovery now checks whether the cell-local
net it walked onto carries **another declared pin's label** (scanned across
every label layer the deck declares, so a rail labelled on `met1` is still
seen from a signal pin labelled on `li1`). If it does, the walk has crossed a
pin boundary, the net's unlabelled fragments can no longer be attributed to
either pin, and only fragments carrying *this* pin's own label are kept — so
the pin falls back to its own declared access point rather than to a wrong
answer. An abstracted cell's interior tie is not something a black box is
allowed to expose in the first place; that is exactly why abstraction erases
the poly/diffusion carrying it before the real extraction pass runs.

A tie output the parent genuinely *does* route to the supply rail is
unaffected: that connection is drawn outside the cell, survives erasure, and
resolves through the pin's own primary access point like any other routed pin.

**Self-check: two declared pins on one net.** After wiring, any abstracted
instance that resolved two or more of its *separately declared* pins onto
the same net produces one aggregated `warnings[]` entry naming the instance,
the pins and the net (up to five instances spelled out, then a count). This
is a warning, never an error — a deliberately tied-off pin is legal — but on
a black box the caller has no interior to inspect and no devices to
cross-check against, so the condition is worth surfacing: a ground pin
resolved onto the power net and an output resolved onto one of its own
instance's inputs both show up as exactly this shape (issue #1366).

Expect this entry to appear — legitimately — on any library whose cells
declare separate body-tie pins that the layout ties to the rails, e.g.
sky130's `VPB`/`VPWR` and `VNB`/`VGND` pairs. That is the design's own
intent, not a fault; the entry is aggregated into a single `warnings[]`
string (with a count for the remainder) precisely so a whole-block flow that
trips it everywhere stays readable. That legitimacy is also why it stays a
warning rather than becoming a hard failure (issue #2142 asked): on a real
sky130 block every abstracted standard cell trips it by design, so failing
on it by default would reject correct netlists wholesale. The fault it was
reported against is instead fixed at its source — see the probe-layer rules
above.

**Escalation: *most* of one instance's pins on one net.** Because the entry
above legitimately fires on every body-tie pair in a block, it is easy for the
one shape that is almost never legitimate to disappear into it: a black box
whose declared pins *mostly* resolved onto a single net (issue #2658 reported
a hard macro whose 109 declared pins nearly all landed on one parent net).
That subset therefore produces its own, deliberately louder second
`warnings[]` entry, prefixed `MOST PINS ON ONE NET:` and stating the ratio and
the dominant net explicitly (issue #2695):

```
MOST PINS ON ONE NET: 1 --abstract-cells instance(s) resolved a majority of
their separately declared pins onto a single net: MACRO_0 (cell 'MACRO'): 104
of 109 declared pins (95%) -> net 'VPWR' (pins ...). ...
```

The ratio is measured per *net* — the **dominant** net's share of that cell
type's declared pin list — and the entry fires only when that net carries
**both** at least 4 of the instance's separately declared pins and strictly
more than 50% of them. Both bounds exist to keep it off the legal cases:

- a per-*instance* "how many of my pins are tied at all" ratio would flag a
  cell that ties `VPWR`/`VPB` and `VGND`/`VNB` to two different rails at 4 of
  6 pins, which is the design's intent; measured per net it is 2 of 6 twice;
- the 50% comparison is strict, so sky130's four-pin `decap`/`tap` cells
  (`VPWR`/`VPB` + `VGND`/`VNB`, 2 of 4 == exactly 50%) stay unescalated;
- the 4-pin floor keeps the smallest legal ties out regardless of ratio — a
  deliberate two-pin tie cell is a 2-of-2 == 100% dominant net by
  construction, and a three-pin `VPWR`/`VPB`/`VGND` fill cell is 2 of 3.

**This is a warning too — there is deliberately no error path and no
`--allow-tied-pins` opt-out.** Issue #2695 weighed adding one (an
`ExtractError` above a second, higher threshold, gated behind an opt-out
mirroring `klt drc`'s `--allow-deck-errors`) and decided against it, for the
same reason the unconditioned entry is not an error plus one more:

- above the threshold the condition is *still legal*. Nothing forbids a macro
  from tying most of its ports together, and an abstracted cell is
  unverifiable by construction — its interior was erased — so the extractor
  cannot tell a deliberate multi-way tie from a binding fault. Only the
  design's own intent can, which means a hard failure would reject correct
  netlists;
- so the strict half would cost a new CLI flag and its JSON-contract surface
  purely to gate a check that cannot be made sound. The distinct warning
  string buys the whole diagnostic value inside the existing
  `warnings: array<string>` container, with no contract change at all.

What the escalation does not reach is a collapse that produces *no* tie entry
to escalate — this is a diagnostic on top of the pin binding, not a
replacement for getting the binding right. The probe-layer rules above remain
the source-level fix.

**Mirrored/rotated instances** resolve their pins correctly: each
occurrence's own instance transform (rotation, mirroring, array
displacement) is applied to the cell-local access point before probing, so
two differently-oriented instances of the same abstracted cell type wire up
to the correct parent nets independently.

**Scope note**: this mode emits a hierarchical **SPICE subcircuit**
netlist only. A gate-level **Verilog** netlist (module instantiations,
port-connected by name) is a deliberately deferred follow-up, tracked
separately — see issue #620's discussion for the rationale (this keeps the
initial delivery to a single bounded change, reusing KLayout's existing
`NetlistSpiceWriter` machinery rather than adding a new output-format code
path).

**Not the same thing as `--subcircuit`** (issue #2245). Both emit a named
`.SUBCKT <cell>`, but for opposite purposes, and they are mutually exclusive:

| | `--abstract-cells <glob>` | `--subcircuit <cell>` |
|---|---|---|
| Purpose | gate-level LVS at the standard-cell boundary | post-layout re-simulation of one sub-block |
| `.SUBCKT` body | **empty** — device recognition is erased inside the matched cells | the sub-cell's **own extracted devices** |
| Scope | every matched cell *type*, all instances, wired into the parent | exactly one named cell, placed exactly once |
| Output | the same, single netlist file | a **second**, standalone deck; the flat netlist is untouched |
| Instantiated by | the flat top-level circuit, via `X` cards | a testbench you write, via an `X` card |

**Ground continuity caveat (issue #2971).** Abstraction erases the cells'
device and tap layers, so substrate ties that join separate Metal1 ground rails
(e.g. per-row `VSS` follow-pin rails with no vertical straps) in a
transistor-level extraction are **not** modelled: the same GDS can report one
`VSS` net without `--abstract-cells` and several with it. `klt lvs`'s
`power_connectivity` ground-pin findings say so; re-extract without
`--abstract-cells` to classify them. (Well conductor/ties are restored; substrate
continuity is not.)

### Bipolar (BJT) device recognition

Both curated decks additionally declare one vertical-BJT device-recognition
entry (`ExtractionDeck.bipolars`, a tuple of `BipolarDevice` — see its
docstring in `src/klayout_tools/decks/__init__.py`), run through KLayout's
native `DeviceExtractorBJT3Transistor`:
- **sky130**: one `pnp` entry — base = `nwell.drawing` (64/20), emitter =
  `diff.drawing` (65/20), marker = `pnp.drawing` (82/44, the layer
  `sky130_fd_pr__pnp_05v5`-style device-cell instances draw over themselves
  for recognition).
- **gf180mcu**: one generic `bjt` entry (the DRM's `DRC_BJT` mark layer
  covers both NPN and PNP polarities with no single named device cell to
  attribute one to, unlike sky130's `pnp_05v5`) — base = `Nwell` (21/0),
  emitter = `Comp` (22/0), marker = `DRC_BJT` (127/5).

Both entries reuse the deck's own MOS-recognition `nwell`/`active` layers for
`base`/`emitter` rather than introducing dedicated bipolar-only masks — the
`marker` layer is what scopes recognition to genuine device-cell instances:
`extract.py` intersects `base` with `marker` before extraction, so an
ordinary PMOS-only `nwell` drawn elsewhere in the layout is never
misrecognised as a bipolar base. Neither curated deck draws a distinct
collector layer (the vertical bipolar's collector is the substrate itself),
so the collector terminal is tied to the deck's global substrate net
(`vsubs` by default), mirroring the NMOS-body wiring above.

**Terminal relations (issue #2863).** A `BipolarDevice` may also define a
terminal by a geometric relation to *another terminal of the same device*,
via the optional `base_relation`/`emitter_relation`/`collector_relation`
fields (each a `TerminalRelation(source=..., op="interacting",
extents=...)`). This is what attributes a base ring to the one device whose
emitter it surrounds when several devices' rings sit side by side — the
SG13G2 `pnpMPA` idiom `pnp_b.interacting(pnp_b.extents.interacting(pnp_mpa_e))`
is `base_relation=TerminalRelation(source="emitter", extents=True)`. When any
relation is declared, each terminal starts from its own layer `& marker`
(the emitter also narrowed by `emitter_requires`/`emitter_excludes`) and is
resolved in a deterministic dependency order; a relation-defined terminal
keeps only the polygons that interact with the resolved source (or, with
`extents=True`, whose bounding box does). A self-reference, a dependency
cycle, or a relation on/against a `None` collector is rejected when the deck
entry is constructed. An entry declaring no relation — both shipped curated
entries — extracts exactly as described above. Because the device is still
formed by the stock `DeviceExtractorBJT3Transistor` (an emitter must lie
inside a base polygon), an `extents` base is recognised over each selected
ring's bounding box while the base terminal is wired through the ring
itself; a lateral collector ring wholly outside that body is not
attributable through the stock extractor. No shipped deck declares a
relation yet (`sg13g2`'s `pnpMPA` still needs the gaps tracked in
#2860–#2862/#2864).
**Derived markers (issue #2860).** `BipolarDevice.marker` is either one drawn
`(layer, datatype)` pair — the form both curated entries above use — or a
`LayerExpr`: a frozen boolean tree of drawn pairs and nested `LayerExpr`
nodes, with `op` `"and"` (intersect every operand) or `"not"` (the first
operand minus every later one). It exists for PDKs whose recognition mark
is not one drawn layer, e.g. IHP SG13G2's NPN marker:

```python
from klayout_tools.decks import LayerExpr

pwell = LayerExpr.not_(PWELL_ALLOWED, NWELL, DIGISUB_GAP, name="pwell")
npn_mk = LayerExpr.and_(TRANS, pwell, PTAP_HOLES, name="npn_mk")
```

`extract.py` evaluates the expression to a region and uses it exactly where
it would use a drawn marker layer. Every leaf layer counts as read by the
deck, so none of them is reported in `ignored_layers`. A leaf missing from
the layout reads as empty. A single-operand expression recognises exactly
what the bare pair does. No curated deck uses the derived form yet: SG13G2's
HBTs also need size-filtered pins, a substrate terminal and
terminal-interaction terminals (#2861–#2863). `klt deck devices` reports a
derived marker as `marker_expression` (see [`deck.md`](deck.md)).

**Base-terminal net resolution — inherits the "PMOS body" limitation
above.** Because `BipolarDevice.base` reuses the deck's own `nwell` layer
(the very layer used for PMOS body recognition), the base terminal's net is
only as resolvable as that `nwell` node is — `extract.py` wires
`l2n.connect(bipolar_base, nwell)`, so the base inherits whatever name
`nwell` picks up. Whether that `nwell` node resolves through to
contact/metals therefore depends on the deck's tap mechanism (drawn `tap`,
or — issue #1084 — a derived one from `tap_nplus`/`tap_pplus`) and/or
`well_label` (`extract.py` only wires `nwell → tap → contact` when a tap
mechanism is declared, and names the node via `nwell → well_label`):

- **gf180mcu** declares no `well_label` and no drawn `tap`, but does declare
  `tap_nplus`/`tap_pplus` (issue #1084), so its `nwell` node — and hence its
  BJT base terminal — resolves through `nwell → tap (derived) → contact →
  metals` exactly when the layout draws an `Nplus`-covered `Comp` well tie
  inside that same `Nwell`, contacted up to a named net; absent such a tie
  it is still a floating, anonymous net. This is the **exact same
  condition** as the "PMOS body" limitation documented under "Coverage"
  above; the drawn BJT's base can no more be LVS'd or simulated against a
  schematic base net than a tie-less gf180mcu PMOS body can.
- **sky130** *does* declare `tap` (65/44, distinct from `diff.drawing`) and
  `well_label` (64/5), so its base terminal resolves correctly through
  `nwell → tap → contact → metals` and picks up its real pin name via the
  `nwell` label — sky130's BJT base is **not** floating, *provided the input
  geometry actually draws a `tap` shape over the base tie*. `klt gen
  bjt_array`'s own sky130 output now does (issue #432 — previously it drew
  the base-tie pad on `diff.drawing` only, with no `tap` shape, leaving its
  own base terminal an isolated node with no path to the recognised `nwell`
  base region despite this deck-level mechanism existing).

A code fix — adding `base_via`/`base_via_metal` fields to `BipolarDevice`
(analogous to the `CapacitorDevice.top_plate_via`/`top_plate_via_metal`
connectivity fix from issue #314) so a gf180mcu base tie could reach the
metal stack directly — is a **possible follow-up but is out of scope for
this issue**, pending confirmation that the gf180mcu DRM defines a legal
base-tie via/metal stack. File it separately if that confirmation lands.

**Optional fourth (substrate) terminal — issue #2862.** A `BipolarDevice`
entry may declare a `substrate` layer, for a PDK whose bipolar has a drawn
substrate contact distinct from the collector (SG13G2's four-terminal NPN
flavours are the motivating case; neither curated deck declares one). An
entry that does extracts through KLayout's `DeviceExtractorBJT4Transistor`
(terminals C/B/E/S) instead of the three-terminal one; an entry that leaves
the field `None` — every deck shipped today — extracts exactly as it did
before the field existed. The `S` region is `substrate & base` (the same
marker-scoped-subset idiom as a drawn `collector`: the substrate mask has to
be drawn inside the marked base footprint), it joins the contact/metal
stack like any drawn diffusion — never the deck's `substrate_net` global,
which stays the collector-less collector's net — and the same dummy-marker
cut the base takes drops the whole four-terminal unit (#295/#462). One
extractor quirk is worth knowing when reading the wiring in `extract.py`:
verified against `klayout==0.30.12`, `DeviceExtractorBJT4Transistor` merges
two same-device terminals' nets that both `connect()` into one shared layer,
so the substrate terminal wires through its own raw layer (`substrate` →
contact) rather than straight into `contact` like the emitter and a drawn
collector — three-terminal entries are untouched, `DeviceExtractorBJT3Transistor`
does not exhibit the merge. A four-terminal entry may combine with
`collector=None` (collector formed by the substrate, substrate contact
drawn): the empty `C` input keeps the three-terminal collector semantics,
staying tied to `substrate_net`.

**Emitter size filter (`BipolarDevice.emitter_size`, issue #2861).** An
optional `SizeFilter` (`klayout_tools.decks.SizeFilter`) tells bipolar
flavours apart by drawn emitter-window size, as SG13G2 does for `npn13G2` /
`npn13G2l` / `npn13G2v`. It holds inclusive `(lo, hi)` ranges in microns for
`bbox_min_um` (shorter bounding-box side), `bbox_max_um` (longer side) and
`area_um2` (µm²); an exact value is `(v, v)`, an unset dimension is
unconstrained, and a window must satisfy every set one. An all-`None`
filter and `lo > hi` or negative bounds are rejected at construction.

- Applied to the **merged** emitter region, after `emitter_requires` /
  `emitter_excludes`, so a window split by the base edge is measured whole.
- Rounding: bounds convert to the layout dbu by rounding to the nearest
  integer (area: nearest dbu²), then compare inclusively at both ends; a
  window one dbu outside a bound does not match. Works at any dbu.
- Entries sharing `base`/`marker`/`emitter` (and narrowing) with overlapping
  size ranges raise `ExtractError`; a window matching none of a group's
  entries yields no device and one `warnings[]` line giving its bbox, size
  and area. Default `None` leaves extraction and deck hashes unchanged.

`devices[].nets` for a bipolar device uses `"c"`/`"b"`/`"e"` terminal keys
(collector/base/emitter) instead of MOS's `"s"`/`"g"`/`"d"`/`"b"` — plus
`"s"` (substrate) for a deck entry that declares the optional `substrate`
layer, see above — and
`devices[].params` is empty (KLayout's `DeviceClassBJT3Transistor` reports
area/perimeter parameters named `AE`/`AB`/`AC`/`PE`/`PB`/`PC`/NE, none of
which match the `W`/`L` parameter names `devices[].params` extracts — see
"JSON response" below).

### MiM capacitor device recognition

Both curated decks additionally declare one or more drawn MiM
(Metal-Insulator-Metal) capacitor device-recognition entries
(`ExtractionDeck.capacitors`, a tuple of `CapacitorDevice` — see its
docstring in `src/klayout_tools/decks/__init__.py`), run through KLayout's
native `DeviceExtractorCapacitor`. A MiM cap is two conductor plates
separated by a thin dielectric, drawn as **two independent layers** — a
purpose-drawn top plate and a bottom plate on an ordinary conductor — rather
than one marked-up conductor the way a drawn resistor or the bipolar entries
above reuse existing layers:

| Deck | `devices[].class` | Top plate | Bottom plate | Area capacitance | Perimeter capacitance |
| ---- | ------------------ | --------- | ------------ | ------------------ | ---------------------- |
| `gf180mcu` | `cap_mim_2f0_m4m5_noshield` | `FuseTop` (75/0), requires `CAP_MK` (117/5) + `MIM_L_MK` (117/10), excludes `efuse_mk`/`plfuse` | "Virtual bottom plate": `Metal4` (46/0) clipped to `FuseTop` sized (oversized) by 1.06µm | **1.99 fF/µm²** | **0.2383 fF/µm** |
| `sky130` | `sky130_fd_pr__model__cap_mim` | `capm.drawing` (89/44) | `met3.drawing` (70/20), unfiltered | **2.0 fF/µm²** | **0.19 fF/µm** |
| `sky130` | `sky130_fd_pr__model__cap_mim_m4` | `capm2.drawing` (97/44) | `met4.drawing` (71/20), unfiltered | **2.0 fF/µm²** | **0.19 fF/µm** |

`klt extract` reads the area `A` and perimeter `P` of the drawn plate
overlap from KLayout and computes `C = A * area_cap_f_um2 + P * perim_cap_f_um`
(issue #512). Both coefficients are transcribed from each
PDK's own **simulation model** (a two-term area-plus-perimeter/fringe law
every MiM device model publishes; a different source than the DRC rule
tables the rest of each deck module cites, and than the official KLayout
**LVS** deck's own single-term, rounded restatement — sky130's
`sky130_fd_pr__cap_mim_m3_1`/`_m3_2` SPICE model cards, gf180mcu's
`sm141064.ngspice` `cap_mim_2f0fF`) and cross-checked against independent
sources in the same PDK install — see the per-deck module docstrings
(`src/klayout_tools/decks/sky130.py`, `.../gf180mcu.py`) for the exact
source files, the derivation each is transcribed from, and every
approximation taken relative to it. gf180mcu's stack additionally needs a
"virtual bottom plate" derivation (its bottom plate is ordinary `Metal4`
routing, not a purpose-drawn cap layer the way sky130's `capm`/`capm2`
are) — clipping the bottom conductor to the sized top-plate outline so an
unrelated `Metal4` trace 1.06µm away from a real MiM cap is not swept in.

The extractor adds the perimeter contribution to the device itself (issue #521),
so the written netlist consumed by `klt sim` and the inline extraction
used by `klt lvs` carry the same capacitance as the JSON report. A deck that
leaves `perim_cap_f_um` at its default of zero reports only the area term.

For both sky130 stacks, the fixed-value SPICE `C` card and JSON
`devices[].params.c_f` use typical-corner coefficients for the area and
perimeter of the drawn overlap. The PDK models adjust both width and length
before calculating area and perimeter, using `m3_dw + tol_m3` on met3 and
`m4_dw + tol_m4` on met4. At the typical corner, each dimension shrinks by
0.025 µm. For example,
a drawn 2 µm × 2 µm met3 overlap extracts as 9.52 fF, while the model's
1.975 µm × 1.975 µm effective plate gives about 9.30 fF.

Two consequences worth knowing:

- **Unmarked conductor is never reclassified.** An ordinary
  `Metal4`-`Metal3` (or, on sky130, plain `met3`/`met4`) overlap with no
  `MIM_L_MK`/`capm`/`capm2` marker drawn stays ordinary connectivity, never
  a capacitor — mirroring the "unmarked conductor is never reclassified"
  guarantee drawn resistors give.
- **Capacitor plate nets are wired into the rest of this deck's metal stack
  wherever the deck declares how (issue #314).** A recognised bottom-plate
  region is tied into the deck's own `metals[]` connectivity node whenever
  `CapacitorDevice.bottom_plate` matches one of the deck's tracked `metals`
  layers, and a recognised top-plate region is tied in the same way through
  an optional declared `top_plate_via`/`top_plate_via_metal` pair — so
  ordinary contact/via/metal routing to either plate's conductor reaches
  that capacitor terminal, and `klt lvs` can match it against a schematic
  net the way it does an ordinary MOS terminal. Neither is a given for every
  deck/plate combination, though:
  - **gf180mcu**: both plates are wired. `bottom_plate` is `Metal4`, one of
    the deck's own `Metal1`–`Metal5` `metals` entries, so the bottom
    terminal is tied straight in. `top_plate_via`/`top_plate_via_metal`
    declare `Via4`/`Metal5` (the official deck's own `main.drc` connectivity,
    `top_via = via4` landing on `top_metal = metal5` for this stack), so the
    top terminal is tied in the same way.
  - **sky130**: both plates are wired. `met3`/`met4` (the two stacks'
    `bottom_plate` layers) became two of this curated deck's own `metals`
    connectivity levels when `metals` grew from `li1`/`met1`/`met2` to the
    full `li1`-through-`met5` stack (issue #619, closing the gap that left
    `_ROUTING_LAYER_RANGE`'s promised `met1-met5` signal-routing range one
    level short of what this deck could actually merge), so each bottom
    plate ties straight into the real met3/met4 routing net around it — the
    same "bottom plate matches a tracked `metals` layer" mechanism
    gf180mcu's `Metal4` bottom plate already used. The real PDK's MiM stacks
    also have a landing via for the top plate (`sky130.lvs`'s `connect(capm,
    via3)` / `connect(capm2, via4)`); once #619 made `via3`/`via4`/`met4`/
    `met5` tracked `vias`/`metals` entries, issue #775 set
    `top_plate_via`/`top_plate_via_metal` on both curated entries
    (`via3`→`met4` for the met3/`capm` stack, `via4`→`met5` for the
    met4/`capm2` stack) — the same `top_plate_via`/`top_plate_via_metal`
    mechanism gf180mcu's stack already used. (A layer serving both a
    `metals` connectivity role and a device-recognition role simultaneously
    — as met3/met4 now do — is not a conflict; see "Device-recognition-only
    layers" below for the reporting distinction this dual role motivated.)

  Plate wiring determines terminal connectivity. The extractor recognises
  the device and computes its capacitance from the same plate overlap
  regardless of that wiring. A layout with no MiM-cap marker anywhere extracts
  bit-for-bit as it did before this feature existed — the capacitor
  extractor is never even invoked for an entry whose plate regions come out
  empty.
  - **A DRM-legal `top_plate_via` does not short the two plates (issue
    #364).** gf180mcu's top-plate-via minimum-overlap rule *requires* the
    bottom plate to enclose/overlap the via — the via and the bottom plate's
    conductor necessarily touch in plan view for a correctly-drawn cap. That
    overlap is excluded from the deck's generic `vias[]` layer before its
    generic per-layer `metals[i]`/`vias[i]` connectivity loop runs, so the
    via still ties the top plate to `top_plate_via_metal` as described above
    without also being read as an ordinary via onto the bottom plate
    beneath it.
- **gf180mcu's stack recognizes only one density by default; all three
  selectable densities are now caller-selectable (issue #1151).** The
  DRM/LVS deck's MiM cap supports 1.0/1.5/2.0 fF/µm² dielectric-thickness
  options selected as a foundry-side runset option, not something a drawn
  layout's own geometry can distinguish — the three densities share
  **byte-identical drawn mask geometry** per metal pair (same `Metal4`
  bottom plate, same `FuseTop` top-plate inset, same `CAP_MK`/`MIM_L_MK`
  markers, same `Via4`/`Metal5` up-hop). Before issue #1151, a design
  drawing a DRM-legal MiM cap for the 1.0/1.5 fF/µm² options had no way to
  get an accurate extraction — worse, drawing that cap's top-plate via
  exactly per the PDK's own minimum-overlap rule (which requires the bottom
  plate to *enclose/overlap* the via, not clear it) is silently read as an
  **ordinary routing via**, merging the bottom-plate net and top-plate net
  into one false short in the extracted netlist, with no diagnostic — not
  merely "unrecognized," a wrong result that can still pass DRC. This deck
  still models only the LVS runset's own default (2.0 fF/µm²,
  `cap_mim_2f0_m4m5_noshield`) when `--deck-option mim_cap=...` is omitted —
  see `decks/gf180mcu.py`'s provenance note — but a design that has
  deliberately committed to the 1.0/1.5 fF/µm² option can now select it
  explicitly via `--deck-option mim_cap=cap_mim_1f0_m4m5_noshield` (or
  `...1f5...`), getting an accurately-valued extraction (right
  `area_cap_f_um2`/`perim_cap_f_um`, right reported device name) and no
  false short. See "Selecting a shared-geometry MiM capacitor density
  flavour" below.
- **gf180mcu models only Option B, not Option A, of the DRM's two
  mutually-exclusive MiM stacks.** The DRM's "10.4 MIM Capacitor" section
  defines Option A (`MIM.*`, bottom plate `Metal2`, for a 3-metal-layer
  process variant) and Option B (`MIMTM.*`, bottom plate `Metal(n-1)` of an
  n-metal stack — `Metal4` on the 5-metal-layer variant this deck models);
  a PDK is wired for one or the other, never both. This deck's `capacitors`
  entry transcribes only Option B, mirroring the fixed 5-metal-layer
  `metals`/`vias` connectivity this whole deck models throughout — not an
  oversight — so Option A is out of scope here for the same reason as the
  rest of this deck's DRC/connectivity coverage; see `decks/gf180mcu.py`'s
  module docstring (its "10.4 MIM Capacitor" note) for the full derivation.

**sky130 gap**: neither MoM (Metal-on-Metal, interdigitated-finger)
capacitors nor any voltage-flavor/size variant beyond the two curated
`capm`/`capm2` stacks above are modelled — out of scope for this curated
starter subset, not a silent omission.

### MoM capacitor devices (issue #1466)

`sg13g2` and `sg13cmos5l` each declare two drawn MoM (Metal-oxide-Metal)
capacitor device-recognition entries (`ExtractionDeck.mom_capacitors`, a
tuple of `MomCapacitorDevice` — see its docstring in
`src/klayout_tools/decks/__init__.py`) — a structural sibling of
`ExtractionDeck.capacitors` for a device family the MiM mechanism above
cannot represent: `cap_cmomi` (interdigitated) and `cap_cmomf` (metal
fringe/finger) are recognised from a **single marker layer** covering the
whole device footprint (`Recog.mom` 99/39, `Recog.momf` 99/40), containing
exactly two per-metal port shapes (on `Metal1.pin`..`Metal5.pin` for
`sg13g2`, `Metal1.pin`..`Metal4.pin` for `sg13cmos5l`, whose stack tops out
at `TopMetal1` with no `Metal5`) told apart
by *position* — sorted by `(x-center, y-center, metal index)`, first/last
mapped to the device's two terminals — rather than by which layer they sit
on. The two ports can land on the *same* metal level (side by side) or on
*adjacent* metal levels (stacked), so there is no "top plate over bottom
plate" pair of independently-drawn layers the way a MiM cap's `top_plate`/
`bottom_plate` split assumes.

`klt extract` runs this recognition through a dedicated
`kdb.GenericDeviceExtractor` subclass (`extract_mom_capacitor.py`'s
`_build_mom_capacitor_extractor`, a Python transcription of upstream's own
`CapMomExtractor`, an `RBA::GenericDeviceExtractor`) rather than a built-in
`DeviceExtractorCapacitor` call, since no built-in KLayout device extractor
models this recognition shape.

**JSON-contract decision: no computed value, measured geometry only.**
Unlike a MiM cap (`c_f`/`area_um2`/`perimeter_um`, computed from the plates'
geometric overlap), this device's real compact model computes its own
capacitance from `density[N]*active_area + Cfeed` — a value supplied by the
SPICE/Verilog-A model, not by LVS extraction (upstream's own extractor
source comment: "the LVS extractor does NOT compute C; LVS matches devices
on topology"). Fabricating an area/perimeter coefficient here would report
a capacitance value with no real source. Instead, `devices[].params` for a
`cap_cmomi`/`cap_cmomf` device carries only `w_um`/`l_um` — the marker's own
bounding-box height/width (`l` → X extent, `w` → Y extent, upstream's own
axis mapping) — the same "dimension-matched, not value-computed" shape a
MOS transistor's `devices[].params` already uses, reusing the existing
`W`/`L` parameter-name branches in `_describe_devices` with **no code
change** needed there: a device class that never registers a `C`/`A`/`P`
KLayout device parameter simply never populates those keys, exactly as a
MOS or bipolar device already does not. No new JSON schema field or
`schema_version` bump was needed for this — see "JSON response" below and
`docs/json-contract.md`'s own capacitor-devices note.

#### `cap_cmomi` `w_um`/`l_um` are marker extents, not the PCell's `w`/`l`

(Issue #11789.) `w_um`/`l_um`, and the written card's `W=`/`L=`, are the
recognition marker's bounding box, matching what the PDK's own LVS runset
extracts. The `cap_cmomi` PCell does **not** draw a marker of its `w` × `l`:
it rounds them down to whole unit tiles of 0.84 µm (X, `l`) by 0.89 µm
(Y, `w`), then draws the marker around the tiles *and* the feed pads:

- `nx = max(1, floor(l/0.84 + 1e-6))`, `ny = max(2, floor(w/0.89 + 1e-6))`.
  The epsilon protects exact pitch multiples from floating-point rounding.

| `feed`   | `l_um` (X)        | `w_um` (Y)        |
|----------|-------------------|-------------------|
| `double` | `nx*0.84 + 1.8`   | `ny*0.89 + 0.64`  |
| `same`   | `nx*0.84 + 1.25`  | `ny*0.89 + 0.42`  |
| `none`   | `nx*0.84 + 0.1`   | `ny*0.89`         |

A `w=30u l=30u feed=double` cell therefore has `nx=35`, `ny=33` and extracts
as `w_um=30.01`, `l_um=31.2`. Each pair of tile counts corresponds to a range
of requested `w`/`l` values that draw the same cell.

This applies to `cap_cmomi` on both `sg13g2` and `sg13cmos5l` (their PCells
draw the same geometry, IHP-Open-PDK `f7bca326`). `cap_cmomf` is not
affected: its PCell draws the marker as exactly `l` × `w` (snapped to grid).
The table uses the PCell's own axes. A 90° or 270° rotation swaps the
reported extents, and a rotated `double` feed reads as unmeasured. Both
orientations can fit the table and imply different tile counts even when
the feed is measured. Use the PCell's axis orientation to resolve such cases.
`klt lvs` compares this class's size by tile count, so a reference netlist may
state the cell's `w`/`l` or these extents — see the
[LVS guide](lvs.md#cap_cmomi-size-is-compared-by-pcell-tile-count-issues-11789-11832).

**Finger-stack metal range: `mmin`/`mmax` (issue #2435).** Alongside
`w_um`/`l_um`, `devices[].params` carries `mmin`/`mmax` — the **inclusive,
1-based metal-index range** the device's fingers are drawn on (`1` =
`Metal1`), the upstream `.subckt`'s own `mmin`/`mmax` parameters. They are
*measured*, never defaulted:

- The recognition step additionally reads each deck-declared metal level's
  own **drawn** `Metal<n>` conductor geometry (not just `Metal<n>.pin`) as
  an extra input layer, narrowed to the polygons lying **entirely inside**
  the recognition marker. `mmin`/`mmax` are the lowest/highest such
  populated level, unioned with the two recognised ports' own levels.
- Only levels the deck's `mom_capacitors[].metal_pins` declares are read.
  A level the deck leaves unreachable for this device family (`sg13cmos5l`'s
  `TopMetal1`, `sg13g2`'s `TopMetal1`/`TopMetal2`) is never counted as a
  finger level, so a landing pad or shield drawn up there inside the marker
  cannot inflate the range.
- `inside()`, not intersection: ordinary routing that *crosses* the
  capacitor leaves the marker footprint and is excluded, while the PCell's
  own bars and teeth are enclosed by construction. Without that narrowing a
  Metal4 flyover across a Metal2–Metal3 device would be reported as a
  three-layer stack.
- The port levels are unioned in because both pins always land on a level
  *inside* the drawn range (the PCell puts them on `mmax`, or on
  `mmax`/`mmax-1` stacked for the `same` feed), so they can only ever
  confirm the drawn range, never widen it — while keeping the measurement
  well-defined for a pin-only abstraction whose routing stubs all leave the
  marker so nothing at all is enclosed by it.
- A measured range with a **gap** in it (e.g. fingers on Metal1 and Metal3
  but nothing on Metal2) is reported as a `warnings[]` entry naming the
  missing levels. A real finger stack is contiguous by construction, so a
  hole means the marker encloses something this measurement cannot tell from
  a finger. The observed min/max is still reported — never silently replaced
  by a PDK default.

Both are emitted as JSON integers under the PDK's own parameter spelling
(`mmin`/`mmax`, not a `_um`-suffixed name): they are dimensionless layer
indices, not a measurement in a physical unit, and `mmin`/`mmax` is the
spelling a consumer diffs against its own `cap_cmom*` instantiation. This is
additive — two new keys on one device class's existing per-class
`params` shape — so it earns **no** `schema_version` bump, exactly as the
class's own arrival did (issue #1466); see `docs/json-contract.md`'s
capacitor-devices note for that precedent.

`devices[].nets` uses generic `"a"`/`"b"` terminal keys (mirroring
`CapacitorDevice`'s own `DeviceClassCapacitor` `"a"`/`"b"` naming), declared
**equivalent** for `klt lvs` matching purposes (order is arbitrary — which
port ends up on `"a"` vs. `"b"` depends only on the geometric sort above,
never on which metal level or PCell polarity it came from); what matters
electrically is that each terminal resolves to *its own* metal's real net,
which each per-metal port region's connectivity wiring into the deck's
`metals[]` stack (mirroring upstream's own `cap_cmomi_connections.lvs`/
`cap_cmomf_connections.lvs`, one `connect(<metal>_ports, <metal>_con)` line
per level) already guarantees.

A marker with anything other than exactly two port polygons under it (e.g.
two adjacent devices whose markers touch and merge into one cluster) is
**dropped, not guessed at** — reported as a `warnings[]` entry naming the
device, mirroring upstream's own extractor guard.

**SPICE writer/reader round trip (issue #1942).** This device class has no
native SPICE element letter (it is not MOS/resistor/capacitor/bipolar/diode
-shaped), so `-o <netlist>`'s `kdb.NetlistSpiceWriter` writes it as an
ordinary subcircuit-call `X` card. Since issue #2355 the card drops the
non-standard `PARAMS:` keyword and carries `W`/`L` with the same unit-suffix
style this deck's resistor cards already use — and, since issue #2435, the
measured finger-stack range — e.g. `XD_$1 A B cap_cmomi W=4U L=10U MMIN=1
MMAX=5`, not the bare-micron `PARAMS: W=4 L=10` a SPICE parser under
`.option scale=1` would misread as 4/10 metres. `MMIN`/`MMAX` carry no unit
suffix: a metal index is a dimensionless 1-based ordinal, not a length. The
uppercase spelling is purely for consistency with the `W=`/`L=` already on
the card — SPICE subcircuit parameter names are case-insensitive, so both
bind onto the `.subckt`'s own lowercase `w`/`l`/`mmin`/`mmax`. `klt lvs`
recognises that
same card shape back as a real device — not the mangled-name abstract
circuit KLayout's own default SPICE reading would otherwise synthesise —
when the relevant side's `layout.deck`/`reference.deck` is given; see
`docs/cli/lvs.md`'s "Custom device classes round-tripped through an `X`
card" section.

**Written card parameters vs. the PDK subcircuit's own (issues #2408,
#2435).** The upstream `.subckt` this card's trailing class-name token binds
onto declares more than `klt extract` measures. Verbatim, from IHP's own
Apache-2.0 model libraries (archived `IHP-GmbH/ihp-sg13cmos5l`, now IHP-Open-PDK `ihp-sg13cmos5l/`, at
`607e18d4bd9214a52575c194b4181ef449f9252f`,
`libs.tech/ngspice/models/cap_cmomi.lib:60` and `cap_cmomf.lib:53`):

```spice
.subckt cap_cmomi PLUS MINUS w=5e-6 l=5e-6 mmin=1 mmax=4 feed=double subblock=0 mm_ok=1
.subckt cap_cmomf PLUS MINUS w=5e-6 l=5e-6 mmin=1 mmax=4 subblock=0 mm_ok=1
```

`w`/`l` and — since issue #2435 — `mmin`/`mmax` are **written**, from the
measurements described above. `mmin`/`mmax` were never mere bookkeeping:
both models scale capacitance with them (same `.lib` headers: `cap_cmomi`'s
coefficients are "keyed by layer count `N = mmax - mmin + 1`", and
`cap_cmomf` computes `C = areacap(mmin, mmax) * w * l`), so a defaulted
range that does not match the drawn one is a wrong modelled capacitance, not
just missing metadata. That is exactly why #2408 declined to write the
defaults out and #2435 measured them instead.

**Feed variant: `FEED` (issue #2445, `cap_cmomi` only).** `feed`
(`none`/`same`/`double`) is **recoverable from the drawn port placement** —
settled against the PCell generator itself (`cap_cmomi_code.py`,
`genLayout`/`_place_pins`, at `607e18d4bd9214a52575c194b4181ef449f9252f`),
which draws:

| `feed`   | feed structure drawn                                   | the two recognised ports                                        |
|----------|--------------------------------------------------------|------------------------------------------------------------------|
| `same`   | two **stacked** left pads, PLUS on `mmax`, MINUS on `mmax-1` | different metals, overlapping in x/y (same pad centre)        |
| `double` | PLUS pad left, MINUS pad right, both on `mmax`         | same metal, same y (pad centre height), far apart in x          |
| `none`   | no pads; pins inside the outer `mmax` bars             | same metal, at *opposite* y edges of the marker                 |

`klt extract` classifies from exactly that (`extract_mom_capacitor_class.py`'s
`_mom_feed_variant`): different port metals that overlap → `same`; same
metal and ≥ 50% of the marker width apart in x, then ports within 25% of the
marker height in y → `double`, or ≥ 75% → `none`. A port layout matching none
of these (typically a hand-drawn abstraction rather than PCell output) is
left **unmeasured**: no `feed` field, no `FEED=` token, the PDK default
applies — never forced onto the nearest variant (the #2408 rule). `none` is
upstream's own *not a standalone two-terminal device* configuration; it is
reported faithfully as `none`, not promoted to `double`.

- **`devices[].feed`** is an additive optional **string** field
  (`"none"`/`"same"`/`"double"`) on a `cap_cmomi` device whose variant was
  measured. It is a top-level device key rather than a `params` entry because
  `params` is an object of numbers; no `schema_version` bump (additive).
  `cap_cmomf` never has it.
- The written card carries `FEED=<token>` after `MMAX=` (e.g. `XD_$1 A B
  cap_cmomi W=4U L=10U MMIN=1 MMAX=4 FEED=none`), `cap_cmomi` only; `cap_cmomf`'s
  `.subckt` declares no `feed`.
- **Carrier decision.** KLayout's `DeviceParameterDefinition` carries a
  `double`, so internally `FEED` is an integer enum (`1` none, `2` same,
  `3` double) mapped back to the string token only when a card is written or
  `devices[].feed` is reported. `0` is the class default and means
  "unmeasured/unstated" (it is why the enum does not reuse the `.lib`'s own
  `0/1/2` numbering). Like `MMIN`/`MMAX` it is non-primary: `klt lvs` never
  compares it, and a reference card that omits `feed` still matches.
- The recovery reads `FEED=<token>` back off an `X` card (round trip).

**Still omitted: `subblock`, `mm_ok`.** These two take their `.subckt`
defaults above, deliberately rather than by oversight — the same #2408 rule
applies unchanged to a value that is still not measured:

- **`subblock`** is a PCell layout switch (substrate isolation block) with
  no counterpart in the recognition geometry at all.
- **`mm_ok`** is a documented no-op in this release for both devices
  ("accepted for interface parity … but a NO-OP — cap_cmom{i,f} has no
  characterised mismatch model", same `.lib` headers), so omitting it costs
  nothing at all today.

**What this means for a consumer.** A `--pdk`-bound extraction's MoM-cap
card states the drawn finger stack's `MMIN`/`MMAX`, and relies on the PDK
subcircuit's own defaults for `subblock`/`mm_ok` (and for `feed` when the
port layout matches no PCell variant). Its `W`/`L` are marker extents (see
above). For `cap_cmomf`, the marker gives the PCell's own `w`/`l`. For
`cap_cmomi`, using marker extents can change the simulated tile counts. The
compact model floors `W`/`L` to tiles (`cap_cmomi.va` uses `floor(w/0.89)`
and `floor(l/0.84)`). For a marker aligned with the PCell axes, the model
reads the drawn row count. It reads two extra columns with `feed=double`,
one extra column with `feed=same`, and the drawn count with `feed=none`.
In the example above `L=31.2U` reads as 37 columns where 35 are drawn, about
5.7% too much active area. If the feed and PCell axes are known, use the drawn
tile extents for simulation (`W = ny*0.89` and `L = nx*0.84`, giving
`W=29.37U L=29.4U` in this example). If the extents fit both orientations
with different counts and the axes are unknown, use the schematic's own
instantiation.

Diffing an extracted card against a design's own instantiation will also
*not* show a mismatch when the design chose a non-default `subblock`: the
extracted card is simply silent on that. If your design overrides it, rewrite
the card (or supply your own wrapper `.subckt`) before simulating. Note this also means an extracted card
and a hand-written reference card can legitimately disagree on
`mmin`/`mmax` — a reference that omits them is *not* asserting `1`/`4`, it
is saying nothing, which is why `klt lvs` never compares these two
parameters (they are declared non-primary on the device class, so a
reference card's silence can never become a `device.property` mismatch).

Both decks declare the family, because both upstream rule decks do: `sg13g2`
is its native home, and `sg13cmos5l`'s own (non-symlinked) top-level
`sg13cmos5l.lvs` `%include`s the same `cap_cmomi`/`cap_cmomf` derivation
files directly — it is not an sg13g2-only artifact cmos5l merely symlinks in
unused. For what `--parasitics` does with a recognised capacitor's own finger
metal, see ["MoM capacitor metal under `--parasitics`"](#mom-capacitor-metal-under---parasitics-issue-11794).
The only per-deck difference is reach: cmos5l's `metal_pins` stops
at `Metal4.pin` (its `Metal5` is on the deck's own forbidden-layer list),
so a cmos5l instance can only populate `m1p`..`m4p`. For `sg13cmos5l` this
is the deck's *only* capacitor family — its forbidden-layer rule blocks the
MiM stack outright, so `ExtractionDeck.capacitors` stays empty there.

### Spiral inductor devices (issues #6726, #10071, #10072)

IHP's `inductor2` and `inductor3` PyCells are plain TopMetal1/TopMetal2 under an
`IND` marker, so an extractor that ignores them shorts each winding's terminals
through the spiral. Before #6726 a layout with one two-terminal winding and two
differently named pin labels reported `merged_net_labels` `a|b`, no device, and
no warning; before #10071 a centre-tapped winding was rejected the same way, as
"a different inductor family". The `sg13g2` deck recognises both families
and extracts each winding as one device whose signal terminals are its labelled
ports, plus `SUB`; since #10072 the `sg13cmos5l`, `sky130` and `gf180mcu` decks
recognise the same two families on the layers the table further down names.

| Device text on TEXT (63/0) | `devices[].class` | Terminals | Written card |
|---|---|---|---|
| `inductor2*` | `inductor` | `A`/`B`, equivalent; `SUB` | `XD_$1 a b vsubs inductor PARAMS:` |
| `inductor3*` | `inductor3` | `A`/`B`, equivalent; `C`, the centre tap; `SUB` | `XD_$2 a b tap vsubs inductor3 PARAMS:` |

```json
{"name": "$1", "class": "inductor",
 "nets": {"a": "a", "b": "b", "sub": "vsubs"}, "params": {}}
{"name": "$2", "class": "inductor3",
 "nets": {"a": "a3", "b": "b3", "c": "tap", "sub": "vsubs"}, "params": {}}
```

**Terminal semantics.** `A` and `B` are the winding's two outer ends, declared
equivalent because the winding is symmetric: `klt lvs` matches a reference that
swaps them. `C` is the centre tap, a terminal of its own -- no equivalence lets
it trade places with an outer end (see `klt lvs`'s "Top-level pin anchoring"
for the one-device layout that needs anchored pins to show that). `nets` has
one key per terminal; the devices carry connectivity only, so `params` is
empty.

**Recognition** follows the PDK's own LVS rules (`ind_derivations.lvs`): an
`IND` polygon (27/0) whose winding metal touches, at the marker's edge, exactly
one distinct pin polygon (27/2) per signal terminal, each labelled on 27/25,
case-insensitively. Two terminal labels on a single polygon invalidate the marker.
The device text names the family, and each family's rule judges only the
markers its text claims:

- `inductor2*` (`inductor`): exactly one `LA` and one `LB` pin, and no `LC`
  pin.
- `inductor3*` (`inductor3`): exactly one `LA`, one `LB` and one `LC` pin,
  where the `LA`/`LB` pins lie on the crossing metal (the symmetric winding's
  outer ends) and the `LC` pin on the winding metal (the tap brought out
  under the winding) -- sg13g2's `ind_la_tm1`, `ind_lb_tm1` and `ind_lc_tm2`.

**Decks and layers (issue #10072).** Every curated deck except `asap7`
declares both families, `device_classes` listing `inductor` and `inductor3`.
Each entry names its own marker, pin, label and device-text layers and its
winding, underpass and port metal:

| Deck | Marker | Pin | Labels and device text | Winding / port metal | Recognised by |
| ---- | ------ | --- | ---------------------- | -------------------- | ------------- |
| `sg13g2` | `IND.drawing` 27/0 | `IND.pin` 27/2 | `IND.text` 27/25; text on `TEXT.drawing` 63/0 | TopMetal2 134/0 winding, TopMetal1 126/0 underpass and leads; every port on either top metal | the PDK's `ind_derivations.lvs`/`ind_connections.lvs` |
| `sg13cmos5l` | `IND.drawing` 27/0 | `IND.pin` 27/2 | `IND.text` 27/25; text on `TEXT.drawing` 63/0 | TopMetal1 126/0 winding, Metal4 50/0 and Metal3 30/0 crossings; `inductor2` ports on TopMetal1, `inductor3` on Metal4 | the PDK's own rule: the same `ind_*.lvs` files, with `sg13cmos5l.lvs` rebinding the coil to `topmetal1` over `metal4.join(metal3)` |
| `sky130` | `inductor.drawing` 82/24 | `inductor.term1` 82/26 | `inductor.label` 82/25, both | met5 72/20 winding, met4 71/20 underpass; `inductor2` ports on met5, `inductor3` on met4 | **klt's convention**, not a sky130 device rule |
| `gf180mcu` | `IND_MK` 151/5 | 151/6 | 151/10, both | Metal5 81/0 winding, Metal4 46/0 underpass; `inductor2` ports on Metal5, `inductor3` on Metal4 | **klt's convention**, not a gf180mcu device rule |

On the two IHP decks the rule is the PDK's own: `ind_cross` lists Metal4 and
Metal3 on cmos5l, and `klt` recognises `inductor3`'s outer ends on Metal4
(the level under TopMetal1), so a coil whose outer ends leave on Metal3 is
reported as not recognised. sky130 and gf180mcu have no LVS rule for a
spiral -- `sky130.lvs` names its three characterized `sky130_fd_pr__ind_*`
coils by geometry and has their extraction commented out, and
`gf180mcu.lvs` reads `ind_mk` without deriving anything from it -- so there
the marker/pin/label rule above is klt's convention on the PDK's inductor
layers, and a winding recognised this way is **not** a characterized PDK
device. Two choices on those decks are klt's own: sky130's single pin layer
(`inductor.term1`; `term2`/`term3` are left to the PDK's cells, the labels
tell the terminals apart) and the family text on the pin label layer, and
gf180mcu's pin and label datatypes, 6 and 10 on the `IND_MK` layer number,
which the PDK layer map assigns only at datatype 5. `klt gen spiral_inductor`
with `recognition_marker: true` draws exactly these shapes
([`gen.md`](gen.md)); its defaults are the winding and underpass of the table.

**Terminals.** Each pin is conductor in its own right: external routing joins
it by touching the pin on the family's port metal, and a net label on that
metal's text layer over the pin names the terminal's net. On sg13g2 that is
**both** top metals for both families (issue #12242):
`ind_connections.lvs`'s `connect(ind_pin, ...)` lines name TopMetal2 under
`inductor2` and TopMetal1 under `inductor3`, but `connect` is global and both
families read the one `IND.pin` layer. So the `inductor2` PyCell's TopMetal1
leads and pins reach their terminals. A pin needs positive-area overlap with
its required metal. Once accepted, the entire pin conducts. Separate pins can
share a net through external routing. A port the recognition rule ties to one
winding layer joins routing on that layer too, which is what makes the
`inductor3` tap reachable on TopMetal2, where the PCell declares its pin
(`TopMetal2.pin`), as well as on TopMetal1. The winding itself is *cut out* of
every winding and crossing layer of its entry (the PDK's `topmetal*_con`
excludes `IND`), which is
what keeps the terminals apart; only recognised windings are cut, so ordinary
unmarked top-metal routing is untouched. The vias that join a recognised
winding's layers go with it (issue #10235): on the `vias` layer between
two adjacent `windings` levels, the footprint lying on the cut metal at
*both* levels is cut too -- left in, it would land on nothing and
`dead_metal[]` would report the device's own spiral-to-underpass array as a
missing connection. That cut is just as narrow: a via that leaves the winding
for other routing keeps that part, and one that merely shares the marker, or
sits under a marker no entry recognised, is untouched. `SUB` is the NWell net
when the marker lies over an NWell, the isolation island's `vsubs_iso<n>`
inside one, and the deck's `vsubs` otherwise.

**Not a device, and said so.** A marker that carries an `inductor*` label but
is not recognised -- a missing or duplicated pin, a tap pin on the wrong
metal, an `inductor2` label on a winding that has an `LC` pin, or a label
naming no recognised family -- leaves its winding as plain wire (the
terminals stay merged, as before) and adds exactly one `warnings[]` entry
naming why, from the rule whose family the label names. A layout mixing both
families earns no diagnostic: a recognised `inductor3` is not second-guessed
by the `inductor2` rule. A marker with no `inductor*` label (on sg13g2, 27/0
is also an exclusion layer in both MiM capacitor flavours, `mimcap_exclude`
and `rfmimcap_exc`, so a bare marker is not an inductor claim) or no winding
metal under it (an isolated label) is silent -- which is also why a sky130
`inductor.drawing` or gf180mcu `IND_MK` shape of the PDK's own changes nothing.

**Not modelled.** No `w`/`s`/`d`/turns parameters are measured (so a
reference's `w=`/`s=`/`d=`/`nr_r=` are not compared) and nothing computes
inductance. The PDK's own model-bearing `L` card spelling (three nodes, or
four for `inductor3`) is not read back: write the reference as the `X` cards
above (see `klt lvs`'s "Custom device classes" section). IHP's `ind_exc` --
other device layers subtracted from the winding metal before the pin test --
is not transcribed. Upstream's `ind3_core` line tests `ind_lb_tm1` twice; the
winding touching all three restricted pins is what is implemented.

### Device-recognition-only layers (issue #619)

`ignored_layers` (see "JSON schema" below) only distinguishes "shape-bearing
layer this deck reads" from "shape-bearing layer this deck never reads at
all" — it cannot tell "read as a `metals`/`vias` connectivity level" from
"read only for a `bipolars`/`capacitors`/`mom_capacitors`/`resistors`/
`diodes` device-recognition role." That ambiguity let a real routing-connectivity gap
hide behind a clean-looking `ignored_layers` report: sky130's `met3.drawing`/
`met4.drawing` were already read as `capacitors[].bottom_plate` (see above)
well before they became `metals` connectivity levels, so a layout with two
nets joined only through a met3/met4 segment extracted as two disconnected
nets with `ignored_layers: []` — nothing in the response said why, because
met3/met4 genuinely were not "ignored."

`device_recognition_only_layers` (see "JSON schema" below) closes that gap:
it lists every shape-bearing layer the deck reads for device recognition
that is **not** also one of its `metals`/`vias` connectivity levels *and*
**not** one of the deck's own MOS-core layers (`active`/`poly`/`nwell`/
`contact`, plus optionals) — the "read but not merged" counterpart to
`ignored_layers`'s "never read at all." A layer can legitimately appear in
*neither* list (a `metals`/`vias` level that also happens to carry a
device-recognition role, e.g. sky130's met3/met4 after issue #619's `metals`
extension — see "MiM capacitor device recognition" above) — that dual role
is not itself a problem.

Unlike `ignored_layers`, a non-empty `device_recognition_only_layers` does
**not** append to `warnings[]`: a deck's own marker/mask geometry (a drawn
resistor's ID layer, a bipolar's marker, a MiM cap's top-plate mark) is
expected to be device-recognition-only by PDK design — it was never a
candidate connectivity level, so its presence is routine, not a
correctness gap. Warning on every occurrence would make `warnings[]` fire
on nearly any layout that uses one of these device classes, defeating the
signal-to-noise this field is meant to provide. The MOS-core exclusion
exists for the same low-noise reason: sky130's vertical-PNP bipolar reuses
the deck's own `nwell`/`diff` layers as its `base`/`emitter` (see "Bipolar
(BJT) device recognition" above), so without excluding MOS-core layers,
*any* ordinary PMOS/NMOS layout — with no bipolar device drawn at all —
would populate this field purely from that coincidental layer-number
overlap.

### Drawn resistors

Both decks additionally recognise **drawn precision-resistor device
classes** (issue #222, extended to cover each deck's other selectable
sheet-rho flavour by issue #299, and to make gf180mcu's shared-geometry
flavours caller-selectable via `--deck-option` by issue #595). A drawn
resistor is a deliberately-marked
segment of an ordinary conductor: the designer draws poly, then covers the
resistive part with the PDK's resistor-ID layer. Without this recognition
that segment extracts as a plain conductor — a **short** between the
resistor's two heads — so a resistor drawn at the wrong length or width
passes LVS silently.

| Deck | `devices[].class` | Models | Body | Marker | Also requires | Sheet resistance | Fixed head/end offset |
| ---- | ----------------- | ------ | ---- | ------ | ------------- | ---------------- | ----------------------- |
| `sky130`   | `res_generic_po` | `sky130_fd_pr__res_generic_po` | `poly.drawing` 66/20 | `poly.res` 66/13 | — | **48.2 Ω/□** | — |
| `sky130`   | `res_high_po` | `sky130_fd_pr__res_high_po_*` | `poly.drawing` 66/20 | `poly.res` 66/13 | `psdm` 94/20, `rpm` 86/20 | **324.827244 Ω/□** | **379.705147 Ω** |
| `sky130`   | `res_xhigh_po` | `sky130_fd_pr__res_xhigh_po_*` | `poly.drawing` 66/20 | `poly.res` 66/13 | `psdm` 94/20, `urpm` 79/20 | **2000 Ω/□** | — |
| `sky130`   | `res_generic_m1` | `sky130_fd_pr__res_generic_m1` (drawn Metal1 resistor, issue #1621) | `met1.drawing` 68/20 | `met1.res` 68/13 | — | **0.120 Ω/□** | — |
| `sky130`   | `res_generic_m2` | `sky130_fd_pr__res_generic_m2` | `met2.drawing` 69/20 | `met2.res` 69/13 | — | **0.120 Ω/□** | — |
| `sky130`   | `res_generic_m3` | `sky130_fd_pr__res_generic_m3` | `met3.drawing` 70/20 | `met3.res` 70/13 | — | **0.047 Ω/□** | — |
| `sky130`   | `res_generic_m4` | `sky130_fd_pr__res_generic_m4` | `met4.drawing` 71/20 | `met4.res` 71/13 | — | **0.047 Ω/□** | — |
| `sky130`   | `res_generic_m5` | `sky130_fd_pr__res_generic_m5` | `met5.drawing` 72/20 | `met5.res` 72/13 | — | **0.029 Ω/□** | — |
| `gf180mcu` | `ppolyf_u` | `gf180mcu_fd_pr__ppolyf_u` (P+ poly, unsalicided) | `Poly2` 30/0 | `RES_MK` 110/5 | `Pplus` 31/0, `SAB` 49/0 | **350 Ω/□** | — |
| `gf180mcu` | `npolyf_u` | `gf180mcu_fd_pr__npolyf_u` (N+ poly, unsalicided, issue #9403) | `Poly2` 30/0 | `RES_MK` 110/5 | `Nplus` 32/0, `SAB` 49/0; outside `Comp` 22/0, `Pplus` 31/0, `Resistor` 62/0 and `DNWELL` 12/0 | **310 Ω/□** | — |
| `gf180mcu` | `nplus_u` | `gf180mcu_fd_pr__nplus_u` (N+ diffusion, unsalicided, issue #9403) | `Comp` 22/0 | `RES_MK` 110/5 | `Nplus` 32/0, `SAB` 49/0; outside `Nwell` 21/0, `Dualgate` 55/0, `Resistor` 62/0, `Poly2` 30/0, `Pplus` 31/0 and `DNWELL` 12/0 | **60 Ω/□** | — |
| `gf180mcu` | `pplus_u` | `gf180mcu_fd_pr__pplus_u` (P+ diffusion in Nwell, unsalicided, issue #9403; `w` is the Nwell net) | `Comp` 22/0 | `RES_MK` 110/5 | `Pplus` 31/0, `SAB` 49/0, the whole body inside `Nwell` 21/0; outside `LVPWELL` 204/0, `Dualgate` 55/0, `Poly2` 30/0, `Nplus` 32/0, `Resistor` 62/0 and `DNWELL` 12/0 | **185 Ω/□** | — |
| `gf180mcu` | `ppolyf_u_1k`/`_2k`/`_3k` | `gf180mcu_fd_pr__ppolyf_u_{1k,2k,3k}` (`POLY_RES` default `1k`, caller-selectable via `--deck-option poly_res=`) | `Poly2` 30/0 | `RES_MK` 110/5 | `SAB` 49/0, `Resistor` 62/0; wholly outside `Dualgate` 55/0 and `DNWELL` 12/0 (touching the well edge counts as outside) | **1000/2000/3000 Ω/□** | — |
| `gf180mcu` | `ppolyf_u_1k_6p0`/`_2k_6p0`/`_3k_6p0` | `gf180mcu_fd_pr__ppolyf_u_{1k,2k,3k}_6p0` (6.0 V area, issue #8351; same `poly_res` selection) | `Poly2` 30/0 | `RES_MK` 110/5 | `SAB` 49/0, `Resistor` 62/0, `Dualgate` 55/0; wholly outside `DNWELL` 12/0 | **1000/2000/3000 Ω/□** | — |
| `gf180mcu` | `ppolyf_u_1k_dw`/`_2k_dw`/`_3k_dw` | runset class `ppolyf_u_{1k,2k,3k}_dw` (inside DNWELL, issue #8355; same `poly_res` selection; `w` is the DNWELL net) | `Poly2` 30/0 | `RES_MK` 110/5 | `Resistor` 62/0 (**no** `SAB`), wholly inside `DNWELL` 12/0, outside `Dualgate` 55/0 | **1000/2000/3000 Ω/□** | — |
| `gf180mcu` | `ppolyf_u_1k_6p0_dw`/`_2k_6p0_dw`/`_3k_6p0_dw` | runset class `ppolyf_u_{1k,2k,3k}_6p0_dw` (Dualgate inside DNWELL, issue #8355; `w` is the DNWELL net) | `Poly2` 30/0 | `RES_MK` 110/5 | `Resistor` 62/0, `Dualgate` 55/0 (**no** `SAB`), wholly inside `DNWELL` 12/0 | **1000/2000/3000 Ω/□** | — |
| `gf180mcu` | `rm1` | `gf180mcu_fd_pr__rm1` (drawn Metal1 resistor, issue #1640) | `Metal1` 34/0 | `metal1_res` 110/11 | — | **0.09 Ω/□** | — |
| `gf180mcu` | `rm2` | `gf180mcu_fd_pr__rm2` | `Metal2` 36/0 | `metal2_res` 110/12 | — | **0.09 Ω/□** | — |
| `gf180mcu` | `rm3` | `gf180mcu_fd_pr__rm3` | `Metal3` 42/0 | `metal3_res` 110/13 | — | **0.09 Ω/□** | — |
| `gf180mcu` | `rm4` | `gf180mcu_fd_pr__rm4` (drawn Metal4 resistor, issue #8354; 5LM/6LM class, see the stack note below the table) | `Metal4` 46/0 | `metal4_res` 110/14 | — | **0.09 Ω/□** | — |
| `gf180mcu` | `efuse` | `gf180mcu_fd_pr__efuse` (eFuse, issue #4312; link `Poly2 & plfuse` inside `efuse_mk`, anode = `Poly2 & lvs_source` 100/8, cathode = the rest of that shape; `A` is always the anode net and `B` the cathode net, whatever the orientation; `klt lvs` leaves `R` out of the compare by default, as the PDK does) | `Poly2` 30/0 | `plfuse` 125/5 | `efuse_mk` 80/5 (scope) | **28.5714 Ω/□** | — |
| `gf180mcu` | `tm6k`/`tm9k`/`tm11k`/`tm30k` | `gf180mcu_fd_pr__tm{6k,9k,11k,30k}` (top-metal thickness flavour, `METAL_TOP` default `9K`, caller-selectable via `--deck-option metal_top=`) | `Metal5` 81/0 (this curated deck's own top-of-stack — see `decks/gf180mcu.py`'s module docstring for the 6LM/`MetalTop` approximation this makes) | `metal5_res` 110/15 | — | **0.06/0.04/0.04/0.0095 Ω/□** | — |

sg13g2's poly resistors `rsil`/`rppd`/`rhigh` are not
drawn as a marked segment of a poly bar: IHP's own `SG13_dev` PCells draw
`PolyRes` (128/0) as the **whole resistive body** and `GatPoly` (5/0) only
as the two contact heads, which *abut* the body with zero overlap area
(issue #2679; sg13cmos5l's identical, symlinked-PCell resistors follow
suit, issue #3094). Their deck entries therefore declare
`ResistorDevice.topology="abutting_heads"`: the recognised segment is the
`PolyRes` region narrowed by each flavour's `requires`/`excludes` masks
(upstream `res_derivations.lvs`'s `polyres_mk` core), kept only where it
touches `GatPoly` in **two separate head regions**. `L`/`W` (and so
`r_ohm`, including each flavour's end-term and width corrections) are
measured from that `PolyRes` body, and the two heads are the device's
terminals — KLayout's native resistor extractor attaches each directly
across its shared edge with the body, so no upstream-style 5 nm port
growth is applied. A body with one head missing, or separated from a head
by any gap, is not a resistor (no device, rather than a guessed one); a
continuous `GatPoly` bar with `PolyRes` over its middle still extracts the
same device. Every other resistor class keeps the default
`topology="overlap"` (`body & marker`) unchanged; `klt deck devices`
reports each resistor class's `topology`.

gf180mcu's poly entries (`ppolyf_u`, `ppolyf_u_1k`/`_2k`/`_3k`, and
`npolyf_u` since issue #9403) declare
`ResistorDevice.terminal_enclosure_um=0.22` (issue #5889): the DRM's own
SB.10 (`poly2.enclosing.sab.1`) *mandates* that Poly2 extend >= 220 nm
beyond every SAB edge, so a DRC-clean drawing necessarily surrounds the
recognised body with an unmarked 220 nm Poly2 band on every side. The two
diffusion entries `nplus_u`/`pplus_u` declare it for the same reason: SB.7
(`sab.rb`, "COMP extension beyond related salicide block") mandates the same
220 nm of Comp around SAB. That
band wraps the body and touches it along its whole perimeter, so "the rest
of the conductor" would merge both contacted leads into ONE terminal
component and the resistor would silently vanish from the extracted
netlist ("Expected two polygons on contacts interacting with one resistor
shape") while `klt drc` reports the layout clean -- before #5889 a
DRC-clean and an LVS-extractable poly resistor were mutually exclusive.
With the field set, the terminal region is narrowed to the Poly2 lying
within 220 nm of Poly2 drawn *beyond* the mandated band -- each lead plus
its channel through the band -- and the band's side flanks are severed
from the terminal conductor's connectivity, so each lead is its own
terminal on its own net (and the severed flanks become isolated, floating
salicided poly). A drawing with no band at all (exact-body markers, SB.10
violated -- the fixture style every pre-#5889 test uses) extracts
bit-for-bit as before; a drawing whose halo is itself part of a conductor
path around the body (e.g. a poly bar uniformly wider than the dilated
body) is genuinely shorted through its own conductor and still forms no
device. `tests/test_extract_gf180mcu_sab_resistor.py` covers the
compliant, exact-body, wide-lead and shared-halo (two SAB bodies at SB.2's
0.42 µm minimum, in series through the gap) cases.

#### Folded (serpentine) bodies (issue #9428)

KLayout's resistor extractor values every recognised body as a straight
bar: `L` is half the non-port edge length (`area / W` for a constant-width
body) and `R = L / W * sheet_rho`. A folded (serpentine) body therefore
reads as one long bar, although the PDK model counts every bend separately,
so a body drawn in the PCell's folded convention could not match its own
schematic card.

For a class that declares a bend model (`ResistorDevice.bend_kappa`; the
sg13g2 and sg13cmos5l poly resistors `rsil`/`rppd`/`rhigh`), a body with
corners is measured the way IHP-Open-PDK's own LVS runset measures it
(`custom_extractor.lvs`, `calc_res_params`):

| `params` key  | meaning                                                              |
| ------------- | -------------------------------------------------------------------- |
| `b`           | bends: corner points of the body not touching a terminal, divided by 4 |
| `ps_um`       | the body's smallest notch (the gap between two runs)                 |
| `run_l_um`    | the vendor runset's `l`: the shortest port-adjacent edge, plus `w`    |

and the device is valued through the PDK's closed form
`L = (b + 1) * l + (2 / kappa * weff + ps) * b`. `R` is re-derived from that
`L`, so the class's own end-term and width-offset corrections finish it
(`width_offset_um` stays in the body-width denominator on both decks);
`l_um` is that model-effective length -- what a straight-bodied schematic
card of the same model value carries -- while `area_um2` / `perimeter_um`
stay the drawn geometry. A straight body reports none of the three keys and
is unchanged bit-for-bit.

**Which width the bend term uses (issue #11970).** `weff` follows the
ngspice compact model at the PDK revision each deck is pinned to, because
the vendor changed that model between revisions:

| deck         | PDK pin          | `weff` in the bend term                                                           |
| ------------ | ---------------- | --------------------------------------------------------------------------------- |
| `sg13g2`     | release `v0.3.0` | `W + width_offset_um` (`rsil` +0.01, `rppd` +0.006, `rhigh` -0.04 µm)             |
| `sg13cmos5l` | `d2cc0355`       | `W`, as drawn                                                                     |

The vendor's own sources do not all agree at the later pin:

| source (bend-term width)                    | `v0.3.0`          | `d2cc0355`                                                                                            |
| ------------------------------------------- | ----------------- | ----------------------------------------------------------------------------------------------------- |
| ngspice `resistors_mod.lib`, `rhigh`/`rppd` | `w + offset`      | `w + dw_*_par`: `w` in `res_typ`/`res_stat`; the width offset is applied separately, as `r3_cmc` `xw` |
| ngspice `.subckt rsil`                      | `w + offset`      | no bend term (`leff = l`)                                                                             |
| xschem `*.sym` `value=`                     | `w + offset`      | `w + offset` (`rsil.sym` has no bend term)                                                            |
| PyCell `CbResCalc`                          | `w + lwd`         | `w + lwd`                                                                                             |
| LVS runset `custom_extractor.lvs`           | computes no `leff` | computes no `leff`                                                                                   |

The two conventions differ by `2 / kappa * width_offset_um` per bend:
`rsil` 0.0108 µm, `rppd` 0.0065 µm, `rhigh` -0.0432 µm. For a 1 µm wide,
roughly 1000 µm `rhigh` that is 1.77 µm (0.18 % of `L`) at 41 bends and
2.38 µm (0.24 %) at 55 bends, enough to fail an
`options.parameter_tolerance` below about `2e-3`. Expect that difference
when the models you simulate are not at the deck's pin:

- `sg13g2` against IHP-Open-PDK `v.0.4.0` or later models, which use the
  drawn `w`: a folded `rhigh` reads `L` short by 0.0432 µm per bend.
- `sg13cmos5l` with its model files symlinked into a `v0.3.0` `ihp-sg13g2`
  sibling (the layout `scripts/fetch-ihp-sg13cmos5l.sh` produces): a folded
  `rhigh` reads `L` long by the same amount.

The extractor values the typical corner. The `dw_*_par` shifts of the
`res_bcs`/`res_wcs` sections are not reflected. This convention concerns
`L` only: the `v0.3.0` model also applies the offset to the body width twice
(`W=weff` plus `xw`), so its simulated resistance differs from `r_ohm`,
which follows the symbol's formula, for straight and folded bodies alike.

A folded `rsil` on `sg13cmos5l` is still valued with its bends, although
that PDK's `.subckt rsil` has `leff = l`. The extracted card carries `L` and
no `b`, and the model takes `l` as given, so a model-effective `L` is the
only way the bends reach simulation. A schematic `rsil` instance on that PDK
has no `b` and cannot express the fold.

A class that declares no bend model keeps the straight-bar `l_um`, and each
of its devices with corners is listed in `resistor_bend_approximations`, so
the approximation cannot be mistaken for the model's value.

In `klt lvs`, `b`/`ps` take part in the compare only when the reference card
states them (`b=31 ps=0.54U` on the `R` or `X` card, the vendor runset's own
spelling; `ps` SI-scaled like `L`/`W`). A card that states neither is
compared on `R`/`L`/`W` alone, and `options.compare_parameters` naming the
class still narrows the compare to the parameters it lists.

#### Drawn resistors inside an isolation well

gf180mcu's high-sheet-rho poly bodies (issue #8355) are judged **whole**
against `DNWELL` (12/0) before the poly is cut into heads
(`ResistorDevice.well`, a `ResistorWell`). This follows the foundry runset
with `consider_dn_dw_features=true`:

| Body vs. `DNWELL` | Extracted resistor | `w` terminal |
| ----------------- | ------------------ | ------------ |
| No overlap, or touching the well edge | `ppolyf_u_<n>k` / `ppolyf_u_<n>k_6p0` | substrate (`substrate_net`) |
| Wholly inside | `ppolyf_u_<n>k_dw` / `ppolyf_u_<n>k_6p0_dw` | the DNWELL net |
| Crossing the well edge | none | — |

- **Pins.** `a`/`b` are the two contacted poly heads. They stay separate
  from the well unless routing joins them. `w` is the drawn DNWELL
  conductor. It is not the per-island substrate identity that
  `substrate_isolation` gives NMOS bodies. A contacted n-tap names the net.
  The tap is `Comp` 22/0 AND `Nplus` 32/0 inside `DNWELL`, minus `LVPWELL`
  204/0 and `RES_MK` 110/5, as in the runset's `ntap_dw`. A tap shape that
  touches `Poly2` 30/0 is dropped: N+ a gate crosses is a MOS
  source/channel/drain, not a tap, so a transistor in the well never shorts
  through it. A tap under `Nwell` 21/0 still counts. Two DNWELL islands give two `w` nets; a DNWELL
  bridge merges them. Without a tap, `w` is an anonymous net of its own.
  The same DNWELL also joins the LDPMOS body (issues #4570, #8896), so one
  physical well is one net even when no `_dw` resistor is present. The well
  conductor and tap are set up only when a `_dw` body or an LDPMOS body on
  `DNWELL` is extracted; a layout with neither keeps its nets.
- **No SAB inside the well.** The runset's `ppolyf_u[_6p0]_dw_h` has no
  `.and(sab)`, so the `_dw` classes do not require `SAB` 49/0. The
  outside-well classes still do.
- **Crossing bodies.** Upstream's two one-head fragments extract nothing.
  Here no class claims the body, so it stays ordinary poly. The
  unclaimed-marker warning (`... claimed by no declared resistor class ...`)
  names it. Before #8355 such a body extracted as a shortened substrate
  resistor (750 or 500 Ω for a 1,000 Ω body).
- **Runset default.** Without `consider_dn_dw_features` (default `false`),
  the foundry runset reports the same inside-well bodies under the base
  names (`ppolyf_u_<n>k`, `ppolyf_u_<n>k_6p0`), still with `W => dnwell`.
  This deck always uses the `_dw` names.
- **Models.** `sm141064.ngspice` at open_pdks `f6eeac7` declares none of the
  six `_dw` names. `--pdk` therefore binds no subcircuit for them. They keep
  the unbound three-terminal card (`X$2 RC RD W1 ppolyf_u_1k_dw r=1000 L=4U
  W=4U`), while `--pdk` rewrites a bound `ppolyf_u_1k` to `r_length`/`r_width`.
  See "SPICE model binding". `klt lvs` still accepts the names in a
  `subckt-call` reference (see `docs/cli/lvs.md`).
- **Still unsupported.** The 350 Ω/□ `ppolyf_u` keeps its plain `DNWELL`
  exclusion: no `ppolyf_u_dw`, and a crossing body is still truncated. The
  salicided `*_s` families and the diffusion `_dw` variants are not modelled
  (the plain `npolyf_u`/`nplus_u`/`pplus_u` are, issue #9403), and neither is
  the `v5_xtor` exclusion.

A Kelvin tap pair — separate force and sense Metal1 islands, each with its
own contacts, on one `ppolyf_u` head — extracts as **one** end net by
design (both labels land on the same terminal of the two-terminal device),
so `klt lvs` cannot see a force–sense metal strap; verify that property
with the two-stack `klt components` recipe in
[`docs/cli/components.md` → "Kelvin-tap verification (force vs. sense)"](components.md#kelvin-tap-verification-force-vs-sense)
(issue #8335).

sky130's `res_generic_m1`..`res_generic_m5` (issue #1621) have no `.subckt`
in the real sky130 device library — only a bare `.model
sky130_fd_pr__res_generic_mN r ...` card — so `--pdk` never turns them into a
guessed `X` subcircuit call. They keep the plain `R`-card form, and under
`--pdk` the card's model token is that `.model` name (issue #10380) and its
`L=`/`W=` are bare micrometres (issue #10429):
`R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6 W=1`, which the PDK's own
`sky130.lib.spice` corner sections resolve. The explicit value fixes the
nominal resistance, so those corners do not move it. Without `--pdk` the
token is the bare class name and the geometry keeps its unit suffix
(`res_generic_m1 L=6U W=1U`), as before; see "SPICE model
binding" below and the "no gen generator yet" note under "Resistor
flavours beyond what's wired". gf180mcu's `rm1`..`rm4`/`tm6k`/`tm9k`/
`tm11k`/`tm30k` (issues #1640, #8354) are the opposite case: all eight **do**
have a real two-terminal `.subckt` in the vendored `sm141064.ngspice` device
library, so `--pdk` binds each to a genuine `X` subcircuit call, the same as
`ppolyf_u`/`ppolyf_u_1k` above — see "SPICE model binding" below.

**gf180mcu `rm4` depends on the metal stack; this deck models 5LM.** The
curated `gf180mcu` deck models the 5LM stack: Metal5 is its top metal (the
`tm*` row above), and Metal4 is an ordinary routing level. So a Metal4 strip
under `metal4_res` (110/14) is always extracted as `rm4` at 0.09 Ω/□, with no
stack option. The PDK's own runset (`res_extraction.lvs` at open_pdks
`f6eeac7d`) agrees on 5LM and 6LM, but on **4LM** Metal4 *is* the top metal,
and the same strip is a top-metal `tm*` device. Measured on one 6 µm × 1 µm
marked Metal4 strip with `metal_top=11K` (issue #8354):

| Same GDS | This deck | Native 4LM | Native 5LM | Native 6LM |
| --- | --- | --- | --- | --- |
| Marked Metal4 | `rm4`, 0.54 Ω | `tm11k`, 0.24 Ω | `rm4`, 0.54 Ω | `rm4`, 0.54 Ω |

The 4LM result is **not reproduced**: a 4LM design gets `rm4` at 0.54 Ω here
where the foundry reports `tm11k` at 0.24 Ω, so compare such a design with
`--engine klayout-runset`, or against a reference that uses `rm4`. Marked
Metal5 (110/15) on a 6LM stack was not measured, and this deck still reports
it as `tm*` only. The `metal_top` option selects among the Metal5 `tm*`
flavours only, and does not change the `rm4` result. A marked Metal4 strip
next to a MiM capacitor (whose bottom plate is also Metal4) extracts as one
`rm4` and one cap. The deck still does not subtract `metal4_res` from the
cap's bottom plate, so a marker drawn *over* a bottom plate is not modelled.

KLayout computes `R = L / W * sheet_rho` from the recognised segment's own
geometry, corrected by `klt extract` itself (issue #518) to
`R = L / W * sheet_rho + fixed_offset_ohm` once KLayout's own
already-computed `L`/`W` device parameters are read back — so the two
coefficients together *are* the accuracy of the extracted value, the
resistor analogue of a MiM capacitor's area/perimeter pair (issue #512).
The sheet-resistance figures are transcribed from that PDK's **own official
KLayout LVS deck** and cross-checked against a second independent source
(open_pdks' magic technology file) in the same PDK install; sky130's
`res_high_po` additionally carries a **fixed head/end-effect offset**,
because its real PDK **simulation model**
(`sky130_fd_pr__res_high_po`'s SPICE `.subckt`) composes a length-scaling
`rbody` term with a fixed-length `rhead` contact term the official LVS
deck's own single-term restatement drops — measured via ngspice against
that model, not transcribed from the LVS deck.

For `res_high_po` the full formula is `R = L / W * 324.827244 + 370.614275 / W
+ 9.090872` (ohm, `L`/`W` in µm), via `ResistorDevice.end_term_ohm_um` and
`fixed_offset_ohm` (issue #3049). The two terms sum to the original constant
379.705147 Ω at `W = 1 µm`, where the model was first measured, so every
`W = 1 µm` value is unchanged. `r_ohm` is **not** bit-identical to the PDK
ngspice model (`sky130_fd_pr__res_high_po`, `tt`, 27 °C) at other widths: the
model's head term scales as roughly `1 / (W + 0.155)`, which these two fields
cannot represent exactly. Verified against ngspice at `W` = 0.35 / 0.69 /
1.41 / 2.85 / 5.73 µm and `L` = 1 / 5 / 10 / 35 µm, the extracted-vs-model
residual is (`L` = 1 / 5 / 10 / 35 µm): 0.69 µm +2.0 / +0.7 / +0.4 / +0.1 %,
1.41 µm −1.2 / −0.4 / −0.2 / −0.04 %, 2.85 µm −1.6 / −0.5 / −0.3 / −0.04 %,
5.73 µm +0.8 / +0.4 / +0.2 / +0.1 %. 0.35 µm, where the model switches to a
different effective-width regime, is **not** fit well: +1.9 / −3.9 / −5.2 /
−6.3 %. Reconcile layout-extracted and schematic ohms with these numbers in
mind; the measured grid is in `src/klayout_tools/decks/sky130.py`. See the per-deck module
docstrings (`src/klayout_tools/decks/sky130.py`, `.../gf180mcu.py`) for the
exact source lines/files, the derivation each is transcribed from, and
every approximation taken relative to it. A deck entry that leaves
`fixed_offset_ohm` at its `0.0` default (every row above except
`res_high_po`) reports `r_ohm` exactly as `L / W * sheet_rho` — the
pre-#518 formula, bit-for-bit.

As with the MiM capacitor's perimeter term, the correction is applied to the
extracted device itself (issue #521): the `R` card in the written `.spice`
netlist and the netlist `klt lvs` compares both carry the corrected
resistance, not just `devices[].params.r_ohm`. (`klt lvs`'s
`options.combine_devices` is the one exception: when set, it defers this
correction until after combining series-connected primitives, so a folded
logical device gets the fixed offset once rather than once per primitive —
see `docs/cli/lvs.md`'s `options.combine_devices` entry, issue #559. `klt
extract` itself — no combine step involved — applies the correction unless
`--defer-resistor-fixed-offset` asks it not to; see "Deferring the fixed
resistor offset" below.)

The written `R` card also carries the same `L`/`W` geometry
`devices[].params.l_um`/`w_um` reports, as an ` L=...U W=...U` suffix
(issue #1927 — matching the MOS path's own `M` card, which KLayout's
default writer already suffixes this way): `R$1 A B 289.2 res_generic_po
L=6U W=1U`. Before this, the plain `R` card carried only the resistance
value, dropping the geometry the very same run's own JSON report measured —
a pre-extracted `layout.netlist` (the documented two-step `klt extract` ->
`klt lvs` flow) then read back with `l_um=0`/`w_um=0`, disagreeing with the
`layout.file` inline-extraction flow on the identical layout. Scoped to a
*named* (deck-declared) resistor class only: `--parasitics`' own injected
`R`/`C` elements stay bare, value-only cards with no `L=`/`W=` (they never
measure a real length/width in the first place — see "Verified compatible
with `klt sim`'s netlist convention" above).

Three consequences worth knowing:

- **Unmarked conductor is never reclassified.** A resistor-*shaped* poly bar
  with no resistor-ID layer over it stays ordinary routing, and a marked
  segment over diffusion stays a transistor gate (both decks exclude their
  own active/COMP layer from the resistor body, mirroring the PDKs' own LVS
  derivations).
- **A resistor flavour these curated decks do not model is left as a short,
  not extracted with the wrong value.** sky130's `rpm`/`urpm` precision
  implant masks each select their *own* wired device class above (so a
  segment marked with one is never mistaken for the other, nor for the
  48.2 Ω/□ generic flavour); gf180mcu's `Resistor` 62/0 high-sheet-rho mark
  selects one of `ppolyf_u_1k`/`_2k`/`_3k` — all three share *identical*
  drawn geometry, disambiguated only by the upstream PDK's build-time
  `POLY_RES` option, which `--deck-option poly_res=<value>` now lets a
  caller select explicitly (issue #595; `1k`, the PDK's own default, when
  the flag is omitted) — see "Selecting a shared-geometry resistor flavour"
  below. gf180mcu's `SAB` is *required* on both `ppolyf_u` entries (without
  it the real device is the ~48× lower-resistance salicided `ppolyf_s`). A
  wrong resistance passing LVS with high confidence is worse than a
  known-unmodelled short.
- **A "deck-coverage gap" warns differently from unmarked geometry.** A
  segment that carries a resistor-marker layer this deck knows about, but
  whose `requires`/`excludes` conditions it does not satisfy (e.g. a
  gf180mcu poly segment marked `RES_MK` without the `Pplus`/`SAB` combination
  either wired flavour above needs), still extracts as an unintended short
  — but is flagged by a **different** `warnings[]` string than fully
  unmarked geometry; see "Known limitation: unmodelled device geometry"
  below.

#### Deferring the fixed resistor offset (`--defer-resistor-fixed-offset`, issue #588)

The `fixed_offset_ohm` term is a **per-logical-device** head/end effect, not a
per-square one: a resistor drawn as N series-connected primitives has one pair
of heads, not N. `klt extract` cannot know which drawn primitives a downstream
consumer will fold together, so by default it applies the correction where it
can see it — once per drawn primitive, at extraction time.

`klt lvs`'s `options.combine_devices: true` is the consumer that *does* know:
it folds the series chain and must add the offset exactly once afterwards. For
the **inline** shape (`layout.file` + `layout.deck`) it handles both halves
itself — it extracts with the correction deferred internally and re-applies it
post-combine. For the **pre-extracted** shape (`layout.netlist` +
`layout.deck` + `combine_devices: true`, issue #585) it can only do the second
half; the netlist it is handed must already have been written with the
correction deferred, or the two additions double-count (the per-primitive
offsets are summed by the fold and cannot be un-summed afterwards).

`--defer-resistor-fixed-offset` is the extraction-time half of that contract,
for a flow that drives `klt` as a subprocess and never imports the package (it
is exactly `run_extract(..., apply_resistor_fixed_offset=False)`):

```sh
# Write a body-R-only netlist for klt lvs's post-combine correction.
klt extract ladder.gds --deck sky130 --defer-resistor-fixed-offset -o ladder.spice

# ... then compare it with the correction applied once per folded device:
#   {"layout": {"netlist": "ladder.spice", "deck": "sky130", "top": "RES"},
#    "reference": {...}, "options": {"combine_devices": true}}
klt lvs request.json --format json
```

Rules of thumb:

- Pair `--defer-resistor-fixed-offset` with `combine_devices: true` **and** a
  `layout.deck`. Deferring without a `layout.deck` (the bare
  `{"netlist": ..., "top": ...}` shape, which attempts no correction at all)
  leaves the offset missing entirely.
- Do **not** defer for any other consumer. A netlist headed for `klt sim`, or
  for `klt lvs` without `combine_devices`, wants the corrected `R` — that is
  the default, so simply omit the flag.
- The flag changes only `R` on `fixed_offset_ohm`-opted-in resistor classes
  (today: sky130's `res_high_po`). Every other device, net, pin, and warning
  in the report — and every byte of the written netlist outside those `R`
  values — is identical either way; on a layout with no such resistors, the
  two outputs are byte-for-byte equal.

#### Selecting a shared-geometry resistor flavour (`--deck-option`, issue #595)

Some drawn-resistor families have two or more sheet-rho **flavours that share
identical recognition geometry** — the same body/marker/`requires`/`excludes`
region — disambiguated only by a build-time variable in the *official* PDK
LVS deck this tool's deck is transcribed from, not by any drawn layer. There
is nothing a curated deck could key off to tell them apart on its own, so it
recognises exactly one flavour by default (the PDK's own default) and leaves
the others unmodelled — a design actually built against a different flavour
of that same geometry previously had **no way to select it**: its resistor
still extracted, but as the wrong device (a 2x/3x-off resistance), or (if the
default entry were narrowed away for any reason) as an unmodelled short.

`--deck-option <key>=<value>` (repeatable) picks the flavour explicitly for
this run. gf180mcu has two resistor cases: `poly_res`, the curated-deck
counterpart of the upstream `POLY_RES` deck variable cited in
`decks/gf180mcu.py`'s own `ppolyf_u_1k` provenance note, and `metal_top`
(issue #1640), the counterpart of the upstream `METAL_TOP` deck variable
cited in the same module's `tm9k` provenance note (a third,
capacitor-shaped case, `mim_cap`, is documented separately below):

| Deck | Key | Values | Selects |
| ---- | --- | ------ | ------- |
| `gf180mcu` | `poly_res` | `1k` (default), `2k`, `3k` | Which of `ppolyf_u_1k`/`ppolyf_u_2k`/`ppolyf_u_3k` (1000/2000/3000 Ω/□) a `Resistor` (62/0)-marked poly segment extracts as. |
| `gf180mcu` | `metal_top` | `6K`, `9K` (default), `11K`, `30K` | Which of `tm6k`/`tm9k`/`tm11k`/`tm30k` (0.06/0.04/0.04/0.0095 Ω/□) a `metal5_res`-marked Metal5 segment extracts as. |

```sh
# A design drawn against gf180mcu's 2000-ohm/sq POLY_RES='2k' flavour:
klt extract cell.gds --deck gf180mcu --deck-option poly_res=2k -o cell.spice --format json

# A design drawn against gf180mcu's 30k-ohm/sq METAL_TOP='30K' top-metal flavour:
klt extract cell.gds --deck gf180mcu --deck-option metal_top=30K -o cell.spice --format json
```

Rules of thumb:

- Selecting the flavour that already matches the deck's default (`poly_res=1k`
  today) is byte-for-byte identical to omitting `--deck-option` entirely,
  including `provenance.deck.options_hash` — only
  `provenance.deck.options_explicit` records the difference between pinning
  that value and defaulting to it (see below).
- An unrecognised key (one no resistor entry in this deck declares) or an
  unrecognised value (not one of the entry's declared flavours) is an
  application error (exit 1), never a silently-kept default and never a
  guessed resistance — the same "known-unmodelled short beats a silently
  wrong value" discipline the deck's own `requires`/`excludes` narrowing
  already applies.
- The **fully resolved** mapping is recorded as `provenance.deck.options` in
  the JSON response — every option key this deck declares, including the ones
  the deck resolved by default because `--deck-option` never named them
  (issue #2394), alongside `provenance.deck.options_explicit` (which values
  the caller pinned) and `provenance.deck.options_hash` (a digest over the
  resolved values, for option-for-option comparison of two records). So a
  record pins exactly which flavour a run resolved — not only which one it
  was *told* to — alongside the deck's own `content_hash`. All three are
  omitted entirely for a deck that declares no selectable option at all (e.g.
  sky130). Full field documentation:
  [`docs/json-contract.md`](../json-contract.md)'s "Shared `provenance`
  block".

  ```console
  $ klt extract cell.gds --deck gf180mcu -o cell.spice --format json | jq .provenance.deck.options
  { "metal_top": "9K", "mim_cap": "cap_mim_2f0_m4m5_noshield", "poly_res": "1k" }
  ```

  Before #2394 this echoed caller-passed keys only, so a run that silently
  took the `1k` default carried no `options` key at all and was
  provenance-identical to a run against a deck with no selectable options —
  the recorded device class and resistance were *one option's* answer with
  nothing in the record saying so.
- This changes only *which* device class/sheet-rho a matched resistor segment
  is reported as — never *whether* a segment is recognised, and never how
  many devices a drawn segment produces (still exactly one, whichever flavour
  is selected).
- Combining `--deck-option` with `--pdk` binds the *selected* flavour's own
  simulation subcircuit (`X … ppolyf_u_2k r_length=… r_width=…`), not the
  default one and not a bare `R` card — every value the key accepts has a
  curated model-binding entry. See "SPICE model binding" below.
- `klt lvs` accepts the same override as `request.layout.deck_options` (issue
  #600) — the JSON-request-document counterpart of this flag, since `klt lvs`
  takes a request document rather than per-flag CLI args. A 2k/3k design's
  layout-side extraction is resolved with the matching flavour instead of
  silently falling back to the deck's default. See
  [`docs/cli/lvs.md`](lvs.md)'s `layout.deck_options` field.

#### Selecting a shared-geometry MiM capacitor density flavour (`--deck-option`, issue #1151)

gf180mcu's MiM cap has the same "one drawn geometry, several PDK-offered
electrical variants" shape as the resistor flavours above, one level up in
consequence: the 1.0/1.5/2.0 fF/µm² density options share **byte-identical
drawn mask geometry** on the same `Metal4`/`FuseTop`/`Metal5` stack (see "MiM
capacitor device recognition" above), disambiguated only by the upstream PDK
LVS deck's build-time `MIM_CAP` variable, not by any drawn layer. Before this
option existed, a design drawn against the 1.0/1.5 fF/µm² options had no way
to select it: the cap still extracted as `cap_mim_2f0_m4m5_noshield`
regardless, and — because the density options' `Via4` top-plate-via geometry
is DRM-legal for all three, not just the recognized one — a correctly-drawn
1.0/1.5 fF/µm² cap's top-plate via is silently read by the deck's generic
per-layer connectivity loop as an ordinary routing via, **shorting the
bottom-plate and top-plate nets together** in the extracted netlist with no
diagnostic — the top-plate-via/`vias[]`-overlap exclusion issue #364 gives
the *recognized* density (see "MiM capacitor device recognition" above)
never fired for a density this deck could not yet recognize as a capacitor
at all.

| Deck | Key | Values | Selects |
| ---- | --- | ------ | ------- |
| `gf180mcu` | `mim_cap` | `cap_mim_1f0_m4m5_noshield`, `cap_mim_1f5_m4m5_noshield`, `cap_mim_2f0_m4m5_noshield` (default) | Which of the three densities (1.0/1.5/2.0 fF/µm² area, plus the matching perimeter/fringe coefficient) a marked `FuseTop`-over-`Metal4` MiM cap extracts as. |
| `gf180mcu` | `mim_option` | `B` (default), `A` | Which MIM process option's geometry is recognised: `B` is `FuseTop` over `Metal4` (`Via4`/`Metal5` top-plate strap); `A` is `FuseTop` over `Metal2` (`Via2`/`Metal3` top-plate strap), reported as `cap_mim_{1f0,1f5,2f0}_m2m3_noshield`. Under `A`, `mim_cap` takes the `..._m2m3_noshield` names; a `..._m4m5_noshield` value is an error. |

```sh
# A design drawn against gf180mcu's 1.0 fF/um^2 MIM_CAP='1' flavour:
klt extract cell.gds --deck gf180mcu --deck-option mim_cap=cap_mim_1f0_m4m5_noshield -o cell.spice --format json
```

`mim_option` (issue #2920) mirrors the PDK runset's own `MIM_OPTION` switch
(`run_drc.py --variant`: A and F use option A; B, C, D, E use option B):

```sh
klt extract cell.gds --deck gf180mcu --deck-option mim_option=A -o cell.spice --format json
```

- Omitting it is option `B`, byte-for-byte today's output; `mim_option` appears
  in `provenance.deck.options` only when `A` is selected.
- Top-plate vias inside `FuseTop` connect the top plate to the strap metal
  only (the runset's `via2_n_cap`/`via2_cap` split); vias outside `FuseTop`
  remain ordinary routing.
- Verified against the PDK pcell and runset (issue #3440, gf180mcuA @
  `c6d73a35f524070e85faff4a6a9eef49553ebc2b`; `gf180mcuF` not installed on the
  verifying host, so A only): the `draw_cap_mim.py` `MIM-A` cap (10x10 um,
  `MIM_L_MK` a thin edge strip) extracts to one `cap_mim_2f0_m2m3_noshield`,
  `area=100`/`perimeter=40`, two distinct plate nets -- the same device, nets
  and `A=100P P=40U` as `gf180mcu.lvs` with `mim_option=A`. A `FuseTop` under
  `efuse_mk` is excluded by both. `CAP_MK`/`MIM_L_MK` select the whole
  `FuseTop` polygon (the runset's `.interacting`), they do not clip it. The
  extracted `C` card uses the deck's nominal area+perimeter value (about
  208 fF here) while the runset reports its nominal `2e-13`; that pre-existing
  difference is untouched.
- If a layout draws an option-A cap but the run uses `B` (or vice versa),
  nothing would claim the cap and its top-plate vias would short the plates, so
  a `warnings[]` entry names the `--deck-option mim_option=<X>` to re-run with.
  It is only emitted for geometry no active entry recognises.

Rules of thumb:

- Unlike `poly_res`'s short `1k`/`2k`/`3k` spelling, `mim_cap`'s values are
  the PDK's own full LVS device-class names (there is no equally short
  upstream token for a density option to mirror) — `cap_mim_1f0_m4m5_noshield`,
  `cap_mim_1f5_m4m5_noshield`, `cap_mim_2f0_m4m5_noshield`.
- Selecting the flavour that already matches the deck's default
  (`mim_cap=cap_mim_2f0_m4m5_noshield` today) is byte-for-byte identical to
  omitting `--deck-option` entirely, including
  `provenance.deck.options_hash` — only `provenance.deck.options_explicit`
  records the difference between pinning that value and defaulting to it.
- An unrecognised key or an unrecognised value is an application error (exit
  1), never a silently-kept default and never a guessed capacitance — the
  same discipline `poly_res` above already applies. A `deck_options` mapping
  that names both `poly_res` and `mim_cap` together resolves both
  independently in the same call.
- The fully resolved mapping is recorded as `provenance.deck.options` (with
  `options_explicit`/`options_hash` beside it), exactly as for `poly_res`
  above.
- This changes only *which* device class/area-and-perimeter coefficients a
  matched MiM overlap is reported as — never *whether* it is recognised, and
  never how many devices a drawn overlap produces (still exactly one,
  whichever flavour is selected).
- Combining `--deck-option mim_cap=...` with `--pdk` binds the selected
  density to its PDK subcircuit (`cap_mim_1f0_m4m5_noshield`/
  `cap_mim_1f5_m4m5_noshield` as well as the default, issue #3090); without
  `--pdk` the capacitor is a fixed-value `C` card. See "SPICE model binding"
  below.

### Junction diodes (issue #542)

The `gf180mcu` deck additionally recognises **junction-diode device classes**
(`ExtractionDeck.diodes`, a tuple of `DiodeDevice` — see its docstring in
`src/klayout_tools/decks/__init__.py`), run through KLayout's native
`DeviceExtractorDiode`. A discrete PN diode is the simplest ESD-clamp
primitive and the one every general-purpose I/O library ships as a baseline
— gf180mcu's own `gf180mcu_fd_io__asig_5p0` analogue-signal pad cell is a
plain dual-diode clamp (`D0 DVSS DVDD diode_nd2ps_06v0`,
`D3 ASIG5V DVDD diode_pd2nw_06v0` in its CDL). Without this recognition that
geometry extracts as **no device at all**, so `klt lvs` cannot verify any
diode-based clamp.

| Deck | `devices[].class` | Models | Anode | Cathode | Marker | Also requires | Excludes |
| ---- | ----------------- | ------ | ----- | ------- | ------ | ------------- | -------- |
| `gf180mcu` | `diode_nd2ps_06v0` | `gf180mcu_fd_pr__diode_nd2ps_06v0` (n+ diffusion in p-substrate) | *substrate* (no drawn mask — tied to the deck's `substrate_net`) | `Comp` 22/0 | `diode_mk` 115/5 | `Nplus` 32/0, `Dualgate` 55/0 | `Nwell` 21/0, `DNWELL` 12/0 |
| `gf180mcu` | `diode_pd2nw_06v0` | `gf180mcu_fd_pr__diode_pd2nw_06v0` (p+ diffusion in Nwell) | `Comp` 22/0 | `Nwell` 21/0 | `diode_mk` 115/5 | `Pplus` 31/0, `Dualgate` 55/0 | `DNWELL` 12/0 |
| `gf180mcu` | `diode_nd2ps_03v3` | `gf180mcu_fd_pr__diode_nd2ps_03v3` (n+ diffusion in p-substrate) | *substrate*, as above | `Comp` 22/0 | `diode_mk` 115/5 | `Nplus` 32/0 | `Nwell` 21/0, `DNWELL` 12/0, `Dualgate` 55/0, `v5_xtor` 112/1 |
| `gf180mcu` | `diode_pd2nw_03v3` | `gf180mcu_fd_pr__diode_pd2nw_03v3` (p+ diffusion in Nwell) | `Comp` 22/0 | `Nwell` 21/0 | `diode_mk` 115/5 | `Pplus` 31/0 | `DNWELL` 12/0, `Dualgate` 55/0, `v5_xtor` 112/1 |

For each class, the drawn terminal layers, marker and required layers must
overlap. Excluded layers cut away geometry from that overlap. The 6 V classes
require `Dualgate`. The 3.3 V classes exclude both `Dualgate` and `v5_xtor`.
Run `klt deck devices --deck gf180mcu --class diode_pd2nw_06v0` to inspect
the installed deck's predicates. See "Marker-gated and predicate-gated device
classes" below for the near-miss diagnostic (issue #2365).

KLayout forms the device from the two terminal regions' **geometric
overlap** and reports that overlap's area (`A`) and perimeter (`P`), which
`klt extract` surfaces as `devices[].params.area_um2`/`perimeter_um`. These
entries are transcribed from gf180mcu's own official KLayout LVS deck
(`klayout/lvs/rule_decks/diode_derivations.lvs` /
`diode_extraction.lvs`) — see `decks/gf180mcu.py`'s provenance note for the
exact derivations and every approximation taken relative to them.

Points worth knowing:

- **Not an I-V model.** A recognised diode is emitted as a
  schematic-equivalent `D` card whose model token is the deck entry's own
  name (`D$1 vsubs CATH diode_nd2ps_06v0 A=1P P=4U`), exactly the fidelity
  level the MOS/bipolar recognisers already provide — a consumer simulating
  the netlist supplies a matching `.model`. `--pdk` model binding (see
  "SPICE model binding" below) binds **two** diode families today: `sky130`'s
  eight `diode_pw2nd_*`/`diode_pd2nw_*` classes are written as
  `X … sky130_fd_pr__<class> area=… perim=…` calls in bare µm²/µm units
  (issue #9882), and `sg13g2`'s `dantenna`/`dpantenna` are written as
  `X … <class> l=… w=…` calls on their real PDK subcircuits (issue #5491).
  Every other deck's diode classes (such as `gf180mcu`'s) keep the bare
  primitive form, like gf180mcu's `bjt`. Without `--pdk`, every deck —
  `sky130` and `sg13g2` included — still writes the bare `D` card above.
- **Card spelling: `A=`/`P=` in the extraction, `area=`/`pj=` for ngspice.**
  The written netlist keeps KLayout's `A=`/`P=` instance parameters because
  `klt lvs` reads it back through KLayout's SPICE reader, which reads
  `area=`/`pj=` as `0`. ngspice's `D` element rejects `A=`/`P=`
  (`unknown parameter (a)`), so `klt pex` includes a rewritten copy of the
  netlist (`dut.<side>-dut.ngspice-diode.spice` in its work dir) with
  `area=178p pj=55.6u` spelling on each `D` card (issue #5178); the file
  `klt extract` wrote is not modified.
- **Unmarked diffusion is never reclassified.** Both terminal regions are
  intersected with the PDK's `diode_mk` device mark before recognition, the
  same guard the bipolar block applies to its base — so an ordinary PMOS's
  p+-in-Nwell source/drain, or a substrate/well tap, is never misrecognised
  as a diode. A layout with no `diode_mk` drawn anywhere extracts
  bit-for-bit as it did before this feature existed (the diode extractor is
  never even invoked for an entry whose terminal regions come out empty).
- **The substrate-side anode inherits the "NMOS body" resolution above.**
  gf180mcu draws no p-substrate mask, so `diode_nd2ps_06v0`'s anode is tied
  to the deck's `substrate_net` global (`vsubs` by default) — the same
  wiring the NMOS body and the collector-less bipolar collector already use.
  As with the NMOS body, a layout that *does* draw a substrate tie the
  deck's tap derivation claims (a `Pplus`-covered `Comp` shape outside every
  `Nwell`, contacted up to a named net — issue #1084) resolves the anode to
  that real, drawn net instead: `connect_global` merges the tie into the
  same node and KLayout names the result from the drawn label.
- **A drawn tie the tap derivation does *not* claim is now reported, not
  silently dropped (issue #1196).** When contacted, labelled geometry sits
  inside the diode's own device-mark footprint — physically the same region
  the substrate-formed terminal is derived from — but is not covered by the
  deck's tap mechanism (e.g. the tie carries no `Pplus` implant), nothing
  joins the two: the terminal keeps the synthesized `substrate_net` name
  while the drawn net exists beside it in the netlist. `warnings[]` now
  carries one aggregate entry per (diode class, terminal) naming the device
  class, the terminal, the drawn label(s) that did **not** name it, and the
  synthesized net substituted for them, e.g.:

  ```
  1 diode_nd2ps_06v0 'a' terminal(s) resolved to the deck-synthesized
  'vsubs' substrate net, but drawn, labelled tie geometry inside the same
  device footprint resolves to a different net (VSS) -- ...
  ```

  Connectivity is unchanged (this is a disclosure, not a re-wiring). No
  warning fires for the common case of a diode with no drawn tie at all —
  landing on the synthesized global is the documented fallback there — nor
  when the tie is unlabelled, nor when its label happens to be spelled
  exactly like the deck's own `substrate_net`.
- **The `Nwell`-side cathode inherits the "PMOS body (gf180mcu only)"
  limitation above.** `diode_pd2nw_06v0`'s cathode shares the deck's own
  `nwell` connectivity node, and gf180mcu's curated deck declares neither
  `tap` nor `well_label` — so that terminal is a floating, anonymous net
  unless the well node picks up a name some other way. Exactly the same gap
  as the BJT base terminal's, documented above.
- **Other PN junction flavours.** The 3.3 V (`_03v3`) pair is modelled, as the
  table above shows. The deep-nwell (`_dn`) variants and the `diode_nw2ps_*`,
  `diode_pw2dw_*` and `diode_dw2ps_*` well-diode families are outside the
  curated deck's coverage.

**GF180D Schottky diode (`sc_diode`).** Inside marker 241/0 and deep N-well
12/0, each unimplanted COMP finger forms a Schottky anode. The adjacent
Nplus COMP fingers tap the common cathode well. Both terminals reach Metal1
through contact cuts. A labeled Metal1 bus with its contacts removed stays
electrically open.

The curated deck emits one `D1 A K sc_diode A=12.4P P=41.24U` card per
0.62 × 20 µm anode finger. JSON reports each junction's area in µm² and
perimeter in µm. One finger gives 12.4 µm² and 41.24 µm. Four parallel
fingers give 49.6 µm² and 164.96 µm. For ngspice, the PEX adapter writes
`area=12.4p pj=41.24u` (m² and m) on each card for the GF180D
`.model sc_diode d`. The Xschem symbol expresses the same device with
per-finger geometry and `m`. Each extracted card already represents one
finger, so its multiplicity is one. For a four-finger LVS reference with
`options.combine_devices: true`, use `D1 A K sc_diode A=12.4P P=41.24U m=4`.
KLayout's reader uses the `A` and `P` spellings for geometry comparison.
[GF180 design manual](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_10_14.html) ·
[Characterized device geometry](https://gf180mcu-pdk.readthedocs.io/en/latest/analog/model_parameters/LV/LV_3.html)

The native LVS deck measures each **cathode** finger (0.36 × 20 µm).
With the open_pdks `f6eeac7` deck and KLayout 0.30.12 in flat netlist-only
mode, the same layouts produced two and five cards, respectively, each
with `A=7.2P P=40.72U`, cathode on K and anode on an unnamed internal net.
The reporter's four-finger run with the `2fdf40d` deck and KLayout 0.30.13
resolved both A and K on its five cathode-sized cards.
[Native comparison in issue #8920](https://github.com/2AMLogic/klayout-tools/issues/8920)

**sky130** (issue #3803): eight diode classes transcribed from `sky130.lvs`'s
diode derivations -- `diode_pw2nd_05v5`, `..._05v5_lvt`, `..._05v5_nvt`,
`..._11v0` (n+/p-substrate; the substrate side is tied to `substrate_net`)
and `diode_pd2nw_05v5`, `..._05v5_lvt`, `..._05v5_hvt`, `..._11v0` (p+/nwell).
Every class needs the `areaid.diode` mark (81/23) over the junction plus
`nsdm` (93/44) or `psdm` (94/20) on the diffusion; the `hvi`/`lvtn`/`hvtp`
implants pick the flavour. Diffusion under `areaid.ed` (81/19) or inside
`dnwell`, and a vertical PNP's emitter (`pnp.drawing`, 82/44), are excluded.
Not modelled: the `photodiode` and the RF diode (`areaid.rfdiode`). Query
the exact set with `klt deck devices --deck sky130 --class diode_pd2nw_05v5`.

**sky130 `lvtn` partial coverage** (issues #5301, #5311): `lvtn` (125/44) is
tested per *gate*, not per diffusion island -- a gate whose area touches
`lvtn` (and no excluding implant such as `hvtp`) binds the `_lvt` model, its
neighbours on the same diffusion keep the plain model. Diffusion shared by a
claimed and an unclaimed gate stays one connected net, and its area and
perimeter (`AS`/`AD`/`PS`/`PD`) are apportioned between the gates sharing it
exactly as in a layout with no `lvtn` at all -- never counted in full for each
side. Only the model name changes with the marker.

### Marker-gated and predicate-gated device classes (issue #2365)

**Most device classes a deck recognises are driven off drawn
conductor/diffusion geometry alone. A minority are not** — they additionally
require a dedicated device-recognition **marker layer** over the geometry,
and/or per-terminal **`requires` implant predicates**. Because the gated
classes are the minority, nothing about a layout suggests that one family has
a prerequisite the others do not:

| Deck | Markerless *and* predicate-free | Marker-gated and/or predicate-gated |
| ---- | ------------------------------- | ----------------------------------- |
| `gf180mcu` | `nfet` only | `pfet` (`Nwell`), `bjt` (`DRC_BJT` 127/5), the `ppolyf_*`/`npolyf_u` poly resistors and `nplus_u`/`pplus_u` diffusion resistors (`RES_MK` 110/5 **plus** `SAB` 49/0, and `Pplus` 31/0, `Nplus` 32/0 or `Resistor` 62/0; `pplus_u` also inside `Nwell` 21/0), the `rm*`/`tm9k` metal resistors (a per-level marker, 110/11…110/15), `cap_mim_2f0_m4m5_noshield` (plate predicates, markerless), the twelve `cap_{nmos,pmos}_*` MOS capacitors (`MOS_CAP_MK` 166/5 **plus** implant/well/`Dualgate`/`DNWELL` predicates), `diode_nd2ps_06v0`/`diode_pd2nw_06v0` (`diode_mk` 115/5 **plus** `Nplus`/`Pplus` + `Dualgate` 55/0), `diode_nd2ps_03v3`/`diode_pd2nw_03v3` (`diode_mk` **plus** `Nplus`/`Pplus`, outside `Dualgate` and `v5_xtor` 112/1), `sc_diode` (Schottky marker 241/0, unimplanted COMP and Nplus COMP in DNWELL) |
| `sky130` | `nfet`, both `cap_mim` classes | `pfet`, `pnp`, the eight `diode_pw2nd_*`/`diode_pd2nw_*` diodes (`areaid.diode` 81/23 **plus** `nsdm`/`psdm` and an `hvi`/`lvtn`/`hvtp` flavour predicate), every `res_*` resistor (marker-gated — one shared 66/13 marker for the three `res_*_po`, a per-level 68/13…72/13 one for each `res_generic_m*`; `res_high_po`/`res_xhigh_po` also carry implant `requires`) |
| `sg13g2` | `nfet`, `cap_cmim` | `pfet`, `rfcmim`, both `cap_cmom*` MoM caps, every resistor, `dantenna`/`dpantenna` |
| `sg13cmos5l` | `nfet` | `pfet`, both `cap_cmom*` MoM caps, both `sg13_moscap_*` MOS caps, every resistor |

Do not transcribe that table (verified against `origin/main`, 2026-09-23) —
**query the installed deck**, which is the whole point of `klt deck devices`
(see [`deck.md`](deck.md)):

```
klt deck devices --deck gf180mcu --class diode_pd2nw_06v0
klt deck devices --deck gf180mcu --format json | jq '.device_classes[] | select(.marker_gated or .predicate_gated) | .name'
```

Each entry reports `marker`, per-terminal `requires`/`excludes`, and a
flattened `required_layers` list, all with layer/datatype numbers.

**Why this matters: a near miss used to be indistinguishable from an empty
layout.** A recognised device is the geometry every member of that set covers
*at once*, so a layout one layer short extracts as `device_count: 0` with
`warnings: []` — which reads as "this layout legitimately contains none of
that device". Downstream, a `klt lvs` compare against a reference netlist that
*does* contain the device reports a device-count mismatch whose cause appears
nowhere in either tool's output. In the reported failure a geometrically
correct drawn p+/Nwell junction took two full passes to diagnose: the first
found the missing `diode_mk` marker by reading the deck's Python source, and
the second found that adding it alone *still* gave `device_count: 0` because
the anode's `Pplus` + `Dualgate` predicates were missing too.

**`klt extract` names the missing layers.** For unclaimed junction geometry
that lacks part of a class's marker/`requires` set, `warnings[]` gives
one aggregate line per class and missing-layer set, with layer names and
layer/datatype pairs. Each unclaimed junction is judged on its own: a layer
drawn at a different junction, or a marker polygon it shares with a
recognised junction, never changes which layers this one is missing. Sibling
classes are compared at the candidate junction even if one of them has
extracted elsewhere in the layout.

```
1 candidate 'diode_pd2nw_06v0' region matches every other drawn-layer
predicate of that device class but is missing its device-recognition marker
diode_mk (115/5). This junction geometry went unrecognised.
Draw the missing layer(s), or run `klt deck
devices --deck gf180mcu --class diode_pd2nw_06v0` for ...
```

Points worth knowing:

- **Several missing members are reported at once.** The search is
  leave-many-out, so a layout short of both the marker and an implant is told
  about both in one run rather than one per pass.
- **Each junction names its own missing layers.** Two junctions with
  different faults give two lines, even when they belong to sibling classes:
  a 6 V junction without `diode_mk` beside a marked 3.3 V junction without
  `Pplus` is reported for both. A junction that lacks only an implant under
  a `diode_mk` shared with a recognised diode is told about the implant
  alone. A bare, unimplanted `Comp` under a diode marker is a near miss of
  the n+ class and is named as one, since it cannot be told apart from an n+
  diode that lost its `Nplus`.
- **A terminal's own declared layer is never reported as missing.** Without
  the anode/cathode conductor there is no junction-shaped region left to be
  "one layer short of a diode" — only a bare implant or marker patch, which
  layouts draw for unrelated reasons.
- **Geometry another recognised structure already explains is not
  reported.** An ordinary 6V PMOS's p+-in-Nwell source/drain satisfies every
  `diode_pd2nw_06v0` predicate except the marker, an n+ substrate tie does
  the same for `diode_nd2ps_06v0`, and so do the two heads of an `nplus_u` /
  `pplus_u` diffusion resistor, which are that resistor's terminals (issue
  #9427); candidates touching a MOS active island (an `active` component a
  gate crosses), the deck's well/substrate-tap geometry or a recognised
  diffusion resistor's heads are dropped, so an ordinary CMOS layout produces
  no near-miss lines at all.
- **`excludes` layers and the deck's `dummy` marker are never dropped from
  the search.** Geometry an `excludes` layer removes was disqualified on
  purpose, and a dummy-marked device is suppressed on purpose; neither is a
  near miss.
- **A deck-declared unmodelled family is named.** When a candidate region
  also overlaps a family the deck lists in `unmodelled_families` (today: the
  sg13g2 SiGe HBT, keyed on its `TRANS` 26/0 layer), the warning ends with a
  note that the geometry is probably that family, which the deck does not
  model, rather than a diode awaiting its marker. Text only; no JSON field
  changes.
- **Diode classes only, for now.** The diagnostic is wired for
  `ExtractionDeck.diodes`, the family the reported failure took. The same
  silent-zero shape exists in principle for the marker-gated
  bipolar/resistor/MoM-cap families; `klt deck devices` covers all of them
  today, the `warnings[]` half does not yet.
- Connectivity is unchanged — this is a disclosure, not a re-wiring. A layout
  that draws nothing diode-shaped produces no line, so a diode-free design
  extracts exactly as it did before.

### Known limitation: unmodelled device geometry (issue #288, #324)

Every layer this deck reads (`active`, `poly`, `nwell`, `contact`, `metals`,
...) is a **connectivity layer**, wired up unconditionally by
`_extract_netlist`'s connectivity block regardless of whether any device
extractor claims the geometry drawn on it. If a layout contains geometry
drawn for a device class the active deck does not (yet) implement — today,
anything beyond `nfet`/`pfet` plus each deck's curated
resistor/bipolar/MiM-cap/diode entries above — that geometry is **not skipped**. It is absorbed into
ordinary interconnect exactly like a routing shape: the device's two (or
more) terminals extract as a **single shorted net** instead of the distinct
nets a schematic keeps them as. `klt extract` still exits `0`; nothing in the
JSON response says "this geometry was not recognised as a device" — the only
symptom is a `klt lvs` net/topology mismatch downstream that reads exactly
like an ordinary routing bug, with nothing pointing at the real cause. The
same failure mode reproduces for the *next* unmodelled device class even
after every device class on today's roadmap lands — it is a property of
"connectivity layer with no matching extractor", not of any specific missing
class.

**Unrecognised ESD structures (issue #3858).** On `--deck sg13g2`, any shape
on `Recog.esd` (99/30) adds one prose `warnings[]` entry stating that ESD
structures (`nmoscl_*` clamps, `scr1`, `diodevdd_*`/`diodevss_*` protection
diodes) have no native recognition and extract as no device, and pointing at
`klt lvs`'s `"klayout-runset"` backend (the PDK's own LVS runset) for layouts
that contain them. Native recognition is declined: the upstream ESD diodes use
size-synthesized terminals, the clamps are keyed on a text label, and `scr1`
has no upstream LVS extraction. Warning only: no new JSON field, and a layout
with nothing on 99/30 (or any other deck) is unchanged.

**Unclaimed resistor marker (issue #3138).** A second, distinct `warnings[]`
string covers a resistor-ID marker the deck *declares* but that no
`ResistorDevice` claims. `_resolve_resistors` drops a spec whose body region
(`body & marker`, narrowed by `requires`/`excludes`) is empty, and the poly
heuristic below does not fire because the marker is declared. So a marker
drawn beside or abutting the conductor (e.g. an abutting-head primitive cell on
an overlap-topology deck), or one whose `requires`/`excludes` conditions fail,
previously extracted as a clean, device-less layout. Now, per marker layer, if
marker shapes interact with none of the pre-`dummy` candidate bodies of the
specs sharing that marker, one warning names the layer, the unclaimed shape
count and the deck's declared resistor classes on it. A marker shared by several
flavours is judged against the union of their bodies, and a body fully consumed
by the `dummy` cut still counts as claimed. Warning only: exit code and
`status` are unchanged and there is no new JSON field.

`warnings[]` now carries one narrowly-scoped heuristic diagnostic for the
most common shape of this problem: a **poly resistor body** drawn without
(or excluded from) a resistor-ID marker layer, or any other conductor shape
sharing poly + contact that no MOS gate extractor claims. Specifically,
`klt extract` flags a `poly` connected component when **both**:

- it does not touch any extracted `nfet`/`pfet` gate region anywhere (a real
  MOS gate, including a legitimate poly-contacted gate strap, and ordinary
  poly routing between two recognised gates — poly needs no via to route on
  itself, so both are one merged polygon *with* the gates — are excluded
  unconditionally), **and**
- it touches `contact` at two or more geometrically separate locations (the
  resistor-body signature: a two-terminal segment contacted at each end,
  distinct from a routing run with a single landing pad), **and**
- it does not touch a region this deck's own drawn-resistor recognition
  (`_resolve_resistors`) already **recognised** as a resistor body on this
  layout (issue #324). Once a resistor body is recognised, its two heads
  survive as separate `poly` components with the body cut out from between
  them — a head with an ordinary (2+) contact array on a wide terminal
  therefore abuts the very body region the deck just extracted correctly,
  and is that resistor's own terminal, not a candidate unmodelled-device
  body, no matter how many contacts land on it.

Since issue #299, a flagged component is further split by whether it
overlaps *any* of the active deck's declared `ResistorDevice.marker` layers
(the raw marker geometry, not narrowed by that entry's own
`requires`/`excludes`) — producing up to two separate warning strings in
`warnings[]`:

- **"…carry no resistor-marker layer at all"** — the original #288 signature:
  no declared resistor marker covers this shape anywhere. Either an entirely
  undeclared device class (this deck has no `ResistorDevice`/other extractor
  for it at all) or a resistor drawn with no marker.
- **"…carry a resistor-marker layer, but do not match any of this deck's
  declared `ResistorDevice` requires/excludes conditions"** — a **deck-
  coverage gap**: the shape *is* marked with a resistor-ID layer this deck
  recognises in principle, but the specific combination of
  `requires`/`excludes` layers actually drawn on it does not match any
  declared flavour (e.g. gf180mcu's `RES_MK` present without `SAB`, or
  present with a fourth, still-unmodelled `POLY_RES` value gf180mcu's
  drawn geometry cannot distinguish from `ppolyf_u_1k` in the first place —
  see "Drawn resistors" above). This case means the deck's *authors* already
  know this marker layer exists and chose not to (or cannot yet) model this
  particular combination — a narrower, more actionable signal than "unmarked
  geometry" for deciding whether to file a coverage-gap issue.

Both strings are reported as warnings pointing back at this section — they
are a **diagnostic, not a device extractor**: neither ever identifies
*which* device class the geometry is (the deck still has no
device-extraction logic for it), and both are deliberately conservative
rather than exhaustive. Neither catches every possible unmodelled-device
shape — e.g. a device that never touches `poly`/`contact` at all, or one
whose body has only a single contact cluster, produces no warning. Treat a
non-empty match here as a strong signal to investigate, and treat its
absence as "nothing matched this specific signature", not as a general
guarantee that every device in the layout was recognised.

The only complete workaround today, for a device class this heuristic does
not catch: do not draw geometry for a device class the active deck cannot
yet extract, and track the omission separately, until the device class is
added to the deck. (The narrower case of a *deliberately non-functional*
device — a drawn dummy — is now handled directly by the `dummy` marker layer
described next, rather than left to this heuristic.)

**Enumerating the flagged shapes (issue #324).** Alongside the prose
`warnings[]` strings, the JSON response's `unmodelled_poly[]` field (see
"JSON schema" above) lists the exact flagged shapes — one entry per
component, each `{"bbox_um", "reason"}` — so a consumer can enumerate and
triage the flagged set once (e.g. "these N are known routing tracks, assert
the count doesn't grow") instead of re-deriving it by re-implementing this
heuristic against the stream.

**Remaining known limitation: ordinary poly routing (issue #324, escape hatch
added in #1425).** The heuristic still has no *geometric* signal
distinguishing a resistor-shaped **routing track** — most commonly a
**deliberate poly underpass**: a poly strip contacted to metal at each end,
used to route one net beneath another on a deck with too few metal levels to
stay planar — from an actual unmodelled resistor body: on a layout whose
signal routing is deliberately drawn on `poly` (e.g. a one-metal-level analog
cell), every track contacted at both ends and touching no gate trips the same
signature as a real missing device, and the false-positive count can dominate
the true-positive count. A caller who can mark the intentional shapes in the
GDS itself should use the `poly_interconnect` deck field below rather than
filter the JSON client-side — it is precise (per-shape) and travels with the
layout. Tightening the *heuristic itself* (e.g. an aspect-ratio floor, or a
"no more than 2 contact clusters" ceiling to separate a two-terminal body from
a track that fans out to every device on its net) remains deliberately
deferred pending validation against more than one deck/layout, and would
silently change reports for every caller, marked or not — the interim
workaround for a shape that is *not* (or cannot yet be) annotated is still
client-side: use `unmodelled_poly[]`'s bounding boxes to filter out shapes
already known to be routing (by inspection, by contact-cluster count, or by
aspect ratio) and assert only on what remains, or track the *change* in the
filtered count across revisions rather than gating on its absolute value.

### Declaring intentional poly interconnect: the `poly_interconnect` marker layer (issue #1425)

A deliberate **poly underpass** — a poly strip contacted to metal at each end,
carrying one net beneath another where the deck has too few metal levels to
stay planar — matches the unmodelled-device signature above exactly (no MOS
gate, contact at 2+ separate points, no resistor marker), even though it is
correct, intentional geometry and the extracted netlist is already right.
Before this field there was no way to tell `klt extract` that a given `poly`
shape is intentional interconnect rather than a missing device: the report
carried a `warnings[]` entry and an `unmodelled_poly[]` record for correct
geometry, and a genuine unmodelled resistor body elsewhere in the same cell
was harder to spot in the same list.

A deck may declare an optional `poly_interconnect` marker layer (a `(layer,
datatype)` pair, like `dummy` above — any layer the deck's PDK does not
otherwise use for connectivity; it never participates in ordinary net
extraction, only in this exclusion check). A `poly` connected component that
overlaps `poly_interconnect` **anywhere** is excluded from the
unmodelled-device diagnostic entirely: it is never counted, never appears in
`unmodelled_poly[]`, and never contributes to `warnings[]`. This is a
per-shape, whole-component exclusion — the same "any overlap counts" idiom
this deck already uses for a recognised MOS gate or resistor body — not a
narrowing of the geometric signature itself, so it never affects a shape the
caller has not annotated. The strip's own extraction is unaffected either
way: it was already correct ordinary poly interconnect before this field
existed; declaring the marker only silences the diagnostic for it.

`poly_interconnect` is opt-in and additive, `None` by default: no shipped
deck (sky130, gf180mcu, sg13g2, sg13cmos5l) declares it as of this field's
introduction, so every deck extracts exactly as it did before the field
existed unless a caller configures it (e.g. via a project-local deck
override). **A shape that goes unannotated still lands in
`unmodelled_poly[]`** — including a genuine poly underpass in a layout whose
deck has not declared this marker, or whose caller has not drawn it — so a
non-empty `unmodelled_poly[]` is not on its own proof of a defect; a caller
reading the report should check whether each flagged shape is a deliberate,
unannotated underpass before assuming it is a missing device.

#### `--fail-on-unmodelled` (issue #5388)

By default a non-empty `unmodelled_poly[]` only adds a warning; the run exits
0 and `device_count` / parasitics totals can look complete. Pass
`--fail-on-unmodelled` to exit 1 through the shared error envelope instead
(`error.message` names the count and points at `unmodelled_poly[]`;
`error.unmodelled_poly_count` carries the count). Both `unmarked` and
`marked_unrecognised` entries count. A clean cell exits 0 as usual. As noted
above, a non-empty list can be a legitimate poly underpass, so the flag is
opt-in. Request-document field: `fail_on_unmodelled`.

### Merged net labels (issue #470)

Two *different* net labels can land on the same electrical net — for
example, a `klt gen-compose` `pins[]` entry names a port that other
connectivity (drawn metal, or a second `pins[]`/`connectivity[]` entry)
already reaches, silently renaming the node that owns the pad rather than
naming the caller's intended net. KLayout does not treat this as an error:
`LayoutToNetlist` simply joins every distinct label text found on one net
into its `Net.expanded_name()` — two labels `Y` and `OUT` shorted together
come back as one joined net name (three or more labels join the same way).

**One spelling everywhere (issue #696).** KLayout's own `Net.expanded_name()`
joins labels with a comma (`Y,OUT`) — but a SPICE node token cannot contain
a comma, so KLayout's `NetlistSpiceWriter` writes the *same* net using `|`
instead (`Y|OUT`) wherever it appears as an actual node reference in the
written netlist (its `.SUBCKT` pin list and every instance line that
connects to it — only its leading `* pin ...` comment keeps the raw,
comma-joined form). `klt extract` renders every net name it reports —
`nets[].name`, `devices[].nets[...]`, `merged_net_labels[].net`, and
`parasitics.nets[].net` — using that same `|`-joined spelling, so a merged
net's name is byte-identical across the written netlist and every JSON field
that names it; `klt lvs`'s `net_correspondence[]` and `mismatches[].net`
follow the same convention (see `docs/cli/lvs.md`). Before this, the JSON
carried the raw, un-escaped comma spelling while the netlist carried the
escaped pipe spelling — the same net, spelled two different ways depending
on which artifact you read it from, with no documented way to join them by
name short of hard-coding the `,` -> `|` substitution yourself.

`klt extract` detects a merge heuristically: any net whose (already
`|`-joined) name splits into 2+ parts on `|` is treated as a label
collision. Each match produces two things:

- A structured entry in the response's `merged_net_labels[]` array (see "JSON
  schema" above): `{ "net": "<full joined name>", "labels": ["Y", "OUT"] }`
  — `net` uses the same `|`-joined spelling as `nets[].name` and the written
  netlist, so it is a usable key into the netlist rather than a separately
  spelled alias of it; `labels` is the joined name pre-split, so a consumer
  does not have to re-derive the label list by re-implementing the `|`-scan
  against `nets[].name` itself.
- A matching prose entry in `warnings[]`, so a caller that only checks
  `warnings[]` (the documented, minimal self-check every `klt` command
  supports) still sees the collision rather than needing to know about
  `merged_net_labels[]` specifically.

`status` stays `"extracted"` and `net_count`/`nets[]`/`pin_count` are
unaffected — this is a diagnostic layered on top of the existing net, not a
rejection of the extraction. The collision is invisible to `klt drc` (the
shapes involved are legal, well-formed, and often not even touching — the
collision is between *labels* on a shared pad, not between wires), so this
is currently the only place in the toolchain that surfaces it.

**Case-only aliases (issue #7724).** A pin labelled twice with spellings that
differ only by case (`VDD` and `vdd`, `A` and `a`) is merged like any other
multi-label net and comes out as `VDD|vdd`, in `nets[]`, in `.SUBCKT`, and in
every device and `--parasitics` star node (`VDD|vdd__t7`). That `|` name is
accepted by a simulator but not as the name you meant: ngspice lower-cases
node names, so it reads the net back as `vdd|vdd`, which never matches a
testbench node or a declared pin called `VDD`. The failure is a silent
name mismatch, not a parse error. When every label of a merged net is the same
name up to case, the `warnings[]` entry therefore says the labels differ only
in letter case (instead of suggesting two nets were shorted) and names the fix: with
`--pins`/`--def-pins` declaring one spelling, `--rename-declared-pins` renames
the net to the declared name — the written netlist, `nets[]` and the star nodes
carry that name and no `|` — and records the alias in `pin_renames.renamed`
(`{"from": "A|a", "to": "A"}`); see
["Renaming promoted pins to their declared name"](#renaming-promoted-pins-to-their-declared-name---rename-declared-pins-issue-2854)
below (the rename is skipped, with a `declared_pin_rename_collision` finding,
when another net already carries the declared name). Without the flag the
default `NAME|alias` spelling above is kept on purpose: it is the documented
contract. Only the warning prose differs for a case alias — `merged_net_labels[]`,
`nets[]` and the written netlist are identical for every input — and a merge
in which any label differs by more than case (`Y`/`Y2`/`y`) keeps the original
wording. The warning cannot tell whether the flag was already passed, so it
names it either way.

**Known limitation (false positives).** The heuristic is a substring split,
not a provenance check: KLayout's `Net.expanded_name()` does not record
*why* a net carries a multi-label name, only the final joined string. A
label that legitimately contains a literal `|` in its own text (unusual, but
not disallowed by any layer's text-shape format) is indistinguishable from a
genuine two-label collision by this heuristic — it will be reported as a
false-positive entry in both `merged_net_labels[]` and `warnings[]`. There is
no server-side fix for this today: a caller that intentionally uses
`|`-containing label text should expect (and can safely ignore) a
`merged_net_labels[]` entry whose `labels` do not actually correspond to
independent naming intents.

### Split net labels (issue #3920)

The inverse of a merged label: the same drawn label text (e.g. `VDD`) sits on
two or more electrically separate nets — typically two supply rails nobody
strapped together. KLayout keeps them as distinct nets, so `nets[]` carries
several entries with the same `name`, and the written netlist can only tell
them apart as `VDD`, `VDD$1`, … pins. Fed to `klt lvs` as a pre-extracted
netlist, that surfaces only as anonymous `net.merged`/`net.split`/
`device.unmatched` errors (the `net.supply_fragmented` finding needs drawn-label
geometry, which only inline extraction has). `klt extract` therefore names the
root cause itself:

- A structured entry in `split_net_labels[]`:
  `{ "label": "VDD", "nets": [4, 7], "count": 2 }` — `nets` are `nets[].net_id`
  values, the only field that distinguishes the same-named nets.
- A matching prose entry in `warnings[]` naming the label and the net count.

The check is label-text based (any label, not only supply names) and uses
`nets[].label_positions_um`, so a label repeated several times on one connected
net is not reported, and a net carrying several different labels is reported
only under `merged_net_labels[]`. `status`, `nets[]` and `pin_count` are
unaffected. `klt lvs` output is unchanged.

### Voltage-domain markers (issue #552) and per-flavour MOS binding (issue #1111)

Some PDKs draw **two gate-oxide/voltage domains** on the same wafer, selected
by a marker layer — e.g. gf180mcu's `Dualgate` (55/0) selects its 5V/6V
thick-oxide domain, whose DRM publishes a distinct set of MOS models with
materially different characteristics from the default (thin-oxide) ones.
This curated deck derives MOS flavour from the well layer alone
(`nfet_active = active - nwell`) plus, as of issue #1111, any additional
marker declared by the deck's `ExtractionDeck.mos_flavours` field: a
transistor whose active-diffusion geometry overlaps such a marker at all
(the whole island, source *and* drain — not split mid-device even when the
marker only partially covers it, since the DRM does not contemplate a
transistor legally straddling a voltage-domain boundary) is claimed entirely
by that flavour. gf180mcu declares one such entry keyed on `Dualgate`, so a
transistor drawn (fully or partially) inside it now extracts bound to
`nfet_06v0`/`pfet_06v0` under `--pdk`, instead of the default
`nfet_03v3`/`pfet_03v3` — the structural `devices[].class`/`device_counts`
labels are unaffected either way (every MOS device, flavoured or not, still
reports the deck's ordinary `"nfet"`/`"pfet"` class; only the *bound SPICE
model name* differs).

**Native-Vt NMOS (issue #8334).** gf180mcu also declares `06v0_nvt`, claimed
ahead of `Dualgate`: an NMOS gate overlapping `NAT` (5/0) and `Dualgate` (55/0),
outside `Nwell` (21/0) and `DNWELL` (12/0), binds `nfet_06v0_nvt` under
`--pdk`. This mirrors the PDK runset's `ngate_nat = ngate_6v_n_dw.and(nat)`.
Classification is per gate, so on shared diffusion only the gate under `NAT` is
native. Two geometries differ from the runset, which emits no MOS card for
them: `NAT` without `Dualgate` binds the default `nfet_03v3`, and `NAT` under
`DNWELL` falls through to `nfet_06v0`.

**Drain-extended LDMOS (issue #4570).** gf180mcu also declares two asymmetric
flavours, claimed ahead of `Dualgate` because the device sits inside it:
`nfet_10v0_asym` (islands interacting `MVSD` 210/0 and `LDMOS_XTOR` 226/0) and
`pfet_10v0_asym` (islands interacting `MVPSD` 11/39, `LDMOS_XTOR` and `DNWELL`
12/0, with no `Nwell` over the device; `DNWELL` is the PMOS body, joined to any
drawn `Nwell` tie). Like every flavour they report the ordinary `"nfet"`/`"pfet"`
class and bind `nfet_10v0_asym`/`pfet_10v0_asym` under `--pdk`. Unlike the others
their source and drain are **not interchangeable**: the drain is the
marker-covered (`MVSD`/`MVPSD`) side, the gate is cut back by the marker, and
the source/drain nets (and `AS`/`AD`/`PS`/`PD`) follow that side even in a
mirrored layout. The GF180D `psd_ldmos` rule closes the PFET diffusion by
0.29 µm and takes each polygon's extents before subtracting the gates.
Both fingers then measure the same drain and each receives half its area
and perimeter. At open_pdks `f6eeac7` the native runset orders S/D
geometrically, so compare junctions by physical net on a mirrored finger.
The shuttle runset at `2fdf40d` assigns the marked drain to D on both fingers.

**N-LDMOS excludes `DNWELL` (issue #8438).** `nfet_10v0_asym` is derived from
its claimed active *minus* `DNWELL` (12/0), as the foundry runset's
`mos_derivations.lvs` derives `ngate_ldmos`/`ns_ldmos`/`nd_ldmos` (lines
109-113); MDN.14 forbids `MVSD` on `DNWELL`, and the PDK has no deep-well
`nfet_10v0_asym` model. `DNWELL` is subtracted from the device geometry, so a
partial overlap narrows or splits a finger (the remaining slabs extract at
their reduced `W`). Source/drain recognition follows the foundry's
`nsd_ldmos`: the diffusion is closed by 0.37 um and takes per-polygon extents,
so a finger left without a gate adjacent to two distinct source and drain
regions yields no device (for example a `DNWELL` stripe of 0.74 um or less
across the gate, which the close bridges), and the geometry never falls
through to `nfet_06v0`/`nfet_03v3`. A surviving finger keeps the global `vsubs` body,
like the foundry's `'W' => sub`, even where its cut diffusion touches the
`DNWELL` island. When `DNWELL` removes every device under an `LDMOS_XTOR`
shape, that shape is reported in `unsupported_devices[]` (below). This is
overlap only: `DNWELL` closer than MDN.14's 6 um but not overlapping is a
DRC violation (`mvsd.separation.dnwell.1`), and both extractors still find
the device. `pfet_10v0_asym` (which lives in `DNWELL`) is unchanged.
`tests/test_lvs_native_cross_check_gf180mcu_ldmos_dnwell.py` checks the
counts against the native runset.

The PDK's own `nfet_10v0_asym` PCell (`klt gen --pdk-pcell
gf180mcu_klayoutapi/nfet_10v0_asym`) extracts as this flavour (issue #4949). It
draws two gate fingers whose drain is several separate `COMP` islands -- the
drift-side stubs and the contacted centre stripe -- that only the `MVSD` marker
spans. The marker therefore acts as the drain's conductor: drain-marked
diffusion under one `MVSD` polygon is one drain net, so both fingers report the
same `D` net (rather than the second finger's drain floating), with a distinct
source net per source island. The result is two `nfet` devices (one per finger)
sharing a drain, not a single merged device.
To compare it to a single-device `nfet_10v0_asym` reference, strap the gates and the
two source stripes and use `klt lvs` with `options.combine_devices` (measured
recipe: `docs/cli/lvs.md`, "gf180mcu LDMOS PCell against a single reference
device"); its 17 DRC markers are known false positives (`docs/cli/drc.md`).

`sg13g2` declares one such entry too (issue #1231), keyed on its
`ThickGateOx` (44/0) marker: a transistor drawn inside it binds the real
thick-oxide `sg13_hv_nmos`/`sg13_hv_pmos` models under `--pdk` instead of
the default `sg13_lv_nmos`/`sg13_lv_pmos` — the split the PDK's own
`general_derivations.lvs` makes (`ngate_hv_base = ngate.and(thickgateox_drw)`
vs. `ngate_lv_base = ngate.not(thickgateox_drw)`). `sky130` declares one too
(issue #1369), keyed on its `hvi` (75/20) marker: a transistor drawn inside
it binds the real 5V-gate/10.5V-drain `sky130_fd_pr__nfet_g5v0d10v5`/
`sky130_fd_pr__pfet_g5v0d10v5` models under `--pdk` instead of the default
`sky130_fd_pr__nfet_01v8`/`sky130_fd_pr__pfet_01v8` — the split the PDK's own
`sky130.lvs` makes (`ngate_high_voltage = ngate.and(hvi)...` vs.
`ngate_low_voltage = ngate.not(hvi)...`). A deck-registered voltage-domain
marker with **no** matching `mos_flavours` entry still only produces the
diagnostic below, never a corrected binding:

- A structured entry in the response's `voltage_domain_warnings[]` array
  (see "JSON schema" above): `{ "marker": "44/0", "description": str }` —
  the same registry entry (and description text) `klt drc`'s
  `coverage.voltage_domain_warnings` surfaces for the same deck, so the
  wording matches across both commands for the same layout. Because the
  description is shared, it also names what the *DRC* side of the same deck
  does and does not model (as of issue #1110 gf180mcu's `DF.1a`/`DF.3a`
  `Comp` width/space rules are `Dualgate`-scoped, see
  [`klt drc`](drc.md#voltage-domain-rule-pairs-_lv_mv-issue-1110)); none of
  that changes extraction, which still ignores the marker entirely.
- A matching prose entry in `warnings[]`.

**Missing flavour markers (issue #2417)**: when a deck declares `mos_flavours`
and a flavour's marker layer has *no shapes at all* in the layout, every MOS
device binds the deck's default flavour (e.g. a missing `hvi` or `Dualgate`
extracts high-voltage devices as core devices, surfacing only later as a
simulator fatal). Extraction reports one `missing_flavour_markers[]` entry
(`{ "deck", "flavour", "marker" }`) plus a prose line in `warnings[]` per such
marker. The check runs only under `--pdk`, where the flavour decides the bound model
name. A marker that is present but does not overlap MOS active geometry is a
legitimate layout and is not flagged.

**MOS capacitors (issue #2919)**: gf180mcu recognises its `cap_nmos_*`/
`cap_pmos_*` family (twelve classes: `cap_{nmos,pmos}_{03v3,06v0}` and their
`_dn` variants, plus the `_b` forms `cap_{nmos,pmos}_{03v3,06v0}_b`) the way the
PDK's own LVS runset does (`moscap_derivations.lvs`/`moscap_extraction.lvs`): an
active (`Comp`) island carrying a poly gate and covered by `MOS_CAP_MK`
(166/5) is a capacitor, **not** a transistor. The model comes from the island's
implant (`Nplus` 32/0 / `Pplus` 31/0), whether it sits in `Nwell`, `DNWELL`
(12/0, the `_dn` variants) and `Dualgate` (55/0, `06v0` vs `03v3`):

| Implant | In `Nwell` | Model |
| --- | --- | --- |
| `Nplus` | no | `cap_nmos_<v>` (`_dn` inside `DNWELL`) |
| `Pplus` | yes | `cap_pmos_<v>` (`_dn` inside `DNWELL`) |
| `Nplus` | yes | `cap_nmos_<v>_b` |
| `Pplus` | no | `cap_pmos_<v>_b` |

The device has two terminals, `a` = the gate poly net and `b` = the merged
source/drain diffusion net (both diffusion sides are one terminal; the well/body
is not a terminal, as in the runset). `params` are the gate region's `area_um2`
(`A`) and `perimeter_um` (`P`) and `c_f = area x 4.4 fF/µm²` (`03v3`) or
`x 2.3 fF/µm²` (`06v0`). They were cross-checked against the PDK runset
(`libs.tech/klayout/tech/lvs/rule_decks/gf180mcu.lvs` at open_pdks `f6eeac7`,
`net_only=true`, `consider_dn_dw_features=true`) run on the same GDS: for a
0.8 × 2.0 µm gate it reports `C$1 G SD 7.04e-15 cap_nmos_03v3_b A=1.6P P=5.6U`
(`cap_nmos_03v3`, `cap_pmos_03v3`, `cap_pmos_03v3_b` identical; 6V rows
`3.68e-15`, `cap_nmos_06v0`, `cap_pmos_06v0_dn`) — the same model, nets, `C`,
`A` and `P` as `klt extract`. `klt deck devices --deck gf180mcu` lists the
twelve classes (`kind: "mos_capacitor"`).

With a resolved GF180 PDK, extraction writes the eight plain and `_b`
classes as calls to their bias-dependent PDK subcircuits. The gate is the
first pin and the strapped source/drain is the second. For example, the
0.8 × 2.0 µm gate above emits
`X$1 G SD cap_nmos_03v3_b c_length=2U c_width=0.8U`. The four `_dn`
classes have no dedicated PDK subcircuit and keep their fixed-value `C`
cards. Extraction without a selected PDK also writes fixed-value cards.
In both cases the report's `c_f` is the nominal area-based capacitance.

Approximations versus the runset: an island overlapping any `moscap_exclude`
marker (resistor, ESD, SAB, `RES_MK`, `DIODE_MK`, `DRC_BJT`, native, `efuse_mk`,
`plfuse`, `mvsd`/`mvpsd`, LDMOS, Schottky; the runset's `lvs_source` is not
modelled) is not a capacitor — the runset subtracts them from the gate
geometrically; and, unlike the runset, a plain `cap_nmos_*` is recognised
without a drawn `LVPWELL`. `--parasitics` still treats the capacitor's gate
poly as ordinary poly interconnect. `klt lvs` reference conversion of the PDK's
`cap_nmos_03v3` etc. `X` cards (a `c_length`/`c_width` call, not `A`/`P`) is not
wired up yet.

**CMOS5L MOS capacitors (issue #11792).** On `sg13cmos5l`, place the text
`moscap_n` or `moscap_p` on the gate's Activ/GatPoly overlap on `TEXT.drawing`
(63/0). Matching is case-insensitive. The n-type core uses active clear of
pSD and nSD.block. The p-type core requires pSD coverage inside NWell. Both
require thin oxide and a contacted body tie with Metal1 within 1.5 µm of the
core. The n-type body connects to the P+ substrate tie, and the p-type body
connects to the N+ tie in the same well. Gates on shared active are classified
individually. An ineligible labelled core produces a location in `warnings[]`,
including when an exclusion covers only part of the gate.

| Class | Ordered terminals in `devices[].nets` | Measured `devices[].params` |
| --- | --- | --- |
| `sg13_moscap_n` | `g`, `sub` | `w_um`, `l_um` |
| `sg13_moscap_p` | `g`, `nw` | `w_um`, `l_um` |

The gate bounding box supplies W (height) and L (width). Capacitance comes
from the PDK model. For example, a 1 µm wide by 5 µm tall p-type core with a
contacted well named `VDD` writes `Xc GATE VDD sg13_moscap_p W=5U L=1U`
(instance names vary). These definitions follow the fetch script's pinned
[CMOS5L capacitor derivations](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/cap_derivations.lvs)
and [MOS capacitor extractor](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/custom_moscap_extractor.lvs).
The links name the `ihp-sg13g2` subtree because the `ihp-sg13cmos5l` paths for
both files are symlinks to it at that commit.

**Unsupported devices (issue #2919)**: a deck may name marker layers that flag
a device class it cannot extract (or cannot classify). gf180mcu's `MOS_CAP_MK`
(166/5) marks MOS capacitors; a marker component the recogniser above could
**not** classify (no poly gate, no or mixed implant, or an excluded marker)
would otherwise vanish from the netlist with `status: "extracted"` and exit 0.
Each such layer with unclassified shapes yields one `unsupported_devices[]`
entry (`kind`, `marker`, `count`, `bbox_um`, `description`) plus a prose line in
`warnings[]`. `status` and the exit code are unchanged, so a caller must check
the field. A marker component that *was* recognised as a capacitor is not
reported.

gf180mcu also registers `LDMOS_XTOR` (226/0, issue #4568), the marker on the
10 V module's drain-extended `nfet_10v0_asym`/`pfet_10v0_asym` devices. The
curated deck extracts recognised LDMOS devices through its `mos_flavours`
(issue #4570), so a 226/0 component on a recognised LDMOS island is not
reported. A 226/0 shape that is not part of a recognised LDMOS (for example a
bare marker with no gate or drain marker, or an N-LDMOS whose every device
`DNWELL` removed, issue #8438) still yields an
`unsupported_devices[]` entry with `kind: "ldmos"` (and a `warnings[]` line)
instead of dropping the device silently.

**A markerless device family is invisible to this field (issue #5477)**:
`unsupported_devices[]` is driven by a deck-declared
`UnsupportedDeviceMarker`, which is a single drawn `(layer, datatype)` pair.
A device family whose recognition region the PDK *derives* from other layers
draws no such marker, so a deck that declares no class for it reports
nothing: the devices are simply **absent** from the netlist, with `status:
"extracted"`, exit 0, an empty `unsupported_devices[]`, and no `warnings[]`
line naming the family. IHP sg13cmos5l's `pnpMPA` is the worked case — its
runset derives `pnp_mk = ptap_holes.not(pnp_exclude)` from Activ/pSD/NWell
(`bjt_derivations.lvs:113`), layers the curated deck already reads for MOS.
Extracting that PDK's own `pnpMPA` testcase (`--deck sg13cmos5l --top
pnpMPA_lvs`, measured 2026-11-13) gives `status: "extracted"`,
`device_count: 0`, `unsupported_devices: []` and `device_classes: ["nfet",
"pfet", "cap_cmomi", "cap_cmomf", "resistor"]`. `ignored_layers` does not
help either — it lists 10/25, 40/0 and 63/0 there, none of which is device
recognition geometry.
There is no deck-side signal for this shape, because the deck is exactly
what is missing. The deck-agnostic signal is a comparison against the
schematic: run `klt pex --extract-only --reference-netlist <schematic.spice>`
(issue #5477) and read `model_mismatch`, which reports the missing model in
`reference_only` with `kind: "model_set"` — see
[`pex.md`](pex.md)'s "A device-model divergence invalidates the comparison
too". Checking it matters for a
[`design-evidence-tiers.md`](../design-evidence-tiers.md) item-7 citation:
a `klt pex` `delta[]` taken over an extraction missing a device family
converges and reports numbers, but compares two different circuits rather
than a parasitic effect. `extraction.device_classes` in the same envelope
says which classes the resolved deck can recognise at all.

**What this field does and does not guarantee**: for a marker with no
`mos_flavours` coverage, it only flags that the bound model name may be
wrong — it does not correct the binding. For a marker `mos_flavours` *does*
cover (gf180mcu's `Dualgate` as of issue #1111, sg13g2's `ThickGateOx` as of
issue #1231, sky130's `hvi` as of issue #1369), the binding gap this field
exists to flag is closed, so `voltage_domain_warnings` no longer fires for
MOS device geometry inside it at all — the registry entry itself is
unaffected (gf180mcu's `Dualgate` entry stays registered for the DRC-rule
residue `klt drc`'s own coverage still tracks — e.g. `PL.1`'s 5V/6V width, not
transcribed by that curated deck yet; sg13g2's `ThickGateOx` entry likewise
stays registered for its own DRC-rule residue, e.g. the `Gat.a1`/`Gat.a2`
channel-length-specific GatPoly widths; sky130's `hvi` entry stays
registered for the largest residue of the three — *no* rule in that curated
deck reads `hvi`, so e.g. its `diff.width.1` rule checks `difftap.1`'s
0.15 µm against geometry the real DRM's medium-voltage column
(`difftap.14`, 0.29 µm) governs, see `UNMODELED_VOLTAGE_MARKERS`'s own
description in `decks/sky130.py`).

### Dummy devices: the `dummy` marker layer (issue #295, extended to resistors/bipolars in #462 and to junction diodes in #542)

Analog matching practice puts **dummy devices** on the edges of a matched
pair or array so every functional device sees the same lithographic/stress
neighbourhood — the same technique applies to matched MOS pairs, resistor
arrays/ladders, and bipolar arrays alike. A dummy is drawn geometry that is
deliberately *not* part of the circuit: its terminals are tied off to a rail,
and it contributes nothing to the schematic. Because a drawn dummy device is
otherwise ordinary device geometry, it used to land in the extracted netlist
as a real device that the schematic-derived reference has no counterpart
for — so `klt lvs` reported a spurious `device.unmatched` (plus the usual net
cascade) for every dummy drawn, forcing an unlayoutable choice between
matching quality and a clean compare.

A deck may now declare an optional `dummy` marker layer (see the deck-schema
table below). Any MOS gate, drawn-resistor body, bipolar unit, or recognised
diode junction lying under a shape on that layer is **dropped before device
recognition**: `_extract_netlist` subtracts the marker region from the
NMOS/PMOS gate regions, each drawn resistor's candidate body region, each
bipolar's base (and, transitively, its emitter/collector) region, and each
diode's two terminal regions before handing any of them to KLayout's device
extractors, so geometry fully covered by the marker is
never recognised as a device at all. The dummy therefore does not appear in
`devices[]`, `device_count`, or `device_counts`, and `klt lvs` no longer sees
a phantom device to mismatch.

Only the **recognition-input region** is cut, never the whole device
footprint. For a MOS gate, the dummy's diffusions (source/drain) and its gate
poly remain in the connectivity graph; for a resistor, the marker-covered
segment of the body layer remains ordinary conductor rather than becoming a
resistive hole; for a bipolar, the parts of its base/emitter/collector
outside the marker (if any) are unaffected; for a diode, the parts of its
anode/cathode regions outside the marker are unaffected (a diode covered by
several declared flavours sharing one device-mark layer is counted **once**,
because the count is taken against the recognised junction rather than the
shared marker). Either way the shape still
extracts as ordinary interconnect and ties off to the rail exactly as drawn —
consistent with a dummy being "tied off to a rail". A marker that only
partially covers a device's recognition-input region is a clean geometric cut
(the same subtraction precedent drawn resistors already use for
`requires`/`excludes`), not an all-or-nothing reclassification: the remaining
area still extracts as a device, and only a component the marker fully
consumes is counted as dropped.

For visibility (rather than a silent drop — the failure mode issue #288 was
filed about), the JSON response carries a `dummy_devices_dropped` count of how
many devices — MOS gates, drawn resistors, bipolars, and junction diodes
alike — the marker suppressed. It is `0` when the active deck declares no `dummy` layer or the
layout draws no dummy geometry. Declaring `dummy` is fully opt-in and
additive: a deck that does not set it extracts exactly as it did before the
field existed, byte-for-byte.

sky130's curated deck (`klayout_tools.decks.sky130`) declares this layer as
of issue #491, gf180mcu's (`klayout_tools.decks.gf180mcu`) as of issue
#2599, sg13g2's (`klayout_tools.decks.sg13g2`) as of issue #2590, and
sg13cmos5l's (`klayout_tools.decks.sg13cmos5l`) as of issue #2602 — none of
the four PDKs has a native per-device dummy-marker GDS layer of its own
(dummy fill in the real PDKs is a density-rule/DRC concept, not a
device-recognition mark), so each reserves a curated, extraction-only marker
layer of its own (see each `EXTRACTION_DECK.dummy`'s own comment for the
exact layer number and why it was chosen — sky130's, gf180mcu's and
sg13g2's each reuse an unused datatype on an assigned marker/annotation
layer number, while sg13cmos5l's reuses a layer number that carries no
purpose at all in that family's own layer table). `klt gen` draws that
marker over its `dummy_cells`' footprint wherever both the generator and the
family support it — `mos_array`/`res_array`/`bjt_array` on sky130 and
gf180mcu, `mos_array`/`res_array` on sg13g2, and `res_array` alone on
sg13cmos5l (see "PDK-family support" in [`docs/cli/gen.md`](gen.md)) — so
this section's suppression actually fires for arrays generated by those
commands — see each generator's own docs above.

`mos_array` can also draw its dummies *without* the marker
(`dummy_marker: false`, issue #11783). They then extract as ordinary devices,
`dummy_devices_dropped` does not count them, and the netlist holds more
devices than the generator's `device_count` (which counts the `rows x cols`
array only). Use it when the reference netlist lists each dummy as a tied-off
device — see "Dummy ring, and dummies as LVS devices" in
[`docs/cli/gen.md`](gen.md).

## ASAP7 FinFET extraction (issue #2761)

`--deck asap7` extracts the open **ASAP7** 7 nm predictive FinFET PDK
(ASU/ARM, BSD-3-Clause) from the checksum-pinned lambdapdk v0.2.17 archive
`scripts/fetch-pdks.sh` fetches (see
[`pdks/README.md`](../../pdks/README.md#asap7-klayout-technology-issue-2758)).
A planar deck derives a MOS device from its drawn gate rectangle (`W`, `L`).
A FinFET's drive strength is set by the **number of fins** the gate wraps,
which that measurement cannot see. A FinFET deck
(`klayout_tools.decks.FinFETExtractionDeck`) is therefore extracted by its
own recogniser (`src/klayout_tools/extract_finfet.py`), and no planar deck's
behaviour changes.

**Pinned inputs the semantics were derived from** (lambdapdk v0.2.17):

| File | sha256 |
| --- | --- |
| `lambdapdk/asap7/base/setup/klayout/asap7.lyt` (technology `ASAP7`, dbu 0.00025 um) | `8c461b1fd406fdbf02875937c11384c3a8d2146e70ab73216cfee68aa5038734` |
| `lambdapdk/asap7/base/setup/klayout/asap7.lyp` (layer names) | `3aaada6c4c2d2f2bee9cc65cf43c30ed2ef9ccd5588a723b99a90d58daba417e` |
| `lambdapdk/asap7/libs/asap7sc7p5t_rvt/gds/asap7sc7p5t_28_R.gds.gz` | `75a7f40e6fa06fcb3d38c4e4a14db2ab715dc6bf382c58e9252ed5f4526777a6` |
| `lambdapdk/asap7/libs/asap7sc7p5t_rvt/netlist/asap7sc7p5t_28_R.cdl` | `3e3e2548fb8f571c2e373dcbf565ecb0288e6433e803fbf06561cb16b70caf53` |
| `lambdapdk/asap7/base/spice/hspice/7nm_TT_160803.pm` (BSIM-CMG, `level = 72`, `version = 107`) | `684708eec0f7d5960be1df6a045de811c8dd2d6b0e1ed7d0f805a3f697f262fc` |

The GDS is true scale at dbu 0.00025 um: gate 80 dbu = 20 nm, fin pitch
108 dbu = 27 nm, fin width 28 dbu = 7 nm, contacted gate pitch 216 dbu. The
reference CDL writes every transistor as
`M<n> d g s b {n,p}mos_{rvt,lvt,slvt,sram} w=<nfin x 27n> l=20n nfin=<N>`.

### Device contract

When the selected ASAP7 circuit instantiates child circuits, `device_count_scope`
is `"selected_circuit"`. The `devices` list, `device_count`, `device_counts` and
`metrics.extract__device__count` describe devices drawn directly in that circuit.
`instantiated_device_count` and `instantiated_device_counts` include those devices
plus each reachable child's devices once per placement. For example, two instances
of an inverter with one nFET and one pFET contribute four devices. The census
precedes parasitic injection. Flat ASAP7 reports retain their existing count fields.

| Field | Meaning |
| --- | --- |
| `devices[].class` | The compact-model name: `nmos_rvt`/`pmos_rvt` by default; `*_lvt`, `*_slvt` or `*_sram` where the channel touches the LVT (98/0), SLVT (97/0) or SRAMVT (110/0) marker; `nmos_io`/`pmos_io` under the predictive THICKOX (111/0) marker (declared gap: the card names are unconfirmed against 2AMLogic/pdks; VT + THICKOX is malformed geometry). A different VT is a different class, so a model mismatch is a class mismatch. |
| `params.nfin` | The fin count **counted from drawn fin geometry**: the fin (2/0) pieces crossing each gate finger, summed over merged fingers. Never derived from `w_um`. |
| `params.fingers` | How many gate fingers were merged into this device. |
| `params.l_um` | Channel area over half its source/drain edge length (20 nm for every ASAP7 cell). |
| `params.w_um` | Drawn active width under the gate, summed over fingers. Reported, but not used to derive `nfin`. |

`as_um2`/`ad_um2`/`ps_um`/`pd_um` are **absent**: junction geometry is not
measured for FinFETs, so fake zeros are omitted.

**Fingers.** The CDL's `nfin` is the total over parallel fingers. `INVx2`
draws two 3-fin fingers and the CDL writes one `nfin=6` device. The
extractor therefore merges fingers that share gate, bulk and (unordered)
source/drain nets and the same `L`, summing `nfin`, `w_um` and `fingers`.
That is the only combination performed. Series stacks stay as drawn.

**Polarity, body, connectivity.** Polarity comes from `Nselect`/`Pselect`
(12/0, 13/0). NMOS bulk is the synthesized `vsubs` global. PMOS bulk follows
the drawn well, named by its `well pin` text (1/251). N-selected active inside
the well forms a tap. A complete contact path connects that well island to
metal. Without the path, even a rail bearing the same label remains separate.
Diffusion reaches `LISD` (17/0) only
through the `SDT` source/drain trench (88/0). `LIG` (16/0) lands on the gate
(after `GCut` 10/0 is subtracted). `LIG` and `LISD` conduct where they
overlap. `V0` (18/0) joins both to `M1`, and `V1`..`V8` climb to `M9`. The
`LISD`-only-through-`SDT` and `LIG`-`LISD` rules were decided against the
corpus, not assumed. `AND2x2` routes `LISD` over a gate, abutting the
stack's internal node, and 31 flip-flop/clock-gate cells overlap
`LIG`/`LISD` with no `V0`. Both match their CDL only under these rules (see
`src/klayout_tools/decks/asap7.py`).

**Exported SPICE.** Each device is written with exactly the reference CDL's
parameter set:

```
M$1 Y A VSS vsubs nmos_rvt L=0.02U W=0.162U NFIN=6
```

There is no `AS`/`AD`/`PS`/`PD` and no finger count: BSIM-CMG's own `NF`
multiplies `NFIN`, and `NFIN` here is already the total.

### Refused geometry (never approximated)

Geometry the recogniser cannot extract faithfully fails the whole run
(exit 1, no netlist written) instead of silently becoming a planar device.
Under `--format json` the error envelope carries `error.code`
(see [`docs/json-contract.md`](../json-contract.md#error-shape)):

| `error.code` | Raised for |
| --- | --- |
| `finfet_malformed_geometry` | A gate finger over active with no crossing fin. A fin clipped by the active edge. A fin that does not cross from source to drain. A channel without exactly two source/drain neighbours. A gate length outside the deck's declared set (ASAP7: 20 nm). Active under a gate with neither, or both, select implants. A PMOS channel not inside the well, or an NMOS channel inside it. A channel touching two VT markers. |
| `finfet_dbu_mismatch` | A layout whose database unit differs from the deck's (0.00025 um). It is refused rather than rescaled, because a stream written at a different scale would extract wrong gate lengths and fin pitches. `klt place-and-route`, `klt gen` and `klt gen-compose` write asap7 streams at 0.00025 um by default (issue #12081), so the default route stream is not refused; a request that overrides `output_dbu_um` to another dbu is. |

`error.message` lists each finding (up to 20) with its bounding box in
micrometres.

### Parasitics (issue #4558)

`--parasitics` (and `--spef`) runs the same first-order lumped-RC pass as the
planar decks and emits the same `parasitics` JSON shape. The coefficient table
is `PARASITICS` in `src/klayout_tools/decks/asap7.py`: per-metal sheet
resistance and ground capacitance for M1-M9, adjacent-pair vertical overlap
coupling, and per-cut resistance. It is **first-order and uncalibrated**: the
numbers are derived from the OpenRCX `typical.rules` and `asap7_tech.lef`
shipped in the pinned lambdapdk archive (checksums in the module comment), but
that file does not state its units, so the unit reading is an assumption, and
the cut resistance is a single placeholder (`ASSUMED_CUT_OHM`) with no public
source. Diffusion and poly are not curated, so only the metal stack
contributes. Do not use these values for signoff.

### Reading a probed gate (`--probe`, issue #10828)

`--probe` works on a FinFET deck and is answered on the connectivity above,
which `klt erc` cannot see: it reads the raw gate layer as drawn, where the
gate polygons of successive rows abut and only `GCut` separates the fingers
(see [`erc.md`](erc.md), "`gate_count` counts extracted nets"). That matters
for `klt erc`'s `floating_gate_allowed`, which excuses a floating gate whose
whole reported bbox lies in one declared box. Before declaring one, a caller
has to tell, for each finger, a dummy gate from a device gate wired only
through the middle of line from a real floating gate, and the extractor is
where that distinction exists:

```bash
klt extract --deck asap7 --top DFFASRHQNx1_ASAP7_75t_R --format json \
  --probe 'name=g,layer=poly,x=0.135,y=0.054' cell.gds
```

(That point is on a gate of the public cell, and its net is also a source or
drain in `devices[]`: a wired device gate.)

**Roles on this deck** are the planar vocabulary, addressed to the FinFET
conductors:

| role | conductor |
|------|-----------|
| `poly` | the gate after `GCut` (10/0) is subtracted |
| `well` | the n-well (1/0); the deck registers no tap conductor |
| `metal<i>` | `M1`..`M9`, so `metal0` is `M1`, the level `V0` lands on |

`LIG` and `LISD` carry connectivity but are not roles: a probe naming either
is an application error that lists the roles. Probe the gate (`poly`) or the
metal they join it to. A role also answers for a layer connected to its
conductor: `poly` over a `LIG` strip with no gate under it returns the strip's
net, `metal0` over a `V0` with no `M1` returns the via's net, and `well` over
N-diffusion with no n-well drawn returns that diffusion's net. So probe where
the conductor you mean is drawn. A point 1 dbu outside a shape still counts as
on it.

**What a probed gate reports.** The classes of a reported
`erc.floating_gate` do not all read the same:

| The finger is | The probe reports |
| --- | --- |
| a device gate wired to a source/drain through `LIG`/`LISD` only, no `V0` | `found: true`, the same `net` and `cluster_id` as a probe on that source/drain |
| a device gate with a channel and nothing on it (a real floating gate) | `found: true`, on a net whose only device terminals are gates: its own label if it carries one, else a `$N` placeholder (`net: null` on a layout that places child cells) |
| a dummy with a gate label | `found: true`, the label, on a net with no device on it |
| a dummy: gate over no active, unwired and unlabelled | `found: false`, exactly as empty space |

The last row is the limit to know. The extractor purges a net that has no
device terminal and no name, so `found: false` cannot by itself separate a
drawn dummy from nothing drawn there: a dummy is settled by its geometry (no
`Active` under the finger) or by its label, not by the probe.

**Settling a finger.** A probe row names a net and lists none of its
terminals, so a floating gate and a gate driven from a pin both read
`found: true` on a net that no source or drain touches. Read the rest of the
report with it. That comparison is by name, so **it needs a flattened file as
soon as the layout places child cells**, also for a device drawn in the top
cell (see "Layouts that place child cells" below). Labels can repeat, so on any
layout two unconnected nets can share a name in `devices[].nets`; probe both
and compare `cluster_id`.

- **Wired to a source/drain?** Look for the probed net in `devices[].nets`,
  comparing each device's `g` with every `s` and `d`. A second probe on the
  source/drain is no substitute: one drawn as `LISD` alone (no `V0`, no `M1`)
  reads `found: false` on `metal0`, and `LISD` is not a role.
- **A net that only gates use** is not yet a floating one: an input pin's
  gates read the same way. Check it for a pin or label (`nets[].pin`,
  `nets[].label_positions_um`) and for metal (a probe on `metal<i>` with the
  same `cluster_id`) before calling it floating.

**Layouts that place child cells.** A FinFET extraction keeps each child cell
as its own circuit, so `nets[]` and `devices[]` list the selected cell only.
Probes on such a layout are answered on a flattened copy of the top cell (a
second extraction) and find what probes on the flattened file find:

- `cluster_id` is **negative**. Compare it with the other `probes[]` rows of
  the same report; it indexes no `nets[]` row.
- an unlabelled net reads `net: null` with `found: true` (text output:
  `unnamed net (cluster_id N)`). The copy numbers its `$N` placeholders
  independently, and the same `$N` in `devices[]` or the netlist can be a
  different net, so none is reported.
- `devices[]` does not list the children's devices, and its net names are the
  hierarchical run's even for a top-cell device. Do not match a probe's `net`
  against it: flatten the layout, extract that file and probe it when you need
  `devices[].nets`.

**Columns across rows.** Because `poly` is the cut gate, two fingers that
share a column across a row boundary are two nets: a probe on each gives
different `cluster_id`s, or one `found: false`, where `klt erc` reports the
column as one gate. A point inside the `GCut` is `found: false` unless `LIG`
crosses it there.

### Not supported (refused by name)

`--pdk`/`--pdk-root`, `--top-cell-pins`,
`--abstract-cells`, `--abstract-cell-lef`, `--mom-net`,
`--critical-net`, `--parasitics-net`, `--def-pins`, `--pin-source-cells`,
`--subcircuit`, `--hierarchical-cells`, `--substrate-spreading` and
`--label-scope` (issue #9298) each exit 1,
naming the option.
None of them has a FinFET implementation. `--probe` (issue #10828) is
supported and reads this deck's own connectivity ("Reading a probed gate"
above). So are `--pins` and `--def-net-names` (issue #4559): they reuse the
planar declared-pin demotion and DEF net-name rename, which is what `klt
place-and-route`'s `post_route_spef` pass needs on a routed ASAP7 GDS. A
hard macro placed from an abstract LEF view contributes no devices on this
deck. With `--def-net-names`, a
named route connected only to such macro pins keeps its wire parasitics
when the device-free instances are purged. Ports keep their pins and
macro-to-macro nets stay internal. Without the option the purge still
drops these nets (issue #10321, see “Hard macros are abstracted” in
[`place-and-route.md`](place-and-route.md)). ASAP7 DRC is the separate
DRC-DSL deck `src/klayout_tools/decks/asap7.drc` (issue #2760; see
[`docs/cli/drc.md`](drc.md)), and `klt lvs` compares a FinFET deck with an
`nfin`-preserving reference reader (issue #2813; see
[`docs/cli/lvs.md`](lvs.md), "FinFET decks").

### Verification status

- **Automated** (`tests/test_asap7_finfet.py`): synthetic nFET/pFET
  fixtures cover 1, 3 and 4 fins, two and three fingers, LVT/SLVT classes,
  the exported card, distinguishable fin counts, and every refusal above. A
  pinned-corpus group, skipped with a reason when the PDK is not fetched,
  checks real cells' `(class, nfin, L)` against the CDL. It also runs a
  net-level `NetlistComparer` check (`NFIN` compared exactly) on `INVx1`,
  `NAND2xp5`, `AND2x2`, `DFFHQNx2` and `ICGx2`, plus the LVT library's
  model classes.
- **Probes** (`tests/test_asap7_finfet_probe.py`, issue #10828): a gate
  wired through `LIG`/`LISD` only, a floating gate, a dummy and a
  `GCut`-separated column, each read through `--probe`.
- **Corpus survey** (one-off, 2026-10-07): **191 of the 208** RVT cells
  that draw devices match their CDL at net level. That run joined the well
  net to `VDD` and `vsubs` to `VSS` by name, which is a comparison-side
  assumption. 11 cells draw parallel series stacks the CDL folds into one
  wider stack. 6 differ from their CDL only in series order. Both groups are
  LVS-comparison questions, resolved in #2813: `klt lvs` passes 191 cells with
  an explicit, disclosed bulk policy; the 11 folded-stack cells are listed as
  unsupported and the 6 series-order cells are adjudicated as a
  reference-vs-layout topology difference. 11 more of those 191 (#8084) differ
  from their CDL only in series order across two commutative inputs: they
  match standalone because the comparer swaps the two ports, and mismatch once
  the pins are anchored or a block wires them to asymmetric nets, so they are
  pinned too. The breakdown is 180 port-identity matches + 11
  `"series-order-port-swap"` = 191 unanchored matches, and 28 masters in
  `KNOWN_UNSUPPORTED_ASAP7_CELLS` across the three limitation tokens (see
  `docs/cli/lvs.md`, "Pinned ASAP7 RVT corpus").
- **Simulation is not verified.** The fleet host's ngspice-46 build rejects
  the ASAP7 `level = 72` BSIM-CMG cards, and no OSDI BSIM-CMG module is
  available. Simulating extracted ASAP7 netlists is tracked in #2814.

### ASAP7 passives: resistors and capacitors (issue #4469)

ASAP7 defines **no resistor-ID, capacitor-ID or MIM layer** (the pinned
`asap7.lyp` carries none), so passives on `--deck asap7` are a **klt
convention**, not PDK data. Without it a schematic `R`/`C` can never match,
because the layout side has nothing to extract them into.

| Role | Convention | Value |
| --- | --- | --- |
| Resistor (`RES`) | A segment of **M1** (19/0) covered by the klt-private marker `KLT_RES_MK` **112/0**; the terminals are the M1 beyond the marker. The body is cut out of M1 connectivity, so a resistor is never a silent short. | `R = rho * L / W` of the drawn segment, `rho = 131 ohm/sq` (**assumed**) |
| Capacitor (`CAP`) | A MOM drawn as **two separate M1 pieces** (plates or combs) under the klt-private marker `KLT_CAP_MK` **113/0**. The metal stays connected; each piece is one terminal. | `C = 2e-16 F/um^2 * marker area` (**assumed**) |

Both coefficients are **predictive/assumed placeholders** (the pinned
lambdapdk files publish no sheet resistance or capacitance density), exposed
as `ASSUMED_M1_SHEET_RHO_OHM_SQ` / `ASSUMED_MOM_AREA_CAP_F_UM2` in
`src/klayout_tools/decks/asap7.py`. Treat extracted values as model-relative,
not silicon-accurate. Layers 112/0 and 113/0 are **klt-private**: a layout
drawn for another flow that uses them would be reinterpreted. No cell in the
191-cell ASAP7 corpus draws them, so existing results are unchanged.

`devices[].params` reuses the existing shapes (`r_ohm`, `l_um`, `w_um` for
`RES`; `c_f` for `CAP`) and the SPICE output carries ordinary `R`/`C` cards;
no JSON field is added. A marker the deck cannot interpret is refused with a
named finding (`finfet_malformed_geometry`, location in um): a resistor body
that does not have exactly two terminals, a capacitor marker that does not
touch exactly two metal pieces, or a marker straddling two metal levels.
`klt lvs` compares `R`/`C` through the usual planar parameter handling (see
[`lvs.md`](lvs.md#finfet-decks-asap7-issues-2761-2813)).
Out of scope: poly/active resistors and MIM capacitors.

## Device rule provenance (issues #868, #867)

`klt drc`'s deck rules gained a machine-readable, per-rule provenance
citation in issue #747 (see [`docs/cli/drc.md`](drc.md)'s "Rule provenance
and the golden-pair manifest") — Epic #711's Phase 1. This is the same
mechanism's extension to the LVS/device-recognition side (Phase 2a):
[`RuleProvenance`](../../src/klayout_tools/decks/__init__.py) — the exact
type `DrcRule.provenance` uses — is now also a field on
[`ResistorDevice`](../../src/klayout_tools/decks/__init__.py),
[`CapacitorDevice`](../../src/klayout_tools/decks/__init__.py),
[`BipolarDevice`](../../src/klayout_tools/decks/__init__.py), and
[`DiodeDevice`](../../src/klayout_tools/decks/__init__.py), and MOS
recognition gets its own `ExtractionDeck.nfet_provenance`/
`pfet_provenance` pair (MOS has no per-entry list the way
resistor/capacitor/bipolar/diode do — a deck declares exactly one NMOS and
one PMOS recognition rule via its own `active`/`poly`/`nwell` fields, so the
two citations live directly on the deck).

For a device-recognition entry, `source_path`/`rule_id` typically cite the
PDK's **KLayout LVS deck** (a different upstream file than the DRC-side
`.lydrc`/`.drc` script `DrcRule.provenance` cites — sky130's `sky130.lvs`,
from a *different* upstream repo, `efabless/sky130_klayout_pdk`, than the
`fossi-foundation/open-pdks` mono-repo the DRC rules above come from) and
its official device-class name (e.g. `"sky130_fd_pr__nfet_01v8"`,
`"sky130_fd_pr__res_generic_po"`, `"sky130_fd_pr__model__cap_mim"`) as
`rule_id` — the LVS analogue of a DRC rule id, naming *which specific
device* an entry's geometry/coefficients were transcribed from.

`provenance` is populated for sky130's curated MOS (`nfet`/`pfet`), all
three resistor entries, both capacitor entries, and the one bipolar entry —
8 device rules total — see `decks/sky130.py`'s `EXTRACTION_DECK` for the
concrete citations. **Issue #904 (Epic #711 Phase 3a) backfills the
gf180mcu counterpart**: MOS (`nfet`/`pfet`), both resistor entries, the one
capacitor entry, the one bipolar entry, and both diode entries — 8 device
rules total, mirroring sky130's own count — see `decks/gf180mcu.py`'s
`EXTRACTION_DECK` for the concrete citations. Unlike sky130's citations
(which name an official upstream device-class name for every entry), the
generic `bjt` bipolar entry has no positively-identified official LVS
device-class name upstream (see `decks/gf180mcu.py`'s own docstring note),
so its `provenance` instead cites the DRM rule (`BJT.3`) that defines the
`DRC_BJT` marker geometry it recognises on. Like `DrcRule.provenance`, this
field is not (yet) surfaced in `klt extract`'s JSON output; it is queryable
only by a caller that imports `klayout_tools.decks` directly (e.g. a
coverage-audit script).

Issue #868 (Phase 2a, the rule-model pilot) validated one entry per named
device *class* against a golden layout→netlist pair (MOSFET: `nfet` only;
resistor: `res_generic_po` only; capacitor: `sky130_fd_pr__model__cap_mim`
only). Issue #867 (Phase 2b) extends this to **every** provenance-cited
device rule — `pfet`, `res_high_po`, `res_xhigh_po`,
`sky130_fd_pr__model__cap_mim_m4`, and the `pnp` bipolar, on top of the
three #868 already covered — mirroring Phase 1's width/spacing golden-pair
discipline applied to the LVS side: each device rule ships a minimal, hand-
computed synthetic layout, run through `run_extract`, asserting the
extracted netlist's device parameters exactly match a value computed
independently from the deck's own provenance-cited coefficient (or, for the
bipolar — whose citation is a fixed device-class-name selection with no
per-rule numeric coefficient the way a resistor's `sheet_rho_ohm_sq` or a
capacitor's `area_cap_f_um2` is — the correct device class and net
resolution). See `tests/test_lvs_device_provenance.py`, whose own
`test_golden_pairs_cover_every_provenanced_device_rule` (parametrized per
deck) enforces this 1:1 coverage: it fails if a future provenance-backfilled
device rule ships without a matching golden pair, mirroring
`tests/golden_deck/`'s own coverage test for `klt drc`'s rules. **Issue #904
(Epic #711 Phase 3a) extends this same golden-pair discipline to all eight
of gf180mcu's provenance-backfilled device rules** (MOS x2, resistors x2,
the one capacitor, the one bipolar, diodes x2), in the same test module.
Epic #711's Phase 2c (cross-checking the compiled sky130 LVS device rules
against the hand-written deck on the #520 corpus) is the next section;
Phase 3a's own gf180mcu counterpart follows it.

## sky130 native-deck (`sky130.lvs`) LVS device-extraction cross-check (issue #869)

Phase 1 (issue #747) resolved `klt drc`'s "cross-check against the
hand-written deck" not by hand-authoring a second Python DRC deck, but by
running KLayout's own native rule-deck runner (`run_drc_klayout_engine`,
`--engine klayout`, issue #565) against the real upstream `sky130A.lydrc`
script and diffing its violations against the compiled `DrcRule` deck's own
results on the same golden layouts — see [`docs/cli/drc.md`](drc.md) →
"Engine" → `"klayout"`. This section is the LVS-device-extraction
counterpart: `tests/helpers/extract_klayout_oracle.py`'s `run_extract_klayout_engine` (a Python
helper, not yet a `klt extract --engine` CLI flag — see "Scope" below) drives
`sky130.lvs` — sky130's single, directly-runnable native LVS/device-
extraction deck, resolved via `klayout_tools.pdk.lvs_deck_file` from the
same `libs.tech/klayout/lvs/` directory `klt pdk find` already discovers —
through the standalone `klayout` application binary and reads back the
device netlist it extracts, in a shape close enough to `run_extract`'s own
`devices[]`/`device_counts` to compare value-for-value.

**A native `.lvs` script is written for a complete LVS flow** (extract, then
`compare` against a reference schematic) and hard-requires a schematic to
exist at all — `run_extract_klayout_engine` always supplies a trivial
synthesized empty-`.SUBCKT` stub purely to satisfy that requirement; the
compare verdict itself is discarded (it is expected to report a mismatch
against the empty stub on every real fixture — that is not a failure, since
there is no trustworthy independent reference schematic to compare against
here; only the extracted netlist is used). Two `-rd` globals
(`net_only=true`, `top_lvl_pins=true`) disable the script's own default
`netlist.simplify` pass, which otherwise silently drops every extracted
device before the netlist is even written. Extracted parameter values are
corrected for a verified, fixed unit round-trip `kdb.NetlistSpiceReader()`
applies when re-reading `sky130.lvs`'s own SPICE writer output (length-typed
params `L`/`W`/`P`/`PS`/`PD` come back scaled ×1e6, area-typed `A`/`AS`/`AD`
×1e12) — see `run_extract_klayout_engine`'s own docstring for the full
mechanism.

**The "#520 corpus."** Issue #520 (Tiny Tapeout) is an open, unbuilt epic
with no vendored corpus anywhere in this repo (no `tt_corpus`-shaped fixture
directory, no vendored GDS). Following the same convention Phase 1's own
golden-pair manifest (`tests/golden_deck/`) and Phase 2a/2b's own golden
layout→netlist pairs (`tests/test_lvs_device_provenance.py`) already
established for this class of cross-check, `tests/test_lvs_native_extraction_
cross_check.py` reuses that synthesized-golden-layout convention as the
corpus stand-in — one minimal layout per device rule `EXTRACTION_DECK`
declares a `RuleProvenance` citation for (the same 8-rule set
`tests/test_lvs_device_provenance.py` already validates against the compiled
deck in isolation), extended where the native deck's own recognition
contract needed geometry (an implant layer, an exact SKU width) the existing
golden pairs did not draw.

**Results** (verified against a real, `volare`-fetched sky130A install,
`open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b` — the same commit
`sky130.py`'s own provenance notes cite — and a real KLayout 0.28.16
binary): **7 of the 8 provenanced device rules were run; 4 agree exactly, 3
disagree for a documented, already-known reason, 1 is deferred** (`pnp` —
the native deck's exact-area/exact-edge-length three-terminal device
selection needs bespoke geometry construction not completed within this
issue's scope; investigated and documented, not silently dropped). Every
non-exact disagreement is a *deliberate, previously documented* refinement
this deck already carries a code-comment citation for — `res_high_po`'s
two-term fit (issue #518) and `cap_mim`/`cap_mim_m4`'s perimeter term (issue
#512) — discovered independently by this cross-check, not introduced by it.
No *undocumented* disagreement was found on the 7 rules actually run.

> **Superseded revision (historical, `c6d73a3`).** Re-qualified 2026-10-29
> under open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` (ciel 2.6.1),
> issue #3420: `tests/test_lvs_native_extraction_cross_check.py` and the
> gf180mcu counterpart re-run under f6eeac7 with KLayout from the system
> package, all passing with no new disagreement; the figures above stay as
> measured under `c6d73a3`.

See
`tests/test_lvs_native_extraction_cross_check.py`'s own module docstring for
the full per-rule table and each test's docstring for the underlying
geometry/coefficient detail.

**Scope.** `run_extract_klayout_engine` is a Python helper used by this
cross-check's own test module (it lives in `tests/helpers/extract_klayout_oracle.py`),
and it is **not** the implementation behind `klt extract --engine`. Issue
#869's acceptance criteria asked for the cross-check to be run and reported,
not for a user-facing engine flag. That flag now exists — `--engine
klayout-runset` (issue #5481), see "Engine" above — but it was written as its
own module (`src/klayout_tools/extract_runset.py`) rather than by promoting
this oracle, which re-reads the runset's own SPICE output and carries per-PDK
unit-rescale workarounds that are appropriate for an oracle and not for a
product surface. This oracle stays test-only.
gf180mcu was out of scope for issue #869 (its device entries carried no
`RuleProvenance` citations yet to cross-check against at the time) — see the
next section for issue #904's own gf180mcu cross-check, once that
provenance backfill landed.

## gf180mcu native-deck (`gf180mcu.lvs`) LVS device-extraction cross-check (issue #904)

Epic #711 Phase 3a's own AC4: "if an existing hand-written gf180 deck exists
in klt, the compiled deck's agreement with it is measured on a corpus and
reported (not asserted)." This section is the gf180mcu counterpart of the
sky130 section immediately above, reusing the exact same infrastructure
(`run_extract_klayout_engine`) and reporting discipline.

**gf180mcu's native LVS deck is a single, directly runnable file.** For #904,
`klayout_tools.pdk.lvs_deck_file` resolved `libs.tech/klayout/lvs/gf180mcu.lvs`
in a `volare`-fetched `gf180mcuD` install, just as it resolves `sky130.lvs`.

The gf180mcu golden-pair DRC cross-check remains deferred because the manifest
tests do not yet run those fixtures through the native engine. Since #4002,
`klt drc --engine klayout|both --pdk <variant>`
resolves the family main script `tech/drc/gf180mcu.drc` as
`native_deck.kind: pdk_main_script`. Both engines completed a live
`--engine both` run on `gf180mcuA` (premise corrected 2026-11-18, issue #5720).

**A generalization `run_extract_klayout_engine` needed for a second PDK.**
sky130.lvs's own custom SPICE-writer delegate emits length/area parameters
as bare, suffix-less numbers, which `kdb.NetlistSpiceReader()` then
mis-reads as meters and rescales internally by a fixed, known factor
(1e6/1e12) that `run_extract_klayout_engine` was undoing unconditionally
(see "Unit round-trip" in that function's own docstring). gf180mcu.lvs uses
KLayout's own built-in `write_spice(...)` instead, which *does* write an
explicit engineering-notation unit suffix (`L=0.4U`, not a bare `L=0.4`) —
and the reader parses that suffix correctly, so the sky130-specific undo
would silently *mis*-scale every gf180mcu length/area parameter by a further
incorrect factor if applied unconditionally (verified empirically: a written
`L=0.4U` round-trips as plain `0.4`, not `400000.0`). Issue #904 adds a
`bare_length_area_units` parameter (default `True`, preserving pre-#904
sky130 behaviour exactly) so a caller can opt out for a native writer
confirmed to already emit unit-suffixed numbers. It also adds an `extra_rd`
parameter (a `{key: value}` mapping of additional `-rd` globals appended to
the invocation), needed below for gf180mcu's own MiM-capacitor variant
selection.

**Results** (verified against a real, `volare`-fetched gf180mcuD install and
a real KLayout binary): **5 of the 8 provenanced device rules were run; 4
agree exactly, 1 agrees with a documented refinement disagreement; 3 are
deferred** (investigated, not executed — the same "well-reasoned,
explicitly-documented scoping decision" issue #869 allowed for sky130's own
`pnp`).

- `nfet`/`pfet`: **exact** (L, W). The native deck's `mos4(...)` recognition
  needs an explicit `Nplus`/`Pplus` implant layer covering the active area
  that the compiled deck does not model — the gf180mcu counterpart of issue
  #869's own sky130 `nsdm`/`psdm` finding.
- `ppolyf_u`/`ppolyf_u_1k`: **exact** (R). Plain sheet-rho × squares on both
  sides; the native deck's default `$poly_res` (`'1k'`) already matches the
  compiled deck's own default flavour, so no `extra_rd` override is needed
  here.
- `npolyf_u`/`nplus_u`/`pplus_u` (issue #9403,
  `tests/test_extract_gf180mcu_unsalicided_resistors.py`): **exact** (R, L,
  W) with no `extra_rd` override, and the same `W` net -- the substrate for
  the first two, and the contacted Nwell for `pplus_u`.
- `cap_mim_2f0_m4m5_noshield`: **documented disagreement** — the native
  deck's raw single-term area coefficient (`2.0e-15` F/µm²) vs. the compiled
  deck's own refined two-term fit (`area_cap_f_um2=1.99e-15`,
  `perim_cap_f_um=2.383e-16`, issue #512's perimeter-term refinement) — the
  gf180mcu counterpart of issue #869's own `cap_mim`/`cap_mim_m4` finding.
  Needs `extra_rd={"metal_level": "5LM"}`: the native deck's own
  `$metal_level` global defaults to `'6LM'` (top-metal stack = Metal6/Via5),
  while `decks/gf180mcu.py`'s MiM capacitor models the 5LM variant (Metal4
  as the stack's bottom plate, per that module's own docstring) — without
  the override the native deck would not recognise a `Metal4` bottom plate
  as the MiM stack's conductor at all.
- `BJT.3` (the generic `bjt` bipolar) and both diodes
  (`gf180mcu_fd_pr__diode_nd2ps_06v0`, `...diode_pd2nw_06v0`): **deferred**.
  The native deck's bipolar recognition is a family of *exact-geometry*
  device classes gated on the emitter's drawn area **and** edge length
  simultaneously (e.g. an emitter within 0.5% of an exact 10×10µm square) —
  the same class of gap as sky130's own deferred `pnp`. The two diodes are
  topologically different devices than the compiled deck's simpler
  recognition: `diode_nd2ps_06v0`'s native `'P'` terminal is an `LVPWELL`
  region the compiled deck's own recognition never draws at all, and
  `diode_pd2nw_06v0`'s native `'N'` terminal requires an actual `Nwell`
  tap/tie region interacting with n+ diffusion, not just the bare `Nwell`
  polygon.

Every non-exact-agreement rule's disagreement/deferral is either a
*deliberate, previously documented* refinement this deck already carries a
code-comment citation for (issue #512, discovered independently by this
cross-check, not introduced by it), or a genuinely different native
device-recognition topology investigated and written up, not silently
dropped. See `tests/test_lvs_native_extraction_cross_check_gf180mcu.py`'s
own module docstring for the full per-rule table and each test's docstring
for the underlying geometry/coefficient detail.

## Overriding a deck's label layers (`--label-layer`, issue #2656)

A curated deck declares, per label role, the **one** GDS `(layer, datatype)`
pair it reads net/pin name *text* from: `metal_labels[i]` per metal level,
plus the optional `well_label`/`poly_label`. A real PDK layer map usually
declares more than one text purpose per conductor, so that declaration is a
*choice* the deck makes on the caller's behalf — and the two IHP decks in this
repo made it differently for the same conceptual field:

| Deck | Metal name text read from |
| ---- | ------------------------- |
| `sg13g2` | the `.text` purpose, datatype 25 (`Metal1.text` 8/25 … `TopMetal2.text` 134/25) |
| `sg13cmos5l` | the `.pin` purpose, datatype 2 (`Metal1.pin` 8/2 … `TopMetal1.pin` 126/2) |

Both values are correct for the layouts they were confirmed against — the
shared `.lyp` declares *both* purposes for every level. But a
placed-and-routed stream from a flow that wrote its names on the purpose the
deck does **not** read names nothing at all, and the failure is silent:
extraction succeeds, every net comes out with an anonymous `$N` placeholder
name, and because `make_top_level_pins()` promotes only *named* nets, the
whole top-level pin interface comes out **empty**. A layout-vs-reference
`klt lvs` against that netlist is then structurally impossible rather than
merely mismatched — the reference top circuit has ports, the extracted one has
none, so the two top circuits can never correspond however correct the layout
is. (The `warnings[]` entry from issue #1385 names the layers that *were*
scanned when a layout carries no recognisable label text at all; it is the
first thing to read when `pin_count` is unexpectedly 0.)

**A zero-label run names the text it skipped** (issue #11864). When no name
is read, and the stream carries text on another datatype of a layer number
one of the deck's label roles uses, `warnings[]` gains a second entry giving
each such datatype, the role that reads that layer, and the override that
reads the text instead:

```
text on datatype(s) this deck does not read named no net in 'TOP': 8/25 (label role 'metal0', read from 8/2). If it holds net names, read it with `--label-layer metal0=8/25` (each replaces that role's label layer, it does not add one). For a `klt place-and-route` layout, `klt extract --def-net-names` also names routed nets from the DEF net names their metal carries (issue #11864)
```

The entry is advisory: it changes no net, pin or `status`. It follows
`--label-scope` (under `top` only the top cell's own text counts), and
`--check --rerun` leaves it out of the comparison. When a role has several
unread datatypes, all are listed and the override uses the one with the most
distinct strings.

**The #1385 entry never contradicts `pin_count`.** Names can reach pins without
any label text, through `--def-net-names` or a global the deck synthesizes
such as `vsubs`. When the response reports at least one pin, the zero-label
entry says the pins take their names from another source, not that "0
top-level pins will be promoted". `--check --rerun` treats the two wordings as
equal, so a report committed with the earlier one still reruns as `match`.

`--label-layer <role>=<layer>/<datatype>` re-points one label role at the
purpose a given stream actually used, for one invocation:

```bash
# A routed sg13cmos5l GDS whose net/pin names are all on the `.text`
# (datatype 25) purpose, under a deck whose default is `.pin` (datatype 2):
klt extract routed.gds --deck sg13cmos5l -o routed.spice \
  --label-layer metal0=8/25 \
  --label-layer metal1=10/25 \
  --label-layer metal2=30/25 \
  --label-layer metal3=50/25 \
  --label-layer metal4=126/25
```

or, as a request document:

```json
{
  "schema": "klt.extract.request/1",
  "file": "routed.gds",
  "deck": "sg13cmos5l",
  "output": "routed.spice",
  "label_layers": {
    "metal0": [8, 25],
    "metal1": [10, 25],
    "metal2": [30, 25],
    "metal3": [50, 25],
    "metal4": [126, 25]
  }
}
```

**Roles.** `well` (`well_label`), `poly` (`poly_label`), and `metal<i>`
(`metal_labels[i]`) — one per level of the deck's own metal stack, 0-based and
index-aligned with it, so `metal0` is the level `contact` lands on (`Metal1`
on the IHP decks, `li1` on sky130). Every metal level is addressable whether
or not the deck declares a label layer for it. A role the deck has no slot for
is an application error naming the available ones, never a silent no-op — a
typo'd role would otherwise be indistinguishable from the zero-pin bug the
flag exists to fix:

```
klt extract: deck 'sg13cmos5l' has no label-layer role(s) named metal9
(available: well, poly, metal0, metal1, metal2, metal3, metal4)
```

**An override that cannot take effect says so.** A `metal<i>` override
whose conductor — the deck's `metals[i]` — draws no shape anywhere under the
selected top cell reads no net name, whatever text sits on the overridden
purpose: the names have no metal to bind to. That is the natural outcome of
reading `metal1` as the PDK's `Metal1` on a layout routed on the first level
alone, and it used to be silent — the issue #1385 "found 0 pin-name
label(s)" entry does not fire either, because the overridden layer carries
text. `warnings[]` now names the cause (issue #11715; `klt lvs` and
`klt pex` emit the same entry):

```
--label-layer re-points label role 'metal1' to 8/25, but that role's conductor 10/0 draws no shape under 'TOP', so the override reads no net name. Metal roles are indexed from the level `contact` lands on: metal0 is 8/0 on this deck (issue #11715)
```

The entry is advisory — `status`, the netlist and `pin_count` are exactly
what they were — and is quiet when the conductor is drawn (in the top cell
or any cell instanced below it), when the role is cleared with `none`, and
when no override is given. `--check --rerun` leaves it out of the
comparison, so a report committed before it existed reruns as `match`.

**It replaces, it does not extend.** The overridden purpose is read *instead
of* the deck's own, never in addition to it. That is deliberate: in the case
this exists for, the deck's default purpose carries foundry-cell-**internal**
pin text, and flattening those in-cell strings into top-level net names is
exactly the mis-naming `--top-cell-pins` exists to avoid. Pass
`<role>=none` to read no label layer for a role at all — the same mechanism,
for a role whose declared purpose carries text you do not want read.

**Only name text moves.** The deck's `metals`/`vias`/device-recognition layers
are untouched; connectivity, device recognition, and DRC are all unaffected. A
redirected label layer still binds to its *own* level's conductor region, so a
name drawn on `TopMetal1.text` still has to reach the net through the via
stack exactly as it would from `TopMetal1.pin`.

**It is per request, and recorded.** The deck's declared default is not
modified, so every other caller — and every committed golden report — is
unaffected. The override is echoed verbatim in the response's `label_layers`
field (`null` when the flag was never given), because `deck` alone no longer
answers "which purpose did this run read names from"; `klt extract --check
<report> --rerun` reads it back and replays the same purposes rather than
reporting the override itself as drift on every net name at once.

**Getting from here to `klt lvs` / `klt pex`.** Both verbs accept the same
override (issue #2686): `klt lvs` as the inline-extraction request field
`layout.label_layers` (same `{"<role>": [layer, datatype] | null}` shape as
this verb's request document), and `klt pex` as the same repeatable
`--label-layer` flag. Each echoes the applied mapping in its own report — see
[`lvs.md`](lvs.md) and [`pex.md`](pex.md):

```json
{
  "layout": {
    "file": "routed.gds",
    "deck": "sg13cmos5l",
    "top": "TOP",
    "label_layers": { "metal0": [8, 25], "metal1": [10, 25] }
  },
  "reference": { "netlist": "schematic.spice" }
}
```

Extracting first and handing `klt lvs` the netlist through its pre-extracted
`layout.netlist` + `layout.deck` path still works, and is the cheaper shape
for an LVS iteration loop, since the extraction is not re-run per comparison
(`layout.label_layers` is rejected on that shape — the netlist's names were
fixed when it was extracted):

```json
{
  "layout": { "netlist": "routed.spice", "deck": "sg13cmos5l", "top": "TOP" },
  "reference": { "netlist": "schematic.spice" }
}
```

**When to change the deck instead.** This is an escape hatch for a stream
whose purpose convention differs from the deck's, not a substitute for a wrong
deck default. If a family's layouts are *consistently* labelled on the purpose
the deck does not read, fix the deck — see
`src/klayout_tools/decks/sg13cmos5l.py`'s own "Settled by #2656" docstring
note for why that deck kept `.pin` (neither purpose is wrong there, so moving
the default would only relocate the same failure onto the layouts it was
confirmed against).

## Top-cell label scope (`--label-scope`, issue #9298)

Extraction is flat: every conductor, via, device-recognition and label layer
is one flattened collection over the chosen top cell, and the layout's cells
are inlined into the one top circuit. For geometry that is exactly what a
flat compare wants. For **labels** it has a side effect: a label drawn inside
an instanced sub-cell lands on whatever parent net touches that point and
joins its string onto the net's name. A sub-cell's port names -- correct when
it was checked standalone -- leak into the parent's naming as soon as it is
instanced.

A buffer built from two labelled inverters shows every symptom at once. The
child carries `A`, `Y`, `VPWR`, `VGND`; the top wires `inv1.Y` to `inv2.A`
and labels its own `A`, `Y`, `VPWR`, `VGND`:

- the net between the child pins is named `A|Y` (child `Y` of `inv1`, child
  `A` of `inv2`) and, being a named net, is promoted to a top-level **pin**
  the reference never declared -- `klt lvs` reports `layout_only_pins:
  ["A,Y", ...]`, and `options.strict_top_level_pin_count` makes it a mismatch;
- `A` and `Y` each name two separate nets (the parent's port and the internal
  node), so `split_net_labels[]` reports both;
- `merged_net_labels[]` reports `A|Y` as two labels shorted onto one net.

`--top-cell-pins` only demotes such pins *after* naming: it keeps the
`A|Y` net internal, but the joined name stays, a child label landing on a
top-labelled net still renames that port (`P|VPWR`), and the split-label
findings stay. `--label-scope top` removes the cause: only the text drawn
**directly in the resolved top cell** (the `--top` cell, or the layout's sole
top) is attached to the connectivity graph, on the deck's label layers as
`--label-layer` resolves them. Nothing below an instance boundary can name a
net, so the extraction is that of the same layout with the child text
deleted -- the "strip the leaf cells before composing" workaround the issue
reports, without the stripped copies:

```bash
klt extract buf.gds --deck sky130 -o buf.spice --label-scope top
```

or, as a request document:

```json
{
  "schema": "klt.extract.request/1",
  "file": "buf.gds",
  "deck": "sky130",
  "output": "buf.spice",
  "label_scope": "top"
}
```

**What changes, and what does not.** Only the label collections narrow.
Conductors, vias and device recognition are still read recursively, every
child cell is still inlined into the top circuit, and the written SPICE is
byte for byte that of the child-text-stripped control. The scope follows the
*resolved* top: with `--top <cell>`, that cell's own labels are the ones
read, whether or not it is the stream's only top. `--top-cell-pins`,
`--pins`, `--def-pins`, `--pin-source-cells`, `--rename-declared-pins` and
`--abstract-cells` keep their contracts; `--top-cell-pins` has nothing left
to demote under the scope.

**Genuine top-cell conflicts still surface.** Two different labels drawn in
the top cell on one net still merge (`A|B` in `merged_net_labels[]`), and one
top-cell label on two disconnected nets still splits (`split_net_labels[]`):
the scope removes sub-cell text, not the top cell's own diagnostics.

**Disclosure.** An applied scope is echoed as the response's `label_scope`
field (`"top"`), and `warnings[]` carries one entry stating that the
extraction is flat, how many labels the top cell contributed, and how many
sub-cell labels were ignored:

```
extraction is flat: every cell under 'BUF' is inlined into the top circuit,
and --label-scope top named nets from the 4 label text(s) drawn directly in
'BUF' on this deck's label layers only -- 12 label text(s) inside instanced
sub-cells (A, VGND, VPB, VPWR, Y) were ignored. ... (issue #9298)
```

The zero-label diagnostic (issue #1385) reads the scoped inventory: a top cell
that labels nothing is reported as `found 0 pin-name label(s) drawn directly
in 'BUF' ... under --label-scope top`, naming the count of ignored sub-cell
labels, instead of being satisfied by text that exists only below it.

**Getting from here to `klt lvs`.** `klt lvs` exposes the same scope as the
inline-extraction request field `layout.label_scope: "top"` (see
[`lvs.md`](lvs.md)); its report echoes it, discloses the flat extraction in
`warnings[]`, and `--check --rerun` replays it. The layout side is flat
either way -- `options.flatten_layout` only flattens an already-hierarchical
*netlist* -- so compare against a flat reference, or pass
`options.flatten_reference: true` for a hierarchy-bearing one. The
pre-extracted `layout.netlist` shape rejects the field: its names were fixed
when it was extracted, so extract with `--label-scope top` first.

**Refused where it cannot apply.** A value other than `top` is an application
error (exit 1) naming the accepted value, never a silent default;
`--engine klayout-runset` (the runset owns its extraction) and FinFET decks
refuse the flag by name. `klt extract --check <report> --rerun` replays the
scope from the committed `label_scope` echo, and rejects a recorded value
that is not `top`.

## Point-to-net probes (`--probe`, issue #2986)

Ask which extracted net lies under a point, answered on the extraction the
command already performs:

```bash
klt extract routed.gds --deck gf180mcu --def-net-names \
  --probe 'name=east_end,layer=metal3,x=12.4,y=-4.0' \
  --probe 'name=macro_pin,layer=metal3,x=40.0,y=-4.0'
```

`--probe` is repeatable; every key (`name`, `layer`, `x`, `y`) is required. `x`
and `y` are micrometres in the top cell's frame — the frame `nets[].
label_positions_um` already uses — and negative coordinates are fine. A
request document carries the same thing as a `probes` array of
`{"name", "layer", "x", "y"}` objects (or the flag's own spec strings).

**Why not compare net names.** Under `--def-net-names` the DEF name replaces
the text labels, so a label check passes on a broken layout and fails on a
good one, and an unlabelled conductor has no name to compare at all. A probe
returns the net the extractor itself resolved, so two probes prove two places
are one net when they share `cluster_id` — which also separates distinct nets
that happen to share a name (see "Net-name collisions from internally-repeated
sub-cells").

**`layer` roles.** The same vocabulary as `--label-layer`: `well`, `poly`, or
`metal<i>`. `i` is 0-based and index-aligned with the deck's metal stack, so
`metal0` is the level `contact` lands on. The mapping to PDK names is therefore
deck-specific, not the PDK's own numbering:

| deck | `metal0` | `metal1` | `metal2` | `metal3` | `metal4` | `metal5` |
|------|----------|----------|----------|----------|----------|----------|
| `sky130` | `li1` | `met1` | `met2` | `met3` | `met4` | `met5` |
| `gf180mcu` | `Metal1` | `Metal2` | `Metal3` | `Metal4` | `Metal5` | — |

(`klt extract` quotes the deck's own role list when it rejects an unknown one.)
`well` is tried against `nwell` then the tap region, as for labels; a FinFET
deck has no tap conductor, so there `well` is the n-well alone.

**JSON.**

```json
"probes": [
  {"name": "east_end", "layer": "metal3", "x_um": 12.4, "y_um": -4.0,
   "found": true, "net": "_019_", "cluster_id": 17},
  {"name": "macro_pin", "layer": "metal3", "x_um": 40.0, "y_um": -4.0,
   "found": false, "net": null, "cluster_id": null}
]
```

- `net` is exactly the `nets[].name` of that net and `cluster_id` its
  `nets[].net_id`, both read after every rename (`--def-net-names`, `--pins`,
  `--rename-declared-pins`) and purge pass, so they always match `nets[]` --
  except on a FinFET layout that places child cells. There `cluster_id` is
  negative and belongs to `probes[]` alone, an unlabelled net has `net: null`
  with `found: true`, and `net` is not to be matched against `nets[]` or
  `devices[]` ("Reading a probed gate" below).
- `cluster_id` is stable within one run only; do not store it across runs.
- Output is in request order. A malformed spec, a missing key or a duplicate
  `name` is an application error (exit 1, the standard error envelope), as is a
  `layer` the deck has no role for.
- A FinFET deck takes `--probe` too and answers on its own connectivity, the
  one place a dummy gate, a gate wired through the middle of line and a real
  floating gate read differently: see "Reading a probed gate" below, under
  "ASAP7 FinFET extraction".

**`found: false` is never an error and never a guess.** It is reported for a
point on empty space, inside a masked black-box region, or on a wire the
extractor purged as floating (no pin, device terminal or label, so it has no
entry in `nets[]` to name). A point exactly on a polygon edge counts as on it.
Probing inside `--abstract-cells` bodies is not a supported query: the body is
a black box, and what comes back there is whatever the preserved cover and the
parent's wiring resolve to.

A probe's net can also be *selected* for the parasitics passes of the same
run, with `--parasitics-net probe:<name>` / `--critical-net probe:<name>` —
see "Selecting a net by probe" below.

The field is additive, so `schema_version` does not move
(`docs/json-contract.md`: only a non-additive change bumps it).

## Top-cell-only pin promotion (`--top-cell-pins`, #291)

This section and the three after it (`--pins`, `--def-pins`,
`--pin-source-cells`) all **reconcile** the promoted-pin set once you already
know which net is the true interface — by name, by a DEF `PINS` list, or by
cell nesting/physical label. None of them help *discover* that interface
when the names themselves are ambiguous (e.g. several internally-repeated
sub-cells collide onto one shared name) — see "Net-name collisions from
internally-repeated sub-cells" below for `nets[].net_id`/`pin_index`/
`label_positions_um`, which exist for exactly that discovery step.

Extraction ends by turning named nets into the top circuit's `.SUBCKT` pins
(KLayout's `Netlist.make_top_level_pins()`). Because extraction is flat, "named
net" includes any net that is named only because a label sits inside an
**instanced sub-cell** — labels that were that sub-cell's own port names when it
was checked standalone, and are ordinary internal nodes once it is instanced.
Left unqualified, those sub-cell labels leak out as spurious **parent** pins, so
composing a verified sub-cell into a larger cell (the normal hierarchical-reuse
story) forces the reference netlist in a downstream `klt lvs` to declare those
internal nodes as ports just to make pin counts match.

`--top-cell-pins` changes which labels are allowed to promote: only labels drawn
**directly in the top cell** become pins. A net named solely by a label found
below an instance boundary keeps its net *name* (still useful in the written
SPICE and in `nets[]`) but is **not** promoted to a pin — it stays the internal
node it actually is once instanced.

`klt pex --top-cell-pins` passes the flag straight through to the DUT
extraction a post-layout comparison re-simulates (issue #9556; echoed as
`extraction.top_cell_pins`) — see [`pex.md`](pex.md), "Choosing which net
becomes a pin".

**How the extractor identifies top-cell ports.** With `--top-cell-pins`, the
extractor probes the conductor at each top-cell label's position. A label
directly over an instance's metal can mark that net as a port. A label in
empty space marks nothing. A separate child net whose naming labels are all
inside instances stays internal, even when a top-level pad has the same name.
This also applies to nets with multiple labels. A physical substrate tie
retains its `connect_global` port, including when its own label is inside
an instance.

For example, a top-cell `vdd` pad and a disconnected transistor supply
labelled `vdd` in a child produce one `vdd` port. Both nets keep the drawn
name in `nets[]`. The child's row has `pin: false` and `pin_index: null`.
In SPICE, the top-cell pad gets `vdd` and the internal supply gets a distinct
name such as `vdd$1`. A demoted island without a device terminal drops out
of the resulting netlist.

With the flag, the warning lists names of nets kept internal. The default
promotion warning identifies label strings found exclusively below the top
cell. The `--pins`, `--def-pins`, and `--pin-source-cells` filters retain
their existing name matching. In particular, `--def-pins` keeps same-named
disconnected pins visible for split-net diagnosis (#2000).

A flat layout (no instances), or any layout whose pin labels all live in the top
cell, has an empty below-top set: `--top-cell-pins` is then a no-op and no
warning fires. `klt lvs` exposes the same control as the `layout.top_cell_pins`
request field (see [`docs/cli/lvs.md`](lvs.md)). The flag demotes *after*
naming, so a child label still renames the parent net it touches; to keep
sub-cell labels out of naming altogether use `--label-scope top` ("Top-cell
label scope" above).

### DEF→GDS-merged (`klt place-and-route`) layouts (#1385, #1390)

`--top-cell-pins`'s "only labels drawn directly in the top cell" heuristic is
sized for a **hand-drawn hierarchical** layout, where a sub-cell's own
internal pin labels genuinely live inside that instance's own cell view. A
layout produced by `klt place-and-route`'s own LEF/DEF → GDS merge is
structurally different: DEF's `NETS` section records every net's physical
pin connections as `(component, local-pin-name)` pairs, and every one of
those connection points ends up geometrically **in the top cell** once the
design is flattened by routing — indistinguishable, by cell-nesting depth
alone, from a genuine DEF `PINS`-section top-level port. `--top-cell-pins`
is a structural no-op against this case (the below-top set is always empty
for a fully-flattened layout — see above), and `make_top_level_pins()`
promotes every one of those DEF-`NETS` connection-point labels right
alongside the real top-level ports, including collided, comma-joined names
where two or more distinct labels land on the same electrical net (surfaced
separately as `merged_net_labels[]`, see
["Merged net labels"](#merged-net-labels-issue-470) above).

**`--def-pins` (issue #1390, below) is the automatic fix for this**: it
derives the design's genuine top-level port set directly from the routed
DEF's own `PINS` section — the same file `klt place-and-route` already wrote
— and applies it as a per-net reconciliation, no hand-derived `--pins` list
required. See ["DEF-derived declared pins"](#def-derived-declared-pins---def-pins-issue-1390)
below for the full mechanism and a worked example against a real macro-scale
corpus fixture.

**IHP `sg13cmos5l` output needs one of these options** (issue #11864). The
router's pin and net text follows the PDK's DEF layer map, so it sits on
datatype 25 (`Metal1` 8/25 … `TopMetal1` 126/25), while the deck reads
datatype 2 by default. A plain `klt extract --deck sg13cmos5l` of that stream
therefore promotes no pin from it, and `warnings[]` names the datatypes. Use
either:

- `--def-net-names`, which names routed nets from the DEF. It names *every*
  routed net, so add `--def-pins` to keep only the design's own ports.
- `--label-layer metal0=8/25 …`, listing the roles the warning names. Without
  `--abstract-cells`, standard-cell pin text on the same datatype is flattened
  into net names too; add `--label-scope top` to read the top cell's text
  alone.

What else is implemented, so this failure mode is never silent even without
`--def-pins`:

- If the layout carries **zero** text on any of the target `--deck`'s own
  label layers anywhere in the cell tree, `warnings[]` says so explicitly and
  points at `klt layers` and, for a `klt place-and-route` layout
  specifically, at `request.io.layer_h`/`io.layer_v` — the observed
  real-world trigger is an I/O-pin-layer choice that lands on a GDS layer the
  target deck never scans for pin-name text at all (issue #1385's root
  cause). This is a whole-layout check, independent of any flag. Text on an
  unread datatype is named as well, and the entry's wording follows the
  response's `pin_count` (issue #11864, see "Overriding a deck's label
  layers" below).
- After every promotion/demotion pass above has run (`make_top_level_pins()`,
  `--top-cell-pins`, `--pins`/`declared_pins`, `--def-pins`), if the top
  circuit ends up with **zero** top-level pins for *any* reason, `warnings[]`
  says so — `klt lvs`'s `NetlistComparer` has no net/device anchor to seed
  correspondence with zero top-level pins, and otherwise reports a full
  mismatch with no hint the root cause is upstream pin promotion rather than
  device extraction disagreement.
- `merged_net_labels[]` (issue #470, see below) already reports every net —
  promoted to a pin or not — whose name is a multi-label collision, which is
  usually the first visible symptom of the DEF-`NETS`-vs-`PINS` ambiguity
  above.

`--pins`/`declared_pins` (below) remains the manual fallback when the DEF is
not available (or a caller wants a hand-curated interface list for some
other reason) — it is unchanged by `--def-pins`'s addition.

## Declared pin set (`--pins`, #514)

`--top-cell-pins` filters labels by **which cell** they were drawn in — the
right axis when interface and internal labels live at different hierarchy
levels. It does nothing when they are all drawn in the same cell, which is
the normal shape for a hand-routed overlay: naming an **internal node** of a
lumped schematic device (e.g. one tap of a metal-option ladder the reference
netlist models as a single series device, wired for documentation) still
promotes it to a top-level pin. A pinned internal node blocks `klt
lvs`'s `options.combine_devices` from folding the series chain through it —
the reference's one device becomes several unpairable extracted devices, and
`klt lvs` reports `device.unmatched` mismatches whose cause is not otherwise
attributed anywhere in the report.

`--pins A,B,VDD,VSS` (a comma-separated list of net names) declares the
**intended interface** explicitly, per net rather than per cell: a promoted
net matches the declared set when **any** one of its comma-joined component
labels is in the set (issue #1687 — not a whole-string match), and every
net that matches none of its labels keeps its name (still visible in the
written SPICE and in `nets[]`) but is demoted to an internal node instead
of being promoted to a pin. A declared name that matched no promoted net's
label set is reported in `warnings` rather than silently ignored (a likely
typo). Applied *after* `--top-cell-pins`'s own reconciliation — it can only
further restrict the promoted set, never re-promote a net `--top-cell-pins`
already kept internal.

Omitting `--pins` (the default) skips this reconciliation entirely: every
named net still promotes to a pin, byte-for-byte identical to extraction
before this flag existed. `klt lvs` exposes the same control as the
`layout.declared_pins` request field (a JSON array of net name strings —
see [`docs/cli/lvs.md`](lvs.md)).

**A declared name can match more than one physically disconnected net**
(issue #2000). Because the reconciliation above demotes by net *name*, two
electrically disjoint nets that happen to carry the identical drawn label
(e.g. a power rail split by a routing gap into two separate islands, each
independently labelled `VDD`) both survive whenever that shared name is
declared — neither is demoted, since demoting by name would remove *both* or
neither, and dropping one arbitrarily would risk hiding a genuine split-net
connectivity defect from a downstream `klt lvs` reference netlist. `nets[]`
carries both as distinct entries (their own `net_id`s), `pin_count` can
therefore exceed `len(declared_pins)`, and the written `.SUBCKT` disambiguates
the repeated name with KLayout's own `$1` suffix (e.g. `VDD VDD$1`). A
dedicated `warnings` entry names any declared pin hit this way, so the
condition is visible without diffing the `.SUBCKT` port list by hand.

**Matching is per-label, not per whole net name** (issue #1687). KLayout's
flat extraction joins every distinct text label found on one electrical net
into a single, comma-separated `Net.name` (see
["Merged net labels"](#merged-net-labels-issue-470) above) — e.g. a library
cell's own pad label plus a top-level wire's label landing on the same pad
composes into `en,en1`. `--pins` used to compare a declared name against
that *whole* joined string, so no declared name could ever match a
multi-label net, and — because `--pins` is itself a comma-separated list —
no `--pins` value could even spell one (`en,en1` parses as two separate
declared names, neither of which equals the net's actual name). `--pins`
now matches whenever **any** one of a net's comma-joined component labels
is a declared name, the same any-label match `--def-pins` (below) already
used — so `--pins en1` promotes the `en,en1` net directly, without needing
to spell the joined name at all, and stays correct if a *future* extra
label lands on that same net.

Note that `nets[].name` and the written SPICE report that same joined name
through `spice_safe_net_name`, which escapes it with `|` instead of `,`
(`en|en1` — see ["Merged net labels"](#merged-net-labels-issue-470) above).
Declare the individual label(s) you actually care about (`--pins en1`)
rather than pasting that reported, pipe-escaped form back into `--pins` — a
pasted `en|en1` is one (never-matching) component label, not two.

## DEF-derived declared pins (`--def-pins`, issue #1390)

`--pins` needs the caller to already have the design's port list in hand.
For a `klt place-and-route`-produced layout that list already exists — it is
the routed DEF's own `PINS` section, the same file `klt place-and-route`
wrote at `response.def_path`. `--def-pins <path-to-def>` parses that section
directly (`place_and_route.def_pin_names`, the same scan `klt
place-and-route`'s own internal post-route SPEF pipeline already relies on,
issue #961) and applies it as the declared pin set — no hand-derived `--pins`
list required. This is the automatic path issue #1385 left open (see
["DEF→GDS-merged layouts"](#defgds-merged-klt-place-and-route-layouts-1385-1390)
above): the practical fix for the "every DEF `NETS` connection point promotes
right alongside the real top-level ports" failure mode, scoped specifically
to a `klt place-and-route`-originated layout (it needs that DEF file to
exist).

**A record named differently from its net declares one port with two
spellings (issue #12590).** A DEF pin record is `- <pinName> [+ NET
<netName>] ... ;`. The declared set is keyed by the **net** name, which is
what `def_pins` echoes and what a SPEF `*PORTS` list spells. The text a
DEF→GDS merge draws on the port's pad is the **record** name, though, and the
two differ whenever synthesis kept a port and the net driving it apart:

```
- in  + NET in    + DIRECTION INPUT  + USE SIGNAL ;
- out + NET u.out + DIRECTION OUTPUT + USE SIGNAL ;
```

So a conductor carrying either `out` or `u.out` is the port `u.out`. It is
promoted under whichever name it carries, and the declaration counts once
even when both labels sit on one conductor. Which name the net ends up with
decides what `klt lvs` can anchor: a pad labelled `out` writes `.SUBCKT top
in out`, which pairs with a reference port `out`; one named `u.out` (by its
label, or by the DEF net-name property under `--def-net-names`) writes
`u_out`, which matches the reference's internal net and not its port. Before
this, only `u.out` was accepted, so the pad labelled `out` was demoted and
the port was missing from the `.SUBCKT`. A net name always stands for its
own record: `- b + NET c` does not make the label `b` a spelling of `c` when
another record's net is `b`. `--rename-declared-pins` still renames to net
names only.

`--def-pins` reuses `--pins`'s own any-component-label reconciliation
(issue #1687) rather than a whole-string match. KLayout's flat extraction
joins every distinct text label found on one electrical net into a single,
comma-separated net name (`Net.name` — see
["Merged net labels"](#merged-net-labels-issue-470) above), and in a
densely-routed DEF-merged layout *most* nets — port or not — carry two or
more such labels: a genuine top-level port's net carries both the DEF
`PINS`-declared label and whichever local instance pin label it physically
connects into, and an ordinary internal net carries a driver's local
output-pin label together with a receiver's local input-pin label. Measured
live against this repo's own routed `gcd` corpus fixture: of 752 pins the
unrestricted default promotes, 494 carry a joined name (e.g. `Y|clk` — `|`
here and in the written netlist, `Net.name`'s own internal spelling is
comma-joined, see `spice_safe_net_name`). So `--def-pins` keeps a promoted
net whenever **any** of its joined component labels is a declared DEF pin
name, not only when the whole joined name matches verbatim — every other
currently-promoted net is demoted, exactly as `--pins` demotes on a miss.
A `warnings` entry lists any net demoted this way, and a separate entry
lists any `--def-pins` name that matched no promoted net's label set. A
third entry mirrors `--pins`'s own (issue #2000): any `--def-pins` name that
matches 2+ physically disconnected nets sharing a drawn label — see
["Declared pin set"](#declared-pin-set---pins-514) above for the full
mechanism and why neither net is demoted in that case.

```
$ klt place-and-route pnr_request.json --format json | jq -r .def_path
/path/to/gcd.def
$ klt extract /path/to/gcd.gds --deck sky130 --def-pins /path/to/gcd.def --format json
```

Applied *after* `--pins`/`declared_pins`'s own reconciliation when both are
given (an unusual combination — normally only one or the other is needed) —
it can only further restrict, never re-promote a net `--pins` already kept
internal. Omitting `--def-pins` (the default) skips this reconciliation
entirely, byte-for-byte identical to extraction before this flag existed. A
given path with no parseable DEF `PINS` section is a clean error (exit 1),
not a silent no-op — unlike `--def-net-connections`'s tolerant "absence is
not proof of zero" convention, a caller passing `--def-pins` has explicitly
asked for its restriction to apply, and silently skipping it would demote
*every* promoted pin instead of the intended subset.

`--top-cell-pins` and `--def-pins` are not mutually exclusive — combining
them is harmless (the below-top-label pass is a structural no-op on a
DEF-merged layout, see above) but does not need to be done, since
`--def-pins` alone already covers the DEF-merge case fully.

`klt pex --def-pins <path-to-def>` passes the flag straight through, the
path read from the working directory as here (issue #9556; the derived
names are echoed as `extraction.def_pins`) — see [`pex.md`](pex.md),
"Choosing which net becomes a pin".

## Renaming promoted pins to their declared name (`--rename-declared-pins`, issue #2854)

`--pins`/`--def-pins` reconciliation (above) only *demotes*: a promoted pin
net whose conductor carries several drawn labels — typical when a macro
labels its internal nodes and the parent adds its own boundary label on the
same conductor — keeps KLayout's comma-joined `Net.name`, written `VGND|g_vss_m1|...|vss`.
The declared name is only one component of that string, and every pin-name
consumer matches names exactly — `klt lvs`'s `options.anchor_top_level_pins`
(#2692) in particular — so such a pin can never pair with a reference pin
named `vss`. Callers had to rewrite the netlist text after extraction
(split on `|`, rename when exactly one component is a declared pin, refuse
when zero or several are). `--rename-declared-pins` moves that rule into
extraction itself:

- **Exactly one declared component** and the name differs: the net is
  renamed to the declared name (the pin's cosmetic name follows). The
  written `.SUBCKT` header, `nets[]`, `devices[].nets[...]`, the
  parasitics passes and every downstream consumer all see the declared
  spelling — the rename runs after the purge and before anything reads a
  net name, the same window the dotted-name rewrite (issue #2145) uses.
- **Two or more declared components**: *reported, never repaired* — one
  conductor carrying two declared interface pins is a **short between
  interface pins**, a layout defect rather than a naming artifact. The net
  keeps its joined name and an `error`-severity
  `declared_pin_short` finding is emitted in the `pin_renames` block,
  mirrored into `warnings` with the `ERROR:` prefix. `klt lvs` surfaces
  the same condition as a `pin.declared_short` `mismatches[]` entry.
- **A rename whose target name another net in the same circuit already
  carries**: skipped and reported (`declared_pin_rename_collision`,
  `warning` severity) — never a silent merge and never two same-named
  nets. A second net squatting on a declared name is itself a finding (a
  demoted internal net, or a physically disconnected island carrying the
  same label).

Every rename performed is disclosed twice: an aggregate `warnings` entry
listing each `'joined name' -> 'declared name'` pair, and the additive
`pin_renames` response field — `null` unless the flag was given, otherwise
`{"declared": [...], "declared_pins": [...] | null, "def_pins": [...] | null,
"renamed": [{"from", "to"}, ...], "findings": [...]}`. `declared_pins` and
`def_pins` echo each original argument on its own (`null` for "flag not
given", a list — `[]` included — for "flag given"), and are what
`--check --rerun` replays both demotion passes from, together with the
always-present `rename_declared_pins` boolean echo; `declared` is the union
of `--pins`/`--def-pins` — the rename pass's own matching set, retained for
readers (the two sets are not interchangeable: `--def-pins`'s demotion only
further restricts what `--pins` kept, and it alone runs the
`def_pin_promotion` report).

The pass applies after every promotion/demotion reconciliation
(`--top-cell-pins`, `--pins`, `--def-pins`, `--pin-source-cells`) and after
the purge, so it only ever renames a net that survived as a promoted pin on
a net a caller actually sees. A pin net already carrying exactly its
declared name (the common single-label case) is a no-op, reported nowhere.
Omitting the flag (the default) is byte-identical to extraction before this
flag existed; passing it with neither `--pins` nor `--def-pins` is a clean
error (exit 1), not a silent no-op — there is no declared set to rename to.

`klt pex --rename-declared-pins` passes the flag straight through (its
effective value is echoed as `extraction.rename_declared_pins`), and
`klt lvs` exposes it as `layout.rename_declared_pins` (a boolean, alongside
`layout.declared_pins`) — see [`docs/cli/lvs.md`](lvs.md).

### `def_pin_promotion`: how the declared port set actually landed (issue #2473)

`--def-pins` also reports its own outcome as a machine-readable top-level
field, `null` unless the flag was given:

```json
"def_pin_promotion": {
  "declared": 48,
  "promoted": 2,
  "unmatched": ["A", "B", "..."],
  "findings": [
    {
      "severity": "error",
      "code": "def_pin_geometry_outside_connectivity_graph",
      "layer": 67,
      "datatype": 16,
      "pins": ["A", "B", "..."],
      "declared_pin_count": 48,
      "promoted_pin_count": 2,
      "message": "..."
    }
  ]
}
```

`declared` is the size of the DEF's own `PINS` set, `promoted` how many of
those names matched a promoted net's label set, and `unmatched` (sorted) the
residue — the same names the "matched no promoted net's label set" warning
already lists, without parsing prose. All three count **net** names, one per
declaration: two records on one net are one, and so is a record whose two
names differ.

`pin_names` (issue #12590) is present **only** when the DEF has a record
named differently from its net, so a report on any other DEF is unchanged.
It maps each such net name to its record name(s), sorted:

```json
"def_pin_promotion": {
  "declared": 3,
  "promoted": 2,
  "unmatched": ["u.extra"],
  "findings": [],
  "pin_names": {"u.extra": ["extra"], "u.out": ["out"]}
}
```

Read it two ways. It says which second spelling the run accepted for a
declaration: here a pad labelled `out` counted as `u.out`. And it turns an
`unmatched` net name back into the DEF pin a designer knows it by: the
unpromoted port is the record `extra`. A net name absent from `pin_names` is
its own record name.

```
$ jq -r '.def_pin_promotion | .pin_names as $p
         | .unmatched[] | ($p[.] // [.])[]' report.json
extra
```

The prose warning names both (`u.extra (pin extra)`), and `--check --rerun`
reads `pin_names` back, since the `def_pins` echo holds net names alone.

**`findings` is the `error`-severity part**, and it is scoped to one specific
defect rather than to every unmatched name: a declared port whose pin-name
label is *measured* to name no net at all (`LayoutToNetlist.probe_net` at the
label's own composed-frame position, the same probe `--pin-source-cells`
uses) while geometry does sit under it on a layer/datatype this deck's
connectivity graph never reads. That port does not electrically exist in the
extracted netlist, and nothing else in the chain catches it: `klt drc` has no
rule against a label drawn over no conductor, and `klt lvs`'s structural
comparer reports `status: "match"` for a layout missing top-level pins
(pinned deliberately — gating LVS on a layout-vs-reference pin-count
disparity would false-positive on every legitimate design whose counts differ
for other reasons). Each finding is mirrored into `warnings[]` prefixed
`ERROR:`, so a `--format text` caller sees it too.

The offending geometry is looked for on a deliberately narrow candidate set:
a **different purpose (datatype) of a GDS layer number this deck does read**
— `67/16` when the deck reads `67/20`/`67/5`, say. That is exactly the
mechanism being diagnosed (the port rectangle landed on its own layer's LEF
`PIN`/`LEFPIN` purpose instead of its conductor purpose), and it keeps the
full-die marker polygon every real DEF→GDS merge carries out of the findings
list: open_pdks' own `sky130A.map` ends with `DIEAREA ALL 235 4`, so `235/4`
covers the whole die, is equally invisible to the connectivity graph, and
sits under every pin label — reporting it would attach a second, misleading
`(layer, datatype)` to the very case this check exists for.

The observed trigger (issue #2473) is a `klt place-and-route` request whose
`io.layer_h`/`io.layer_v` named a layer the router never draws signal
conductor on — sky130's `li1`. OpenROAD writes that port's DEF `PINS`
rectangle to li1's `LEFPIN,PIN` layer-map row (GDS `67/16`), not its `NET`
row (`67/20`, li1's conductor), and reaches the cell pin from above through
`mcon`; the pin-name text lands on `67/5` over nothing the deck reads. The
reported design produced `pin_count: 2` against a DEF declaring 48 pins, with
a clean DRC and a `"match"` LVS. `klt place-and-route` now rejects such a
request up front — see
[`docs/cli/place-and-route.md`](place-and-route.md)'s "IO pin layers must be
inside the signal-routing range" section — and this finding covers a layout
that already exists.

An ordinary unmatched-name miss (a DEF typo, a port renamed by synthesis, a
name that only ever existed in the reference netlist) leaves `findings` empty
and keeps only its long-standing prose warning: nothing in the layout is
invisible, the name simply is not there.

## Pin-source cells (`--pin-source-cells`, issue #1513)

`--top-cell-pins` and `--def-pins` both cover a *single* governing DEF's
worth of layout — a hand-drawn hierarchical block, or one `klt
place-and-route`-produced macro. Neither covers **composing several
already-independently-verified blocks** — at least one of them a
placed-and-routed standard-cell macro with its own generic internal pin
labels (`A`, `X`, `Q`, `Y`, `D`, `S`, ...) — into one flat top-level layout
via `klt gen-compose` plus hand-drawn interconnect, where the *composition*
itself has no single governing DEF to anchor `--def-pins` on:

- `--top-cell-pins` demotes every genuine top-level pin: a `gen-compose`d
  assembly's own hand-drawn interconnect labels necessarily live in an
  *instanced* sub-cell (the routing cell the composition step created),
  never literally in the new top cell's own shapes — exactly the below-top
  case `--top-cell-pins` is built to exclude.
- `--pins`/`--def-pins` match by **string**, not by which physical label
  drew it: once *two* independently-labelled macros happen to share a
  generic pin-name spelling (e.g. both use `CLK` internally), declaring
  that string with `--def-pins` promotes **both** the intended net and the
  unrelated one — there is no way, using only a joined-name component
  match, to tell "the net whose only relevant component is this string"
  from "any net carrying this string as one of several".

`--pin-source-cells CELL[,CELL...]` (a comma-separated list of cell names)
sidesteps both failure modes by identifying a **specific physical label**,
not a name or a cell-nesting depth: for every drawn pin-name label anywhere
under the top cell — at any depth, in any instance — whose *immediate
owning cell* has one of these names, `klt extract` probes that label's own
composed-frame position against the deck's own conductor geometry
(`LayoutToNetlist.probe_net`) to recover the **real extracted net** that
label names, independent of what string it spells or what other net
elsewhere happens to carry the same string. Every currently-promoted pin
whose net is not reached this way is demoted, exactly as `--pins`/
`--def-pins` demote on a miss.

Name the cell a composition step's own hand-drawn interconnect script draws
its top-level pin labels into — for a block composed in by `klt
gen-compose`, that is the `f"{block_id}__{src_cell_name}"` sub-cell
`gen-compose` itself creates for that block; for a hand-authored
interconnect step, whatever cell its own drawing code targets:

```
$ klt extract composed_top.gds --deck sky130 \
    --pin-source-cells interconnect__route_top --format json
```

A label found in a named cell that resolves to no drawn conductor at its
own position (a label with no underlying shape, or one erased by a
black-box/abstract-cell mask) is reported in `warnings` rather than
silently ignored. Applied *after* `--pins`/`--def-pins`'s own
reconciliation (when either is also given) — it can only further restrict,
never re-promote a net either of those already kept internal; combining
`--pin-source-cells` with an earlier demoting flag on the *same* net
reports a separate `warnings` entry explaining why the net stayed internal
regardless. Omitting `--pin-source-cells` (the default) skips this
reconciliation entirely, byte-for-byte identical to extraction before this
flag existed. `klt lvs` exposes the same control as the
`layout.pin_source_cells` request field (a JSON array of cell name strings
— see [`docs/cli/lvs.md`](lvs.md)).

**Declared names follow the same labels (issue #8807).** With
`--pin-source-cells`, the labels drawn in the named cells also decide which
*declared* name each surviving pin carries — for `--rename-declared-pins`, the
`declared_pin_short` finding (and `klt lvs`'s `pin.declared_short`), and the
"matched 2+ physically disconnected nets" warning. A label drawn inside a
non-abstracted child cell is not a pin source, so it can neither short two
declared names nor duplicate one: two separate conductors that both carry an
internal `VDD` label, one of them also labelled `VDD_SUB_B` in the
pin-source cell, extract as two pins named `VDD` and `VDD_SUB_B`. Two
*different* declared labels from the named cells on one conductor are still
a short that names both pins; the same label repeated on one conductor counts
once; the same label on two disconnected promoted conductors still gets the
duplicate-name warning. That warning is reported after the `--pin-source-cells`
demotion, so only surviving pins count. A surviving pin with no label of its
own in a named cell (kept only because its joined name equals a probed pin's)
keeps the joined-name match. Without `--pin-source-cells` every joined label
counts, as before.

`klt pex --pin-source-cells CELL[,CELL...]` passes the flag straight through
(issue #9556; echoed as `extraction.pin_source_cells`). Before it did, a
`gen-compose`d block whose port labels sit in a sub-cell could be extracted
correctly by `klt extract` yet only over-promoted by `klt pex`, where every
`delta[]` row then failed with `pin_count_mismatch` — see [`pex.md`](pex.md),
"Choosing which net becomes a pin".

## Net-name collisions from internally-repeated sub-cells (issue #1540)

A flat extraction's net names come from KLayout's own `Net.expanded_name()`
— the drawn text labels touching that net, joined with `\|` (see "Anonymous
nets are backslash-escaped" / "Merged net labels" above). A block that
instantiates the *same* leaf cell several times in a chain — e.g. a ring of
N identical 2-input stages, each stage's `y` output pad touching the next
stage's `a` input pad — produces N genuinely distinct junction nets that all
carry the identical name (e.g. `a\|y`), because every junction is named from
the same pair of pin labels. This is a structural consequence of flat
extraction, not a bug: KLayout's own `NetlistSpiceWriter` disambiguates the
collision at *write* time with a `$1`/`$2`/... suffix (`a\|y`, `a\|y$1`,
`a\|y$2`, ...) that this tool does not control.

The problem this creates: default flat extraction's `make_top_level_pins()`
promotes **every** named net to a top-level pin, so all N of those
identically-named junction nets — plus the block's one true externally-routed
pin, if one of the junction nets happens to be it — show up as separate
`.SUBCKT` port positions with no way to tell them apart by name. Worse, the
JSON `nets[]` array is sorted by `name` (see above), so it cannot even be
positionally correlated back to the `.SUBCKT` header's actual port order.
**`--pins`/`--top-cell-pins`/`--def-pins`/`--pin-source-cells` do not help
here** — all four *reconcile* an already-known interface (a name, a DEF
`PINS` list, or a cell-depth/physical-label heuristic) after the fact; none
of them help *discover* which position is the true external pin when the
names themselves are the ambiguous part.

`nets[].net_id`, `nets[].pin_index`, and `nets[].label_positions_um` (see
the `nets[]` schema table above) close this gap:

- `net_id` is that net's own `cluster_id` — unique per net *object*, so N
  identically-named `nets[]` entries are still N distinct dictionary keys.
- `pin_index` gives the net's zero-based position in KLayout's original
  `.SUBCKT` port order, or `null` for an internal net. An explicit `--pins`
  order can change the final top-level header after KLayout writes it.
- `label_positions_um` reports every drawn label's own `(x_um, y_um)`
  position naming that net, so a caller with independent floorplan knowledge
  (a known pin location from `klt place-and-route`'s DEF, or its own
  generator's placement record) can positively identify *which* collided
  entry is the one it means.

Worked example — a small ring of 4 identical 2-input stages (`a`/`y`
labelled li1 pads, each stage's `y` pad touching the next stage's `a` pad,
wrapping around), reproducing
`tests/test_extract.py::_make_repeated_stage_ring_layout(num_stages=4)`
exactly (the fixture backing
`test_repeated_stage_ring_collides_names_but_discloses_position`); output
below is the actual `klt extract ring.gds --deck sky130 --format json`
response for that fixture, unedited:

```
$ klt extract ring.gds --deck sky130 --format json
```

```json
{
  "nets": [
    {"name": "a|y", "pin": true, "device_count": 0,
     "net_id": 1, "pin_index": 0,
     "label_positions_um": [{"text": "a", "x_um": 3.15, "y_um": 0.3},
                             {"text": "y", "x_um": 2.15, "y_um": 0.3}]},
    {"name": "a|y", "pin": true, "device_count": 0,
     "net_id": 2, "pin_index": 1,
     "label_positions_um": [{"text": "a", "x_um": 6.15, "y_um": 0.3},
                             {"text": "y", "x_um": 5.15, "y_um": 0.3}]},
    {"name": "a|y", "pin": true, "device_count": 0,
     "net_id": 3, "pin_index": 2,
     "label_positions_um": [{"text": "a", "x_um": 9.15, "y_um": 0.3},
                             {"text": "y", "x_um": 8.15, "y_um": 0.3}]},
    {"name": "a|y", "pin": true, "device_count": 0,
     "net_id": 4, "pin_index": 3,
     "label_positions_um": [{"text": "a", "x_um": 0.15, "y_um": 0.3},
                             {"text": "y", "x_um": 11.15, "y_um": 0.3}]}
  ]
}
```

This run used the default pin order. The header contains the four ports in
`pin_index` order.

```
.SUBCKT TOP a|y a|y$1 a|y$2 a|y$3
```

All four entries share `name: "a|y"` — indistinguishable by name alone,
exactly as KLayout's own writer renders them (`a|y`, `a|y$1`, `a|y$2`,
`a|y$3`) in the `.SUBCKT` line above. But each has its own `net_id` and
`pin_index`, and a caller that already knows (from its own floorplan record)
that the block's one true external connection is wired near, say, `(11.15,
0.3)` can pick out the exact matching `nets[]` entry — here, `net_id: 4`,
`pin_index: 3`, i.e. the fourth `.SUBCKT` port (`a|y$3`) — from
`label_positions_um` alone, with no `klt lvs` run against a reference
schematic required.

This disclosure is purely diagnostic/positional — it does not change which
nets get promoted to pins. Once a caller has used it to determine the true
interface, `--pins`/`--def-pins`/`--top-cell-pins`/`--pin-source-cells` are
still the right tools to *apply* that knowledge and demote the internal
chain nodes back off the promoted-pin set.

## Per-device GDS instance attribution (`devices[].instance_path`, issue #1666)

`nets[].pin_index`/`label_positions_um` (the section immediately above) let a
caller identify a specific *net* inside a block built from repeated
sub-cells. The device-side counterpart was missing: nothing in the report
associated a `devices[]` entry with the **cell placement it came from**, so a
caller could not say "these devices are repeated-instance copy 3" without
already holding the block's placement record independently — which a general
`klt extract` consumer does not.

Why the gap existed: extraction's device-recognition regions are built from
`cell.begin_shapes_rec()` — a recursive shape iterator that collapses the
whole instance tree into one flat `Region` **before**
`LayoutToNetlist.extract_netlist()` runs. Instance identity is therefore
gone before device recognition even starts, and the resulting circuit is
always a single flat `.SUBCKT` with no `kdb.SubCircuit` hierarchy to
interrogate.

`devices[].instance_path` closes it by reconstructing the association
*after* extraction, **positionally**: each device's own recorded position
(KLayout's `Device.trans`, the recognition shape's centre in the top cell's
micrometre frame) is resolved against the layout's still-intact static
instance tree via `Cell.begin_instances_rec_touching()`, KLayout's
spatially-indexed recursive instance query. The result is the chain of
placements containing that point, **outermost first**:

```json
"instance_path": [{"cell": "GROUP",   "array_index": null},
                  {"cell": "RESUNIT", "array_index": [0, 2]}]
```

- `cell` — the placed cell's name at that nesting level.
- `array_index` — the element's 0-based `[ia, ib]` position within its
  `CellInstArray` when the placement is a regular array; `null` for a plain
  single placement (nothing to disambiguate).
- `[]` — the device's recognition geometry was drawn **directly in the top
  cell**, inside no placed sub-cell at all. This is the common, legitimate
  result for a flat design, not an error, and it is what every pre-#1666
  fixture in this repo produces.

### Design decision: an additive field, not a `--preserve-instances` mode

Issue #1666 offered two shapes — an additive per-device field, or a mode
that stops flattening and emits one nested `.SUBCKT` per instance. This
implements the **additive field**, deliberately:

- **It changes nothing that already works.** Every existing consumer keeps
  the same single flat `.SUBCKT` and the same flat `devices[]`; the field is
  purely additive (no `schema_version` bump, matching the #1540 precedent).
  A non-flattening mode would fork the netlist topology — and with it
  everything downstream that reads it (`klt lvs`, `klt sim`, SPEF export,
  the parasitics star model) into two shapes to maintain.
- **It answers the actual question.** The gap is "which devices belong to
  this placement", not "give me a hierarchical netlist". A tag on each
  device answers it directly and is trivially invertible (group `devices[]`
  by `instance_path`) to recover exactly the per-instance device lists the
  nested-`.SUBCKT` mode would have produced.
- **Positional resolution is sound here.** The concern that made the
  additive option look hard is that no instance handle survives extraction —
  true, but the *layout* is still in hand, and a device's own recorded
  position is enough to re-derive the placement it sits in. Overlapping
  placements are resolved deterministically (deepest chain first, then
  smallest matched bounding-box area, then `(cell, ia, ib)` per level); a
  non-overlapping design — the repeated-instance case this exists for —
  has exactly one candidate and no tie to break.
- **It is cheap.** The lookup uses KLayout's native spatial index, not a
  per-device walk over sibling placements. Against
  `tests/corpus/place_and_route/gcd.gds.gz` (4303 top-level standard-cell
  placements) 2000 point queries resolve in ≈0.1s total; a naive
  `each_inst()` walk, the first cut, stalled for minutes on the same block.

If a genuine hierarchical-netlist mode is ever wanted, it remains open as a
separate capability — this field does not foreclose it.

### Worked example

An array of 4 identical `RESUNIT` placements (a real `kdb.CellInstArray`)
plus one distinct single `RESUNIT_WIDE` placement, reproducing
`tests/test_extract.py::_make_repeated_resistor_array_layout(num_instances=4)`
(the fixture behind
`test_repeated_cell_inst_array_attributes_each_device_to_its_own_instance`).
Output below is the actual response for that fixture, abridged to the fields
under discussion:

```
$ klt extract resarray.gds --deck sky130 --format json
```

```json
{
  "devices": [
    {"name": "$1", "class": "res_generic_po", "params": {"l_um": 6.0, "r_ohm": 289.2},
     "instance_path": [{"cell": "RESUNIT", "array_index": [0, 0]}]},
    {"name": "$2", "class": "res_generic_po", "params": {"l_um": 6.0, "r_ohm": 289.2},
     "instance_path": [{"cell": "RESUNIT", "array_index": [0, 1]}]},
    {"name": "$3", "class": "res_generic_po", "params": {"l_um": 6.0, "r_ohm": 289.2},
     "instance_path": [{"cell": "RESUNIT", "array_index": [0, 2]}]},
    {"name": "$4", "class": "res_generic_po", "params": {"l_um": 6.0, "r_ohm": 289.2},
     "instance_path": [{"cell": "RESUNIT", "array_index": [0, 3]}]},
    {"name": "$5", "class": "res_generic_po", "params": {"l_um": 10.0, "r_ohm": 482.0},
     "instance_path": [{"cell": "RESUNIT_WIDE", "array_index": null}]}
  ]
}
```

The written netlist (same run) shows what the field is *for* — five devices
whose cards are otherwise indistinguishable in origin, four of them
byte-identical apart from their synthesized names:

```
.SUBCKT TOP RA RA$1 RA$2 RA$3 RA$4 RB RB$1 RB$2 RB$3 RB$4
R$1 RA   RB   289.2 res_generic_po L=6U W=1U
R$2 RA$1 RB$1 289.2 res_generic_po L=6U W=1U
R$3 RA$2 RB$2 289.2 res_generic_po L=6U W=1U
R$4 RA$3 RB$3 289.2 res_generic_po L=6U W=1U
R$5 RA$4 RB$4 482   res_generic_po L=10U W=1U
.ENDS TOP
```

`instance_path` is the only thing in the report that says `R$3` is array
element 2 of `RESUNIT` — and that `R$5` is the lone `RESUNIT_WIDE`
placement, not a fifth array element.

### Caveats

- **The array axis is the GDS file's, not your authoring order.** A
  `CellInstArray` authored `na=4, nb=1` may legitimately read back from GDS
  as `na=1, nb=4` (an AREF is free to encode the lone non-zero pitch vector
  on either axis). Treat `[ia, ib]` as an opaque, stable *element key* —
  distinct per element, reproducible for a given file — rather than assuming
  which component carries the variation. The fixture tests above assert this
  axis-agnostically for exactly this reason.
- **It is positional, so it follows geometry, not intent.** A device whose
  recognition shape is drawn in the top cell but sits *inside* a placed
  cell's bounding box will resolve to that placement. For the repeated-cell
  case this feature exists for, that is the right answer; for a deliberately
  overlapping floorplan it is a tie broken by the rules above, not a
  hierarchy lookup.
- **It does not change extraction.** No device, net, parameter, or written
  netlist line differs with this field present; it is disclosure only, in
  the same spirit as `nets[].label_positions_um`.

## Sub-circuit isolation (`--subcircuit`, issue #2245)

Extraction is flat (see "Engine"), so the written netlist is one
`.SUBCKT <top cell>` body with every recognized device in it. That is the
right default for DRC/LVS/sign-off, but it leaves a specific gap for
**post-layout re-simulation**: a schematic-level characterization campaign
measures sub-blocks *by name* — a bare `.subckt delaywin_hv` deck, a bare
`.subckt schmitt_hv` deck — and the flat extraction has no equivalent for any
of them. There is no `.SUBCKT` boundary to instantiate, so the post-layout
counterpart of a committed schematic-level row cannot be produced at all
without hand-editing the netlist.

`--subcircuit <cell>` closes that gap **without making extraction
hierarchical**. It runs the same flat pass, writes the same flat netlist, and
then *slices* one named sub-cell's own devices out of the finished circuit
into a second, standalone deck:

```bash
klt extract routed.gds --deck sky130 --parasitics \
  --output build/routed.spice \
  --subcircuit delaywin_hv \
  --format json
# writes build/routed.spice            (the flat deck -- unchanged)
#    and build/routed.delaywin_hv.spice (the sliced sub-block deck)
```

```spice
* build/routed.delaywin_hv.spice (abridged)
.SUBCKT delaywin_hv A Y VGND VPWR vsubs
M$1 net1 A VGND VGND nfet ...
M$2 net1 A VPWR VPWR pfet ...
Rnet1_t0 net1__t0 net1 214.5
Cnet1 net1 vsubs 3.71e-16
...
.ENDS delaywin_hv
```

A testbench then instantiates it exactly like a schematic-level sub-circuit;
the response's `subcircuit.instance_line` is the `X` card, already in the
emitted pin order:

```spice
.include "build/routed.delaywin_hv.spice"
XDUT in out 0 vdd 0 delaywin_hv
```

**Additive, off by default.** With the flag unset, nothing changes — the same
convention `--abstract-cells` holds itself to. With it set, the flat netlist
at `--output` is written (and hashed) *first* and is byte-for-byte what the
same run produces without the flag; the slice is a purely additive second
artifact plus one additive `subcircuit` JSON block.

### How devices and nets are attributed

**Devices, positionally.** A device belongs to the slice when the named cell
appears anywhere in the GDS-level placement chain
[`devices[].instance_path`](#per-device-gds-instance-attribution-devicesinstance_path-issue-1666)
already reports. Nesting is followed: naming an outer cell selects everything
below it too.

**Nets, electrically.** Each net is then classified from that device
attribution:

| Class | Definition | In the emitted `.SUBCKT` |
|---|---|---|
| `internal` | every device terminal on it belongs to the sub-cell, and it is not a pin of the flat deck | an internal node |
| `boundary` | it also carries a terminal of a device *outside* the sub-cell, **or** it is a pin of the flat deck (`--pins`/`--def-pins`/label promotion) | a pin, named after the net |
| `outside` | no terminal of the sub-cell touches it | absent — unless a kept parasitic element references it (below) |

`pins[]` reports the declared pin order with a `role` per pin: `boundary` for
a real port of the block, `parasitic` for a node exposed only because a kept
parasitic element needs somewhere to attach (the substrate/ground reference,
or a coupling aggressor).

### The boundary-crossing parasitic attribution rule

With `--parasitics`, a net's model is a star: each device terminal sits on its
own leg node, a series resistor bridges each leg back to the net's **hub**,
and the lumped ground capacitor (plus any coupling capacitor) hangs off that
hub (see "The model: a star topology"). A net that crosses the sub-cell
boundary therefore has parasitics that are genuinely shared with the parent,
and they have to be attributed to one side. The rule, in full:

1. **An `internal` net keeps everything.** Both per-terminal legs, the lumped
   ground capacitor, a `--distributed-rc` ladder, a `--mom-rlc-net` series
   inductor — all carried over unchanged.
2. **A `boundary` net becomes a pin at its hub, keeping only its series
   legs.** The sub-cell keeps the leg resistor from each of *its own* device
   terminals to the pin node — that is the share
   `_terminal_star_weights` already computed for those specific terminals, and
   it is physically inside the block. The net's **shunt** elements — its
   lumped ground capacitance, and any coupling capacitance on the hub whose
   far side is *not* itself `internal` (when it is, rule 3 wins and the
   capacitor is kept) — are attributed to the **parent**, together with the
   legs of devices outside the sub-cell.

   This is not a coin flip. A boundary pin is driven by the testbench, and a
   shunt element hung off an ideally-driven node is not observable in the
   measurement, while its series share is. Attributing the shunt to the parent
   therefore costs nothing in the sub-block measurement and keeps the number
   in exactly one place.
3. **A coupling capacitor is kept whenever either side is `internal`**, with
   the far net promoted to a `parasitic`-role pin. Dropping it instead would
   silently remove real capacitive load from an internal node and make every
   post-layout timing number optimistic; keeping it lets the testbench
   terminate the aggressor (tying it to a quiet rail is the conservative
   default). A coupling capacitor between two *non*-internal nets is dropped —
   both ends are ideally-driven pins.
4. **The substrate DC tie survives.** The 1 Tohm shunt to SPICE node `0` (see
   "Substrate DC reference") is kept for every substrate net that survives the
   slice, so the sub-deck inherits the same no-floating-substrate guarantee
   the flat deck has. Node `0` is never exposed as a pin — it already means
   the same node in every scope. A substrate net that the slice exposes as a
   pin gets no `.GLOBAL` card in the slice's deck, whatever the flat deck did
   (issue #11838), so the testbench's connection to that pin takes effect.

**Nothing vanishes silently.** Every element rule 2 attributes to the parent
is counted in `subcircuit.excluded_parasitics` (`r_count`, `c_count`,
`l_count`, plus the total `resistance_ohm`/`capacitance_ff`), so a caller can
reconcile the slice against the flat `parasitics` block.

**Nothing is double-counted either.** The flat deck and the sliced deck are
**alternatives, never combined** — the slice is a standalone DUT, not a
sub-circuit the flat deck instantiates. A boundary-crossing coupling capacitor
appears in both files, but no single simulation ever reads both.

### JSON (`subcircuit`)

`null` unless `--subcircuit` was given. Otherwise:

```json
{
  "subcircuit": {
    "cell": "delaywin_hv",
    "path": { "path": "build/routed.delaywin_hv.spice", "scope": "repo" },
    "sha256": "…",
    "pins": [
      {"name": "A", "role": "boundary"},
      {"name": "Y", "role": "boundary"},
      {"name": "vsubs", "role": "parasitic"}
    ],
    "device_count": 14,
    "net_count": 17,
    "instance_line": "XDUT A Y vsubs delaywin_hv",
    "excluded_parasitics": {
      "r_count": 2,
      "c_count": 3,
      "l_count": 0,
      "resistance_ohm": 612.4,
      "capacitance_ff": 4.918
    },
    "warnings": []
  }
}
```

`device_count`/`net_count` count what the emitted `.SUBCKT` actually carries,
parasitic R/C/L included — unlike the top-level `device_count`/`net_count`,
which stay the schematic-equivalent counts for the whole flat extraction.
`subcircuit.warnings[]` entries are also appended to the top-level
`warnings[]`, so a caller that only reads `warnings[]` still sees them.

`subcircuit.path` is a `{"path", "scope"}` envelope since `schema_version` 7
(issue #9639), the same shape as `netlist_path` and for the same reason: a
committed `--subcircuit` report must not carry its producing checkout's
absolute path. Inside the checkout containing the input layout it is
`{"path": "<repo-relative>", "scope": "repo"}`; a deck written outside it (or
in a git-ignored directory) is `{"path": null, "scope": "external"}`, with
`sha256` binding the report to the written bytes. A testbench that
`.include`s the deck takes the path it passed as `--subcircuit-output`, or
the default derived from `--output` — and the Python `run_extract` return
still carries the real path.

### Errors and limitations

`--subcircuit` is an application error (exit 1), never a silent fallback, when
the named cell:

- **is the top cell** — the flat netlist already *is* that cell's `.SUBCKT`;
- **is not placed under the resolved top cell** at all;
- **is placed more than once.** `devices[].instance_path` records cell
  *names*, not per-placement identities, so two sibling placements of one cell
  are indistinguishable and a slice would silently merge both copies' devices
  into a single, plausible-looking `.SUBCKT`. Refused rather than guessed.
  Extract a layout with a single placement of the cell instead;
- **contributes no recognized device** — an empty body is exactly
  `--abstract-cells`' deliberate black box and useless as a post-layout DUT.
  Same refusal when the *whole layout* has no recognized device (a
  routing-only stream, or the wrong `--deck`): the flag is placement-checked
  before extraction runs, so being placed is not by itself evidence that the
  deck found anything to slice;
- **is combined with `--abstract-cells`.** An abstracted cell becomes a
  subcircuit *instance* in the flat netlist, and an instance carries no
  position to attribute it with (unlike a device). Run the two modes as
  separate extractions.

Known limitations:

- **One cell per run.** The flag is not repeatable; measuring two sub-blocks
  means two `klt extract` runs today.
- **A labelled net with no outside connection stays internal.** It is a node
  of the block, not a port, so it is not promoted — but it *is* reported in
  `subcircuit.warnings[]` (and `warnings[]`) by name, so a label meant as a
  probe point is never silently swallowed. Draw the label in the top cell, or
  declare it with `--pins`/`--def-pins`, to force it to a pin.
- **A `--distributed-rc` ladder on a boundary net is dropped, not partially
  kept**, when no single segment bridges the sub-cell's own terminal to the
  pin node: the terminal is connected straight to the pin instead, with a
  named `warnings[]` entry. The star model (the default, and every net not
  named by `--distributed-rc`) always keeps its leg.
- `--check --rerun` cannot reconstruct this flag (like every other optional
  `klt extract` flag — see "Full mode"), so a report committed from a
  `--subcircuit` run legitimately shows drift under `--rerun`. Use cheap
  `--check`.

## Hierarchical output (`--hierarchical-cells`, issue #2722)

`klt extract` is **flat by default**: one `.SUBCKT <top>` carries every
recognized device (see "Engine"). That leaves `klt lvs`'s per-circuit options
— `options.combine_devices_per_circuit` (issue #1552) above all — nothing to
key on on the *layout* side of a composed layout: when two placed macros need
opposite whole-netlist `combine_devices` settings, no single global value is
right and the extracted side cannot be scoped.

`--hierarchical-cells CELL[,CELL...]` (request field `hierarchical_cells`)
rebuilds that hierarchy in the extracted netlist before the ordinary SPICE
writer runs:

```bash
klt extract composed.gds --deck sky130 --top-cell-pins \
  --hierarchical-cells macro_a,macro_b -o composed.spice
```

```spice
.SUBCKT TOP IN_A IN_B OUT_A OUT_B
XMACRO_A_1 IN_A OUT_A MACRO_A
XMACRO_B_1 IN_B OUT_B MACRO_B
.ENDS TOP

.SUBCKT MACRO_A IN_A OUT_A
R$1 IN_A MID_A 289.2 res_generic_po L=6U W=1U
R$2 MID_A OUT_A 289.2 res_generic_po L=6U W=1U
.ENDS MACRO_A
...
```

- **Nested selections (issue #2916).** A named cell may contain other named
  cells: each gets its own `.SUBCKT` and the outer definition instantiates it
  (`XSTAGE_1 IN_1 STAGE` inside `.SUBCKT OUTER`), numbered per parent
  circuit. A device is written in exactly one circuit — the innermost named
  placement it is drawn in. A net is a pin of the outer definition when it
  touches a device outside the outer placement's whole subtree (nested cells
  included) or is a pin of the flat deck; a nested instance's pins are wired
  to the outer definition's nets by the flat net they resolve to.
- **One definition per cell, one instance per placement.** Two placements of
  `macro_a` write one `.SUBCKT MACRO_A` and two `X` cards
  (`XMACRO_A_1`, `XMACRO_A_2`, numbered in a deterministic placement order),
  each wired to its own parent nets.
- **Devices are attributed to a placement positionally**, with the same
  instance-path query `devices[].instance_path` uses, but keyed on the
  placement's accumulated transform so sibling placements stay distinct. The
  top circuit keeps every device not drawn inside a named cell.
- **Pins.** A net inside a named cell becomes a `.SUBCKT` pin when, in at
  least one placement, it also touches a device outside that placement or is a
  pin of the flat deck. In a placement where it is internal the pin is still
  wired (to a parent net nothing else touches), so every placement
  instantiates the same definition. Internal nets keep their layout label as
  the child's net name. Model binding, net-name escaping, `.GLOBAL`
  declarations, provenance and `netlist_sha256` are the existing writer's.
- **Conservation.** Before anything is written, every pre-transform device
  must appear exactly once (checked per device class, across the top circuit
  and every definition × its instance count from the top, so the check spans
  every nesting level); a transform that lost or duplicated a device is an
  error.
- **Placements must be identical.** All placements of one cell must have the
  same devices at the same cell-local positions with the same parameters and
  the same net partition; otherwise one shared definition would be wrong for
  some placement and the run fails naming the cell. (Typical cause: an
  outside wire shorting two of a placement's nets.)

- **Placed-cell naming for composed layouts (issue #4200).** A cell placed
  by `klt gen-compose` is named `<block id>__<cell name>`, and that full name
  is what `--hierarchical-cells` must be given (e.g.
  `--hierarchical-cells ota__diff_pair,ota__mirror`). Splitting the hierarchy
  this way keeps same-case-folded net names (`pb` / `PB`) in different
  circuits; a flat extraction that contains such names emits a `warnings[]`
  entry ("differ only by case"), because `klt lvs` reads the netlist back
  case-insensitively and would report a false `net.merged`. Pair it with
  `options.flatten_layout` in `klt lvs` — see
  [`klt lvs`](lvs.md) (`options.flatten_layout`).
- **Case-equivalent node names are refused, not written (issues #7091,
  #9279, #9311).** Any run that would *write* a flat netlist — device-only
  or `--parasitics` — in which two distinct nets of one circuit differ only
  by case fails instead (exit 1), naming each colliding group: ngspice folds
  case, so the two nets would become one node — the deck would list the port
  twice in `.SUBCKT` and silently short two nets the layout keeps separate.
  The run refuses before the output is opened, comparing the spelling each
  net will have in the *finished* deck, per circuit: the writer's own `$<n>`
  suffix for a repeated name (two `Y` nets beside a drawn `y$1` collide as
  `Y$1` / `y$1`), its `\xHH` escapes (a literal `a|b` is written `a\x7cb`),
  the ports `--tie-declared-pins` adds, port aliases, and any
  `--safe-spice-names` spellings (which can join names the default spelling
  keeps apart, such as `A|B` and `a_b`). A `--parasitics` run is compared
  after the parasitic elements are injected, so the nodes they add are
  screened too (issue #9311). It then applies one more refusal, on the
  names the parasitic cards take: every card is named after its net's own
  layout name with each unsafe character replaced by `_`, and any two nets
  whose card names differ only by ASCII case are refused even where the
  writer spells their nodes apart — the merged `A,B`, written `A|B`,
  beside a literal `a|b` (issue #7091), or beside a literal `a_b`, whose
  layout name differs from `A|B` by more than case (issue #9359) — because
  their net-derived parasitic cards (`RA_B_t0` / `Ra_b_t0`) would be
  rejected as duplicate devices, whichever nets `--parasitics-net` /
  `--critical-net` select. The refusal names the colliding nets and the
  card names they take. Non-ASCII labels such as `ß` and `SS` never meet,
  because ngspice folds only ASCII, and two names that become the same
  card name (a literal `A_B` beside a merged `A,B`) are not a collision
  either: the writer keeps those cards apart with a `_dup<n>` suffix. A
  deck can still be written when the writer disambiguates
  an internal net (`vpwr` → `vpwr$1` beside a `VPWR` port) or when
  `--hierarchical-cells` places the names in separate circuits. On refusal,
  an existing output file, including the default `<input>.spice`, is left
  untouched. `klt pex` reports `extraction failed` before any simulation.
  `--no-netlist` still returns the report — both `nets[]` entries and the
  warning — and is how to take a census of such a layout without relabelling.
  Several labels on *one* net (`A|a`) are not a collision.

### Flat vs hierarchical

| | flat (default) | `--hierarchical-cells` |
| - | - | - |
| circuits written | one `.SUBCKT <top>` | `<top>` plus one per named cell |
| `devices[]`, `nets[]`, `device_count`, `net_count`, `pin_count` | the flat extraction | **unchanged** — still the flat view |
| `hierarchy` JSON field | absent | present |
| `klt lvs` layout-side per-circuit options | no circuit to match | scope each named cell |

### JSON (`hierarchy`)

Absent unless `--hierarchical-cells` was given (a flat run's JSON is
byte-for-byte what it was). Otherwise:

```json
"hierarchy": {
  "cells": [
    {"cell": "MACRO_A", "circuit": "MACRO_A", "placements": 2,
     "device_count": 2, "pins": ["IN_A", "OUT_A"],
     "instances": ["XMACRO_A_1", "XMACRO_A_2"]}
  ],
  "top_device_count": 1,
  "top_instance_count": 2,
  "circuits": ["TOP", "MACRO_A"]
}
```

`instances` lists the instances placed in the *top* circuit. A cell that holds
nested named cells also carries a `children` array
(`[{"cell": "STAGE", "instances": ["XSTAGE_1", "XSTAGE_2"]}]`) naming the
instances inside its own definition; leaf cells omit it, so a non-nested run's
JSON is unchanged. `placements` counts every placement, nested ones included.
`device_count` is per definition (not multiplied by placements);
`top_device_count`/`top_instance_count` describe the top circuit; `circuits`
lists every emitted `.SUBCKT`, top first.

### Worked example: opposite per-circuit combine settings

```bash
klt extract composed.gds --deck sky130 --top-cell-pins \
  --hierarchical-cells macro_a,macro_b -o composed.spice
```

```json
{
  "layout": {"netlist": "composed.spice", "top": "TOP"},
  "reference": {"netlist": "ref.spice", "top": "top"},
  "options": {"combine_devices_per_circuit": {"MACRO_A": true, "MACRO_B": false}}
}
```

folds `MACRO_A`'s series pair to its lumped reference resistor while leaving
`MACRO_B` device-for-device (`tests/test_lvs.py`
`test_extract_hierarchical_cells_scopes_combine_devices_per_layout_circuit`).
Extracting the same layout flat reports `combine_devices_per_circuit.unmatched`
for the layout side and a mismatch.

### Errors and limitations

All of these are application errors (exit 1) raised **before any output file
is written**:

- a named cell that is **absent**, **is the top cell**, or **has no reachable
  placement** under the top cell;
- a named cell that **contributes no recognized device**;
- **placements of one cell that are not electrically identical**;
- combination with **`--parasitics`**, **`--subcircuit`** or
  **`--abstract-cells`/`--abstract-cell-lef`** — the error names the
  combination and the reason.

Those three combinations are **rejected by design** (decision recorded in
issue #2916), not deferred:

- `--parasitics`: parasitic elements are extracted on the flat deck against
  flat nets, and a net crossing a `.SUBCKT` boundary has no single owning
  circuit, so splitting boundary and coupling elements across definitions
  would drop or double count them. Extract parasitics from a flat run.
- `--subcircuit`: it writes a second, flat slice of one cell from the flat
  deck, which would compete with the emitted hierarchy.
- `--abstract-cells` / `--abstract-cell-lef`: abstracted cells are erased
  before extraction, so the placements this option attributes devices to no
  longer exist.

`--check --rerun` cannot reconstruct this flag (like every
other optional flag — see "Full mode"); use cheap `--check`. Not supported for
FinFET decks (see "Not supported (refused by name)").

## Matched-device geometry check (`--matched-group`, issue #1018)

Standard analog-layout review practice treats a matched pair's post-layout
geometry as something that must be **verified, not assumed**: a differential
pair or current-mirror leg that ends up with unequal `W`/`L` after layout —
a hand-edit slip, or a mis-parameterized generator call — silently breaks
the matching assumption the sizing exercise was based on. `--matched-group
NAME=INST1,INST2[,...]` (repeatable, one group per flag) declares a set of
device instances (`devices[].name`, e.g. `"$1"`) expected to stay
geometrically matched, and checks — after extraction — that every parameter
every resolved member reports in common (`devices[].params`, e.g.
`w_um`/`l_um` for a MOS pair, `r_ohm` for a matched resistor pair) is
identical across the whole group:

```
klt extract mirror.gds --deck sky130 --matched-group mirror_leg=$1,$2 --format json
```

This is a **self-consistency check within one extracted netlist** — it does
not require a reference netlist. Comparing extracted geometry *against* a
golden schematic netlist is `klt lvs`'s job (`options.parameter_tolerance`,
see [`docs/cli/lvs.md`](lvs.md)); this flag catches the layout
contradicting *itself*.

- **Instance names, not net names.** A group member names a device
  (`devices[].name`, KLayout's synthesized `"$<n>"` instance name unless the
  extraction writer names it otherwise), not a net — run `klt extract`
  once without `--matched-group` first to read off the instance names to
  declare.
- **Only fields present on every resolved member are compared.** The
  comparison is the intersection of `params` keys across the group's
  resolved members — a group whose members share a device class compares
  every parameter that class reports (e.g. both `w_um` and `l_um` for a MOS
  pair); a group mixing incompatible device classes with no shared `params`
  key compares nothing and reports no mismatch.
- **Post-rounding equality, no numeric tolerance.** `devices[].params`
  values are already rounded to extraction's own precision
  (`_PARAM_PRECISION_UM` / `_PARAM_PRECISION_OHM`), which already clears
  floating-point noise — this feature does not introduce a separate
  tolerance concept.
- **An unresolved instance name is a warning, not an error.** A declared
  name matching no extracted device in this layout is reported in
  `matched_device_groups[].unresolved_instances` and `warnings`, mirroring
  `--critical-net`'s own tolerant "declared but absent" convention — a
  caller may legitimately reuse one group declaration across several
  layout variants.
- **A mismatch is a warning, not a hard failure.** Some intentional
  near-matches exist (e.g. a deliberately skewed mirror leg) — a divergent
  group does not fail the extraction, it is reported in
  `matched_device_groups[].mismatched_fields` and `warnings`, citing the
  group name, the mismatched field(s), and every resolved member's value.
- **A malformed declaration is an error.** A group name given fewer than
  two instance names, or repeated across two `--matched-group` flags,
  exits `1` with a clean message rather than silently keeping only the
  last occurrence or comparing a group of one.

Output, additive:

| Field | Meaning |
|---|---|
| `matched_device_groups[].name` | The declared group name. |
| `matched_device_groups[].instances` | The declared member list, echoed back verbatim (as given, not sorted/deduplicated — matches `parasitics.critical_nets`'s own echo convention). |
| `matched_device_groups[].unresolved_instances` | The subset of `instances` matching no extracted device, sorted. |
| `matched_device_groups[].mismatched_fields` | `[{"field": "<param name>", "values": {"<instance name>": <float>, ...}}, ...]` — one entry per parameter that diverges across the group's *resolved* members. Empty when every compared field agrees (which includes fewer than two resolved members — nothing to compare). |

`matched_device_groups` is always present, `[]` when `--matched-group` was
never given — byte-identical to extraction before this flag existed.

### Worked example

Given a layout with two NMOS devices `$1` and `$2` intended as a
current-mirror pair, but `$2`'s gate was drawn with twice `$1`'s channel
length:

```
$ klt extract mirror.gds --deck sky130 --matched-group mirror_leg=\$1,\$2 --format json
```

```json
{
  "matched_device_groups": [
    {
      "name": "mirror_leg",
      "instances": ["$1", "$2"],
      "unresolved_instances": [],
      "mismatched_fields": [
        {"field": "ad_um2", "values": {"$1": 0.8, "$2": 0.6}},
        {"field": "as_um2", "values": {"$1": 0.8, "$2": 0.6}},
        {"field": "l_um", "values": {"$1": 0.4, "$2": 0.8}},
        {"field": "pd_um", "values": {"$1": 3.6, "$2": 3.2}},
        {"field": "ps_um", "values": {"$1": 3.6, "$2": 3.2}}
      ]
    }
  ],
  "warnings": [
    "matched-group 'mirror_leg' declares $1, $2 as intentionally matched, but their extracted geometry diverges -- ad_um2: $1=0.8, $2=0.6; as_um2: $1=0.8, $2=0.6; l_um: $1=0.4, $2=0.8; pd_um: $1=3.6, $2=3.2; ps_um: $1=3.6, $2=3.2 -- this likely breaks the layout's matching assumption (a hand-edit slip or a mis-parameterized generator call). See docs/cli/extract.md's 'Matched-device geometry check' section."
  ]
}
```

(`l_um` diverges directly from the gate-length difference; `ad_um2`/`as_um2`/`pd_um`/`ps_um` diverge incidentally, since the drain/source diffusion pocket's own area/perimeter shift with the gate — a mismatched-field list is not limited to the one dimension a caller intentionally changed.)

A correctly matched pair (equal `l_um`/`w_um` on both instances) reports the
same `matched_device_groups[0]` shape with `"mismatched_fields": []` and no
matching `warnings` entry.

## PDK resolution

`--pdk`/`--pdk-root` are **optional** and resolved through
`klayout_tools.pdk.find_pdk` — the same resolver `klt pdk find`/`klt pdk
env` use ([`docs/cli/pdk.md`](pdk.md)):

- Omit both — the default — and extraction runs entirely from the curated
  `--deck` table; no PDK install is touched or required. This matches `klt
  drc`'s CI posture: both commands are runnable with nothing installed
  beyond `pip install klayout`.
- Give either — an explicit `--pdk <variant>` and/or `--pdk-root <root>` —
  and the PDK is resolved before extraction runs; an unresolvable PDK
  (nothing found, or the named variant is absent) is an application error
  (exit 1), and the resolved `variant`/`root`/`version` are echoed in the
  response's `pdk` field for provenance.

### SPICE model binding (`--pdk` given + resolvable)

Before this behavior existed, `--pdk`/`--pdk-root` only affected the JSON
response's `pdk` provenance field — the *written netlist* was identical
either way, using the curated deck's bare device-class label
(`nfet`/`pfet`) as an `M`-card model name:

```
M$1 Y A VGND vsubs nfet L=0.15U W=0.65U AS=0.234P AD=0.234P PS=1.6U PD=1.6U
```

`nfet` is the deck's own class label, not a model any real PDK ships —
sky130 and gf180mcu both ship their primitive MOS device as a SPICE
`.subckt` (taking `d g s b` terminals plus `l`/`w` geometry), never a
built-in `nmos`/`pmos` model — so this `M` card cannot bind a real PDK model
library at all.

**The bare `M` card is also not mismatch-capable.** A PDK that puts its
statistical-mismatch expressions in the device subckt wrapper's body (e.g.
gf180mcu's `sw_stat_mismatch`-gated `delvto`/`mulu0` terms) has them skipped
by this form: the card instantiates the raw class label, never the wrapper.
A netlist that simulates identically at the nominal point is then silently
mismatch-free under `klt sim` Monte Carlo (every draw returns bit-identical
measurements, with no diagnostic from klt or ngspice; see `docs/cli/sim.md`
§ `family_mismatch`). Do not adapt the bare card by rewriting the class name
by hand — extract with `--pdk` (below) so each device is written as the
wrapper `X` call instead.

**When a PDK resolves now**, each extracted device is written as an `X`
subcircuit call against the resolved PDK's real device library instead:

```
X$1 Y A VGND vsubs sky130_fd_pr__nfet_01v8 L=0.15 W=0.65 AS=0.234 AD=0.234 PS=1.6 PD=1.6
X$7 RA RB sky130_fd_pr__res_generic_po l=6 w=1
X$8 net1 net2 sky130_fd_pr__cap_mim_m3_1 l=10 w=5
X$9 vsubs BASE EMIT sky130_fd_pr__pnp_05v5_W0p68L0p68
X$10 vsubs CATH sky130_fd_pr__diode_pw2nd_05v5 area=10 perim=14
```

The device is bound via small curated per-class tables in
`src/klayout_tools/pdk_models.py` — and, for junction diodes,
`src/klayout_tools/pdk_diode_models.py` — (see those modules' docstrings for
the exact provenance of every bound subcircuit name and parameter spelling,
each read off a real fetched PDK install rather than assumed) and a
`kdb.NetlistSpiceWriterDelegate` subclass that overrides KLayout's default
primitive-card writer only for classes present in the resolved tables.

**Geometry units follow the resolved PDK's own convention** (issue #1396).
The unbound `M` card above keeps KLayout's explicit unit suffixes
(`L=0.15U`, `AS=0.234P`); the bound `X` card writes whichever form the target
vendor deck expects:

| PDK family | Bound `X`-card geometry | Why |
|---|---|---|
| sky130 | bare micrometres — `L=0.15 W=0.65 AS=0.234` | The vendor deck (`libs.tech/combined/corners/all.spice`) sets `.option scale=1.0u` and documents the convention itself: *"1 micron width is W=1, not W=1u."* |
| gf180mcu | explicit unit suffixes — `L=0.28U W=10U AS=0.5P` | No `.option scale` anywhere in `libs.tech/ngspice/`; its subcircuits declare raw-metre defaults (`.subckt nfet_03v3 d g s b w=1e-5 l=2.8e-7`), so an absolute literal is correct. |
| sg13g2 | explicit unit suffixes — `l=6U w=1U` | Confirmed (issue #1457) against a real fetched IHP-Open-PDK v0.3.0 install: no `.option scale` anywhere in `libs.tech/ngspice/`; its `sg13_lv_nmos`/`rsil`/`rppd`/`rhigh` subcircuits all declare raw-metre defaults, same convention as gf180mcu. |

The sky130 convention covers the **resistor classes by name** (issue #1159's
repro): a `--pdk`-bound `res_high_po`/`res_xhigh_po`/`res_generic_po` `X`
card carries its geometry suffix-free (`X$1 A B W sky130_fd_pr__res_xhigh_po
l=6 w=1`). This is load-bearing for the with-bulk poly flavours specifically:
their vendor subcircuit's own `.param` block computes `leff = {l-0.0592}`
and `Efac = {1/leff*(1+...*log(leff/w))}` in bare micron-scale units, so a
unit-suffixed `l=6U` made `leff` negative at *any* drawn length and the
`Efac` `log()` a `NaN` — ngspice aborted with `The internal check of parse
tree ... ( nan ) ... failed` / `parameter value out of range or the wrong
type`. (Verified against the real unmodified
`sky130_fd_pr__res_xhigh_po.model.spice`: the suffix-free card solves to a
sane divider, the suffixed one reproduces the exact `nan` abort.)

A sky130 `res_high_po`/`res_xhigh_po` of any width is written as the generic
parent subcircuit with its measured `w=`, never as a width-specific wrapper
such as `sky130_fd_pr__res_xhigh_po_1p41`. `klt lvs` accepts a schematic that
names the wrapper (see [`lvs.md`](lvs.md)), and `klt pex` rewrites the card to
match it when its width is exact: [`pex.md`, "Fixed-width precision poly
resistors"](pex.md#fixed-width-precision-poly-resistors-model_selections).

This matters because `.option scale` is applied **on top of** the parsed
literal — ngspice multiplies a MOS card's `l`/`w`/`ps`/`pd` by `scale` and its
`as`/`ad` by `scale²`. Writing sky130's cards with unit suffixes therefore
made every geometry 10⁶× too small, and the resulting device matched no model
bin at all: ngspice rejected it with the generic `could not find a valid
modelname`. The same mistake in the other direction (bare numbers for
gf180mcu) would be wrong by the same factor, which is why the convention is
resolved per PDK family rather than picked globally.

**Coverage** (issue #339 extended #209's MOS-only binding to the other
recognised analog device classes):

| Device class | sky130 | gf180mcu | sg13g2 | Geometry on the `X` card |
|---|---|---|---|---|
| MOS (`nfet`/`pfet`) | ✅ (plus `hvi`-scoped `g5v0d10v5` flavour, issue #1369) | ✅ (plus `Dualgate`-scoped `06v0` flavour, issue #1111) | ✅ `sg13_lv_*` (plus `ThickGateOx`-scoped `sg13_hv_*` flavour, issue #1231) | `L`/`W`/`AS`/`AD`/`PS`/`PD`, read off the device (issue #695) |
| Resistor | ✅ poly flavours; `res_generic_m1`..`res_generic_m5` keep their `R` card under the PDK's `.model` name `sky130_fd_pr__res_generic_mN` (issue #10380; no `.subckt` exists, #1621) | ✅ (all flavours) | ✅ `rsil`/`rppd`/`rhigh` (issue #1457); ❌ `res_metal1`/`res_metal2` (verified carve-out — no real subcircuit or model exists) | `l`/`w` (sky130 or sg13g2) or `r_length`/`r_width` (gf180mcu), read off the device |
| Capacitor (MiM) | ✅ | ✅ | ✅ `cap_cmim`/`rfcmim` (issue #1470) | `l`/`w` (sky130 or sg13g2) or `c_length`/`c_width` (gf180mcu), derived from the extracted plate area+perimeter |
| Capacitor (MoM) | — (no MoM recognition in that deck) | — (no MoM recognition in that deck) | ❌ (bare, unmodelled-value card — `cap_cmomi`/`cap_cmomf` are recognised as of issue #1466, on `sg13g2` **and** `sg13cmos5l`, with no `C` at all to bind; a curated `--pdk` model table is out of scope until this device gets a real compact model to bind against) | n/a |
| Bipolar | ✅ (`pnp`) | ❌ (carve-out) | — (no bipolar recognition in that deck yet) | none — a geometry-named variant selected by emitter area |
| Junction diode | ✅ all 8 `diode_pw2nd_*`/`diode_pd2nw_*` classes (issue #9882) | ❌ (bare `D` card) | ✅ `dantenna`/`dpantenna` (issue #5491) | `area`/`perim` (sky130, bare µm²/µm) or `l`/`w` (sg13g2, derived from the extracted junction area+perimeter) |

MOS flavour note (issue #1111, extended to sky130 by issue #1369): gf180mcu's
and sky130's `nfet`/`pfet` bindings are no longer a single fixed subcircuit
name. A transistor drawn (fully or partially — see "Voltage-domain markers
and per-flavour MOS binding" above) inside `Dualgate` (55/0) binds
`nfet_06v0`/`pfet_06v0` instead of gf180mcu's default `nfet_03v3`/
`pfet_03v3`; a transistor drawn inside sky130's `hvi` (75/20) binds
`sky130_fd_pr__nfet_g5v0d10v5`/`sky130_fd_pr__pfet_g5v0d10v5` instead of
sky130's default `sky130_fd_pr__nfet_01v8`/`sky130_fd_pr__pfet_01v8`; a
transistor drawn entirely outside either marker is unaffected. Selecting a
flavour this way never changes `devices[].class` (every flavour reports the
deck's ordinary `"nfet"`/`"pfet"` class) or `device_counts` — only which real
subcircuit the `X` card names.

Narrow-width nFET fallback (issue #4575, sky130 only): the scalable
`sky130_fd_pr__nfet_01v8` is a binned model whose narrowest width bin starts
at 0.42 µm (`wmin = 4.2e-07` in `sky130_fd_pr__nfet_01v8__tt.pm3.spice`), and
ngspice rejects a narrower `W` at parse time. An `nfet` whose extracted `W`
is below 0.42 µm is therefore written against the fixed-geometry
`sky130_fd_pr__special_nfet_01v8` (same ports and `L`/`W`/`AS`/`AD`/`PS`/`PD`
parameters; only the model token changes), and each such device adds one
`warnings[]` entry naming the device, its W/L and the substituted subcircuit.
A `W` at or above 0.42 µm is unchanged. A device that already carries a
flavour override (e.g. `hvi`) keeps its flavour subcircuit. The special
subcircuit has a single bin (`W` ≈ 0.36 µm, `L` ≈ 0.15 µm), so a device that
narrow with other dimensions still needs a model decision from the caller.
`--device-model` accepts bipolar classes only, so it cannot name `nfet`; there
is no override to conflict with this rule. pfet and the other PDKs are
unchanged.

Resistor note: the binding is **flavour-complete** on gf180mcu — every value
`--deck-option poly_res=` accepts binds its own real subcircuit
(`ppolyf_u_1k` / `ppolyf_u_2k` / `ppolyf_u_3k`, all three confirmed in
`sm141064.ngspice` on the identical three-terminal `r_length`/`r_width`
convention), so combining `--pdk` with a non-default flavour emits
`X … ppolyf_u_2k r_length=… r_width=…`, not a bare `R` card. Selecting a
flavour changes *which* subcircuit is called; it never changes
`devices[].class` handling or the extracted resistance, which the deck
computes from that flavour's own sheet rho either way. The same is true of
`npolyf_u`/`nplus_u`/`pplus_u` (issue #9403; `.subckt <name> 1 2 3
r_length=l r_width=w`, three pins as `ppolyf_u` has), `rm1`..`rm4` and every
value `--deck-option metal_top=` accepts
(`tm6k`/`tm9k`/`tm11k`/`tm30k`, issues #1640, #8354) — all have a real,
two-terminal `.subckt` in `sm141064.ngspice` (confirmed the same way), so
none of them fall back to a bare `R` card under `--pdk` either.

sg13g2 antenna-diode note (issue #5491): `dantenna`/`dpantenna` bind to their
real, identically-named two-terminal subcircuits (`X … dpantenna l=4.5U
w=4.5U`, anode first). Unlike every other unbound class, the bare `D` card
this replaced was not merely low-fidelity, it was **unloadable**: a real
fetched IHP-Open-PDK v0.3.0 install defines both names *only* as `.subckt`s in
`libs.tech/ngspice/models/diodes.lib` — there is no `.model dantenna` or
`.model dpantenna` anywhere — so ngspice stopped at netlist load with `could
not find a valid modelname`, and `klt pex` reported `ngspice_fatal` on the
extracted leg of every `delta[]` row for any pad-connected cell.

The junction geometry is stated as the **equivalent rectangle** of the
extracted junction's own area and perimeter — the same recovery the MiM
capacitor binding uses for a plate (`A=20.25P P=18U` → `l=4.5U w=4.5U`;
`A=4P P=8U` → `l=2U w=2U`). For these two cells that is exact rather than an
approximation: both use `l`/`w` only through `DEV_A=(l*w)/1p` and
`DEV_P=(l+w)/0.5u`, so any `(l, w)` reproducing the measured area and
perimeter hands the underlying `.MODEL` cards identical values, whatever the
drawn shape was. A junction "rounder" than any real rectangle falls back to
the `sqrt(area)` square, as for a capacitor plate. `DEV_C` (corner count) is
left at the subcircuit default of 4 — the extractor does not measure it.

`klt lvs` reads the same call back (`docs/cli/lvs.md` → "Per-deck coverage"):
`X … dantenna l=.. w=..` converts to `D … dantenna A=l·w P=2(l+w)`, so a
reference netlist calling the PDK subcircuit compares on real area and
perimeter against the layout-extracted side.

sky130 junction-diode note (issue #9882): all eight curated classes
(`diode_pw2nd_05v5{,_lvt,_nvt}`, `diode_pw2nd_11v0`,
`diode_pd2nw_05v5{,_lvt,_hvt}`, `diode_pd2nw_11v0`) bind to their
`sky130_fd_pr__`-prefixed two-terminal wrapper subcircuits
(`X … <anode> <cathode> sky130_fd_pr__diode_pw2nd_05v5 area=10 perim=14`),
defined in `libs.tech/ngspice/sky130_fd_pr__model__r+c.model.spice` (included
by `sky130.lib.spice`'s `tt` library) and
`libs.tech/combined/continuous/models_diodes.spice`. Each wrapper forwards its
first and second terminals directly to an internal `D` card and passes `area`
and `perim` as `area` and `pj` in bare µm²/µm units (matching the model cards'
`1e-12`/`1e-6` junction scaling). Without `--pdk`, extraction still writes the
bare `D … A=… P=…` card. `klt lvs` reads the `--pdk`-bound `X` call back via
the existing issue #4319 ingestion path (`area`/`perim` → `A`/`P`). `gf180mcu`'s
diode classes remain unbound in the forward direction (bare `D` cards).

sg13g2 resistor note (issue #1457): `rsil`/`rppd`/`rhigh` bind to their real,
identically-named 3-terminal subcircuits (`X … rsil l=… w=…`, the bulk-tie
third terminal wired to `vsubs`) — a real fetched IHP-Open-PDK v0.3.0 install
confirms all three in `libs.tech/ngspice/models/resistors_mod.lib`.
`res_metal1`/`res_metal2` are a **verified carve-out**, not a "not implemented
yet" gap: the same install defines no `.subckt`/`.model` for either name
anywhere, so there is no real subcircuit for this table to bind to — they
keep the bare `R`-card form under `--pdk`, unchanged from today, matching the
"Scope limits" carve-out discipline below.

sg13g2 capacitor note (issue #1470): `cap_cmim` binds to its real,
identically-named subcircuit; `rfcmim` binds to `cap_rfcmim`, IHP's real
upstream name for the device (not `rfcmim` itself) — both confirmed in the
same fetched IHP-Open-PDK v0.3.0 install's
`libs.tech/ngspice/models/capacitors_mod.lib` (`.subckt cap_cmim PLUS MINUS`
/ `.subckt cap_rfcmim PLUS MINUS bn`), both taking plain `l`/`w` in raw
metres, the same convention as this family's MOS/resistor bindings.

gf180mcu capacitor note (issue #3090): all three `--deck-option mim_cap=`
densities bind to their identically-named PDK subcircuit, taking
`c_length`/`c_width` — confirmed in the installed PDK's
`libs.tech/ngspice/sm141064_mim.ngspice`:

| `mim_cap` class | Bound subcircuit |
|---|---|
| `cap_mim_1f0_m4m5_noshield` | `cap_mim_1f0_m4m5_noshield` |
| `cap_mim_1f5_m4m5_noshield` | `cap_mim_1f5_m4m5_noshield` |
| `cap_mim_2f0_m4m5_noshield` (default) | `cap_mim_2f0_m4m5_noshield` |

Binding matters for corners: the PDK's `mimcap_ff`/`mimcap_ss` sections scale
the subcircuit via `mim_corner_*`, which a bare `C` card cannot follow. A
capacitor written as a fixed-value `C` card instead (no `--pdk`, or a class
with no curated row) earns one aggregate `warnings[]` line saying so, and under
`--parasitics` the same line in the netlist header comment.

Bipolar note: sky130's `pnp_05v5` ships as discrete geometry-named cells
(`…_W0p68L0p68`, `…_W3p40L3p40`), not one parameterized cell, so the writer
selects the variant whose nominal emitter area is nearest the device's
measured `AE` and emits its three `c b e` terminals (the vendor subcircuit
declares only `c b e mult=1`; the extraction deck ties the collector net to
the substrate internally, but no separate substrate pin is emitted on the
`X` card).

### Device-card node order matches the bound subcircuit's own declared order (issue #1673)

The SPICE writer emits each bound `X` card's nodes in the order given by
`pdk_models.DeviceBinding.terminals`. For sky130 MiM capacitors, the first
subcircuit pin (`c0`) is the **top plate** and the second (`c1`) is the
**bottom plate**. This also applies to the device's nodes after
`--parasitics` inserts series resistances. The default KLayout LVS engine
accepts either reference plate order, so check the `X` card itself when
verifying which electrode is `c0`.

| Device kind | Node order on the `X` card | Matches |
|---|---|---|
| `mos` (`nfet`/`pfet`) | `D G S B` | sky130's/gf180mcu's/sg13g2's MOS subcircuits' own `d g s b` declaration |
| `resistor` (2-terminal) | `A B` | the target `.subckt`'s own two-pin declaration |
| `resistor` (bulk-tied — sg13g2's `rsil`/`rppd`/`rhigh`) | `A B W` | the target `.subckt`'s own three-pin declaration, bulk tie last |
| `capacitor` (sky130 MiM) | `B A` | `sky130_fd_pr__cap_mim_m3_1` takes capm then met3. `sky130_fd_pr__cap_mim_m3_2` takes capm2 then met4. Both match Magic's `ext2spice` order. |
| `capacitor` (gf180mcu, sg13g2) | `A B` | the extraction terminals in their existing binding order |
| `bipolar` (sky130 `pnp`) | `C B E` | the vendor subcircuit's own `c b e` declaration |

The MOS gate is pin 2 across the curated families. Both cards below put gate `A` there.

```
XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=0.15u W=0.65u   # D=Y G=A S=VGND B=VGND
XM1 Y A VGND VGND nfet_03v3 L=1.5e-7 W=6.5e-7 m=1           # D=Y G=A S=VGND B=VGND (gf180mcu)
```

**Practical consequence**: because the order is fixed *per model* rather
than *per extraction*, a caller can classify every terminal on a net as
receiver-side (a gate — always position 2 of a `mos` card) versus
driver-side (every other position) purely from the device's class and its
position on the card, with **no per-instance attribution needed at all**.
Combined with the star topology's per-terminal addressability above
(`parasitics.nets[].terminals[].terminal`, e.g. `"G"`), this is enough to
answer "is this terminal on the net a gate or a driver" for a flattened,
`--parasitics`-extracted block without consulting `devices[].instance_path`
(issue #1666) or any other instance-level tag.

**The unbound / bare-primitive case is a *different* order-determination
mechanism, not the same guarantee minus curation.** When no binding exists
— no `--pdk`, or the device's class has no curated `DeviceBinding` entry
(see "Scope limits" below) — `write_device` falls through to KLayout's own
default `NetlistSpiceWriterDelegate.write_device`, whose node order comes
from the built-in device class's own primitive-card writer, not from
anything this repo curates. Verified against the installed `klayout` Python
package (0.30.10) by writing a minimal netlist through each built-in device
class this repo's extractors produce:

| Device class | `terminal_definitions()` order | Actual bare-card node order |
|---|---|---|
| `DeviceClassMOS4Transistor` (`M` card) | `S G D B` | `D G S B` — KLayout's own writer reorders MOS terminals into the conventional SPICE `M`-card shape; it does **not** follow the class's raw terminal-declaration order |
| `DeviceClassResistor` / `ResistorWithBulk` (`R` card) | `A B[ W]` | `A B[ W]` — matches `terminal_definitions()` directly |
| `DeviceClassCapacitor` (`C` card) | `A B` | `A B` — matches `terminal_definitions()` directly |
| `DeviceClassBJT3Transistor` (`Q` card) | `C B E` | `C B E` — matches `terminal_definitions()` directly |

Only the MOS case reorders; every other class this repo extracts writes its
bare card in the same order `terminal_definitions()` reports. **Do not
assume `terminal_definitions()` order for an unbound MOS card** — check the
actual written card (or KLayout's own writer source) instead, not the raw
terminal declaration. A bare sky130 MiM `C` card writes `A B` (bottom then
top). Reading a bound sky130 MiM subcircuit call back into a plain-element
netlist restores that order. For MOS, the gate is pin 2 in both forms.

**Scope limits** (deliberately narrower than the general PDK-device-metadata
resolver `docs/design/pdk-device-corner-metadata-spike.md` proposes as a
future epic):

- **One voltage/flavor per class, with documented exceptions.** sky130's
  `01v8` MOS core devices, sky130/gf180mcu's specific resistor/capacitor
  device names, and gf180mcu's *default* `03v3` MOS core devices (gf180mcu
  has no `gf180mcu_fd_pr__`-prefixed naming convention the way sky130 does)
  are each still the one *default* flavor those classes distinguish. All
  three decks' MOS classes now have a marker-scoped exception (issues
  #1111/#1231/#1369): a `Dualgate`-marked gf180mcu transistor binds
  `nfet_06v0`/`pfet_06v0`, a `ThickGateOx`-marked sg13g2 transistor binds
  `sg13_hv_nmos`/`sg13_hv_pmos`, and an `hvi`-marked sky130 transistor binds
  `sky130_fd_pr__nfet_g5v0d10v5`/`sky130_fd_pr__pfet_g5v0d10v5`, instead of
  their decks' defaults — see the "MOS flavour note" above.
- **gf180mcu bipolar is deliberately left unbound** — its recognised `bjt`
  device stays a bare `Q` card under `--pdk`, **not** a subcircuit call. This
  is a *documented carve-out*, not an oversight: the gf180mcu deck itself has
  no positively-identified single device-cell name to bind against — an
  existing, already-documented data gap in that deck
  (`src/klayout_tools/decks/gf180mcu.py:557-559`), which this binding cannot
  resolve without guessing a subcircuit name and polarity. sky130's `pnp` has
  a positively-identified cell family, so it *is* bound. This is the design
  choice for an un-bindable combination: a **documented bare-primitive
  carve-out** rather than a hard error, so a gf180mcu layout containing a
  bipolar still extracts under `--pdk` (its MOS/resistor/capacitor devices
  bind; only the `bjt` stays a bare card). Any other recognised device class
  with no curated binding entry is likewise written as its bare primitive card
  rather than a guessed subcircuit call. To simulate such a netlist, name the
  cell yourself with `--device-model bjt=<subckt>` (issue #4234), which writes
  the `X` card; the carve-out itself is unchanged when the flag is absent.
- **An unbound *capacitor* class writes a bare, value-only `C` card**
  (issue #1558) — `C$1 net1 net2 1.119e-13`, with **no** trailing
  device-class token. This is the one place `klt extract` does not simply
  defer to KLayout's own primitive-card writer, which would append the
  class name as a 4th token (`… 1.119e-13 cap_mim_1f0_m4m5_noshield`).
  ngspice's native `C` element parser reads any non-numeric 4th token as a
  required capacitor `.model` reference, and no deck's capacitor class name
  is a real `.model` in any PDK model library — gf180mcu's
  `cap_mim_*_m4m5_noshield`, sky130's `sky130_fd_pr__model__cap_mim*` and
  sg13g2's `cap_cmim`/`rfcmim` are `klt`-internal class labels or (at best)
  *subcircuit* names, which a `C` card cannot reference either. The card was
  therefore unsimulatable as written (`unknown parameter (…)` / `could not
  find a valid modelname`), breaking the extracted-netlist → simulation leg
  of the flow outright. Reachable **without** `--pdk` (no bindings at all,
  so every deck's capacitor class is unbound) and, in principle, with
  `--pdk` for a recognised flavour with no curated table row (none today:
  gf180mcu's `1f0`/`1f5` densities were bound by issue #3090). Nothing is lost: the flavour
  identity is still on the writer's own preceding
  `* device instance … <class>` comment line and in `devices[].class`.
  `--parasitics`' own ground/coupling capacitors are unaffected — their
  device class is anonymous, so KLayout already wrote them bare. Unlike the
  `R`/`Q` carve-outs above, whose trailing token *is* a usable
  consumer-supplied-`.model` reference (see `res_metal1`/`res_metal2`
  below), a capacitor's never was. **The SPICE-text round trip is not a
  gap**, as of issue #1876: `klt lvs` recovers a capacitor's real class name
  when re-reading a `layout.netlist` pre-extracted netlist (or a
  `reference.netlist` reference that itself passed through this same
  writer) — from the writer's own preceding `* device instance … <class>`
  comment, never from the bare `C` card's own text — so a two-step `klt
  extract -o … && klt lvs` pipeline against a reference that names the
  capacitor's class explicitly (a plain, 2-terminal `C…value…<class>` card,
  the schematic-equivalent form this issue's own repro uses) reaches
  `status: "match"` exactly as it did before #1558's bare-card fix. A
  missing or hand-edited/malformed comment degrades gracefully to the
  reader's generic `CAP` device class, exactly as before this recovery
  existed. This is distinct from, and does not change, the guarantee
  `devices[].class` in the JSON report already gave: that field was never
  affected by the SPICE-text round trip in the first place. **One shape
  remains genuinely unaffected**: a `reference.form: "subckt-call"`
  reference's normalized 3-terminal `A=…P=…` capacitor card is a
  structurally different device from the extracted 2-terminal `C`-value
  card regardless of class name, and still compares as `device.unmatched`
  — the identity a compare needs there still comes from re-extracting
  (`layout.file` + `layout.deck`, where the class name comes from the
  deck), not from recovering a class name onto a shape that cannot match
  anyway.
- **`sg13g2`'s drawn metal resistors are a verified carve-out** (`res_metal1`/
  `res_metal2`, issue #1235's classes; the carve-out itself confirmed by
  issue #1457): a real fetched IHP-Open-PDK v0.3.0 install defines no
  `.subckt`/`.model` for either name anywhere under `libs.tech/ngspice/` or
  `libs.tech/xyce/`, so there is no real subcircuit for this binding to call
  — they stay bare `R` cards under `--pdk`, the same documented
  bare-primitive carve-out gf180mcu's `bjt` gets above, not an error. Their
  model token is already the PDK's own device-class name (`res_metal1`/
  `res_metal2`), so a consumer can supply the matching `.model` itself. Its
  drawn *poly* resistors (`rsil`/`rppd`/`rhigh`, issues #1231/#1235) **do**
  bind, as of issue #1457 — see the "Coverage" table and "sg13g2 resistor
  note" above.
- **sky130's drawn metal resistors are the same verified carve-out**
  (`res_generic_m1`..`res_generic_m5`, issue #1621): sky130's own
  `sky130_fd_pr__model__r+c.model.spice` wraps a `.subckt` around
  `res_generic_po` (its base poly flavour) but defines **only** a bare
  `.model sky130_fd_pr__res_generic_mN r ...` card for every metal flavour
  — no `.subckt` at all — so there is no real subcircuit for this binding to
  call. They keep the plain `R` card under `--pdk`, the same discipline as
  sg13g2's `res_metal1`/`res_metal2` immediately above; see
  `decks/sky130.py`'s provenance comment on these five entries for the full
  verification (including the milliohm/ohm unit-convention mismatch between
  `sky130.lvs`'s metal- and poly-resistor blocks). **The card's model token
  is that `.model` name** (issue #10380): `R$1 RA RB 0.72
  sky130_fd_pr__res_generic_m1 L=6 W=1` — value and nodes are those of the
  card the bare form writes, and `devices[].class` and
  `device_counts` still report `res_generic_m1`. Before #10380 the token was
  the bare class name, which nothing under `libs.tech/ngspice` defines, so
  `klt sim` stopped at netlist load on every `sky130.lib.spice` corner with
  `unknown parameter (res_generic_m1)`. sg13g2's `res_metal1`/`res_metal2`
  are unchanged: their install defines no model to name, so the bare class
  token stays. A `--pdk` deck still reads back as its class in `klt lvs`, so
  the extracted layout compares against a schematic that spells the device
  either way (see [`docs/cli/lvs.md`](lvs.md), the foundry-style `R` card
  note under `reference.form: "subckt-call"`).
- **That card's value is a fixed nominal: process corners do not move it,
  temperature does** (issue #10429). The card states the resistance
  explicitly, and ngspice lets an explicit value win over the model's own
  `rsh · L / W`:

  ```spice
  R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6 W=1
  *         |    |                            '-- bare micrometres (6 um x 1 um)
  *         |    '-- the PDK .model: only its tc1r/tc2r (tnom = 30 C) apply
  *         '-- extracted value: 6 squares x the deck's 0.120 ohm/sq
  ```

  Every `sky130.lib.spice` section (`tt`, `ff`, `ss`, `ll`, `hh`, `hl`, `lh`)
  therefore simulates the same resistance for the bar, and a corner sweep
  shows no variation in these devices. The model still scales the value
  with temperature. Measured for issue #10429 with ngspice 47 against a real
  sky130A install, 1 V across this 6 µm × 1 µm met1 bar:

  | | −40 °C | 27 °C | 30 °C | 125 °C |
  |---|---|---|---|---|
  | Card as written, every section | 0.5609 Ω | 0.7131 Ω | 0.7200 Ω | 0.9395 Ω |
  | Model alone (value token removed), `tt` | | | 0.780 Ω | |
  | Model alone, `ll` / `hh` | | | 0.681 Ω / 0.884 Ω | |

  The model's own figure is not the extracted one: its `rsh` is 0.125 Ω/□
  against the LVS deck's 0.120, and its width correction narrows the drawn
  bar, so the model alone sits 8 % above the card for this bar and 44 % above
  it for a 1000.02 µm × 0.14 µm one (1237.6 Ω against 857.16 Ω). The
  extracted value can thus lie outside the PDK's corner spread for a narrow
  bar. It stays on the card because it is the figure `klt lvs` compares and
  `devices[].params.r_ohm` reports; budget a metal resistor's process spread
  separately. Whenever one or more of these cards are written, `klt extract`
  says so in **one aggregate `warnings[]` entry** naming the count, the
  classes and their models:

  ```text
  1 drawn resistor ('res_generic_m1') written as a valued 'R' card under the
  PDK model ('sky130_fd_pr__res_generic_m1') -- the explicit value (the
  deck's nominal sheet-resistance figure) fixes the nominal resistance, so
  PDK process corners do not move it and a corner sweep shows no variation in
  these devices; the model still applies its temperature coefficients. ...
  ```

  A poly-only deck raises no such entry (its `X` calls let the PDK subcircuit
  compute the value, corners included), and neither does an extraction
  without `--pdk`, whose card names no PDK model at all.
- **That card's `L=`/`W=` are bare micrometres, like the family's `X`
  calls** (issue #10429). Every MOS corner file of `sky130.lib.spice`
  includes `all.spice`, which sets `.option scale=1.0u`, and ngspice applies
  the scale to a primitive `R` card's geometry too. The unit-suffixed
  `L=6U W=1U` this card carried before #10429 therefore reached the model as
  6 pm × 1 pm (measured: `@r[l] = 6e-12`), where `L=6 W=1` reaches it as
  6 µm × 1 µm — the same dimensions the poly call `X$1 RA RB
  sky130_fd_pr__res_generic_po l=6 w=1` hands its own resistor. With the
  explicit value present the simulated resistance is the same under either
  spelling; with the value removed, the mis-scaled geometry evaluated to a
  *negative* resistance. The unbound card (no `--pdk`) names no PDK model, so
  no library scales it, and it keeps the absolute `L=6U W=1U`. `klt lvs`
  reads both spellings as the same bar (see [`docs/cli/lvs.md`](lvs.md)).
- **Three curated decks** (`sky130`, `gf180mcu`, `sg13g2` — the last as of
  issue #1231, resolved from the `ihp-sg13g2` variant name IHP-Open-PDK
  installs use); a resolved PDK whose
  family has no curated MOS table entry for the requesting `--deck` (e.g. the
  `sky130` deck against a resolved `gf180mcuA` install, or a variant name
  matching no known PDK family at all) is an application error (exit 1)
  naming what was tried — **never** a silent fallback to the bare primitive
  form. (This up-front deck/PDK-mismatch guard keys off the MOS table, which
  every deck has; it is distinct from the per-class carve-out above.)
- Geometry values on every `X` card follow the resolved PDK family's own
  convention (see "Geometry units follow the resolved PDK's own convention"
  above): bare micrometres for sky130 (`L=0.15`, `l=6`, `AS=0.234`), an
  explicit unit suffix for gf180mcu and `sg13g2` (`L=0.28U`, `r_length=6U`
  for a length in micrometres, `AS=0.5P` for an area in square
  micrometres). Both forms rely on the resolved
  subcircuit's own defaults for everything else (`nf`/`mult`/`par`/`m`, all
  confirmed `1`-equivalent in the fetched real installs each table was
  verified against — the extractor has no opinion on multi-finger/multiplied
  devices, so there is nothing measured to carry there). MOS source/drain
  junction area+perimeter (`AS`/`AD`/`PS`/`PD`, present on the bare `M`-card
  form) **are** carried onto the `X` card (issue #695) — both curated PDKs'
  target subcircuits declare matching `as`/`ad`/`ps`/`pd` call-site
  parameters, so nothing is lost for a bound MOS device.
- **Not every dropped parameter has somewhere to go.** sky130's bound `pnp`
  is the one case today: `pnp_05v5_W0p68L0p68`/`_W3p40L3p40` are
  fixed-geometry cells selected by name (see `variants` above), so they take
  no per-instance base/collector-area/perimeter or emitter-count override at
  all — the extractor's measured `PE`/`AB`/`PB`/`AC`/`PC`/`NE` (KLayout's
  `DeviceClassBJT3Transistor`, present and non-zero on the bare `Q`-card
  form) have no parameter to land on. Rather than dropping them silently,
  `--pdk` binding emits one aggregate `warnings[]` entry per affected class,
  naming both the class and the specific parameters dropped (issue #695's
  acceptance criterion) — re-run without `--pdk` to recover them from the
  bare `Q`-card form.
- **The JSON response's `devices[].class`/`device_counts` are unaffected**:
  they always report the deck's own class label (`nfet`/`pfet`/
  `res_generic_po`/`cap_mim_2f0_m4m5_noshield`/`pnp`/`bjt`/…), regardless of
  `--pdk` — model binding rewrites the *written SPICE* only.
  `devices[].params`, by contrast, always carries every parameter the
  extractor measured (see "`devices[]` entries" below) — independent of
  `--pdk`, since it is built from the extracted device objects before the
  `--pdk`-bound netlist is even written.

## Parasitic (RC) extraction (`--parasitics`)

`--parasitics` is an **opt-in, additive** mode implementing the interface
decision recorded in
[`docs/design/lvs-extraction-spike.md`](../design/lvs-extraction-spike.md) →
"Addendum (#216): parasitic (RC) extraction interface decision" (the
implementation is issue #217). When the flag is omitted the parasitics path is
skipped entirely and the written SPICE and JSON are byte-identical to a
schematic-equivalent extraction.

<a id="selecting-a-gf180mcu-interconnect-corner"></a>

### Selecting an interconnect corner (GF180MCU, sky130)

`klt extract layout.gds --deck gf180mcu --parasitics --deck-option parasitic_corner=hrlc`
selects the high-resistance, low-capacitance model for that extraction.
Omitting the option and explicitly selecting `nominal` use the same coefficients.
Both produce byte-identical SPICE netlists and the same `parasitics` report block.
The four named corners come from the deck's own public Magic technology file,
the one its nominal table is transcribed from: `gf180mcuD.tech` for GF180MCU
and `sky130A.tech` for sky130, both at open-pdks commit
`f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`. Each corner block is transcribed
as published.

| Corner | Interconnect resistance | Interconnect capacitance |
| --- | --- | --- |
| `hrhc` | High | High |
| `hrlc` | High | Low |
| `lrhc` | Low | High |
| `lrlc` | Low | Low |

The selection covers poly and metal sheet resistance, modeled cuts, ground
area and fringe capacitance, adjacent-metal overlap and metal sidewall
coupling. Explicit cut resistance and per-net MoM values retain precedence.
Other decks accept `nominal` only; a value the deck does not have is refused
with the list it accepts. The resolved value is recorded in
`provenance.deck.options.parasitic_corner`, and its `options_explicit` entry
records whether it was requested. Simulation PVT settings are independent.

### Parasitic coefficients from a file (`--parasitics-file`, issue #11236)

`--parasitics` takes its R and C from the deck's curated
`ParasiticsDeck` tables. `--parasitics-file <coeff.json>` replaces those
tables with a JSON file, in one of two uses:

- **With `--deck`:** the curated deck still supplies the devices and the
  layers, and the file replaces its coefficients. The file must not carry
  `layers`, and its metal lists must match the deck's stack (sky130: 6
  metals, so `metals` has 6 entries, `metal_overlaps` and `cuts` 5).
- **Without `--deck`:** the file's `layers` block binds each role to a
  `layer/datatype`, and the file is the deck. The report's `deck` is `null`
  and `provenance.deck` identifies the file (`name`, `content_hash`,
  `released: null`), the way the runset engine pins its runset. The written
  netlist's first line reads `extracted by klt extract --parasitics-file
  <basename>` (never a host path, which would make the same extraction hash
  differently in every checkout), followed by a comment naming the file's
  digest. Devices are generic `nfet`/`pfet` once `active` and `nwell` are
  bound; without them the netlist is wiring only. `--pdk`/`--pdk-root` and
  `--substrate-spreading` need a curated deck and are refused by name.

```
klt extract side.gds --parasitics --parasitics-file coeff.json -o side.spice
```

A complete file for a made-up three-level stack (every value invented):

```json
{
  "layers": {
    "poly": "100/0", "contact": "101/0",
    "metals": ["102/0", "103/0", "106/0"], "cuts": ["104/0", "105/0"],
    "metal_labels": ["102/10", "103/10", null]
  },
  "diffusion": null,
  "poly": {"sheet_res_ohm_sq": 10.0, "cap_area_ff_um2": 0.1, "cap_perim_ff_um": 0.05},
  "metals": [
    {"sheet_res_ohm_sq": 1.0, "cap_area_ff_um2": 0.05, "cap_perim_ff_um": 0.04},
    {"sheet_res_ohm_sq": 0.5, "cap_area_ff_um2": 0.03, "cap_perim_ff_um": 0.03},
    {"sheet_res_ohm_sq": 0.25, "cap_area_ff_um2": 0.02, "cap_perim_ff_um": 0.02}
  ],
  "metal_overlaps": [0.02, 0.01],
  "metal_sidewalls": [0.06, 0.05, null],
  "metal_sidewall_lookback_um": [0.2, 0.2, null],
  "cross_layer_sidewalls": [
    {"role_a": "poly", "role_b": 0, "cap_ff_um": 0.05, "lookback_um": 0.3}
  ],
  "cuts": [{"name": "V1", "nominal_ohm": 5.0}, {"name": "V2", "nominal_ohm": 4.0}],
  "poly_contact": {"name": "PC", "nominal_ohm": 2.0},
  "diffusion_contacts": null
}
```

**The coefficient keys** follow `ParasiticsDeck`. All keys in the table are
required except the sparse `cross_layer_sidewalls` and `gate_sidewalls`
tables and the optional `sub_metals` list. Write `null` for
an unmodelled conductor or overlap. The corresponding gap report and warning
identify the missing coefficient and its file. A metal with unknown sheet
resistance still supplies its physical geometry for coupling, cut landings
and the resistance graph. A graph through that metal reports
`sheet_resistance_unknown`. Nets with only cut landings still report their
cut inventory, and a graph can price the via between two ideal conductors.
With a FinFET `--deck` (asap7), only the metal stack is extracted.
`diffusion`, `poly`, `poly_contact` and `diffusion_contacts` must model
nothing, and both roles of each cross-layer row must be metal indices.

The keys and their shapes:

| Key | Shape | Length |
| --- | --- | --- |
| `poly`, `diffusion` | a conductor object, or `null` | — |
| `metals` | array of conductor objects or `null` | one per metal |
| `metal_overlaps` | array of numbers or `null` (fF/um²) | `len(metals) - 1` |
| `metal_sidewalls` | array of numbers or `null` (fF/um) | one per metal |
| `metal_sidewall_lookback_um` | array of numbers or `null` (um) | one per metal; each entry `null` exactly when its `metal_sidewalls` entry is |
| `cross_layer_sidewalls` | array of cross-layer rows, or `null` | optional, one row per modelled unordered role pair |
| `gate_sidewalls` | array of gate-sidewall rows, or `null` | optional, one row per modelled conductor (issue #11529) |
| `sub_metals` | array of conductor levels below `metals[0]`, or `null` | optional (issue #11529) |
| `cuts` | array of cut objects or `null` | `len(metals) - 1`, index-aligned with the adjacent metal pairs; a written `lower_metal_index` must equal the entry's position |
| `poly_contact` | a cut object, or `null` | — |
| `diffusion_contacts` | `{"nfet_sd": cut, "pfet_sd": cut}` with both roles written and either `null`, or `null` | — |

A **cross-layer row** names two distinct conductors in `role_a` and `role_b`.
Each is `"poly"`, a zero-based integer index into `metals`, or the `name` of
a `sub_metals` level.
`cap_ff_um` gives the capacitance per micrometre of facing edge (fF/µm).
`lookback_um` gives the exclusive edge-to-edge distance limit in µm.
Rows using only `"poly"` and metal indices round that limit to the layout
grid with a minimum of one database unit and retain zero-valued pairs.
Both values must be finite and nonnegative. Reversing the roles names the
same pair, so a second row in either order is an error. Omitting the table,
writing `null`, or supplying an empty array models no cross-layer pairs.
With `--critical-net`, the example row gives 0.5 fF for 10 µm of facing
poly and metal 0 edges separated by 0.2 µm when either net is critical.

A **gate-sidewall row** (issue #11529) is `{"role", "cap_ff_um",
"lookback_um"}` and charges the same lateral term from a transistor's
**gate edge** to the contact conductor beside the channel. The `"poly"`
cross-layer role is gate-subtracted (issue #226): a contact bar beside the
channel faces no poly edge there, only the field-poly endcaps. The gate
role uses the physical poly boundary of extracted MOS gate terminals.
`role` takes a `metals` index, a `sub_metals` level name, or
`"contact"` for the deck's own contact cut layer. Unlike the
cross-layer and same-layer rows, a gate row runs for **every** net pair
with no `--critical-net` selection. Only shapes within `lookback_um` of a
gate region are paired with it (a spatial query), so the cost follows the
number of gates and what is drawn beside them. A qualifying conductor can
include routing or belong to a substrate reference net. Under
`--parasitics-net` both ends must be named, including any references.
Each coupled reference has a report row with its net ID and coupling
entries, and has zero ground capacitance and series resistance. SPICE,
SPEF and merged PEX use those identities to place the coupling capacitor.
A `cross_layer_sidewalls` row between two `sub_metals` levels, which have no
physical order, charges the mean of the facing lengths on the two sides, so
renaming a level changes no value. At 0.2 fF/µm,
a 0.5 µm gate edge 0.02 µm from a bar couples 0.1 fF. Separation must be
strictly below `lookback_um`, and zero lookback disables the row. For a
tapered contact only the portion of the facing edge inside the limit
contributes. Rows with zero capacitance contribute no pair or SPICE card.
The `poly` row excludes the gate edge, and `cross_layer_pairs` lists
`["gate", <role>]` beside the `["poly", <role>]` entries so the report
says which declaration fed a pair. On a deck-less run, gate rows require
`layers.active` and `layers.nwell`.

> **Double counting.** A device model's `CGDO`/`CGSO` (or `CGG`) already
> includes the gate-to-source/drain *overlap and fringe* capacitance, part
> of which is this gate-edge-to-conductor term. A `gate_sidewalls` row is
> additive on top of the model: declare one only for the share the model
> leaves out (a far contact bar or local interconnect the model's fringe
> does not reach), or the netlist counts that charge twice. No built-in
> deck curates a row; examples and tests use invented values.

A **`sub_metals` level** (issue #11529) is a conductor *below* `metals[0]`
-- a local interconnect or contact bar between the devices and the first
metal -- that a process with separate gate and diffusion contacts needs and
the single `contact` layer cannot describe:

```json
"sub_metals": [
  {"name": "gate_contact", "layer": "110/0",
   "sheet_res_ohm_sq": 25.0, "cap_area_ff_um2": 0.0, "cap_perim_ff_um": 0.0,
   "cuts": [{"name": "plicon", "layer": "111/0", "joins": "poly"},
            {"name": "gup", "layer": "112/0", "joins": 0}]},
  {"name": "diff_contact", "layer": "120/0",
   "sheet_res_ohm_sq": 25.0, "cap_area_ff_um2": 0.0, "cap_perim_ff_um": 0.0,
   "cuts": [{"name": "dlicon", "layer": "121/0", "joins": "diffusion"},
            {"name": "dup", "layer": "122/0", "joins": 0}]}
]
```

`name` is the role token `cross_layer_sidewalls` and `gate_sidewalls` use
and the `by_layer[].layer` spelling. Each name must be unique and avoid
reserved roles (`poly`, `gate`, `contact`, `diffusion`, `nfet_sd`, `pfet_sd`,
and `metal<n>`), integer indices, and the `/` separator. The three
conductor coefficients are optional together (omit all three for a level
with no ground R/C) and take the same corners as any conductor. Each entry
of `cuts` is a cut layer the level is joined by, and `joins` names the
other end: `"poly"`, `"diffusion"` (every recognised MOS source/drain
region), a `metals` index, or another level's `name` (never its own).
Diffusion cuts require `layers.active` and `layers.nwell` on a deck-less run.
The level joins nets, takes part in the resistance graph, and reports
`by_layer[]` under its name. The file declares no per-cut resistance, so a
two-sided landing keeps its net's graph on `legacy`
(`via_resistance_unknown`) unless the uniform `--resistance-graph-r-cut`
value prices it (`0` states an ideal cut). A cut joining diffusion can connect a MOS device face
to its labelled pin in that graph. The default cut inventory includes each
declared cut, with `ohm_per_cut: null` for a two-sided landing because the
file declares its geometry alone. The lumped `R` of each conductor a
cut joins (the level and the other end) has one port per pair of joined
conductors, made of the cuts that land on both, whichever cut layer draws
them; a cut with one side missing is not a port.
On a net with `sub_metals` cuts on poly, the dead-end gate-poly split is not
computed. Every `sub_metals` layer must be distinct from all effective
deck bindings, including label layers after overrides, and outside the
reserved annotation range. With `--deck`, the levels
are bound in the file itself (a `layers` block is still refused), and
extend the curated deck's layer set; without `--deck` they extend the
`layers` block's. A conductor or cut on a layer the curated deck already
reads is refused. Because the levels change connectivity, `klt pex
--device-only-leg` applies them to both legs, and `klt extract` accepts such
a file without `--parasitics` (the report then names it under
`provenance.deck.coefficient_file`, which `--check` verifies). A FinFET
`--deck` refuses `sub_metals`. No built-in deck declares a level.

A **conductor object** carries `sheet_res_ohm_sq`, `cap_area_ff_um2` and
`cap_perim_ff_um` (required, numbers ≥ 0) and may carry the optional
`sheet_res_high_ohm_sq` / `sheet_res_low_ohm_sq`. A **cut object** carries
`name` (a non-empty string) and `nominal_ohm` (required), and may carry
`high_ohm` / `low_ohm`. `--deck-option parasitic_corner=high|low` selects
those corner resistances for every modelled role; a role that publishes none
for the selected corner is an error naming it. The file has no capacitance
corner, and no other deck option: without `--deck`, any other
`--deck-option` key is refused.

**The `layers` block** (deck-less runs only) carries `poly`, `contact`,
`metals` and `cuts` (`layer/datatype` strings; `cuts` index-aligned with the
adjacent metal pairs, one per pair) and optionally `metal_labels` (one per
metal, `null` for none), `poly_label`, `substrate_net` (default `vsubs`; one
SPICE node name: letters, digits and `_.!<>[]:#-`, starting with a letter,
digit or `_`) and
`active` + `nwell` (both or neither). `diffusion` and `diffusion_contacts`
measure MOS source/drain geometry, so without `active`/`nwell` they must model
nothing (`null`, or for `diffusion_contacts` both roles `null`). Two conductor roles on one `layer/datatype` is an error.

**`correspondence_ignore_layers`** (issue #11907, optional, with or without
`--deck`) is an array of `layer/datatype` strings naming source layers the
LVS runset never reads, such as a second copy of a metal on another datatype.
Only the merged `klt pex --engine klayout-runset` route uses it, to identify
unnamed runset layers; extraction itself is unaffected. A pair the effective
extraction deck reads, or one listed twice, is an error. See
[`pex.md`](pex.md#a-source-layer-that-repeats-a-conductor-issue-11907).

**Strictness.** An unknown key, a missing key, a list of the wrong length, a
negative or non-numeric value, a key written twice, a `layers` block beside
`--deck`, and `diffusion` without `active`/`nwell` each exit `1` with
`--parasitics-file '<path>': ...` naming the key — never a silent zero. A
missing or unreadable file is the same exit `1`.

**Report and `--check`.** A file run adds `parasitics.coefficient_file`
(`{name, path, sha256}`; `path` is the usual `{path, scope}` envelope and
`sha256` the bare hex digest `sha256sum` prints; a symlink inside the checkout
is recorded as the link, so `--check` follows it to its current target, while a
link leaving the checkout is `external`) and one header line to the
written netlist naming the file's basename and its digest. `--check` compares the
recorded digest with the file's current one: a changed file is `drifted`
(exit `3`), a missing or unreadable one `unverifiable` (exit `4`), as for the input
layout and the netlist. `--check --rerun` replays `--parasitics` with the
recorded coefficient file, including for a deck-less report (a `sub_metals`
report made without `--parasitics` replays the file alone); the other
parasitics flags (`--critical-net` and so on) are still not replayed. A file
recorded as outside the checkout has no path to replay and is an error.
A run without the flag writes the same report and netlist as before.

### Parasitic resistance at a temperature (`--resistance-temperature-c`, issue #12122)

The curated tables and `--parasitics-file` give resistance at one temperature,
while a corner simulation moves the device models. These two flags, given
together, evaluate the interconnect at the simulated temperature too:

```sh
klt extract block.gds --deck gf180mcu --parasitics --resistance-graph \
  --resistance-temperature-c 125 --resistance-tempco-file tempco.json \
  -o block.125c.spice
```

`klt pex` takes the same two flags. Every sheet and per-cut resistance is
re-priced **before** any geometry is solved:

```
R(T) = R_ref * (1 + tc1_per_c * dT + tc2_per_c2 * dT^2),  dT = T - T_ref
```

so the series sums, the `--resistance-graph` values and the reduced
`--resistance-network` are all solved from the adjusted values, and the current
split between parallel paths of different layers follows the temperature. One
multiplier on a finished resistance cannot reproduce that.

**Coefficient file.** A JSON object, read like a `--parasitics-file` (gzip
accepted, a key written twice refused):

```json
{
  "reference_temperature_c": 25,
  "roles": {
    "metals[0]": {"tc1_per_c": 0.003},
    "metals[1]": {"tc1_per_c": 0.001},
    "cuts[0]": {"tc1_per_c": 0.0008, "tc2_per_c2": 0.0000002}
  }
}
```

The numbers above are placeholders that show the shape, not process data.

| Key | Unit | Meaning |
|---|---|---|
| `reference_temperature_c` | degrees C | **Required.** The temperature the run's sheet and cut resistances are stated at. It comes from the source of those resistances, which the curated tables do not record, so the file has to say |
| `roles` | object | **Required**, non-empty. One entry per role |
| `roles.<role>.tc1_per_c` | 1/degrees C | **Required.** Linear coefficient |
| `roles.<role>.tc2_per_c2` | 1/(degrees C)^2 | Optional, default `0`. Quadratic coefficient |

A role is spelled as its key path in a `--parasitics-file`: `poly`,
`diffusion`, `metals[i]`, `sub_metals[i]`, `cuts[i]` (the via joining
`metals[i]` to `metals[i+1]`), `poly_contact`,
`diffusion_contacts.nfet_sd` and `diffusion_contacts.pfet_sd`. For `gf180mcu`,
`metals[0]` is Metal1 and `cuts[0]` is Via1.

**Range.** Both `applied` and `reference` temperature must lie from `-55` to
`200` degrees C. The quadratic form is only as good as the range the caller's
coefficients were fitted over, which the command cannot check.

**No coefficient is built in.** Every value comes from the caller's file. The
resistances they scale are the run's own: the curated table at the selected
`parasitic_corner`, or the `--parasitics-file`.

**Roles the file does not name** are held at their reference resistance, vias
and contacts included. Nothing is inferred from a neighbouring layer. Each one
is listed in `held_at_reference`, its `roles[]` row reads
`"treatment": "held_at_reference"`, and a `warnings` entry names them all. A
role the run's table does not model (`diffusion` on `gf180mcu`, say) is
refused.

**What changes.** Only resistance. Capacitance and device parameters are
untouched, and at `T = T_ref` every factor is exactly 1, so resistances equal
those of the same run without the flags at the same corner. Which resistances a
number contains does not change either: the plain `nets[].resistance_ohm` star
holds no via or contact resistance, so a cut coefficient moves only what counts
cuts (the resistance graph, the reduced network, the `--load-solve` voltages,
and the graph's selected resistance that `klt pex --resistance-graph` writes).

**One temperature per netlist.** The written `R` cards carry no `tc1`/`tc2`, so
a simulator's `.temp` does not move them. The netlist header states the
temperature, the reference and the file's SHA-256. The standalone SPICE decks
from `--subcircuit` and `--resistance-subcircuit` carry the same note. Extract
once per temperature corner and simulate each netlist at its own temperature.

**Not covered.** A resistance you supply directly is used as given:
`--mom-rlc-resistance-ohm` and `--substrate-tie-ohms` are not re-priced. Nor is
the `--substrate-spreading` estimate, which comes from the substrate's
resistivity rather than from any conductor or cut role.

**Refused**, with the exit code of any other extraction error unless noted:

- one of the two flags without the other;
- either flag without `--parasitics` (a usage error, exit `2`);
- a temperature outside the range, or not finite;
- a coefficient set that gives a zero, negative or non-finite scale factor;
- a sheet resistance times its measured squares, or a sum of resistances,
  that overflows. The error identifies the net where this occurred;
- `--resistance-graph-r-cut`, which replaces the per-cut values the
  coefficients apply to;
- `--engine klayout-runset` without parasitics, and `--backend batch` on
  `klt extract` (the file would have to reach the executing host).

**Report and `--check`.** The run adds `parasitics.resistance_temperature`:

| Field | Meaning |
|---|---|
| `reference_temperature_c`, `applied_temperature_c` | the two temperatures |
| `equation` | the formula above, as a string |
| `coefficient_file` | `{name, sha256, path}`; `path` is the usual `{path, scope}` envelope |
| `roles[]` | per modelled role: `role`, `cut_name` (`null` for a conductor), `unit` (`"ohm/sq"` or `"ohm"`), `reference_resistance`, `resistance`, `tc1_per_c`, `tc2_per_c2` (both `null` when held), `treatment` |
| `held_at_reference` | the roles with no coefficient |

`--check` compares the coefficient file's SHA-256 (a changed file is
`drifted`, a missing one `unverifiable`), and `--check --rerun` replays both
flags.

### Engine: a first-order lumped reduction (not a wrapped PEX engine)

The addendum deferred the engine choice to this implementation. KLayout's pip
`db` module — this repo's sole runtime dependency — has **no built-in
interconnect-mesh RC extraction call**: its `DeviceExtractorResistor` /
`...Capacitor` recognize *explicitly drawn* R/C devices (a precision poly
resistor, a MiM cap), not the parasitic R/C of ordinary wiring. Surveying the
open-source alternative (wrapping an external PEX layer) found no
suitably-licensed (MIT/Apache/BSD), headless, KLayout-scriptable
interconnect-PEX engine that works from a GDS/OASIS stream without pulling in a
**second geometry backend** and a non-pip toolchain — the same "two backends"
cost the spike's §1/§3 rejected for the LVS engine choice. So, matching the
addendum's lean and the DRC-deck curation pattern, `--parasitics` builds a
**first-order, lumped reduction** on top of the per-net/per-layer geometry
KLayout's `LayoutToNetlist` already tracks (`polygons_of_net`), using curated
per-PDK sheet-resistance / area-perimeter-capacitance coefficient tables.

### The model: a star topology (issue #592)

For each net (except the deck's substrate/ground net, and nets with no
eligible interconnect geometry) the pass computes one lumped `(R_total,
C_total)` from the net's own geometry, then distributes it as a **star**:
the net itself is the star's **hub**, every device terminal that was
connected directly to the net is moved onto its own per-terminal "leg" net,
and a series resistor bridges each leg back to the hub. The hub's total
ground capacitance still hangs off the hub as a single capacitor:

```
term_a --Ra--> net(hub) <--Rb-- term_b
                 |
                 Ctotal
                 |
           <substrate_net>
```

So two terminals on the same net now sit in series through two resistors
(`Ra + Rb`), not on one shared node with zero resistance between them — the
topology issue #338 documented as the pre-#592 gap (a resistor that carried
no DC current and never appeared in series between two terminals). A net
with a single terminal degenerates to exactly the pre-#592 **Γ-section**
(one resistor carrying the net's whole computed resistance, `term --R-->
net(hub) --C--> <substrate_net>`); a net with **no** device terminal at all
(routed geometry with nothing electrically attached) falls back to the same
shape, but through a fresh internal node rather than the net itself
(`net --R--> net__par --C--> <substrate_net>`), since there is no terminal
to make the net double as a hub for.

**Addressing one terminal's own resistance.** Because every device terminal
on the net gets its own leg and its own series resistor, a caller never has
to disentangle a single shared value to get at one terminal's contribution —
every terminal is individually addressable, by construction, not by a
separate lookup step. In the JSON, filter `parasitics.nets[].terminals[]`
(documented in the field table below) by `device`/`terminal` and read that
one entry's own `resistance_ohm`. In the raw SPICE, that same leg is its own
`R` card — named `R<net>_t<i>` (see "Parasitic R/C instance names are
sanitized" below), one card per terminal, in the same order as the JSON
array — never merged with any other terminal's resistor into one shared
lumped card. This holds regardless of how many terminals share the net: two
terminals never collapse onto a single `R<net>` card the way a naive
per-net lumped model would produce.

- **C to ground** (femtofarads) = Σ over conductor roles of
  `(area_um2 − coupled_area_um2) * cap_area + perimeter_um * cap_perim`, the
  net's lumped ground capacitance — unchanged by the star split, still one
  capacitor per net. The reference node is the deck's `substrate_net`
  (`vsubs`), which `--parasitics` gives a DC reference of its own (see
  "Substrate DC reference" below) and which a `klt sim` testbench ties to
  the AC ground.
  `coupled_area_um2` is the part of that role's area that sits directly over
  or under *another* net's conductor on an adjacent metal level, which is
  charged between the two nets instead — see "Vertical-overlap coupling
  capacitance" below. It is zero for every non-metal role, zero for the
  perimeter/fringe term (only the *area* term moves), and zero on any deck
  that curates no overlap coefficients.
- **total series R** (ohms) = Σ over conductor roles of `sheet_res *
  n_squares`, where `n_squares` is counted **per connected fragment** of the
  net's conductor on that role and summed (a series combination: two
  electrically disjoint fragments are joined through some *other* layer, so
  their squares add). Contact and via resistance is **not** in this sum: the
  cuts that join those fragments contribute nothing to it, and each net's
  `cut_landings[]` lists them instead (see "Cut landings left out of the
  star" below). Each fragment is measured one of two ways:

  - **Whole-fragment fit** (the default) — model the fragment as one
    equivalent rectangle with its area `A` and perimeter `P` (`L`,`W` = roots
    of `t² − (P/2)t + A = 0`; squares = `L/W`, clamped ≥ 1; exact for a
    single rectangular wire, → 1 for a square). This biases series resistance
    conservatively high for L-shaped and other non-convex fragments.
  - **Direction-corrected** — when the fragment's own terminals imply which
    way current crosses it, *and* it is (near enough) a rectangle traversed
    in a straight line. Terminals are this net's contact/via landings on the
    fragment, plus any edge where the fragment abuts a device body cut out of
    the conductor region (a transistor gate, a drawn resistor's marked body).
    Terminals stay grouped by interface: each landing layer (contacts, the
    via below, the via above) is one interface, and the fragment's cut faces
    are another. When there are exactly two interfaces, each a straight row
    (a cut face, or two or more landings), parallel, separated across their
    common direction by more than either row's own scatter, and facing each
    other along at least half the longer row, the current axis is the normal
    between the two rows (#7028). A straight row can have up to one grid
    diagonal of transverse scatter from rounding its landing centres.
    Examples are a wide poly head contacted by
    a row of licons opposite the resistor body, or a li1 pad joining a licon
    row to a parallel mcon row. A 20 × 0.8 µm head reads 0.04 squares
    whether it carries one centred contact or twenty along its width.
    Otherwise the axis joins the fragment's two farthest-apart terminals. In
    both cases the path length `L` is the fragment's extent along the axis
    and `A / L` its effective width, so squares = `L² / A`. The smaller of the two measurements is used, so this
    can only ever remove a long-axis artefact, never add resistance the
    whole-fragment fit did not already charge.

  > **Why not one rectangle fitted to the whole net?** Until #2359 the fit
  > was applied once to a net's *merged* area and perimeter across all of its
  > fragments on a role. That turned two disjoint stubs into a single long,
  > thin rectangle, and always measured `L/W` along a fragment's long axis
  > even when current crosses its short one. The internal node between two
  > series poly-resistor units — two 0.42 × 1.0 µm contacted heads plus a
  > metal jumper — read ~360 Ω of poly against a ~40 Ω first-order
  > expectation. The "conservatively high" framing does hold per fragment
  > (nothing reports more squares than the whole-fragment fit), but it never
  > held *across* fragments: the inflation scales with fragment count rather
  > than with resistance, so two legs of a divider with the same resistance
  > but different unit counts picked up different parasitic burdens —
  > distorting every ratio built from unit chains (dividers, ratio-set
  > references, R-2R ladders).
  >
  > **A net's total can move either way, and that is expected.** A net of a
  > few similar fragments drops, often sharply — the resistor node above
  > loses the long-thin artefact outright. A net whose fragments differ
  > widely in *aspect ratio* rises instead: the merged fit averaged a big
  > plate's area together with several thin straps' perimeter into one
  > intermediate rectangle resembling neither (a 30 × 30 µm plate plus ten
  > 10 × 0.2 µm straps fits 26.5 squares against 501 counted fragment by
  > fragment), understating every strap. Neither number is a single path
  > length — the per-terminal leg split below apportions the total across the
  > net's terminals with weights summing to `1.0`. Fragments genuinely in
  > *parallel* are still charged in series; that limitation is unchanged by
  > #2359 and is tracked as Stage 3 in
  > `docs/design/extract-fidelity-roadmap.md`.
  >
  > **Known limitations of the series sum (issues #2391, #2458).** Within one
  > role, fragments that carry current side by side (for example one tap per
  > device on a supply rail) are summed, so the net's `resistance_ohm` grows
  > with tap count even though the real resistance between two fixed points
  > does not. Across levels, two strapped layers joined at both ends are
  > charged as the sum of both, not their parallel combination, while two
  > levels joined at a single landing correctly add. A net routed as a tree
  > is over-charged the same way: the total sums every branch in series,
  > including stub arms that end on terminals carrying no DC current (e.g.
  > MOS gates), so it overstates the trunk-plus-two-arms path between the
  > current-carrying terminals. The star keeps such a stub's dead-end *poly* off
  > the non-gate legs (issue #9918, "Dead-end gate poly" below), but
  > `resistance_ohm` itself still includes it and so does the ladder. The
  > true value depends
  > on which terminals carry current and on the boundary conditions, and a
  > net with three or more terminals has no single scalar. `--distributed-rc`
  > does **not** repair this: the ladder redistributes the *same*
  > `resistance_ohm` along the terminal order and conserves its total, so it
  > inherits the bias. The opt-in terminal-aware resistance graph
  > ("Terminal-aware resistance graph" above, from Stage 3 of
  > `docs/design/extract-fidelity-roadmap.md`) is the cross-check: it
  > reports the per-terminal-pair path resistance.
  > Only a two-terminal net gets a graph-sourced scalar; a net with three or
  > more terminals keeps the legacy total and must be read pairwise through
  > its `pair_resistance_ohm` matrix.
- **per-terminal leg R** — the net's total series R distributed across its
  terminals, weighted by each terminal's Euclidean distance from the
  centroid of all of the net's terminal positions (a terminal farther from
  the net's other connections gets more of the total; an equal split when
  every terminal coincides). A terminal's position is read from
  `Device.trans` — KLayout records one placement transform per *device*
  (typically its recognition shape's center), not a distinct position per
  terminal, so this is a **coarse** proxy, not a true per-segment routing
  measurement (that is Option 2, still out of scope — see "What it does
  *not* do" below).

  **Dead-end gate poly goes to the gate legs (issue #9918).** The poly role
  keeps every poly shape outside the channel — a multi-finger device's gate
  comb, its strap, the lead into a resistor head — so on a net that ties
  several gates to terminals carrying DC current (a divider node with gate
  fingers on it) the poly term could be over 90 % of `resistance_ohm`, and the
  plain split put tens of kiloohms in series with resistor heads whose own
  metal path is under a hundred ohms.

  Pass 1 restores each net's gate channels to trace paths through continuous
  poly. A gate stripe can carry current between two resistor heads connected
  on opposite sides of the channel. Removing the channel before tracing those
  paths would make each side look like a dead end.

  The extractor follows contacts and metal through vias to find poly shapes
  connected to a gate channel. This includes a gate lead joined to its comb
  by a metal jumper. For each shape, it locates contact landings, exposed
  poly pin anchors, device cut faces such as resistor heads, and MOS
  capacitor plates connected directly to poly. These are its *non-gate
  ports*. A contact is a landing when its metal reaches an exposed pin or a
  non-gate device terminal, or bridges poly components along a path between
  those endpoints. For a well pin, the extractor traces the labeled well
  through its taps to the metal landings. A floating pad on a gate stub
  contributes no port, even with several contact cuts or a via stack.
  The extractor uses the same rectangular mesh as `klt power` and
  `--resistance-graph` to find cells on a simple path between two ports.
  This includes a U-shaped detour from an exposed poly pin to a resistor head.
  A finger hanging off that route is a dead end. At a path endpoint, the
  extractor trims the cell along its long axis to the port or connection,
  so a lead extending beyond the last contact stays off the through path.

  For the resistance measurement, the extractor intersects that path with
  the original poly fragments, which exclude the channels. It measures the
  retained squares in each fragment. The rest of the fragment's resistance
  is dead-end poly. A connected shape with fewer than two ports has no
  through path. All the cuts from one poly island to one metal group are
  a single port, so a gate branch that reaches the same pad at two places
  has no through path between them. Poly components with no traced
  connection to a gate channel keep their full measured resistance. The
  extractor also keeps the full measured poly resistance in the shared
  star budget when it cannot locate a pin or device terminal, or connect
  those endpoints and the gates in its poly/metal graph. Examples include
  an abstracted cell's pin
  (`--abstract-cells`) and a MiM capacitor plate on a derived device layer.
  Separate metal groups with contacts to disjoint source/drain islands can
  still be analyzed. The extractor retains the full poly budget on the
  shared legs if the contacts reach a common diffusion island or another
  connection below metal remains unresolved, such as taps into a shared
  well. In those cases the integrity report gives `poly_dead_end_ohm` as
  `null` and explains the uncertainty. A measured zero means the analysis
  found no removable dead-end poly.

  On a net whose legs mix MOS gates with non-gate terminals the star then
  keeps the position weights over every leg for everything but the dead-end
  part (the metal and the through poly — the *backbone*) and re-weights the
  dead-end part over the gate legs alone, by each gate's distance from the
  gate group's own centroid. A non-gate leg is therefore cut from the
  backbone only. The legs still sum to `resistance_ohm`, and
  `resistance_ohm`/`by_layer[]` are unchanged — only the legs move, which is
  what `model_revision` `4` discloses. The measured part is applied as a share
  of the net's own `by_layer` total, so a net whose `resistance_ohm` another
  model replaced (`--mom-net`, `klt pex`'s graph-selected scalar) still
  splits proportionally. A net whose legs are all gates, that has no gate leg,
  or on which nothing was measured as dead-end keeps the plain split above:
  its poly is each leg's own lead, its own routing, or a path.

  The rule is one-sided on purpose: it never drops a branch it cannot tell
  apart from the path. A dead-end branch is dropped only when every route from
  it to a port goes through one mesh cell of the path. A branch that meets the
  path through a wider neck (more than one cell), and a connected poly shape that cannot
  be meshed — not Manhattan, or over the 4096-cell cap — stay on the backbone,
  so nothing here removes real path resistance. None of this is hidden: the
  `poly_dominance` finding reports the net, and `--resistance-graph` is the
  geometric answer. `--distributed-rc` does **not** apply the split: the
  ladder conserves the whole total along the terminal order, and the
  finding's `reason` says so.

Conductor roles map to the deck's geometry layers: `poly` and each
`metals[i]` metal-stack layer. Two roles are deliberately excluded because
their capacitance is already captured by the extracted device models, and
counting them here would double-count it (#226):

- **Transistor gate poly** is subtracted from each net's poly shapes before
  measuring — the gate sits over the channel, not the substrate the
  coefficients describe, and its capacitance is in the device model. Only the
  parasitic measurement subtracts it; device connectivity is untouched.
- **Source/drain diffusion** carries no parasitic role: the extracted MOS
  card already emits `AS`/`AD`/`PS`/`PD` — the bare `M`-card form always has,
  and a `--pdk`-bound `X` card does too (issue #695) — from which the device
  model derives the junction capacitance. Both PDKs' own magic tech files
  comment their active-layer parasitic caps out for the same reason.

The coefficients are curated per-PDK-family in each deck module's `PARASITICS`
table (`src/klayout_tools/decks/sky130_parasitics.py` / `gf180mcu_parasitics.py`
/ `sg13g2_parasitics.py` / `sg13cmos5l.py`),
**transcribed with citations from each PDK's public magic-format technology
file** — `sky130.tech` / `gf180mcu.tech` in fossi-foundation/open-pdks
(GPLv3), and `libs.tech/magic/ihp-sg13g2-extract.tech` in
IHP-GmbH/IHP-Open-PDK and `libs.tech/magic/ihp-sg13cmos5l-extract.tech`
in IHP-GmbH/ihp-sg13cmos5l (archived; now IHP-Open-PDK `ihp-sg13cmos5l/`; both Apache-2.0) — sheet resistances from its `resist`
entries, area/fringe capacitances from its `defaultareacap` /
`defaultperimeter` entries, vertical-overlap coupling from its
`defaultoverlap` entries — never NDA'd, the same public-source curation
pattern as the DRC decks and the SPICE model-binding table (#214). Each changed
coefficient carries an inline citation (source file + field name) in its deck
comment.

**Via/contact cut resistance and interconnect-resistance corners (issue
#3053).** `gf180mcu` and `sky130` also curate, in `PARASITICS.cuts`
(`CutRC` rows, importable from `klayout_tools.decks`), the per-cut resistance
of each via/contact layer between adjacent metal levels, from the same
magic tech file's `contact` rows, plus the PDK's published high-R
(`variants (hrhc),(hrlc)`) and low-R (`variants (lrhc),(lrlc)`) corners for
both cuts and metal sheet resistance (`LayerRC.sheet_res_high_ohm_sq` /
`sheet_res_low_ohm_sq`). Corners are named `nominal` / `high` / `low`
(`CutRC.resistance(corner)`, `LayerRC.sheet_res(corner)`); a corner the PDK
does not publish is `None`, never zero. Cut values are per layer: gf180mcu
prices every inter-metal cut at 4.5 ohm nominal (15 ohm high-R, 3.3x).
The sky130 inter-metal values range from 0.38 ohm (`via4`) to 9.3 ohm (`mcon`). **A published 0 ohm is stored as
published** (gf180mcu's low-R corner prices every cut at 0): `klt power`
treats a `resistance_ohm: 0` edge as an ideal short, so the low-R corner
means ideal-short cuts and nothing is clamped. `sg13g2` curates the nominal
per-cut value of every landing (issue #9895; see the SG13G2 table in the
`--resistance-graph` section below) without high/low corners; `sg13cmos5l`
is not yet curated for cuts; `describe_cut_resistance_gaps(deck, n_metals)`
reports every uncurated adjacent metal pair rather than leaving it silently
zero. Both `klt extract --resistance-graph` and `klt power --deck` use these
inter-metal values. The default `--parasitics` star does not: it counts
conductor sheet resistance only and reports each net's landings with these
per-cut values in `nets[].cut_landings[]` (see "Cut landings left out of the
star" below).

`sg13g2`'s `PARASITICS` table covers its full seven-level metal stack
(Metal1-TopMetal2, `EXTRACTION_DECK.metals[0:7]`) and all six adjacent-pair
vertical-overlap coefficients (issue #1281, extending #1277's initial
Metal1/Metal2 curation) — see
`src/klayout_tools/decks/sg13g2.py`'s `PARASITICS` module comment for the
full rationale, including why `ihp-sg13g2-extract.tech` (not
`libs.tech/parasitics/itf/sg13g2_typ.itf`) is the source: the `.itf` file
carries only a raw process-stack description with no directly-transcribable
area/perimeter-capacitance table.

`sg13cmos5l` covers all five metal levels (Metal1-Metal4, TopMetal1) and
four adjacent vertical-overlap pairs (issue #2113). Its coefficients come
from its own [pinned Magic extraction file](https://github.com/IHP-GmbH/ihp-sg13cmos5l/blob/607e18d4bd9214a52575c194b4181ef449f9252f/libs.tech/magic/ihp-sg13cmos5l-extract.tech),
using nominal `variants (),(lvs)` resistance and `variants ()` capacitance.
Source mΩ/square and aF-based capacitances are divided by 1000 for Ω/square
and fF-based coefficients. Magic's `metal5` here is **TopMetal1 (126/0)**;
SG13G2's Metal5 and TopMetal1 capacitances do not describe this stack.
The table uses the source's `defaultperimeter` values, including M2/M4
entries that differ from its `defaultsideoverlap`-to-substrate primitive.
This adds nominal, first-order interconnect R/C to the existing extraction
model; it does not add process-corner selection or calibrated PLL/PVT
signoff. Diffusion/poly, via resistance, and lateral coupling coefficients
remain uncurated for this deck.

Even so, the R/C values remain **order-of-magnitude and uncalibrated to
silicon**: while now sourced and re-verifiable against the published process
data, calibrating parasitic-extraction *accuracy* against silicon is an
explicit non-goal of this first cut (#216 "Non-goals"). The model is fixed,
not tunable — there is no `fast`/`accurate` mode selector.

### Leg-resistance spread across matched devices (issue #9407)

The per-terminal leg R above is a pure function of layout position: a
terminal farther from the net's terminal centroid gets more of the total. A
schematic would call two same-model, same-W/L devices on one net *matched*,
but the star has no way to know that -- so a current mirror whose sources
share one ground net gets **unequal source-leg resistances**, a systematic
source-degeneration mismatch that exists only in the extractor's lumped
star, not in the layout's current path. In a post-layout bias or
quiescent-current comparison it appears as a current shift with no physical
cause.

`--parasitics` therefore checks every lumped star for exactly that case and
warns. For each `rc_model == "lumped"` net, the leg terminals (those with a
non-zero `terminals[].resistance_ohm`) are grouped by **(device model, W,
L, terminal role)**: device model is the extracted device class name (the
`devices[].class` spelling), W and L are read from the device in
micrometres (`null` for a class that defines neither, such as a diode),
and terminal role is the terminal name (`S`, `D`, `G`, `B`, ...). A group
with two or more members whose largest leg R exceeds its smallest by more
than **1.5x** is flagged with one `warnings` entry that names the net,
every member terminal with its leg R, and the cross-check: re-extract with
`--distributed-rc --critical-net <net>` (see "Distributed (multi-segment)
RC ladder for critical nets" below), which replaces that net's star with a
position-ordered ladder and so removes the per-terminal weighting the
spread comes from. The machine-readable form is the additive
`parasitics.leg_resistance_spread` field below.

"Matched" is **inferred from layout geometry**, because the extractor has
no schematic at this stage: two devices land in one group when their model,
W, L and terminal role agree, whether or not the designer intended them as
a pair -- the warning says so. The check moves no extraction number: no
weight, leg value, total or SPICE card changes.

Never flagged:

- a net with `rc_model` `"distributed"` or `"reduced"` (not a star);
- `drop-r` / `drop-r-body` hub-only terminals, whose `resistance_ohm` is
  `0.0` (see "--parasitic-variant" below) -- a `drop-r` net has no leg
  terminals at all to group;
- a group with a single member, or one whose max/min ratio is `1.5` or less.

A run with nothing to flag adds neither the field nor a warning: its output
is byte-identical to one produced before this check existed.

| Field | Type | Description |
|---|---|---|
| `parasitics.leg_resistance_spread[]` | array\<object\> | One entry per flagged group, in `nets[]` order and then each net's first-appearance group order. **Absent** when no group is flagged. |
| `leg_resistance_spread[].net` | string | The net's own `nets[].net` spelling -- the value to pass to `--critical-net`. |
| `leg_resistance_spread[].net_id` | integer | The net object's `nets[].net_id`, which disambiguates same-labelled islands (issue #765). |
| `leg_resistance_spread[].group` | object | The group key: `{"model", "w_um", "l_um", "terminal"}`. |
| `leg_resistance_spread[].group.model` | string | The extracted device class name. |
| `leg_resistance_spread[].group.w_um` / `.l_um` | number \| null | The group's device width / length in micrometres; `null` for a class that defines no such parameter. |
| `leg_resistance_spread[].group.terminal` | string | The shared terminal role (`"S"`, `"B"`, ...). |
| `leg_resistance_spread[].min_resistance_ohm` / `.max_resistance_ohm` | number | The smallest / largest `terminals[].resistance_ohm` in the group, exactly as reported on the net. |
| `leg_resistance_spread[].ratio` | number | `max_resistance_ohm / min_resistance_ohm`, rounded to 4 decimals. Always greater than `threshold_ratio`. |
| `leg_resistance_spread[].threshold_ratio` | number | The ratio a group must exceed to be flagged (`1.5`). |
| `leg_resistance_spread[].terminals[]` | array\<object\> | The group's leg terminals in the net's own `terminals[]` order: `{"device", "terminal", "resistance_ohm"}` -- the same values `nets[].terminals[]` carries, so each one's `R<net>_t<i>` card can be found by position. |

### Coverage: every net with interconnect, not just labelled pins (#283)

Every net with eligible interconnect geometry gets a `parasitics.nets[]`
entry — including purely **internal, unlabelled** nets (e.g. a local driver's
output inside a larger block, which is only a pin one hierarchy level down).
A net does not need a layout label or a `.SUBCKT` pin to be measured: the pass
reads geometry per net object directly from `LayoutToNetlist`, independent of
whether that net happens to carry a name. This matters because the internal
nodes are usually the ones a post-layout resimulation cares about most (DAC
bottom plates, comparator regeneration nodes) — a supply pin's lumped C is
comparatively uninteresting.

Within the selected net scope, `parasitics.nets[]` includes every layout net
with geometry on a measured conductor role or with a contact or via counted
in `cut_landings` or `unlisted_cut_count`. The deck's substrate net and its
isolated substrate references are excluded. A net consisting solely of
transistor gate poly has no eligible interconnect after gate subtraction.

A wire with zero R/C coefficients, a metal with unknown sheet resistance,
and a plate whose entire ground area term moved to coupling each retain a
net entry. Its `capacitance_ff` can be `0.0` even when it is an endpoint of
a coupling capacitor. Requesting `--resistance-graph` adds graph data to
the same set of nets.

### Vertical-overlap coupling capacitance (issue #760)

Where one net's conductor on metal level `i` sits **directly under** a
*different* net's conductor on the adjacent level `i+1`, that overlap is a
parallel-plate capacitor between the two nets. `--parasitics` models it:

- **Geometry.** For each adjacent level pair, the two nets' already-extracted
  per-level regions are intersected (`Region & Region` on
  `LayoutToNetlist.polygons_of_net` output). This is a plain boolean AND on
  geometry the extraction already has — there is **no halo search, no
  neighbour-search structure, and no new dependency**, which is why the
  crossover term is affordable while the lateral term (Stage 2b) is not yet.
- **Coefficient.** `overlap_area_um2 × PARASITICS.metal_overlaps[i]`, the
  PDK's own `defaultoverlap` value for that level pair (fF/µm²), transcribed
  with a per-value citation exactly like the area/fringe coefficients.
- **Charge moves; it is not duplicated.** The overlap area is subtracted from
  **both** nets' ground *area* term on their own respective level, so the
  same area is never charged twice. Perimeter/fringe terms and series R are
  untouched — resistance is a property of a conductor's own geometry, not of
  what sits above or below it.
- **Same-net overlap is excluded by construction.** A net's own via stack (or
  its own li1 routed under its own met1 strap) is overlap between one net and
  itself; coupling is only ever computed between two *distinct* nets, so that
  area stays on the ground term. On the `gcd` corpus block this is the
  majority of all crossover area — 79.2 fF-equivalent of 146.3 fF-equivalent
  total, with 67.1 fF-equivalent inter-net (66.729 fF-equivalent between
  distinctly named nets plus 0.376 fF-equivalent between distinct nets that
  share a label, per issue #9516). These figures are the decomposition
  measured by `tests/test_extract.py::test_gcd_parasitics_coupling_magnitude`,
  which is their source — re-measure there before changing them here.
- **Coupling is per net *object*, keyed by `net_id` (issue #9516).** Where a
  layout gives several genuinely distinct nets the same label (`gcd` has 105
  separate, un-strapped `VGND` rail islands), each pair is keyed by its two
  nets' `net_id`s and each `C` card hangs between those exact two nets' own
  hub nodes, so one `Y`-labelled island's capacitor never merges with — or
  lands on — another `Y` island's. Overlap between two such same-named nets
  is a genuine capacitor between two distinct nodes (KLayout's SPICE writer
  renames duplicates on write: `VGND`, `VGND$1`, …) and is emitted like any
  other pair. Before issue #9516 pairs were keyed by name: every capacitor
  between `X` and a `Y` island shared one device name, the netlist kept only
  one of them (on whichever island registered last, carrying their summed
  value), and every `Y` island's `coupled[]` listed the union of all of
  them — a silently wrong netlist. A layout with no repeated label reports
  exactly what that model did.

Output is additive:

| Field | Meaning |
|---|---|
| `parasitics.nets[].coupled[]` | Per net, its coupling counterparts: `{"net", "net_id", "capacitance_ff", "levels", "lateral_levels"}`, sorted by counterpart name then `net_id`. `net_id` (additive, issue #9516) is the counterpart's own `parasitics.nets[].net_id` — the field that tells same-labelled islands apart, since `net` alone can name several. `levels` is the list of `[lower_metal_index, upper_metal_index]` deck-`metals` index pairs that contributed vertical coupling; `lateral_levels` (issue #976, see below) is the list of same-`metal_index` levels that contributed lateral coupling; `cross_layer_pairs` (issue #11237, see below, present only where that pass fed) is the list of `[role, role]` pairs that contributed cross-layer coupling; `poly_pairs` (issue #12312, see "SG13G2 GatPoly capacitance" above, present only where those terms fed) lists their `[role, role]` pairs — `capacitance_ff` is their sum when a pair has more than one. Each pair appears from **both** sides, so summing `coupled[].capacitance_ff` across `nets[]` double-counts — use `total_coupling_capacitance_ff`. |
| `parasitics.cc_count` | Number of coupled net **pairs** (equivalently, coupling `C` cards emitted) — vertical and lateral combined; a pair with both kinds still gets exactly one card. |
| `parasitics.total_coupling_capacitance_ff` | Sum over distinct pairs, each counted once. |
| `parasitics.overlap_pairs_without_coefficient[]` | Gap report — adjacent metal-level pairs the deck declares with no curated overlap coefficient. See below. |

`c_count` keeps its documented meaning — always one per `nets[]` entry, ground
capacitors only. Coupling capacitors are counted by `cc_count`, not folded
into it.

In the emitted SPICE, each coupled pair becomes one two-terminal `C` card
between the two nets' **hub** nodes (named `cc_<net_a>_<net_b>`, sanitized the
same way every other parasitic instance name is; two pairs that would spell
the same name — same-labelled islands — get `_dup<n>` appended, like every
other colliding instance name, issue #9516). Because both terminals sit
on real nets rather than on the substrate net, this is the first element in
`klt extract`'s output that can carry a disturbance from one net to another —
i.e. the first extracted netlist that can show crosstalk in `klt sim` at all.

**Still a fixed, quasi-static, uncalibrated model.** Adding this term makes
the crossover charge better *attributed* and better *sized*; it does not make
`--parasitics` a PEX tool. See "What it does *not* do" below.

### SG13G2 GatPoly capacitance (`poly_capacitance`, issue #12312)

`--deck sg13g2` models the capacitance of GatPoly (5/0). The coefficients are
the nominal `variants ()` `allpoly` rows of IHP-Open-PDK's
[`ihp-sg13g2-extract.tech`](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/5cccb161f7492697cfa52eb14dc03beb00bdca9e/ihp-sg13g2/libs.tech/magic/ihp-sg13g2-extract.tech#L168-L466)
at commit `5cccb161f7492697cfa52eb14dc03beb00bdca9e` (v0.3.0). The source
states aF/µm² (area and overlap) and aF/µm (perimeter and sidewall); the deck
holds the same numbers divided by 1000, in fF.

| Term | Source value | Applies to |
|---|---|---|
| Ground, area | 87.433 aF/µm² | every net, no flag needed |
| Ground, perimeter | 44.537 aF/µm | every net, no flag needed |
| Sidewall | 11.722 aF/µm | a net pair with a `--critical-net` side |
| Overlap with Metal1 / Metal2 / Metal3 / Metal4 | 78.653 / 25.537 / 14.808 / 10.427 aF/µm² | every net pair |
| Overlap with Metal5 / TopMetal1 / TopMetal2 | 8.046 / 6.204 / 3.408 aF/µm² | every net pair |

- **Ground.** Area and perimeter of the net's poly less its recognised MOS
  gate regions, whose capacitance is the device model's (issue #226). The
  perimeter includes the cut edges where field poly meets a gate region, as
  for every deck's poly role. A 10 × 0.30 µm field-poly strip reads
  1.179761 fF. It appears in the net's `by_layer[]` as `"poly"`.
- **Sidewall.** Field poly of two distinct nets, edges strictly closer than
  0.36 µm (twice the 0.18 µm GatPoly minimum space, `Gat.b`; the source's
  second `defaultsidewall` parameter is not read, as for the metals). The
  charge is `facing length × coefficient` with no distance scaling: two
  10 µm strips 0.20 µm apart couple 0.11722 fF. The facing length is the
  union of the qualifying spans on each edge, averaged over the two nets, so
  drawing order does not change it. It is not deducted from either ground
  term.
- **Poly-to-metal overlap.** The plan-view overlap of one net's poly with
  another net's metal, where no lower metal (any net's, or none) is drawn
  between them: Metal1 shields everything above it where it is drawn, and so
  on up. Gate regions are included here, because the device model covers a
  gate's coupling to its channel and not to wiring above it (the source
  likewise keeps device types for capacitance from upper layers to poly).
  Overlap within one net adds nothing. The overlapped area comes off the
  **metal** net's ground area term only, once even where the metal-to-metal
  pass also claims it: the poly lies between that metal and the substrate, so
  the poly keeps its own substrate term. Metal perimeter terms are unchanged.
  A net consisting entirely of recognized gate geometry has zero ground
  capacitance. Its overlap capacitor connects directly to the MOS gate node.

**Not modelled:**

- The source's two directional `defaultsideoverlap` rows per metal level
  (metal edge onto the poly face, poly edge onto the metal face). Only the
  plate term is charged, as between metals.
- Contact-to-poly fringe. The pinned capacitance block has no contact row
  (its `pc` entry is a contact resistance), so no coefficient is
  substantiated and none is charged.
- Poly sheet resistance. The nominal resistance block has no poly sheet row,
  so poly adds no series resistance (`resistance_ohm` is `0.0` in its
  `by_layer[]` row) and no `--resistance-graph` or `--load-solve` conductor.
  A capacitance-only net keeps its original node for its capacitors and
  device terminals. On a mixed poly/metal net, the metal contributes its
  modeled series resistance.
- Poly resistor bodies (`rsil`, `rppd`, `rhigh`), which are cut out of the
  poly conductor and belong to the device.

Other decks are unchanged: `sky130` and `gf180mcu` have a poly ground model
with no poly sidewall or poly-to-metal overlap term, and `sg13cmos5l` and
`asap7` have no poly model (see
`conductors_without_capacitance_coefficient` below). `--parasitics-file`
replaces the deck's coefficients, and its format has no poly sidewall or
overlap key.

A pair these terms feed carries `poly_pairs` in its `coupled[]` entry:
`["poly", "poly"]` for the sidewall, `["poly", <metal index>]` for an overlap.

### Non-adjacent metal overlap (issue #10570)

The crossover pass above charges a net pair only on **adjacent** metal
levels. Where a conductor on level `N` lies over another net's conductors on
level `N-2` or lower with **nothing drawn on the metal levels between them**,
no coupling element is written, both nets keep their full ground capacitance
(each still charges that area to the substrate node), and before issue
#10570 nothing in the report said so: the plate's `coupled[]` was simply
short, and `metals_without_coefficient` /
`overlap_pairs_without_coefficient` were empty because every *adjacent* pair
has a coefficient. A MiM capacitor bottom plate, or any wide plate or shield
drawn over devices and their lower-metal wiring, faces thousands of µm² of
other nets exactly this way.

`--parasitics` now **reports** that geometry. It does not model it: no
capacitance is estimated for the overlap, coupling to device poly is out of
scope, and the reporting itself changes no R or C value.

- **Geometry.** For each level pair `(lo, hi)` of the deck's routing stack
  with `hi - lo >= 2`, the *exposure zone* is the drawn geometry common to
  levels `lo` and `hi` minus the drawn union of every metal level strictly
  between them. A net pair's exposed overlap is `lower net's shapes on lo &
  upper net's shapes on hi` inside that zone, in µm².
- **Any drawn conductor shields**, whichever net it belongs to — an
  unlabelled patch, the substrate net, a net left out by `--parasitics-net`
  — because the shield is read from the layout's own metal layers, not from
  the nets the pass measured. Only the deck's *metal* levels shield: a via
  layer between two empty metal levels does not, since the finding is stated
  in the routing stack's own levels.
- **Plates are measured nets.** Under `--parasitics-net` only a named net
  can appear in a finding (an unmeasured net has no region to report), the
  rule coupling follows. The deck's substrate net and floating metal that
  joins no net are never measured, so an overlap with either is in neither
  field (`dead_metal[]` reports the floating shape itself).
- **Same-net overlap is not a finding**, for the reason the adjacent pass
  skips it. Two *distinct* nets sharing a label are a pair (issue #9516),
  each named by its own `net_id`.
- **Cost.** A level pair whose exposure zone is empty costs only the
  whole-layer booleans that form the zone (one intersection and one
  subtraction per intervening level) and no per-net work. Where the zone is
  not empty, KLayout's own shape-tree spatial query finds the nets whose
  shapes touch each merged piece's bounding box; each is clipped to the
  piece once, and only nets with geometry left in the piece are paired. A
  piece as wide as a ground pour or a guard ring therefore costs one clip
  per net it encloses on each level, not one per *pair* of them.

Output is additive and present on every `--parasitics` report:

| Field | Meaning |
|---|---|
| `parasitics.unmodelled_overlaps[]` | One finding per net pair **and** level pair with an exposed area of at least **10 µm²**: `{"lower": {"net", "net_id", "metal_index", "layer", "datatype"}, "upper": {…}, "area_um2"}`. `lower`/`upper` describe the net on the lower and on the upper level of the pair; `metal_index` is the 0-based `deck.metals` index and `layer`/`datatype` that level's drawing layer. `net` is spelled as `parasitics.nets[].net` and `net_id` is that net's own `parasitics.nets[].net_id`. Sorted by `(lower.net, upper.net, lower.metal_index, upper.metal_index, area_um2, net_id)`. |
| `parasitics.unmodelled_overlap_by_layer_pair` | The same overlaps in total, with nothing below the list's minimum dropped: `{"<lo>/<hi>": {"count": <net pairs with any exposed overlap>, "area_um2": <their total exposed area>}}` for every level pair with any, keyed like the slim report's `coupling_by_layer_pair`. Measured nets only, as in the list (see "Plates are measured nets" above). `{}` when there is none. |
| `warnings[]` | **One entry per run, not one per finding**, when at least one finding's `area_um2` is **at least 100 µm²**. It names how many findings reached the threshold and the largest of them (area, both layers, both nets). Below the threshold the findings are in the two structured fields only. |

**Why the list has a minimum.** Ordinary routing leaves a sub-square-micrometre
crossover wherever a wire passes over another two levels away — tens of
thousands of them on a routed block, each a small fraction of a femtofarad.
The per-pair list is kept to plate- and strap-scale overlaps so it stays
readable; the per-layer-pair totals carry every exposed µm² between two
measured nets, listed or not, so "not carried" is a statement of the report
rather than something a caller has to derive from the geometry. The two
numbers are code constants (`UNMODELLED_OVERLAP_MIN_UM2`,
`UNMODELLED_OVERLAP_WARN_UM2` in `extract_parasitics_unmodelled_overlap.py`),
not flags.

### MoM capacitor metal under `--parasitics` (issue #11794)

A recognised `cap_cmomi`/`cap_cmomf` (see
["MoM capacitor devices"](#mom-capacitor-devices-issue-1466)) is one device
card, but its finger stack is also ordinary metal on the two terminal nets.

**By default it is included** in those nets' interconnect RC, so three terms
can overlap with what the device model already represents:

- **Ground area on upper levels.** Every level is charged to the substrate
  node, including metal directly over the same net's own lower metal. There is
  no inter-layer shielding, and each level also gets its full perimeter term.
- **Series R.** The squares of every finger fragment on every level are summed
  in series, although the fingers conduct in parallel. On a large capacitor
  this can exceed the routing resistance of the same net many times over.
- **Terminal coupling.** Where the two terminals overlap on adjacent levels
  inside the marker, a parasitic capacitor is emitted beside the device card.

So the reported shunt capacitance and series R of those nets are
approximations. The report says so in one `warnings[]` entry and in
`parasitics.mom_capacitor_metal`.

**`--parasitics-exclude-mom-cap-metal`** removes the device's own metal before
R, ground C and coupling are measured:

```
klt extract cap.gds --deck sg13cmos5l --parasitics \
    --parasitics-exclude-mom-cap-metal --format json
```

"Own metal" means metal of a recognised device's **two terminal nets**, inside
that device's **marker**, on the levels its card claims (`MMIN`..`MMAX`).
Routing beyond the marker keeps its R and C and stays connected, as do other
nets and terminal metal above or below the stack. A terminal tied to the
substrate loses the same metal as a `gate_sidewalls` coupling target, though
the substrate net itself is never listed. The netlist's devices, nets
and connectivity are the same either way; only the R/C values change. A marker
that yields no device (for example, no port polygons) excludes nothing.

Whether to use it depends on the model the card binds to. In IHP's
`ihp-sg13cmos5l` ngspice libraries (at the commit cited in
["MoM capacitor devices"](#mom-capacitor-devices-issue-1466)), `cap_cmomi` is
a full RF equivalent circuit with series R/L and a substrate shunt, while
`cap_cmomf` has **no substrate node and no series R or L**: exclude a
`cap_cmomf`'s metal and nothing models those two parasitics. The option applies
to every recognised MoM capacitor in the run; it has no per-class form.

Remaining approximations with the option on:

- Routing is cut at the marker edge, so the cut edge counts toward the
  perimeter (fringe) term of the piece outside.
- Coupling between the excluded metal and **other** nets goes with it: a route
  over the capacitor no longer couples to the fingers and charges that area to
  the substrate node instead.
- `cut_landings[]` is a count of physical cuts, never an R term, so it still
  lists the vias inside the capacitor.
- The levels come from the card's `MMIN`..`MMAX`. Terminal metal outside that
  range, inside the marker or not, is kept.

`--check --rerun` replays the option only for a `--parasitics-file` report, the
one case where it replays `--parasitics` at all. It reads the recorded
`treatment`, and compares a `null` `mom_capacitor_metal` equal to an absent one
(a report written before the key existed).

It requires `--parasitics`, and is refused with `--mom-net` (a field solve over
the net's full drawn metal) and with `--resistance-graph` or any option that
needs it (the graph's device terminals sit on the excluded metal). `klt pex`
does not take the option.

`parasitics.mom_capacitor_metal` is `null` when no recognised MoM capacitor has
a terminal on a measured net and the option is not given. With the option it is
always an object, with empty `device_counts` and `nets` in that case, so the
request is on record. Its fields:

| Field | Type | Description |
|---|---|---|
| `treatment` | string | `"included"` (default) or `"excluded"`. |
| `device_counts` | object | `{"cap_cmomi": n, "cap_cmomf": m}` — recognised devices with a terminal on a measured net; a class with none is absent. |
| `nets` | array\<object\> | `{"net", "net_id"}` for each such terminal net, spelled and numbered as `parasitics.nets[]`, sorted by `(net, net_id)`. With exclusion, a net with no metal left outside the capacitor and no cuts has no `parasitics.nets[]` entry. |

### Scoping the ground R/C pass to named nets (`--parasitics-net`, issue #1700)

Everything above is a **whole-layout** pass: `--parasitics` measures the
ground R/C of every net in the design. That is the right default, but it is
also the dominant cost on a large block — the pass queries each net's
geometry once per conductor role, so a mixed-signal top cell with a few
thousand nets spends tens of minutes producing R/C for thousands of nets
when the caller wanted it for a handful. `--parasitics-net <net>`
(repeatable; requires `--parasitics`) restricts the ground R/C pass to the
named nets:

```
klt extract cell.gds --deck sky130 --parasitics --parasitics-net VOUT --parasitics-net VCTRL --format json
```

- **What it changes: which nets are measured, never how.** A named net's
  `resistance_ohm`/`capacitance_ff` are bit-for-bit what the full-layout pass
  reports for it. An unnamed net is measured not at all: no
  `parasitics.nets[]` entry, no injected `R`/`C` cards, and no contribution
  to `total_resistance_ohm`/`total_capacitance_ff`.
- **Coupling follows the scope.** Both coupling passes (vertical-overlap
  above, and `--critical-net`'s lateral pass below) are computed from the
  per-net geometry the ground pass caches, so under a scoped run **only a
  pair of both-named nets can couple**. Naming only the victim of a
  crosstalk pair and not its aggressor reports zero coupling for it — name
  both sides. A `--critical-net` name left out of `--parasitics-net` is
  called out in `warnings` for exactly this reason.
- **A name matching no net is a warning, not an error.** Same tolerant
  convention as `--critical-net` (and unlike `--mom-net`): a caller may
  legitimately name several candidate nets across several blocks/runs, so an
  unmatched name is reported in `warnings` rather than raised.
- **Many nets.** A request document's `parasitics_nets` already accepts an
  array, and `--parasitics-net-pattern GLOB` (issue #2974) selects by glob —
  see the `--critical-net` section's "Many nets" paragraph for the matching
  rules.
- **Naming an anonymous net.** Matches against the same spelling
  `parasitics.nets[].net` reports (see "Anonymous nets are backslash-escaped"
  below) — an unlabelled net's placeholder must be given backslash-escaped
  (`--parasitics-net '\$2'`), exactly as for `--critical-net`. To name one
  without knowing its placeholder, select it by a `--probe` instead:
  `--parasitics-net probe:<name>` ("Selecting a net by probe" below).
- **Omitted is unchanged.** With the flag absent the full-layout pass runs
  exactly as before this flag existed.

This trades completeness for runtime and says so explicitly — it is the only
`--parasitics` flag that *removes* content from the report, so the request is
echoed back so a consumer can tell a deliberately-scoped run from a layout
whose other nets genuinely had no ground-eligible geometry:

| Field | Meaning |
|---|---|
| `parasitics.parasitics_nets` | The `--parasitics-net` request, echoed back verbatim. `[]` when the flag was never given (i.e. a full-layout pass). Once the list uses a selector (a glob, a `probe:` name or a `literal:` escape), the resolved concrete net names, sorted. |

### Dropping parasitic elements to attribute a failing delta (`--parasitic-variant`, issue #3056)

After a `klt pex` delta row fails, the next question is *which* parasitic
elements explain it. `--parasitic-variant <variant>` (repeatable, composable;
requires `--parasitics`) omits elements **at injection time**, where the tool
already knows which card is which net's leg/hub/ground cap/coupling cap — no
dependence on the (cosmetic, sanitized) `R<net>_t<k>`/`C<net>`/`Ccc_*` card
names:

| Variant | Effect |
|---|---|
| `drop-r:NET` / `drop-r:*` | Short the net's star legs into its hub: device terminals stay on the hub, no series resistor. The hub and its ground C are unchanged. A net with no device terminal (Gamma-shunt fallback) gets no series R either. |
| `drop-r-body:NET` / `drop-r-body:*` | Keep only the net's **body/bulk** terminals on the hub — no leg net, no series R for them — and re-split the net's total R across the remaining signal terminals, so the leg sum is unchanged (issue #7317; see the known-issue note below). Class-aware: MOS4 `B`, ResistorWithBulk/CapacitorWithBulk `W`, BJT4 `S`; a BJT3's `B` is the *base* and is never treated as a body. A net whose terminals are all body-class keeps the full star. |
| `drop-c-ground:NET` / `drop-c-ground:*` | Omit the net's ground capacitor (and the `--mom-rlc-inductance-nh` series inductor that sits in series with it). |
| `drop-c-coupling` | Omit every `Ccc_*` coupling card. |

"All C removed" is `drop-c-ground:*` + `drop-c-coupling`; "all R removed" is
`drop-r:*`.

**Known issue — near-floating body terminals (issue #7317).** Extracted
decks whose devices have *near-floating* body terminals — OSDI compact
models whose body node is driven only by internal capacitances, with no
low-impedance path of its own — can make ngspice transient analysis fail
(`timestep_too_small`, Newton non-convergence) when the body terminal sits
on its own star leaf behind a many-ohm series resistor. Merging the body
leaf onto the net hub makes the transient converge. Body terminals are not
signal paths, so a quasi-static star gains nothing from separating them:
use `--parasitic-variant drop-r-body:*` (opt-in; default output is
byte-identical without it).

```
klt extract cell.gds --deck sky130 --parasitics --parasitic-variant drop-r:VOUT --format json
```

- **Closed grammar.** Anything else is a usage error (exit 2), as is the flag
  without `--parasitics`.
- **Unmatched `NET` is a warning**, as for `--parasitics-net`.
- **`--distributed-rc` nets** are left unchanged by
  `drop-r`/`drop-r-body`/`drop-c-ground` (with a warning) — no new modelling
  for the ladder.
- **Accounting follows the netlist.** `r_count`, `c_count`, `cc_count` and
  the `total_*` fields count what was actually emitted; per-net
  `resistance_ohm`/`capacitance_ff` remain the computed values. A net left
  with neither R nor C is not reported as an orphan by `parasitics.integrity`.
- **Omitted is unchanged:** netlist and JSON are byte-identical to a run
  without the flag.

| Field | Meaning |
|---|---|
| `parasitics.parasitic_variant` | The `--parasitic-variant` request, echoed back verbatim. Present only when the flag was given. |

`klt pex` accepts the same flag, passes it through, and echoes it as
`extraction.parasitic_variant` so a variant run is attributable. Re-measuring
only the extracted side on a corner subset is a separate capability and not
part of this flag.

### Lateral (same-layer, sidewall) coupling capacitance for critical nets (`--critical-net`, issue #976)

Vertical-overlap coupling above only ever fires when one net's conductor
sits directly over another's on an *adjacent level* — it says nothing about
two nets routed side by side on the *same* level, which is the dominant
same-layer crosstalk path on a crowded bus (`docs/design/
extract-fidelity-roadmap.md`'s Stage 2b: "the largest [fidelity gain] of any
stage in this roadmap"). `--critical-net <net>` (repeatable; requires
`--parasitics`) closes part of that gap, for the nets Epic #709's Phase 2
names as the ones that matter — a design's high-impedance nodes, a SAR
ADC's CDAC top plate, a PLL loop filter — **without** running a full-layout
lateral search, which the roadmap flags as real, unbounded cost on a routed
block:

```
klt extract cell.gds --deck sky130 --parasitics --critical-net VOUT --critical-net VCTRL --format json
```

- **Scope: a caller-declared net set, not the whole layout.** A same-layer
  net pair only gets lateral coupling computed when **at least one side** is
  named `--critical-net` — geometry between two nets neither of which was
  named is untouched, same as before this flag existed. This is a
  deliberate scope decision (see the roadmap's own Stage 2b cost estimate),
  not an accuracy compromise on the nets a caller actually names.
- **Geometry.** For each named net's shapes on a metal level, KLayout's own
  `Region.separation_check` (the same primitive `klt drc`'s `check:
  "separation"` rules already use) finds every same-layer neighbour within
  that level's own minimum-spacing DRC rule — the tightest legal routing
  configuration, and thus the dominant real same-layer coupling case. The
  coupling length is the **mean of the two nets' summed facing-edge
  lengths**. The sides differ where the facing edges are unequal (a short
  stub beside a long wire), and using both keeps the value independent of
  which net the extractor happens to visit first.
- **Coefficient.** `facing_length_um × PARASITICS.metal_sidewalls[i]`, the
  PDK's own `defaultsidewall` value for that level (fF/µm), transcribed the
  same way `metal_overlaps` was. `metal_sidewalls`/its lookback distance are
  index-aligned with `metals` directly (one entry per level), unlike
  `metal_overlaps`' adjacent-*pair* indexing.
- **Additive, not deducted.** Unlike the vertical case, this charge is
  **not** subtracted from either net's substrate fringe term — a documented
  simplification, not an oversight: magic's own fringe-shielding model needs
  its `defaultsidewall` *second* parameter's semantics resolved first (an
  explicitly open question, see the roadmap doc), so this increment adds the
  coupling term without also attempting that deduction.
- **A name matching no net is a warning, not an error.** Unlike `--mom-net`,
  a `--critical-net` name that matches nothing in this particular layout is
  reported in `warnings` rather than raised — a caller may legitimately name
  several candidate nets across several blocks/runs.
- **Naming an anonymous net.** `--critical-net`/`--distributed-rc` match
  against the same spelling `nets[].name`/`parasitics.nets[].net` report
  (see "Anonymous nets are backslash-escaped" below) — an unlabelled net's
  KLayout-synthesized placeholder must be given backslash-escaped (e.g.
  `--critical-net '\$2'`), not bare (`--critical-net '$2'` matches no net,
  issue #1162). To name one without knowing its placeholder, select it by a
  `--probe` instead: `--critical-net probe:<name>` ("Selecting a net by
  probe" below).

**Many nets: lists, globs, all-nets (issue #2974).** For a regular generated
array (`bl_0 .. bl_N`) do not expand one flag per net:

- In a request document, `critical_nets` / `parasitics_nets` already accept
  a JSON array of exact names (or a bare string), so argv length is not a
  limit there.
- `--critical-net-pattern GLOB` / `--parasitics-net-pattern GLOB` (repeatable;
  request fields `critical_net_patterns` / `parasitics_net_patterns`) take a
  shell-style glob (`fnmatch`: `*`, `?`, `[seq]`), resolved against the
  extracted nets once they exist, and merged with any exact names. They are
  separate flags because a net name may itself contain `*`/`[`/`?`, which
  would make an exact `--critical-net` ambiguous. Matching uses the escaped
  spelling `parasitics.nets[].net` reports; an anonymous `\$N` net matches
  only a glob that itself starts with `\$`.
- `--critical-net-all` marks every labelled (non-anonymous, non-substrate)
  net critical; `--critical-net-exclude GLOB` (repeatable, requires
  `--critical-net-all`; also applied to `--critical-net-pattern` matches)
  removes supply/substrate nets, e.g. `--critical-net-exclude VSS
  --critical-net-exclude 'sub*'`.
- A pattern matching no net, or `--critical-net-all` selecting none, is a
  `warnings` entry naming the pattern (distinct from the exact-name
  "match no net with ground-eligible parasitics geometry" text). With
  `--strict-net-patterns` it is an error (exit 1) instead.
- A top cell that extracts to no circuit at all (the deck recognized no
  device, named net or subcircuit in it) leaves every selector — a pattern,
  `--critical-net-all`, a `probe:` name — with nothing to resolve against.
  That is an error (exit 1) naming the flags, never a zero-match warning.
  Exact names and bare `literal:` escapes name their net verbatim and keep
  the warning above (issue #11095).
- `--distributed-rc` accepts a pattern-resolved set; if it resolves empty,
  the run errors. It also accepts a probe-resolved one (`--critical-net
  probe:<name> --distributed-rc`).
- Omitted, none of this changes anything: the report is byte-identical.

Output, additive:

| Field | Meaning |
|---|---|
| `parasitics.critical_nets` | The `--critical-net` request, echoed back verbatim. `[]` when the flag was never given. When a pattern / `--critical-net-all` was given, or the list names a `probe:` selector or a `literal:` escape: the resolved concrete names, sorted (exact names included). |
| `parasitics.lateral_coupling` | Capability signal for this pass (`"computed"` / `"unmodelled"`): `"computed"` when the deck curates at least one `metal_sidewalls` coefficient, `"unmodelled"` when it curates none (the pass reports zero lateral coupling for every requested net), `null` when no critical-net selection was requested. Lets a consumer distinguish "no coupling at this separation" from "this deck cannot model coupling" without string-matching `warnings` — the deck-level `warnings` entry below stays as back-compat; both read the same predicate, so neither can report a capability the other denies for a resolved selection. |
| `parasitics.critical_net_patterns` / `.critical_net_all` / `.critical_net_excludes` / `.parasitics_net_patterns` | The requested selectors, present only when given. (`parasitics.parasitics_nets` likewise echoes the resolved sorted names when `--parasitics-net-pattern` was given.) |
| `parasitics.critical_net_probes` / `.parasitics_net_probes` | Which net each `probe:` selector resolved to — present only when such a selector was given. See "Selecting a net by probe" below. |
| `parasitics.nets[].coupled[].lateral_levels` | Per coupling counterpart, the sorted list of same-`metal_index` levels that contributed lateral coupling to that pair — `[]` unless one side was named `--critical-net`. |

`sky130`, `gf180mcu` and `sg13g2` curate `metal_sidewalls`/its lookback
distance for every metal level (gf180mcu as of issue #5742, sg13g2 as of
issue #9653; `sg13cmos5l` and `asap7` curate none); a deck that does not
populates neither, so `--critical-net` on it reports zero lateral coupling
for every requested net, `parasitics.lateral_coupling` reads `"unmodelled"`,
and a `warnings` entry names the gap (mirroring
`overlap_pairs_without_coefficient`'s gap-reporting discipline rather than
silently zeroing).

### Cross-layer (side-by-side) coupling capacitance for critical nets (issue #11237)

The two passes above are blind to two conductors on *different* layers that
run side by side without overlapping — a gate poly line next to a
local-interconnect (`li1`) line in a transistor-level cell, one of the
tightest spacings a standard cell has. Vertical overlap charges only what
overlaps, and the same-layer pass compares nets within one metal level.
`PARASITICS.cross_layer_sidewalls` closes that gap with one `CrossLayerRC`
row per unordered pair of conductor roles — `"poly"` or a `metals` index
against another — each with its own fF/µm coefficient and lookback in µm:

- **Scope.** The same as the same-layer pass: a pair is considered only when
  at least one side is named `--critical-net`, and only between two
  *distinct* nets. Without a critical-net selection nothing runs and the
  report is unchanged.
- **Geometry.** `Region.separation_check` at the row's lookback, the
  primitive the same-layer pass uses: the summed facing-edge length between
  the two nets' shapes on the two roles, times the row's coefficient. A row
  using only `"poly"` and metal indices measures that length on its first
  role's side (`"poly"` first, then the lower metal index).
- **Poly is field poly.** The poly side is the gate-subtracted region the
  ground pass already measures (issue #226), so a poly edge running along a
  transistor's gate over diffusion is never a facing edge.
- **Zero from this pass** for a separation at or beyond the lookback, the
  same net, two nets neither of which is critical, and shapes that overlap
  (a separation check reports only edges that do not overlap).
- **Additive.** Like the same-layer pass, the charge is not deducted from
  either net's ground term.

A pair that couples across layers *and* vertically or on one layer gets one
`C` card with the sum — the pass folds into the coupled-pair list the other
passes built — and its `coupled[]` entry names the cross-layer role pairs
that fed it in `cross_layer_pairs`.

**No built-in deck curates a coefficient.** The decks transcribe magic's
`defaultsidewall` (same plane) and `defaultoverlap`; there is no verified
public value for the side-by-side term between two planes (whether
`defaultsideoverlap`, the roadmap's Stage 2c, covers it was not checked). On
a built-in deck the result is therefore zero, and the report says so rather
than reading as "no coupling": a run with a critical-net selection carries
`parasitics.cross_layer_pairs_without_coefficient`, listing every role pair
the pass can couple but the deck does not (see "Curated-coefficient gaps"
below). No `warnings[]` entry mirrors it — with no built-in coefficient it
would fire on every such run. Supply measured rows in the
`cross_layer_sidewalls` table of the `--parasitics-file` JSON document.

Output, additive:

| Field | Meaning |
|---|---|
| `parasitics.cross_layer_pairs_without_coefficient` | Present only when a critical-net selection was requested: one `{"role_a", "role_b", "layer_a", "datatype_a", "layer_b", "datatype_b"}` entry per uncurated role pair, `"poly"` first, then `sub_metals` level names, then ascending metal indices. See below. |
| `parasitics.nets[].coupled[].cross_layer_pairs` | Present only on the pairs this pass fed: the sorted list of `[role, role]` pairs (`["poly", 0]` is poly against `metals[0]`, `["gate", 0]` a `gate_sidewalls` row from the gate edge to `metals[0]`, issue #11529) whose rows contributed to `capacitance_ff`. |

### Selecting a net by probe (`probe:<name>`, issue #10207)

`--parasitics-net` and `--critical-net` name nets by their spelling, which an
unlabelled net does not have: its only name is the `\$N` placeholder the
extractor assigns, which is unknown until an extraction has run and is not
stable across tool versions. Scoping a pass to such a net therefore used to
take two extractions and a hand-written join. A `--probe` already resolves
"the net under this point" inside a run, so its name can be used as the
selector, on that same extraction:

```
klt extract cell.gds --deck sky130 --parasitics \
  --probe 'name=bit3,layer=metal2,x=12.4,y=-4.0' \
  --parasitics-net probe:bit3 --critical-net probe:bit3
```

- **Syntax.** `probe:<name>` anywhere in a repeatable `--parasitics-net` /
  `--critical-net` list selects the net the `--probe` called `<name>` found.
  In a request document the same string goes in the `parasitics_nets` /
  `critical_nets` array, beside the `probes` array that defines it:

  ```json
  {
    "schema": "klt.extract.request/1",
    "file": "routed.gds",
    "deck": "sky130",
    "parasitics": true,
    "probes": [{"name": "bit3", "layer": "metal2", "x": 12.4, "y": -4.0}],
    "parasitics_nets": ["probe:bit3", "VDD"],
    "critical_nets": ["probe:bit3"]
  }
  ```

- **What it selects.** The probed net object, resolved through its
  `cluster_id` (the `probes[].cluster_id` / `nets[].net_id` this run reports)
  to the same identity spelling every other selector compares against —
  never through the displayed `probes[].net` alone, which can differ from it.
  From there the net is treated exactly as if that spelling had been named:
  the ground pass measures it, the lateral pass runs for it, and the results
  are bit-for-bit those of naming the net directly.
- **Merges with the other selectors.** Probe-resolved nets join the exact
  names, `--critical-net-pattern` / `--parasitics-net-pattern` matches and
  `--critical-net-all`, and the flag-combination rules are unchanged — a
  probe-selected critical net still has to be inside the `--parasitics-net`
  scope for lateral coupling to be measured, and `--distributed-rc` accepts a
  probe-resolved `--critical-net`.
- **Echo.** Once a list uses selector syntax, `parasitics.parasitics_nets` /
  `parasitics.critical_nets` carry the resolved concrete names, sorted, as
  for a pattern. The association itself is reported as
  `parasitics.parasitics_net_probes` / `parasitics.critical_net_probes`,
  present only when such a selector was given — `{<probe name>: {"net", "net_id"}}`,
  where `net` is that selector's spelling and `net_id` the probed net's
  `nets[].net_id`. It agrees with the same run's `probes[]` row by
  construction: both are read from one probe evaluation.

  ```json
  "parasitics_nets": ["\\$3"],
  "parasitics_net_probes": {"bit3": {"net": "\\$3", "net_id": 3}}
  ```

- **Errors, all before any parasitics is computed.** A `probe:` selector
  never silently broadens the pass, picks a different net, or falls back to
  a literal name; the run fails with the standard error envelope instead:
  - the selector without `--parasitics`;
  - `<name>` is not a `--probe` of this request (`--probe` names are listed)
    — caught before the layout is opened;
  - the probe is `found: false` (empty space, a black-box region, a wire the
    extractor purged) — the error names the point and layer;
  - the probe landed on a net the passes never select (the deck's substrate
    net);
  - the top cell extracted to no circuit, so there is no net to resolve the
    selector against (as for every selector, issue #11095).

  Because a probe selector is strict by itself, `--strict-net-patterns` does
  not apply to it and still requires a pattern selector.
- **Migrating existing exact names.** `--parasitics-net` and `--critical-net`
  now reserve the `probe:` and `literal:` prefixes, as do `parasitics_nets`
  and `critical_nets` in request documents. If an existing entry names a net
  labelled `probe:clk`, change it to `literal:probe:clk`. For a net labelled
  `literal:foo`, use `literal:literal:foo`. A bare `literal:foo` now selects
  `foo` if that net exists. The report echoes the resolved name, so add the
  escape again when copying a name with either prefix into a new request.
  In `--critical-net-pattern` and `--parasitics-net-pattern`, both prefixes
  are ordinary glob text.
- **Same-named islands.** Selection is by spelling, so a probe on one of
  several un-strapped islands that share a label selects all of them, exactly
  as naming the label would; a `warnings` entry says how many nets share it.
  An unlabelled net's `\$N` placeholder is unique, so this cannot happen to
  the net the feature exists for.
- **Scope.** The two selector lists only: `--mom-net`, `--mom-rlc-net`,
  `--substrate-spreading` and `--parasitic-variant` keep naming nets by
  spelling. `klt pex` forwards `--critical-net` but not `--probe`, so a
  `probe:` selector there is refused by name. A FinFET deck takes `--probe`
  (issue #10828) but still refuses `--critical-net` and `--parasitics-net`,
  so a `probe:` selector is refused there as well, naming that flag.

Requests whose exact-name entries use neither prefix keep their previous
selection and report behavior. The optional probe association fields use the
existing `schema_version`.

### Distributed (multi-segment) RC ladder for critical nets (`--distributed-rc`, issue #977)

Every net's parasitic resistance/capacitance above (including a
`--critical-net`-named one) is still a single **lumped** element: one star
hub, all of the net's capacitance at that one node, one resistor leg per
device terminal — a topology that overstates a net's own Elmore delay by
roughly 2x versus a genuinely distributed line (`docs/design/
extract-fidelity-roadmap.md`'s Stage 3, citing Elmore 1948 and Rubinstein/
Penfield/Horowitz 1983). `--distributed-rc` (requires `--critical-net`;
reuses that flag's own net set rather than a second net-classification
mechanism) replaces the star with a multi-segment ladder for the same
"nets that matter" Epic #709's Phase 2 names — high-impedance nodes, a SAR
ADC's CDAC top plate, a PLL loop filter:

```
klt extract cell.gds --deck sky130 --parasitics --critical-net MID --distributed-rc --format json
```

- **Scope: exactly the `--critical-net` set, and only where there is
  something to chain.** A named net with 2 or more device terminals gets
  the ladder; a named net with fewer than 2 (nothing to chain — the star
  and the ladder coincide at 0 or 1 terminal) silently keeps the star model
  and is reported in `warnings`, not an error — the same "declared but not
  fully applicable" tolerance `--critical-net` itself already has for a
  name matching no net.
- **Terminal ordering is a physical-spread proxy, not routed geometry.**
  Terminal positions (the same device-placement centroids the star topology
  already reads) are ordered along the axis between the two most distant
  terminals, giving a deterministic node sequence for the chain — still an
  approximation (terminal position is a device-placement proxy, not true
  per-segment routing geometry) but a strictly finer-grained one than a
  single hub.
- **Conservation.** The ladder redistributes the *same* `resistance_ohm`/
  `capacitance_ff` totals `--parasitics` already computes for that net — it
  changes **where** the R/C sits, not **how much** exists. Consequently the ladder
  cannot repair parallel resistance: if the series-sum total overstates a
  net with parallel fragments or strapped levels (see the "Known limitations
  of the series sum" note under "Parasitic (RC) extraction"), the ladder
  carries the same overstated total. `N` terminals
  become `N - 1` series segment resistors (summing back to the net's total
  resistance, split proportional to each segment's inter-terminal distance)
  and `N` per-terminal ground capacitors (summing back to the net's total
  capacitance; an interior node gets the average of its two adjacent
  segments' length share, an end node half of its one segment's — the
  standard "half the capacitance of each adjoining segment" lumped-element
  discretization of a distributed RC line).
- **The coupling-attachment point is the ladder's middle leg**, a
  coarse choice flagged rather than silently assumed — coupling geometry
  (vertical or `--critical-net`-scoped lateral) is not in general localized
  to one exact point on a real routed net. A net with both `--distributed-rc`
  and an inter-net coupling capacitor still gets exactly one coupling `C`
  card, attached to that middle node instead of the star's single hub.
- **The net's own name (the subcircuit pin) is also the middle node**
  (`order == N // 2`), not an end. A testbench that drives the pin drives
  the line from its centre, so a far-end delay measured that way is that of
  a half-length line (roughly 4x smaller RC for a uniform line). The ladder's
  direction is a geometric proxy (projection onto the axis between the two
  most distant terminals, ties broken by terminal index) with no relation to
  where the port label is drawn. To model a delay from an end, drive the
  `order` 0 or `order` N-1 node: find its name in `terminals[].leg_net` (the
  end nodes are internal `<net>__t<i>` nodes, not ports). `pin_order` reports
  which `order` is the pin.

Output, additive:

| Field | Meaning |
|---|---|
| `parasitics.distributed_rc` | `true` only when `--distributed-rc` was given. `false` for a plain `--critical-net`-only run (Phase 2a's own baseline) and whenever the flag was never given. |
| `parasitics.nets[].rc_model` | `"lumped"` (the star/Gamma-shunt model, every net unless this feature applies) or `"distributed"` (the ladder above). |
| `parasitics.nets[].segments[]` | The ladder's per-segment resistors, in node order: `{"net_a", "net_b", "resistance_ohm"}`. `[]` unless `rc_model == "distributed"`. |
| `parasitics.nets[].pin_order` | The `order` of the terminal whose `leg_net` is the net's own name (the subcircuit pin) — the ladder's middle node, `N // 2`. `null` unless `rc_model == "distributed"`. |
| `parasitics.nets[].terminals[]` (distributed) | Same array as the star's, but each entry's shape differs for a distributed net: `{"device", "terminal", "leg_net", "order", "capacitance_ff"}` — `order` is the terminal's 0-based position in the ladder's node sequence, `capacitance_ff` its own per-node ground capacitance (there is no per-leg `resistance_ohm` here; resistance lives on `segments[]` instead, between adjacent nodes, not per terminal). |

`c_count`/`r_count` reflect actual emitted device counts either way: a
distributed net contributes `N` capacitor devices (one per terminal) instead
of the star's 1, and `N - 1` segment resistors instead of the star's `N` leg
resistors — `total_resistance_ohm`/`total_capacitance_ff` are unaffected,
since both models redistribute the identical per-net totals.

A net with fewer than two device terminals or with only a capacitance
model keeps a lumped topology. The report lists such requested nets in
`warnings`. `--distributed-rc` given without `--critical-net` is a clean
`ExtractError` (`"--distributed-rc requires --critical-net"`) — there is no
net set to scope this onto otherwise.

### Point-to-point series resistance over a distributed ladder (`--resistance-path`, issue #2765)

A net's `resistance_ohm` is one lumped number. Debugging a slow or
IR-sensitive net usually needs the resistance **between two specific
terminals** of it instead. `--resistance-path NET_ID FROM TO` (repeatable)
answers that over the `--distributed-rc` ladder this same run emits:

```
klt extract block.gds --deck sky130 --parasitics --critical-net OUT --distributed-rc \
    --resistance-path 3 OUT__t0 OUT__t1 --format json
```

**What is reported: the shortest series path resistance.** The query treats
the selected net's ladder as an undirected resistor multigraph and returns
the minimum *sum of series resistor values* over any path between the two
nodes (Dijkstra), plus that path's ordered nodes and resistors
(`quantity: "shortest_series_path_resistance"` on every result). It is
**not**:

- the *effective* two-port resistance — parallel paths are never combined
  (two parallel 2 Ω and 3 Ω resistors report `2.0`, not `1.2`; the
  effective value needs a Laplacian solve, a possible follow-up);
- an extracted physical-route resistance — the ladder is the
  `--distributed-rc` approximation (terminals ordered along their
  approximate physical spread, the net's lumped total R split between
  adjacent terminals; see the section above), not a geometrically recovered
  route, and no geometry/bounding boxes are reported or implied;
- an IR-drop solve.

On today's ladder (a simple chain) the series path is unique, so the value
is the sum of the segments between the two terminals; the query itself is a
general multigraph search so later adapters can reuse it
(`klayout_tools.resistance_path.shortest_series_resistance`).

**Inputs.**

- `NET_ID` — the net's `parasitics.nets[].net_id`, an integer. Selection is
  by `net_id` only, never by display name: several distinct net islands can
  share one name (and a ladder's middle node reuses the net's own name), so
  a name cannot identify a graph unambiguously. `net_id` is a run-local
  identifier (a "bookkeeping" field — see "Field classes" below): read it
  from a report of the same layout/deck/flags and the same build; it is
  deterministic for identical input. Each result echoes `net` so a caller
  can confirm the selected net.
- `FROM`/`TO` — exact emitted node IDs, i.e. that net's own
  `terminals[].leg_net` values (the written netlist's node spellings; the
  ladder's middle node keeps the label's report spelling, whose deck node
  `spice_name` names, issue #9314). No coordinate snapping, no device-pin
  aliasing.
- `--resistance-path-max-nodes N` / `--resistance-path-max-resistors N` —
  positive integers, default `10000` each, applied to every query. A
  ladder over `N` terminals has `N` nodes and `N - 1` resistors.

**Requirements and validation** (each a clean `ExtractError`, exit `1`):
`--resistance-path` requires `--parasitics` and `--distributed-rc` (and so
`--critical-net`); a non-integer `NET_ID`; a limit that is not a positive
integer; a limit flag given without `--resistance-path`. A malformed emitted
ladder (a negative/non-finite resistance, a duplicate node or segment, a
segment endpoint naming no node) is refused the same way before any search
— never answered over silently dropped segments. The pure helper raises
`ValueError` for bad limits and `ResistanceGraphError` (a `ValueError`) for
malformed graph data.

**Statuses.** Checks run in this order, the first that applies decides:
net resolution (`node_not_found`) → graph size against the caps
(`limit_exceeded`) → graph validation (error, above) → endpoints
(`node_not_found`) → identical endpoints (`ok`, `0.0`) → search (`ok` /
`no_path`).

| `status` | When | Payload |
|---|---|---|
| `node_not_found` | No `parasitics.nets[]` entry has this `net_id`, or that net's `rc_model` is not `"distributed"` (a lumped star is not queried), or `FROM`/`TO` is not one of that net's nodes. Holds for identical endpoints too: `FROM == TO` absent from the net is still `node_not_found`. | `reason` names which. |
| `limit_exceeded` | The selected net has more nodes than `max_nodes` or more resistors than `max_resistors`, checked from the counts alone **before** validation, endpoint lookup, adjacency or search (a graph exactly at a cap is searched). | `node_count`/`resistor_count` say how big it was. |
| `no_path` | Both endpoints exist but no resistor path joins them. Unreachable on a well-formed ladder (a chain is always connected); defined for the general helper. | `reason`. |
| `ok` | A path exists. `FROM == TO` (present) is `0.0` with a one-node path. | finite `resistance_ohm`, ordered `path_nodes`/`path_resistors`. |

**Result entry** (`parasitics.resistance_paths[]`, one per query, in
request order):

| Field | Type | Meaning |
|---|---|---|
| `net_id` | integer | The query's `NET_ID`, echoed. |
| `net` | string \| null | The selected entry's `net`; `null` when no entry has this `net_id`. |
| `rc_model` | string \| null | The selected entry's `rc_model` (`"distributed"` for an answered query); `null` when no entry matched. |
| `from` / `to` | string | The query's endpoints, echoed verbatim. |
| `quantity` | string | Always `"shortest_series_path_resistance"`. |
| `status` | string | `ok` / `limit_exceeded` / `node_not_found` / `no_path`. |
| `reason` | string \| null | Human-readable explanation for every non-`ok` status; `null` for `ok`. |
| `resistance_ohm` | number \| null | Ohms. `ok` only (always finite); `null` for every other status — no partial value is ever published. |
| `path_nodes` | array\<string\> | `ok`: the path's node IDs from `from` to `to`, in order. `[]` otherwise. |
| `path_resistors` | array\<string\> | `ok`: the path's resistor IDs in order (one fewer than `path_nodes`; resistor `i` joins nodes `i` and `i + 1`). `[]` otherwise. |
| `node_count` / `resistor_count` | integer \| null | The selected net's graph size; `null` when no distributed net was selected. |
| `max_nodes` / `max_resistors` | integer | The limits in force. |

**Resistor IDs are query-local.** The report's `segments[]` records carry no
device name, so a resistor is identified as `seg<i>` — an index into **that
net's own** `segments[]` array (it is also the suffix of the written
netlist's `R<net>_seg<i>` card, but treat it as the index). It is meaningful
only together with the result's `net_id`.

**Units and rounding.** Values are the report's serialized
`segments[].resistance_ohm` (rounded to 4 decimals at emission; the netlist
card carries the unrounded value, so they differ by at most `5e-5` Ω per
segment). `resistance_ohm` is their sum, rounded to the same 4 decimals.

**Tie-breaking.** Among equal-cost paths the result is fixed for a given
input order: nodes are settled in `(distance, position in terminals[])`
order, each node's resistors scanned in `segments[]` order, and a candidate
replaces a node's current best only when strictly cheaper. The same report
always gives the same path; a reordered input may pick a different equally
cheap path, never a different `resistance_ohm`. Zero-ohm segments and
zero-ohm cycles are handled (each node is settled once).

**Scope of traversal.** A query's graph is exactly the selected entry's
`terminals[].leg_net` nodes and `segments[]` resistors: it never crosses into
another net (same-named or not), and never traverses a capacitor, coupling
capacitor, functional device, inductor or the substrate DC tie.

**Worked example.** `OUT` of a four-terminal fan-out fixture
(`tests/test_extract.py`'s `_make_subcircuit_slice_layout(out_fanout=True)`)
gets a 4-node ladder. Its `parasitics.nets[]` entry (abridged):

```json
{
  "net": "OUT", "net_id": 3, "rc_model": "distributed",
  "terminals": [
    {"leg_net": "OUT__t0", "order": 0}, {"leg_net": "OUT__t3", "order": 1},
    {"leg_net": "OUT", "order": 2}, {"leg_net": "OUT__t1", "order": 3}
  ],
  "segments": [
    {"net_a": "OUT__t0", "net_b": "OUT__t3", "resistance_ohm": 466.6728},
    {"net_a": "OUT__t3", "net_b": "OUT", "resistance_ohm": 466.6728},
    {"net_a": "OUT", "net_b": "OUT__t1", "resistance_ohm": 466.6728}
  ]
}
```

`--resistance-path 3 OUT__t0 OUT__t1` then reports
`3 × 466.6728 = 1400.0184` Ω:

```json
"resistance_paths": [
  {
    "net_id": 3, "net": "OUT", "rc_model": "distributed",
    "from": "OUT__t0", "to": "OUT__t1",
    "quantity": "shortest_series_path_resistance",
    "status": "ok", "reason": null,
    "resistance_ohm": 1400.0184,
    "path_nodes": ["OUT__t0", "OUT__t3", "OUT", "OUT__t1"],
    "path_resistors": ["seg0", "seg1", "seg2"],
    "node_count": 4, "resistor_count": 3,
    "max_nodes": 10000, "max_resistors": 10000
  }
]
```

Text mode prints one line per query, e.g.
`resistance_path: net_id=3 OUT__t0 -> OUT__t1  status=ok  series_R=1400.0184 ohm  via OUT__t0 -> OUT__t3 -> OUT -> OUT__t1`.

**Additive, no `schema_version` bump.** `parasitics.resistance_paths` is
new and present only when `--resistance-path` was given; without it every
field is byte-identical to before this feature existed, and with it every
other field is unchanged. `klt pex` does not forward this flag; a `klt
power` resistive-network adapter, rendering overlays and an effective
(Laplacian) resistance are follow-ups.

### `klt mom` cross-check for one net (`--mom-net`, issue #798)

`--parasitics` (above) is a fast, curated-coefficient model — the same
lumped-RC table for every net on a given metal level, regardless of that
net's actual neighbours. Epic #701's Method-of-Moments field solver
([`klt mom`](mom.md)) is the opposite: a real per-shape electrostatic solve,
too slow to run for every net in a design but exact for the one you point it
at. `--mom-net <net>` wires the two together for exactly one net at a time —
Phase 1b of the epic, "prove the shipped MoM solver improves real extraction
fidelity, not just canonical benchmarks":

```
klt extract cell.gds --deck sky130 --parasitics --mom-net Y --format json
```

- **Requires `--parasitics`.** There is nothing to cross-check against
  otherwise; given alone, `--mom-net` is a clean error.
- **Naming an anonymous net.** `--mom-net` matches against the same
  spelling `nets[].name`/`parasitics.nets[].net` report (see "Anonymous
  nets are backslash-escaped" below) — an unlabelled net's KLayout-
  synthesized placeholder must be given backslash-escaped (e.g. `--mom-net
  '\$2'`), not bare (issue #1162).
- **Requires the `klt_mom_native` extension** to be built — see
  [`docs/cli/mom.md#building-the-native-extension`](mom.md#building-the-native-extension).
  An unbuilt extension, a `<net>` matching no net with ground-eligible
  parasitics geometry, or a solver-level failure (e.g. the panel-count guard)
  is a clean `ExtractError`, not a silent fallback to the lumped-RC value —
  this flag is an explicit request for a specific net's MoM-derived number,
  so silently substituting a different model would hide exactly the failure
  a caller invoking it wants to know about.
- **Genuinely replaces**, not merely reports alongside: the named net's
  ground capacitance in both the written SPICE `C` card and its
  `parasitics.nets[]` entry becomes the MoM-solved value. Every other net's
  parasitics are completely unaffected.
- **The comparison is also reported**, in a new `parasitics.mom_crosscheck`
  object — see "JSON `parasitics` block" below for the field list.
- **A name shared by several net islands solves the lowest-`net_id` one**
  (issue #811). A layout label is not a net identity: several genuinely
  distinct, electrically unconnected nets can carry the same one (the `gcd`
  corpus block has 105 separate un-strapped `VGND` islands, 88 `VPWR`).
  `--mom-net` picks the island with the lowest `net_id` — i.e. the first
  entry carrying that name in `parasitics.nets[]`, which is sorted by
  `(net, net_id)`, so the choice is reproducible run to run — reports which
  island it solved as `mom_crosscheck.net_id`, and emits a `warnings[]` entry
  naming the number of matching islands. Every other same-named island keeps
  its lumped-RC capacitance. The `parasitics.nets[]` entry that receives the
  MoM value is resolved from that same `net_id`, never re-matched by name, so
  the island measured and the island swapped are the same one by
  construction.

**Method.** The named net's geometry on each of the deck's `metals` roles
(`PARASITICS.metals` — see "The coefficients are curated per-PDK-family"
above) is read via the same `LayoutToNetlist.polygons_of_net` call
`--parasitics` itself uses, and each constituent shape's axis-aligned
bounding box becomes a `klt mom` conductor panel for that net (the same
bbox-based discretisation `klt mom`'s own GDS path uses — see
[`docs/cli/mom.md`](mom.md#spec-file)). A second conductor, a synthesized
ground plate, is placed directly beneath each such shape:

1. **z-gap.** `PARASITICS.metals[i].cap_area_ff_um2` is the PDK's own
   area-capacitance coefficient — inverting the parallel-plate formula
   (`C/A = ε₀·εᵣ/d`) at a fixed relative permittivity (εᵣ = 3.9, SiO₂ — the
   same value [`docs/cli/mom.md`](mom.md)'s own worked examples use) gives
   the z-gap `d` an idealised infinite parallel plate at that permittivity
   would need to reproduce the coefficient's area term. This does **not**
   claim to recover the real physical li1/met1-to-substrate distance — this
   repo's decks curate no such stackup height (`ParasiticsDeck` has no
   `z0_um`/`z1_um` field) — it is a modelling choice, stated plainly rather
   than left implicit.
2. **Ground plate size.** A plate exactly the same size as the net's own
   shape loses a large share of its edge field lines to open space instead
   of terminating them on the plate below (the deck's own coefficient
   implicitly assumes an effectively infinite plane — see
   `docs/design/extract-fidelity-roadmap.md` section 2.2). The synthesized
   plate is padded by 3× the implied z-gap in every direction, a factor
   chosen from a convergence sweep run during this feature's implementation
   (moving from 2× to 5× padding changed the answer by under 0.3% at a fixed
   panel size on a representative net).
3. **Panel size.** `min(0.5, gap / 4)` micrometers, keeping the solve inside
   [`docs/design/mom-validation.md`](../design/mom-validation.md)'s ~1%-accuracy band
   for a `gap`-scale panel while staying well under the 8000-panel guard for
   a single standard-cell-scale net.
4. **Solve.** `klt mom`'s native solver runs directly on this synthesized
   two-conductor request (no intermediate GDS/spec-file round trip — see
   `klayout_tools.mom.solve_capacitance_matrix`), and the returned matrix's
   `net`/`net` diagonal — the capacitance between the net and the ground
   plate in this isolated two-conductor system, the same reading
   [`docs/cli/mom.md`](mom.md#reading-the-matrix)'s own parallel-plate
   worked example uses — is the reported `mom_capacitance_ff`.

**Scope, stated plainly.** Only the deck's `metals` roles are modelled — a
net whose lumped-RC ground capacitance also draws on the `poly`/`diffusion`
roles (when a deck curates them; sky130 curates no `diffusion` role at all)
is not fully represented by the MoM side of the comparison, and
`mom_crosscheck.warnings` always says so explicitly. This is a genuine,
deliberate limitation — pick a net whose interconnect is entirely metal
(most output/routing nets) for the cleanest comparison; a gate net that also
draws poly will show a correspondingly larger, and honestly-flagged, delta.

**Worked example.** `tests/corpus/sky130/sky130_fd_sc_hd__inv_1.gds`'s output
net `Y` is exactly the net `docs/design/extract-fidelity-roadmap.md` section
4 already cites as this repo's committed schematic-vs-extracted
sensitivity-floor example, and its ground capacitance comes entirely from a
single li1 shape — the cleanest possible case (no poly/diffusion
contribution to exclude):

```
$ klt extract tests/corpus/sky130/sky130_fd_sc_hd__inv_1.gds \
    --deck sky130 --parasitics --mom-net Y --format json
```

Measured result (reproducible against the pinned corpus fixture and deck —
re-running the command above reproduces it exactly):

| Field | Value |
|---|---|
| `lumped_rc_capacitance_ff` | `0.23966` |
| `mom_capacitance_ff` | `0.17338` |
| `delta_ff` | `-0.06628` |
| `delta_pct` | `-27.656` |
| `panel_size_um` | `0.23332` |
| `panel_count` | `834` |

MoM's ab-initio electrostatic solve reports about 28% *less* capacitance for
this net than the lumped-RC coefficient table's area+fringe sum — the
lumped model's `cap_perim_ff_um` fringe term (itself a PDK-curated,
field-solver-derived approximation for an *arbitrary* neighbouring
environment) does not, for this specific net's actual isolated geometry,
match a direct solve as closely as the area term alone would suggest. This
is exactly Epic #701's stated Phase 1b goal: a **measured**, not asserted,
fidelity delta on a real corpus net — read as "these two models disagree by
this much on this net," not as a verdict that either number is the "true"
capacitance (silicon or a full non-idealised field solve would be needed for
that).

### Substitute a caller-supplied `klt mom` R/L/C for a critical net (`--mom-rlc-net`, issue #988, Epic #709 Phase 3a)

`--mom-net` above drives its *own* MoM solve (an idealised, synthesized
ground plate) and reports the comparison. `--mom-rlc-net <net>
--mom-rlc-resistance-ohm <r> --mom-rlc-capacitance-ff <c>
[--mom-rlc-inductance-nh <l>]` is the mechanical complement: it substitutes a
caller-supplied R/L/C — e.g. the output of a *separate*, real [`klt
mom`](mom.md) run against that net's actual geometry (arbitrary stackup, not
an idealised infinite-plane assumption) — for that one named net's Phase 1/2
lumped-RC/coupling-C value, so the net a caller has singled out as critical
carries a MoM-grade parasitic in the extracted netlist a later
[`klt sim`](sim.md)/[`klt pex`](pex.md) re-simulation actually uses.

```
klt extract cell.gds --deck sky130 --parasitics \
    --mom-rlc-net CRIT --mom-rlc-resistance-ohm 42.5 \
    --mom-rlc-capacitance-ff 3.1 --mom-rlc-inductance-nh 0.8 \
    --format json
```

- **This command never calls `klt mom` itself.** Unlike `--mom-net`, the
  three numeric values are opaque caller input — where they came from (a
  `klt mom` spec-file run, hand computation, a third-party field solver) is
  none of this flag's concern. Run `klt mom` separately (see
  [`docs/cli/mom.md`](mom.md)) and pass its numbers through.
- **Requires `--parasitics`** and at least one of
  `--mom-rlc-resistance-ohm`/`--mom-rlc-capacitance-ff`/
  `--mom-rlc-inductance-nh` (and vice versa: any of the three given without
  `--mom-rlc-net` is also an error). Each of the three is independently
  optional — a caller trusting MoM for capacitance only, say, can omit
  `--mom-rlc-resistance-ohm` and keep the lumped-RC value for that
  component.
- **A `<net>` matching no net with ground-eligible parasitics geometry is a
  clean `ExtractError`** — the same "an explicit request for a specific
  net's value should never silently fall back" convention `--mom-net`
  follows, not `--critical-net`'s tolerant `warnings`-only convention (a
  caller supplying a real measured value for a specific net expects it
  applied).
- **Naming an anonymous net.** `--mom-rlc-net` matches against the same
  spelling `nets[].name`/`parasitics.nets[].net` report (see "Anonymous
  nets are backslash-escaped" below) — an unlabelled net's KLayout-
  synthesized placeholder must be given backslash-escaped (e.g.
  `--mom-rlc-net '\$2'`), not bare (issue #1162).
- **Mutually exclusive with `--distributed-rc` naming the same net** (via
  `--critical-net`) — a caller-supplied lumped R/L/C total and a
  multi-segment ladder derived from the deck's own coefficient table cannot
  both describe one net's model at once; combining them for the same net is
  an `ExtractError`.
- **`--mom-rlc-resistance-ohm`/`--mom-rlc-capacitance-ff` genuinely
  replace**, not merely report alongside: the named net's series
  resistance/ground capacitance in both the written SPICE `R`/`C` card(s)
  and its `parasitics.nets[]` entry become the substituted values. Every
  other net's parasitics — JSON and SPICE — are completely unaffected
  (net-scoped).
- **`--mom-rlc-inductance-nh` is purely additive**, not a substitution —
  this command's default model (`PARASITIC_MODEL_SCOPE`) has no inductance
  term for anything to replace. When given, one series inductor is spliced
  into the named net's star/Gamma-shunt hub, in henries, in the written
  SPICE `L` card: `hub --L--> <fresh node> --C--> ground` (the ground
  capacitor moves from the hub to the inductor's far end, rather than
  sitting in parallel with it).
- **Resolved by net name**, not `net_id` (matching `--critical-net`'s own
  convention, not `--mom-net`'s) — there is no single solved net object here
  to key on, since the R/L/C values are opaque caller input rather than the
  output of a solve this flag ran itself. Every distinct net object sharing
  this net name (e.g. several un-strapped islands with the same layout
  label) is substituted the same way.
- **The substitution is also reported**, in a new
  `parasitics.mom_rlc_override` object — see "JSON `parasitics` block"
  below for the field list.
- **`klt pex`** ([`docs/cli/pex.md`](pex.md)) forwards all four flags
  straight through to its own extraction step, so the re-simulated
  extracted-side testbench (and the resulting `delta[]` rows) reflect the
  substituted net's MoM-grade parasitic.

### SPEF export (`--spef`, issue #948, Epic #700 Phase 3)

`--spef <path>` writes `--parasitics`'s existing per-net R/C model as a
Standard Parasitic Exchange Format file (SPEF, `*SPEF "IEEE 1481-1999"`) at
`<path>`, alongside the existing JSON/SPICE outputs — for `read_spef`-style
STA consumption (e.g. [`klt place-and-route`](place-and-route.md)'s `route`
stage, via its own `post_route_spef` request field). Requires
`--parasitics`; given without it, `--spef` is a clean `ExtractError`, the
same "a flag naming something invalid is an error, not a silent no-op"
convention `--mom-net` above already follows.

```
klt extract routed.gds --deck sky130 --parasitics --spef routed.spef --format json
```

**A format translation of already-computed data, not a new extraction
pass** (`docs/design/post-route-sta-survey.md` §3.1/§4.1): every SPEF `*CAP`/
`*RES` value is copied verbatim from `parasitics.nets[]` — the same
distributed-ladder model documented above, re-expressed as SPEF's `*D_NET`/
`*CONN`/`*CAP`/`*RES` block syntax instead of KLayout SPICE `R`/`C` device
cards. A lumped net's per-device-terminal star legs are the one thing *not*
translated (see "Parasitic model" below, issue #11265). Units are declared
(`*C_UNIT 1 FF`, `*R_UNIT 1 OHM`) to match `parasitics`'s own units exactly,
so no femtofarad/ohm conversion — and no conversion error — is introduced.

With `--distributed-rc --critical-net <net>`, SPEF preserves the selected
net's ladder: one `*RES` row per `segments[]` entry and one ground `*CAP`
row per terminal node, using `terminals[].capacitance_ff`. The middle node
(`pin_order`) reuses the net's primary SPEF node; other nodes use fresh
`<net>:<N>` identifiers. Ground capacitance is distributed across the nodes
instead of concentrated at the hub; the `*D_NET` total stays the same.
Coupling capacitance still attaches at the middle node. Lumped nets keep
their lumped capacitance, zero-ohm pin legs and (for a net with no device
terminal) Gamma-shunt resistor. This changes no JSON report fields.

**Net-name correlation by default; optional device-terminal correlation via
`--def-net-connections` (issue #948, extended by #961).** Each `*D_NET`
block is keyed by `parasitics.nets[].net` — the same layout-label-derived
name the survey's §2.1 flags as the one identifier a downstream STA tool
needs to resolve against its own (Verilog-derived) flat net list. `*CONN`
entries always name a net's own **port** membership (`*P <name> B`, when
the schematic-equivalent extraction's `nets[].pin` marks it a top-level
pin); device-terminal (`*I <inst>:<pin>`) connectivity is **not** emitted by
default, because the per-device names inside `parasitics.nets[].terminals[]`
are this repo's own layout-driven `Device` naming (`$1`, `$2`, …) — never
asserted to correlate with a digital flow's own linked-design instance
names. `*CONN` is optional per the SPEF grammar, so this narrower,
net-name-only form is still a syntactically valid file.
`docs/cli/place-and-route.md`'s `spef_sta` field is where that net-name
correlation is actually *checked* (an explicit "N of M nets annotated"
count against the linked design), not merely assumed here.

**Reproducible output (issue #1627).** The header's `*DATE` line is a fixed
placeholder (`"Thu Jan 01 00:00:00 1970"`), never the write's own wall-clock
time — `*DATE` is optional and informational-only per the SPEF grammar (no
reader parses it back), so this is a no-op for correctness but means running
the same `--spef` request twice in a row against an unchanged input layout
produces byte-identical output, matching the same reproducibility guarantee
`klt place-and-route`'s DEF→GDS merge makes for GDS2 output (issue #1367).
That holds at one klt version: `*DATE` is fixed, but the `*VERSION` line names
the klt version, so a byte-compare across klt pins needs the one-line
normalization in ["Comparing SPEFs across klt pins"](#comparing-spefs-across-klt-pins-version-issue-11544)
below.

**`--def-net-connections <def_path>` (issue #961)** parses a routed DEF's
own `NETS` section for each net's real `(instance, pin)` connections — in
the same instance/pin spelling the linked gate-level design already uses,
since DEF preserves the flow's original names verbatim (unlike this repo's
own `Device` naming). For every net whose name appears exactly once in this
extraction (see the duplicate-name caveat below), this emits one additional
`*I <inst>:<pin> B` `*CONN` entry per connection and wires it into the RC
network with a zero-ohm `*RES` leg from the net's own primary internal node
— this does **not** model resistance *between* DEF-level pins (this repo's
extracted parasitics have no notion of which pin drives a net or the
physical wire path to each load), only that each real design pin sits at
the net's own lumped potential. This is what lets a real OpenSTA
`read_spef` session actually attach a net's total capacitance to a
driver/load pin instead of discarding the whole `*D_NET` block as
unconnected. Requires `--spef`; a net name that appears more than once in
the extraction (e.g. several un-strapped `VGND` islands sharing one label)
is skipped rather than asserting connectivity no single island actually
has — the DEF's own `NETS` section declares each logical net name once,
with every one of its real connections, so attaching that full list to
every same-named `*D_NET` block would overclaim. `klt place-and-route`'s
own `post_route_spef` pass does this automatically, sourcing the DEF path
from the same routed DEF `declared_pins` already reads.

**Pair it with `--def-pins` (issue #3257).** `--def-net-connections` alone
leaves every labelled net a top-level port, and OpenSTA resolves a bare-name
port hub through the design's *pin* names. Whether such a net then attaches
is **layout-dependent** -- it hinges on whether the label happens to match a
real design pin or port name in the routed DEF (one layout drops every RC
element, `STA-1656`; the #3560 `gcd` run annotated 537 / 537 with
`delay_changed: true`), so the no-`--def-pins`/`--pins` annotation outcome
is not a stable signature and must not be asserted on in either direction.
Pass `--def-pins <routed.def>` (or `--pins`) too. Without either, the
response's `warnings[]` carries a `--def-net-connections without
--def-pins/--pins` entry -- a pure function of the flags, and the stable
invariant a `--def-pins`-omitted negative control should assert on (the
SPEF's `*PORTS` count exceeding the routed DEF's `PINS` count is a second).
The SPEF bytes are unchanged by the warning.

**Live OpenSTA check (issue #3560).** Measured on the `gcd` corpus design
(`klt place-and-route` to `route`, OpenROAD `26Q3-1510-g6cb3f2b704`, tt
corner), `klt extract --abstract-cells 'sky130_fd_sc_hd__*' --parasitics
--spef … --def-net-connections gcd.def --def-pins gcd.def`, then `klt sta`:

| `klt extract` flags | `design_nets_annotated` | `STA-1650` | unannotated drivers | `delay_changed` |
| --- | --- | --- | --- | --- |
| above, no `--def-net-names` | 52 / 537 | 520 | 486 | `true` |
| above plus `--def-net-names` | 537 / 537 | 35 | 3 | `true` |
| plus `--def-net-names`, no `--def-pins` | 537 / 537 | 1036 | 3 | `true` |
| plus `--def-net-names`, after issue #3580 | 494 / 494 | 0 | 3 | `true` |

So `--def-pins` and `--def-net-names` are both required: without
`--def-net-names` the extracted net names are `$N` and almost nothing
correlates. Before issue #3580, even with both, `annotation_complete` stayed
`false` because 35 `*D_NET \$N` blocks for unlabelled layout nets were
rejected (`STA-1650`); these are now omitted (see below), which is the last
table row (35 blocks omitted, `reader_warning_count` 0). The remaining 3
unannotated drivers are `clkload0/Y`, `clkload1/Y` and `clkload2/Y`: the
unconnected outputs of CTS dummy-load cells. They drive no DEF net, so there is
no wire for the SPEF to annotate; this is an inherent limit, not an extraction
defect. Since issue #3662 `klt sta` reports such no-net drivers separately
(`floating_driver_count`/`floating_driver_sample`) and no longer counts them
against `annotation_complete` (see `docs/cli/sta.md`).

**Port PIN name ≠ NET name (issue #3257).** For a DEF `- PortA + NET netA`
record, the `*PORTS` list and the net's `*P` entry use the PIN name
(`PortA`) and the net's RC hub is the internal `netA:1` node, not the bare
net name. The PIN names come from the `( PIN <name> )` references in the
DEF `NETS` section. A port whose pin and net names agree is unchanged.

**Floating duplicate-named outputs (issue #3257).** With
`--def-net-connections`, a non-port net name that appears on several islands
and is absent from the DEF `NETS` section (for example the unconnected
output pins of CTS dummy-load cells, which share a pin label) is **omitted**
from the SPEF, along with any coupling capacitor that referenced it. Several
same-named `*D_NET` blocks are rejected by OpenSTA (`STA-1650`) and attach to
no driver. `warnings[]` lists the omitted names. This also drops duplicate
supply nets (`VGND`/`VPWR` islands) that the DEF only declares in
`SPECIALNETS`.

**Unlabelled `$N` nets (issue #3580).** The same omission applies to a
unique-named, non-port net spelled `$<digits>` (an unlabelled layout net) that
is absent from the DEF `NETS` section; OpenSTA rejects its `*D_NET` block
(`STA-1650`) just the same. `warnings[]` lists the omitted names. Nothing
changes without `--def-net-connections`.

**Sub-cell label nets (issue #3662).** With `--def-net-connections` the DEF is
the authority on which nets the design has, so the omission is no longer
limited to duplicate-named or `$N` nets: *every* net that is neither a declared
port nor in the DEF `NETS` section is omitted. This covers labels found only
below the top cell (`Z`, `ZN`, internal nodes of instanced standard cells),
which OpenSTA otherwise discards with `STA-1650`.

**Parasitic model (default, non-`--distributed-rc`).** The SPEF carries a
single lumped capacitance per net, hung on the net's hub node, and no wire
resistance between DEF-level pins: each DEF pin joins the net's primary node
through a zero-ohm `*RES` leg. The per-device-terminal star legs the SPICE
netlist writes are **not** written to the SPEF (issue #11265): their far
nodes were internal `<net>:<N>` nodes nothing else in the block referenced,
so the cards read as wire resistance while no current crossed them. The one
lumped-model `*RES` that carries resistance is the Gamma-shunt resistor of a
net with no device terminal, and it sits in the path — between the pins'
node and the capacitance node. A net with device terminals puts its pins,
its ground capacitance and its coupling capacitance on that one primary
node, whatever its `hub_net` spelling. Timing from this SPEF therefore sees
wire *capacitance* but not wire *delay* on pin-to-pin paths. This is the
intended model (see "The model: a star topology"), not an omission;
`parasitics.nets[].terminals[]` and the SPICE netlist keep the star.

A `generate`-block hierarchy's net/instance names are Verilog-*escaped*
identifiers — the DEF `NETS` section spells them with a backslash before
every special character (`g_slice\[0\].u_slice\/_08_`), the same
per-character convention SPEF's own grammar uses. `--def-net-connections`
un-escapes both the net name and each `(instance, pin)` ref back to their
real spelling (`g_slice[0].u_slice/_08_`) before matching them against
this extraction's own layout-label-derived, already-unescaped net names —
mirroring `klt sta`'s SPEF correlation check, which un-escapes SPEF
identifiers the same way (issue #1623). Without this, an escaped DEF
identifier never matches its unescaped extraction-side counterpart, and
the affected net silently gets no `*CONN` block at all.

**Hierarchy divider (issue #2969).** The SPEF written here declares
`*DIVIDER /`, so SPEF distinguishes `sub/_001_` (a hierarchical path) from
`sub\/_001_` (a flat name containing a literal slash). Matching un-escapes
both spellings to the same string, so the writer keeps the DEF's own
spelling for every DEF-sourced name: a bare `/` in the DEF is written bare
in `*D_NET`, `*I` and `*RES`/`*CAP` nodes, and an escaped `\/` stays
escaped. Names with no DEF origin (and port names) keep the uniform
escape-everything rule, `/` included. Whether a given OpenSTA netlist
resolves the bare form is a property of that netlist (hierarchical vs.
flattened with escaped names); the writer follows the DEF rather than
guessing.

The writer also preserves DEF bus indices and literal brackets on non-port
nets and instance names. For example, the DEF spelling `u_cap/mem\[0\][3]`
keeps both its literal word index and its bus bit in the SPEF. Regenerate
the SPEF with the routed DEF connections to apply this fix to older output.

Measured against a real OpenSTA session (issue #3448, OpenROAD
`26Q3-1510-g6cb3f2b704`, sky130_fd_sc_hd `tt_025C_1v80`, `klt sta` in `def`
mode with `spef`): a two-inverter DEF whose instances are named
`g_slice\[0\].u/_08_` (bare divider) and, separately,
`g_slice\[0\].u\/_08_` (escaped divider, the #1623 shape), each paired with
the SPEF this writer emits for it, reports `annotation_complete: true`,
`design_nets_annotated == design_nets_total == 4`,
`reader_warning_count: 0`, `unannotated_driver_count: 0` and
`delay_changed: true` for **both** spellings, with no `/` -> `__` rewrite.
Scope of that measurement: the DEF-loaded design only (`klt sta` rejects
`spef` together with `verilog`), on a two-cell fixture; a flattened
Verilog netlist linked separately is not covered.

A DEF net whose name contains `.` (a flattened hierarchical name such as
`top.sub/_n1_`) is renamed by the extractor to its dot-free spelling
(`top_sub/_n1_`, or a collision-suffixed `_1`, `_2`, ... — see
"Hierarchical net names are dot-free"). `--def-net-connections` keys follow
that same rename, so the net keeps its `*CONN` block (issue #2903), and the
SPEF `*D_NET`/`*CONN`/coupling references keep the **DEF's own** spelling
(`top.sub/_n1_`) so a linked design's `read_spef` matches the net (issue
#3900); only `nets[].name` and the SPICE netlist carry the dot-free spelling.
When a written `*D_NET` that corresponds to a
DEF net still ends up without instance `*CONN` pins (a duplicated net name
stays port-only, or a dotted DEF name could not be matched), one
`warnings[]` entry names the affected nets. The warning is additive; the
JSON envelope is otherwise unchanged.

**Every two-terminal `*RES`/coupling `*CAP` endpoint is a colon-scoped
internal node, a `*CONN`-declared instance-pin identifier, or (for an
unambiguously-named port net) the port's own bare name — never a bare
*non-port* net name (PR #984's root-cause topology fix, plus issue #961's
own residual fix, both live-verified 2026-08-14).** OpenSTA's SPEF reader
only accepts a bare *non-port* net name as a **single-node**
self-capacitance-to-ground reference — never as one of the two endpoints of
a `*RES` or coupling `*CAP` entry. Only a colon-scoped, two-part identifier
resolves there for a non-port net: `*I <inst>:<pin>` (a real DEF-derived
instance pin) or `<net>:<N>` (a properly-scoped internal SPEF node, IEEE
1481-1999's own convention for a net's non-pin internal nodes — and,
live-verified, resolvable even when referenced *across* `*D_NET` blocks by
a coupling `*CAP` entry, contrary to what a purely-per-block reading of the
grammar might suggest).

**A `*CONN`-declared port name is a different story, live-verified against
OpenSTA's own shipped `examples/gcd_sky130hd.spef` test fixture and against
a fresh `gcd` SPEF built by this repo:** a bare port name *does* resolve as
a two-node `*RES`/`*CAP` endpoint — through OpenSTA's own pin lookup
(`findParasiticNode`'s bare-token branch calls `findPortPinRelative`, a
`Network::findPin` lookup on the design's own top-level pin), not through
any net-name lookup, so the earlier PR #984 finding that "even a
`*P`-declared bare port name never resolves" was correct for the general
bare-*net*-name defect it fixed but incomplete for *ports* specifically. A
**bus-indexed** port (`a_in[0]`) needs one more adjustment on top: its
brackets must stay **un-escaped** (`a_in[0]`, not `a_in\[0\]`) — an escaped
bracket tells the reader "this is a literal backslash-bracket character,
not a bus index" per this file's own `*BUS_DELIMITER [ ]` declaration, so
`findPin` looks for a pin that does not exist and warns `pin a_in\[0\] not
found`, live-reproduced isolating this exact mechanism. This is the *one*
identifier position this writer does not run through the general escaping
helper (see "Identifiers are escaped" below).

Every `*D_NET` block has a primary `net_node` for `*I` pin legs and the
Gamma-shunt resistor. A qualifying port uses its bare name with unescaped
brackets. An internal primary node uses `<net>:<N>`, usually `<net>:1`.
Single-node lumped islands with the same label use distinct indices, so
coupling between them joins two separate nodes. A lumped block's ground
and coupling `*CAP` cards attach to its `hub_node`. The Gamma-shunt uses
`<net>:2` as a separate hub. A net with device terminals uses its primary
node even when the report's `hub_net` spelling differs from `net` (issue
#11265). `*P <port> B` is emitted for a declared port as block-level
"this net is also a port" metadata
(OpenSTA's own SPEF grammar, `*P`, is a documentation-only production with
no connectivity effect of its own — the electrical tie-in comes entirely
from `net_node`/`hub_node` being the port's own bare name, not from the
`*P` line).

**Measured live end to end on the routed `gcd` corpus fixture (2026-08-14,
`openroad/orfs:latest`):** `report_parasitic_annotation` went from **533**
partially-unannotated drivers (the pre-#984 net-name-only baseline) to
**52** after PR #984's topology rework, to **0** after this residual fix —
and `spef_sta.worst_slack_ns` reads more pessimistically than the top-level
(rung 2) value across `read_spef` for the first time, unaffected by this
residual fix (it was already correctly wired for the paths it changed; the
residual only affected `report_parasitic_annotation`'s own completeness
bookkeeping for port-adjacent connections, not the delay values already
attached through the rest of the RC network). See
[`docs/cli/place-and-route.md`](place-and-route.md)'s "`*CONN`
device-terminal pin correlation" subsection for the full live-verification
log, including the isolated single-net reproductions (against OpenSTA's own
`gcd_sky130hd.spef` example and against this repo's `gcd` SPEF) that pinned
down the pin-lookup-vs-net-lookup and bracket-escaping mechanisms.

Direction on every declared `*PORTS` entry is always `B`
(bidirectional/unspecified) — a GDS text label carries no I/O-direction
metadata, so this is a declared "unknown," never a guessed `I`/`O`.

**Pair `--spef` with `--pins` whenever you also pass `--def-net-names`
(issue #961).** Flat extraction promotes *every named* net to a top-level
pin, and `--def-net-names` names every routed net — so together they declare
the design's ordinary internal nets (`_019_`, …) as `*PORTS`/`*P` entries, a
claim a reading STA tool will try, and fail, to resolve against its own
port list. `--pins` (issue #514) is the existing per-net declared-interface
restriction: every promoted pin outside the set is demoted back to an
internal net, and only real design ports survive into `*PORTS`. On the
routed `gcd` corpus fixture this is 463 declared ports before, 54 after,
with the `*D_NET` set unchanged. `klt place-and-route`'s own
`post_route_spef` pass does this automatically, sourcing the port list from
the routed DEF's `PINS` section — see
[`docs/cli/place-and-route.md`](place-and-route.md)'s "`*PORTS` lists only
real design ports" subsection.

**Identifiers are escaped, and that is load-bearing — with one deliberate
exception.** SPEF's own (IEEE 1481-1999) identifier grammar admits only
`[A-Za-z0-9_]` bare; every other character is a *special character* that
must carry a leading backslash. KLayout's extracted names hit that
constantly — an unlabelled net is named `$<n>`, a net carrying several
layout labels is named by joining them with `|`, and a bussed pin label
keeps its `[`/`]` — so every identifier this writer emits (`*PORTS`
entries, `*D_NET` names, `*CONN`/`*P` entries, and each non-port
`*CAP`/`*RES` node) is escaped: `$1009` → `\$1009`, `A|A2|Y` → `A\|A2\|Y`,
`a_in[13]` (as a `*D_NET`/`*PORTS`/`*P` name) → `a_in\[13\]`. Without it a
real OpenSTA `read_spef` aborts on the *first* `*D_NET` line
(`[ERROR STA-1670] … syntax error`, reproduced on the routed `gcd` corpus
fixture against `openroad/orfs:latest`); with it the identical file parses
cleanly. Reading tools strip the backslashes back off for *net*-name
matching, so the name matched against a netlist's own nets is the unescaped
one either way.

**The one exception: a unique-named port's own bare-name `*RES`/`*CAP` node
reference leaves `[`/`]` un-escaped** (see "Every two-terminal `*RES`/
coupling `*CAP` endpoint" above) — `a_in[13]` as that specific node, not
`a_in\[13\]`, live-verified as the one shape OpenSTA's *pin*-lookup path
(as opposed to the net-name-matching path the previous paragraph covers)
actually resolves for a bus-indexed port. Every other identifier position
for that same net (`*D_NET a_in\[13\] …`, `*PORTS`/`*P a_in\[13\] B`) still
escapes it — the exception is narrowly scoped to the specific `*RES`/`*CAP`
node text, not the net's identity everywhere else in the file.

**Duplicate net names are a known, inherited limitation**, not something
this writer resolves: a layout label shared by several distinct, un-strapped
net islands (e.g. the `gcd` corpus's 105 separate `VGND` islands, see
"Coverage" above) emits one independent `*D_NET` block per island under the
identical name — SPEF's own net-name-keyed grammar has no per-island
qualifier the way this response's own `net_id` field does. Immaterial for
genuine signal nets (never un-strapped this way in practice). Each island's
block does carry only that island's own coupling `*CAP` rows (issue #9516:
the coupling plan is keyed by `net_id`, so a `Y`-labelled island no longer
inherits every other `Y` island's couplings); the inherited part is that the
blocks, and the `<net>:<N>` node names a coupling row references, cannot
tell the islands apart by name.

Additive fields: `spef_path` (top-level, alongside `netlist_path`) — the
written SPEF, or `null` when `--spef` was omitted (byte-identical to before
this feature existed) — and `spef_content_hash`, the `sha256:<hex>` digest of
the SPEF bytes, `null` exactly when `spef_path` is. Beside them, `spef_sha256`
(issue #9587) is the same digest as bare SHA-256 hex, `null` exactly when
`spef_path` is: the form `--backend batch` checks the SPEF it collects from
the runner against, as it does the netlist against `netlist_sha256`. A long
extraction can run on the fleet instead of this host: a request document with
`spef` under `--backend batch` returns the SPEF (see "Batch backend").

Since `schema_version` 5 (issue #9586) `spef_path` is the `{path, scope}`
envelope `file` already is, resolved against the same repo root (the checkout
containing the input layout): `{"path": "layout/block.spef", "scope": "repo"}`
when the SPEF was written inside it, `{"path": null, "scope": "external"}`
when it was written outside it or into a git-ignored directory. The report
therefore never carries the producing checkout's absolute path, so a committed
`--spef` report stays portable; the caller chose `--spef` and already knows
the file's location. `spef_content_hash` binds the report to the SPEF's bytes
instead — the SPEF is reproducible (fixed `*DATE`, issue #1627), so the digest
is the same from any checkout at one klt version (the `*VERSION` header line
names the klt version, so the digest changes on a klt pin bump even when the
parasitics did not — "Comparing SPEFs across klt pins", below). `klt sta`
reports its own `spef_content_hash` in the
same form. Reports committed at `schema_version` 4 keep the plain absolute
string (docs/json-contract.md, "Path fields: envelope vs. plain string");
`--format text` prints either shape without a traceback (`spef_path:
layout/block.spef`, or `<outside repo>` for an external SPEF). Rationale and
the #9226/#9187 precedent: `docs/json-contract.md`.

#### Comparing SPEFs across klt pins (`*VERSION`, issue #11544)

Three header lines look alike and are not the same kind of thing. The
`*SPEF "IEEE 1481-1999"` line is the **format declaration** — the standard the
file is written against, the same on every klt pin. `*DATE` is the **fixed
placeholder** above, the same on every pin too. `*VERSION` is **producer
metadata**: the klt version that wrote the file (`klt --version`'s own build
identity, `"unknown"` when no git provenance can be recovered). It is the one
line the writer derives from the klt version, so it changes on every klt
bump whether or not the extraction did: for identical parasitics, a bump
moves exactly this one line and nothing else (checked on
`sky130_fd_sc_hd__inv_1.gds` with the sky130 deck: 723 bytes at 0.10.0, 724
at 0.10.12, line 6 the only difference —
`tests/test_extract_spef_sha256.py` pins it).

`spef_content_hash` and `spef_sha256` are digests of the **original emitted
bytes**, header included, so both change on that bump along with the file —
as does any whole-file SHA-256 a gate takes itself, and the
`spef_content_hash` a `klt sta` run on that SPEF reports. A regeneration gate
that byte-compares SPEFs, or pins those digests, across a klt pin bump
therefore reports drift on **every** bump, identical parasitics or not: the
difference means "the files differ", not "the parasitics differ".

To compare **parasitics** across pins, normalize just the `*VERSION` header
in comparison copies and compare those. The committed files stay as written:

```sh
sed '/^\*VERSION /d' old.spef | sha256sum
sed '/^\*VERSION /d' new.spef | sha256sum
```

`*VERSION` occurs exactly once, in the header, and the column-0-anchored
pattern drops that line and nothing else (a `//` comment mentioning it does
not match). A header-only version difference then compares **equal**; a
changed `*CAP` or `*RES` value — copied verbatim from `parasitics.nets[]` —
still compares **different**. Normalize no more than that one line: dropping
the whole header would also hide a changed `*DESIGN`, which is a real
difference. The normalized digest belongs to the comparison copy only — it
is not `spef_content_hash` or `spef_sha256`, which stay the digests of the
original bytes, and `--backend batch` verifies the SPEF it collects against
`spef_sha256` exactly as written.

[`klt place-and-route`](place-and-route.md)'s `post_route_spef` pass writes
its SPEF with this same writer, so the same rule applies there
(["Comparing the SPEF across klt pins"](place-and-route.md#comparing-the-spef-across-klt-pins-version-issue-11544)).

### Slimming the parasitics report (`--report-parasitics {full,slim}`, issue #5816)

`--spef` and the JSON report describe **the same measurement twice**: the
SPEF is a format translation of the per-net R/C model `parasitics.nets[]`
already reports (every `*CAP`/`*RES` value is copied verbatim from it), and
each coupling capacitor appears in the JSON once *from each side of the
pair* (so summing `coupled[].capacitance_ff` across `nets[]` double-counts
— use `total_coupling_capacitance_ff`). On a routed block of a few hundred
nets with ~6k coupling capacitors, ~94% of a ~4 MB pretty-printed report is
`parasitics.nets[]` — and almost all of that is either a re-statement of
the SPEF or one constant repeated per net. A caller who wants the complete
measurement and a *committable* report should not have to commit the same
bytes twice.

`--report-parasitics slim` (requires `--spef`; meaningful only beside one)
shapes the JSON `parasitics` block down to what the SPEF does **not**
carry. Per `parasitics.nets[]` entry it drops:

- `coupled[]` — the per-side copy of every coupling capacitor (the SPEF's
  two-terminal `*CAP` rows carry the same values, bit-for-bit). The global
  `parasitics.coupling_by_layer_pair` histogram summarizes the vertical
  `levels`, same-layer `lateral_levels`, cross-layer `cross_layer_pairs` and
  poly `poly_pairs`
  from those entries.
- `hub_net` — the net's hub node spelling, which the SPEF's own
  `*D_NET`/`*CONN` node naming already encodes.
- `terminals[]`/`segments[]`/`pin_order` — **only when empty/constant**
  (the lumped model's defaults). A `--distributed-rc` net's populated
  ladder fields are per-net data no SPEF row spells out and are kept, as
  is any per-net `integrity` sub-key carrying a real finding.
- the five vacuous lumped-model `integrity` sub-keys (`open` when its
  status is the star model's `not_applicable`; `islands`/`orphan_nodes`/
  `suspicious_resistors`/`short_candidates` when `count` is 0 with empty
  `details`). The top-level `parasitics.integrity` summary — which already
  aggregates the counts — is untouched; a net with a real finding keeps
  that sub-key (and its `details[]`, which the summary does not carry).
  `integrity.capacitance` (the net's own declared-vs-emitted
  reconciliation) is always kept.

Everything else is untouched: `net`/`net_id`/`spice_name`, `resistance_ohm`,
`capacitance_ff`, `inductance_nh`, the `--parasitics-top-cell-only` shares,
`by_layer`, `resistance_graph` (`--resistance-graph`), every summary scalar
and the whole `metrics` block. Two additive fields tell a reader which
shape it is looking at:

| Field | Meaning |
|---|---|
| `parasitics.report_shape` | Always `"slim"` on a slimmed report; a `full` report carries no `report_shape` key at all (its shape is the documented default). |
| `parasitics.coupling_by_layer_pair` | Maps `"<lower_metal_index>/<upper_metal_index>"` to `{"count", "capacitance_ff"}`. For same-layer coupling, both indices equal the level from `lateral_levels` (for example, `"1/1"`); for cross-layer coupling (issue #11237) the key spells the two roles the same way, for example `"poly/0"`; `poly_pairs` (issue #12312) adds its overlaps under the same spelling and the poly sidewall as `"poly/poly"`. The histogram is `{}` when no coupling was measured. |

Each capacitor contributes one count and its full measured capacitance to
every layer pair it spans, after deduplicating the two `coupled[]` entries
for the same capacitor. A lateral-only capacitor contributes to its same-layer
buckets. Summing across buckets can count a capacitor more than once. Read
`cc_count` and `total_coupling_capacitance_ff` for the report's totals.

```
klt extract routed.gds --deck sky130 --parasitics --spef routed.spef \
    --report-parasitics slim --format json
```

A slim run's SPEF and written SPICE are **byte-identical** to a full run's
— the flag shapes the JSON only, and is applied strictly after the SPEF
writer and the `metrics` re-keying have consumed the full block.
`--report-parasitics full` (the default) is byte-identical to the output
before this flag existed; given without `--spef`, `slim` is a clean
`ExtractError`, the same convention `--def-net-connections requires
--spef` follows. The request document carries the same choice as the
`report_parasitics` string field.

### DEF-derived net names (`--def-net-names`, issue #951, Epic #700 Phase 3)

`--def-net-names` names each net the DEF names — every *routed* net from the
DEF net name its own routed metal carries, plus (issue #1488) every
**unrouted single-pin** net from the marker shape the DEF→GDS merge
synthesizes for it — rather than from GDS text labels.

**Why it exists.** Extraction's default naming source is text labels
(see "Coverage" above). On a routed GDS produced by
[`klt place-and-route`](place-and-route.md), the DEF→GDS merge emits label
texts for **top-level pins only** — 52 of them on the `gcd` corpus fixture —
so every *internal* routed net is named either by KLayout's synthesized
`$<id>` placeholder or by joining whatever standard-cell pin labels happen to
touch it (`A,X`). Neither is what the design calls that net (`_019_`,
`req_msg[3]`, …), so the `--spef` file above named nothing an STA tool could
resolve: correlation measured **0 of 981 / 1904 / 449** nets on
`gcd`/`modexp`/`mult8` when `--spef` shipped.

**Where the real names come from.** KLayout's LEF/DEF reader records each
routed-net shape's DEF net name as a **GDS shape property** —
`LEFDEFReaderConfiguration.net_property_name`, whose default is property
`1` — and GDS `PROPATTR`/`PROPVALUE` round-trips it. A routed GDS therefore
already carries the design's own net names; nothing about the artifact
needed to change to recover them. (The committed
`tests/corpus/place_and_route/gcd.gds.gz` fixture carries all **458** of
that design's DEF net names on its routed metal — which is why closing this
gap required no fixture regeneration.) This flag reads that property off the
routed-metal shapes, resolves each name to its extracted net, and renames
it, overriding the label-derived name.

**Unrouted single-pin nets (issue #1488).** KLayout stamps that property only
onto the geometry it *draws* — a `NETS` record's `ROUTED`/`NEW` wires, in the
top cell. A net with exactly one instance pin and nothing to route to (a
tie-cell output, a synthesis-inserted constant driver) has no wire, so nothing
carried its name and it reached extraction as a synthesized `$<id>`. Its only
physical presence is the standard cell's own **pin geometry**, which lives
inside the shared macro cell rather than the top cell — so no change to what
this flag reads could have found it. `klt place-and-route`'s DEF→GDS merge
now closes that from the other side: it resolves each such net's one
`(instance, pin)` connection to a placed point (the DEF component name
KLayout records on each instance, plus the LEF `PIN`/`PORT` rectangle and the
instance's placement transform) and draws a 2 dbu marker shape there carrying
the same property, on the pin's own layer, **inside** the already-drawn
conductor — so the marker is a geometric no-op for DRC/LVS/extraction and
this flag needs no special case for it. Nets the merge could not resolve
(no open_pdks layer-map file, an undeclared LEF macro/pin, a pin centre not
covered by drawn conductor) are named in that command's own
`def_net_names.unresolved_single_pin_nets` response field and keep the
`$<id>` fallback; see
[`docs/cli/place-and-route.md`](place-and-route.md).

**Composed layouts (issue #1689).** A DEF-merged macro that
[`klt gen-compose`](gen-compose.md) has placed into a larger layout keeps its
DEF net names too. KLayout stamps the property onto the routed geometry it
draws in the *merge's own* top cell, and composition places that exact cell
one level below the composed top (`<block_id>__<src_cell_name>` — hierarchy
is preserved, not flattened, when a block is placed as a whole-cell
instance), so the names live one level down rather than in the cell being
extracted. This flag reads them there: the scan covers the extraction top
cell's own shapes **plus exactly one level into each direct child cell
instance**, transforming each probe point into the composed top cell's own
coordinate frame first. Before this, extracting a composed layout with
`--def-net-names` silently degraded that block's nets to `$<id>`
placeholders. A standalone (non-composed) layout behaves exactly as before.

**Known limitation — depth 1 only.** The scan stops one level down, so a
block composed *more than one* level deep (a macro composed into a macro
composed into a macro) is not reached: its DEF net-name properties sit at
depth 2+ under the outermost composed top and those nets keep the `$<id>`
fallback. Nothing `klt` itself produces has that shape — `gen-compose` always
places a source block exactly one level below its own composed top. The bound
is deliberate rather than incidental: it preserves the false-positive guard
this flag has always had, since a property found deeper would more likely be
an ordinary standard cell's own internal annotation (property `1` carries no
guaranteed meaning outside a LEF/DEF merge) than a top-level net name.

```
klt extract routed.gds --deck sky130 --def-net-names \
  --parasitics --spef routed.spef --format json
```

**Opt-in, deliberately.** Property `1` carries no guaranteed meaning in a
GDS that did *not* come from a LEF/DEF merge, so this is never inferred:
without the flag, every layout's output is byte-identical to before the flag
existed. `klt place-and-route`'s own `post_route_spef` path passes it
internally, since it knows its GDS came from its own DEF→GDS merge.

**Never a silent no-op.** A run that opts in and finds no such property on
any routed-metal shape says so in `warnings` ("`--def-net-names` found no DEF
net-name shape property (1) …"), rather than quietly returning
default-named output that a caller might read as DEF-named. A run where some
DEF names resolve to no extracted net (geometry the deck's connectivity
graph does not join) reports those names too.

**One net per name.** A DEF net that extraction splits into several
electrically disconnected islands names one island and leaves the rest
alone, rather than minting duplicate net names into the SPICE/SPEF output —
the same posture as the duplicate-net-name limitation noted above.

### Reference net names from an LVS report (`--net-names-from-lvs`, issue #9334)

`--net-names-from-lvs <report.json>` takes a `klt lvs --format json` report
whose `status` is `"match"` and replays its
[`net_correspondence[]`](lvs.md#net_correspondence-entries) — the layout net
↔ reference net pairing the compare *proved* — onto this extraction: every
top-circuit net the correspondence covers is renamed to its **reference**
(schematic) name, and every other net keeps the name it has today.

**Why it exists.** An unlabelled net is named by KLayout's `$N` placeholder,
or from the labels and devices around it, and neither spelling survives a
layout regeneration ("Anonymous net numbering (`$N`) is NOT a stable
cross-platform contract" above). `klt lvs` still matches, but a flow that
wants design-level net names after LVS had to keep an alias table keyed on
those spellings, and a regenerated layout silently rewired it: every alias
still resolved, just to a net that was no longer the one meant, and nothing
in the extract output or the LVS result said so. The correspondence already
says which layout net is which reference net; this flag applies it, so no
alias table is needed and a stale one has nothing left to key on.

```
klt lvs lvs-request.json -o design.lvs.json
klt extract design.gds --deck sky130 --parasitics \
  --net-names-from-lvs design.lvs.json -o design.pex.spice --format json
```

where `lvs-request.json` compares the same `design.gds` against the
schematic (`{"layout": {"file": "design.gds", "deck": "sky130"},
"reference": {"netlist": "schematic.spice"}}`).

**Same inputs, same options.** The report must describe *this* layout,
extracted the way this run extracts it: run both commands with the same
net-naming options (`--def-net-names`, `--pins`, `--def-pins`,
`--top-cell-pins`, `--label-layer`, …). `klt lvs` read its layout names off
the end of those passes, and the rename looks nets up by exactly those
spellings — the `nets[].name` spelling, so an anonymous net appears as
`\$4` — and, for a name several nets share, by the attachment list, which
is read off the same extraction's own devices. A report from another
layout, or from a run with different options, fails closed (below).

**One spelling everywhere.** The rename runs after every other net-rename
pass and before anything reads a net name — the same place as the
hierarchical-name rewrite — so `nets[].name`, `devices[].nets`, the
`--parasitics` model and its synthesized leg/hub nets, the `--spef` output
and the written netlist all carry the reference name. A renamed pin net
takes its `.SUBCKT` port name with it: a port the reference names differently
from the layout's label is written under the reference name, so a testbench
instantiating the extracted cell wires to the schematic's port names.
`merged_net_labels[]` and its `warnings[]` line are keyed on the final name,
so a covered net whose layout name was a label join (`A|B`) is reported
under its reference name and no longer listed there — the same effect
`--def-net-names` and `--rename-declared-pins` have.

**Fail-closed, never a partial rename.** A report that does not describe
this extraction is an error (exit `1`) raised **before any net is renamed**
and before the netlist is written, with a documented `error.code`:

| `error.code` | Raised for |
| --- | --- |
| `lvs_report_unreadable` | The path does not exist, is a directory, is not JSON, is not a `klt lvs` report (no string `status`, no `net_correspondence` array, or a row that is not an object with `layout` and `reference` keys), is a `netgen`-engine report, which records no correspondence (`net_correspondence: []`), or is a report produced with `klt lvs --omit-net-correspondence` (issue #11147; `net_correspondence_omitted: true`, its rows dropped) — a rename would silently do nothing. The compaction is read off that echo, never inferred from an empty list: an ordinary report whose correspondence is genuinely empty is still read, and takes the zero-rename `warnings[]` path below. The message names the omission and the dropped-row count; rerun `klt lvs` without the flag. For a compacted Netgen report, the message also names the engine limitation and advises `--engine klayout`. |
| `lvs_report_not_matched` | The report's `status` is not `"match"`. Reference names are only valid for a layout LVS has verified. |
| `lvs_report_net_unknown` | A row's `layout` name is borne by no net of this extraction — the stale-report case: a different layout, or different net-naming options. |
| `lvs_report_net_ambiguous` | A `layout` name that several nets of the top circuit share and the row's `layout_structural_id` does not single out — an older report without the field, an identity none of them has, or one they all share (so the row cannot say which one it means) — or one net paired with two different reference names. |
| `lvs_report_net_conflict` | A rename that would put two nets under one name: one reference name for two layout nets, a reference name another net that keeps its name already has, or a reference name containing `.` (ngspice's hierarchy separator, issue #2145). |

A swap-shaped correspondence (`OUT` paired with `Y` while `$2` is paired
with `OUT`) is not a conflict: every name is resolved before any is
written.

**Same-named nets are resolved by identity, or refused.** Several distinct
nets can share one display name — every sibling copy of an instanced
sub-circuit's `y` pin, for instance, which the SPICE writer disambiguates as
`q|y`, `q|y$1`, `q|y$2`… only at write time. Since issue #9342 each
`net_correspondence[]` row carries `layout_structural_id`: the layout net's
own sorted `<device>.<terminal>` attachment list
([`klt lvs`, "net_correspondence[] entries"](lvs.md#net_correspondence-entries)),
which `klt lvs` reads off the very extraction this flag replays onto. A
`layout` name borne by exactly one top-circuit net renames that net, as
before; a name several bear is resolved to the one whose attachment list is
the row's identity, so six sibling `q|y` nets each take the reference name
LVS proved for *that* sibling. Nothing is guessed: a report without the
field (written before #9342), an identity none of the same-named nets has
(a report for another layout or other net-naming options), siblings wired
identically and so sharing one identity, and nets with no device terminal
all refuse the whole report (`lvs_report_net_ambiguous`), naming the case.
Give such nets distinct labels, or run both commands with `--def-net-names`
so the layout side has unique names first.

**Rows that rename nothing.** A row with `reference: null` (a layout-only
supply pin of a `gate-level-verilog` reference), one the comparer flagged
`heuristic: true` (a guessed supply pairing, not a verified one — see
[`klt lvs`'s "Supply correspondences are not validated supply
connectivity"](lvs.md#supply-correspondences-are-not-validated-supply-connectivity)),
and one naming only a pin-only stub circuit's net (`--abstract-cells`) each
name no verified top-circuit rename: the net keeps its name and the row is
tallied under `unapplied`.

**Output.** The response gains one additive block, present only when the
flag is given, so every other report is byte-identical to before the flag
existed:

```json
"net_names_from_lvs": {
  "renamed_count": 4,
  "renamed_sample": [
    { "from": "\\$10", "to": "N4" },
    { "from": "\\$4", "to": "N1" }
  ],
  "unapplied": { "no_reference": 0, "heuristic": 0, "other_circuit": 0 },
  "report_sha256": "<sha256 of the LVS report file>"
}
```

`renamed_sample` lists up to five `from -> to` entries sorted by `from`;
`renamed_count` is the full tally. `report_sha256` lets a committed
extraction say which LVS report named its nets (informational: `--check`
does not re-verify it). A row whose two names already agree renames nothing
and is counted nowhere.

**Never a silent no-op.** Every report that is *wrong* fails closed, but a
valid match can still rename nothing: an empty `net_correspondence`, rows
that were all unapplied, or rows whose reference names the layout already
bears. That run still exits `0` with the net names unchanged, and — like
`--def-net-names` when it finds no DEF property — it says so in `warnings`
rather than leaving `renamed_count: 0` as the only trace:

```
--net-names-from-lvs: no net was renamed -- the matched LVS report's net_correspondence renames nothing in this extraction (unapplied rows: no_reference 0, heuristic 22, other_circuit 0; every other row's reference name already equals its layout name) -- net names are unchanged
```

The warning is additive to any other `warnings[]` entries and appears once,
whatever the report's size. It is emitted only when `renamed_count` is `0`:
a run that renamed at least one net never carries it, even with unapplied
rows. Without the flag there is no block and no warning.

**Not replayed by `--check --rerun`.** Like the other unechoed flags ("Full
mode" below), the report path is not recorded, so a `--rerun` of a flagged
report drifts on every renamed net. Use cheap `--check`.

**Not for the runset engine.** `--engine klayout-runset` allocates its own
anonymous net numbers, independently of the curated engine's, so the flag is
refused by name there. On `--backend batch` the report is an input file:
name it in a request document (`net_names_from_lvs`), not on the command
line.

### What it does *not* do

- **Lateral (same-layer, sidewall) coupling capacitance and fringe
  shielding** are out of scope. Two wires running side by side on the *same*
  level couple to each other in the real layout; this model gives that
  exactly zero, and additionally charges each of their facing edges the full
  isolated-edge `defaultperimeter` fringe term to substrate as though the
  neighbour were not there. Both need spacing-aware neighbour geometry (a
  halo search) that the crossover pass below deliberately does not do. They
  are Stage 2b/2c of `docs/design/extract-fidelity-roadmap.md`, named
  follow-ons rather than open-ended future work. This scope is self-declared
  in the output — see "Parasitic model scope (`parasitics.model`)" below
  (issue #728).

  *Vertical* (crossover) coupling **is** modelled as of issue #760 — see
  "Vertical-overlap coupling capacitance" below — but only on *adjacent*
  metal levels: overlap on non-adjacent levels with no conductor between
  them is reported, not modelled (issue #10570, see "Non-adjacent metal
  overlap").
- **Device connectivity, as reported in `devices[]`/`nets[]`, is untouched.**
  Those two fields are built from the schematic-equivalent netlist *before*
  parasitics injection and carry their exact documented meaning whether or
  not `--parasitics` was given — no existing device instance is removed, no
  net name a caller already sees is renamed, and no pin is added or dropped.
  The netlist stays a drop-in `klt sim` `netlist`. This is **not** a claim
  that the injected SPICE leaves each device's own terminal-to-node wiring
  untouched (see below — as of issue #592 it does not, by design).
- **Per-terminal resistance is coarse, not a true routing measurement
  (issue #592).** The star topology above puts real, non-zero resistance
  in series between any two terminals on the same net — the practical gap
  #338 first documented (a driver-to-receiver or receiver-to-receiver path
  through a shared net previously carried exactly zero series resistance,
  regardless of the net's drawn geometry). What it does *not* do is
  approximate the *routed path* between two specific terminals: each leg's
  resistance is the net's total computed R weighted by one coarse per-device
  position (`Device.trans`, not a true terminal- or segment-level location),
  not a measurement of the actual copper between those two points. A full
  distributed, per-segment RC ladder (the standard PEX-style network) is a
  strictly more accurate but substantially larger undertaking, deliberately
  deferred as issue #592's own "Option 2".
- **Resistance *through silicon* between substrate taps is not in the
  netlist.** Every synthesized substrate net gets one DC-tie shunt to ground
  (see "Substrate DC reference"), so two taps 20 µm apart on the same bulk
  net are perfectly shorted in the written SPICE. `--substrate-spreading
  <net>` (issue #2561) *reports* a two-terminal closed-form estimate of that
  missing impedance — see "Substrate spreading resistance between taps" —
  but it injects nothing, and it is an estimate between one contact pair,
  not the N-terminal substrate network solve issue #2515 tracks.

### Known gap: an anonymous PMOS body net has no DC bias path (issue #555)

This is a **simulation**, not just an LVS-comparison, caveat — read it before
resimulating a `--parasitics`-extracted netlist directly, not only if you are
comparing it against a schematic reference.

"Coverage" above documents when this happens: a PMOS device's body terminal
extracts onto a **floating, anonymous net** (a KLayout-synthesized `$5`-style
name) rather than a real, named net whenever no well tie — drawn (sky130's
`tap.drawing`) or derived (gf180mcu's `tap_nplus`/`tap_pplus`, issue #1084) —
reaches that device's `nwell` island. On **gf180mcu**, before #1084 this hit
*every* PMOS unconditionally (no tap mechanism existed at all); since #1084 a
layout that draws an `Nplus`-covered `Comp` well tie, contacted to a named
net, resolves the PMOS body to that real net instead — a layout with no such
tie still hits this gap exactly as before. This is unlike the NMOS body,
which always resolves to the deck's synthesized global substrate net
(`vsubs`) via `connect_global` absent a drawn/derived substrate tie, and
unlike a PMOS body reached by a real well tie (sky130's drawn `tap.drawing` +
`well_label` pin, e.g. `VPB`, or gf180mcu's derived `tap_nplus` tie), which
resolves to that real net instead of this floating one.

The consequence for `--parasitics` (and for any direct resimulation of the
extracted netlist, with or without `--parasitics`): that anonymous net has
**no DC bias path at all** — not even the substrate/ground shunt every other
net gets. For a real PDK MOS subcircuit model (which implements its own
body-diode network, not a bare terminal), the body node's DC operating point
is left to float to whatever the source/drain-body junction diodes balance
to, rather than sitting at the real supply rail (e.g. `vdd`) every real
single-well gf180mcu design ties its PMOS wells to. Concretely: a lone PMOS
with its source driven to 0 V, resimulated directly against the real
gf180mcu model library, comes back with its anonymous body net at ~0 V DC,
not `vdd` — a full supply rail's worth of `Vsb` error, which moves every
device's threshold voltage (body effect) and, at the wrong bias point, can
forward-bias a source/drain-body junction outright. This makes a full-circuit
resimulation of an extracted gf180mcu netlist with more than one PMOS
source/drain voltage **physically wrong**, not merely imprecise — the
netlist "simulates" (ngspice converges) but the numbers it produces are not
comparable to a schematic-level netlist's.

The anonymous net's synthesized name is not left to grepping the written
SPICE body for a `$`-prefixed node: it is surfaced structurally in the JSON
response two ways —

- Every affected PMOS device's `devices[].nets["b"]` already carries the
  exact net name (e.g. `"\$5"`, backslash-escaped per "Anonymous nets are
  backslash-escaped" above, issue #1162), same as any other terminal.
- The top-level `unbiased_pmos_body_nets[]` array (see "JSON schema" below)
  flags it explicitly, one `{"device", "net"}` entry per affected PMOS
  device, plus a single aggregate prose `warnings[]` entry with the affected
  device count baked in (e.g. `"148 PMOS devices tie their body to an
  anonymous net with no DC bias path..."`, issue #599) — not one line per
  device, so `warnings[]` does not scale with the device count on a large
  design — so a caller does not have to independently discover KLayout's
  `$<n>` anonymous-net convention to detect the gap. Present (and non-empty
  when applicable) whether or not `--parasitics` was given, since the
  DC-bias gap exists either way.

**This issue does not re-bias the net.** No device-physics change is made:
the anonymous net's connectivity, and the fact that it carries no bias, are
unchanged — this is a *reporting* fix, not a fix to the underlying gap. An
opt-in flag that would actually tie the anonymous net to a named rail at
extraction time (e.g. a `--tie-well-to=<net>`-style hint, mirroring how
`klt lvs`'s `hints` accommodate deck-coverage gaps for LVS-comparison) is a
**known, deliberately deferred follow-up** — a real API design decision
(new CLI flag semantics plus extraction-time net-merging logic) intentionally
out of scope here. File a follow-up issue if your workflow needs the net
actually re-biased rather than merely flagged.

### Single-device-terminal nets (issue #596)

A net that touches exactly one device terminal — most often an MOS gate with
no driver — has no DC path from anywhere else in the netlist. Nothing about
this is invisible in the layout: it is DRC-clean, and `klt lvs` can report
`status: "match"` against a reference that carries the identical defect (a
generator-driven flow that draws the layout and writes the reference from the
same buggy source draws the same unconnected net on both sides). The failure
only shows up several stages downstream, when a transient solver reports
`singular matrix: check node <net>` against an anonymous node name — or,
worse, converges to a self-consistent but physically wrong operating point.

`klt extract --format json` detects this directly from the already-extracted
netlist: every `nets[]` entry already carries `device_count`
(`Net.terminal_count()`) and `pin` (see "JSON schema" below), so "exactly one
device terminal, not a declared pin" is a structural condition, not a
heuristic. Surfaced two ways:

- The top-level `single_terminal_nets[]` array (see "JSON schema" below)
  flags every match, `{"net", "device", "terminal", "terminal_kind"}` — one
  entry per affected net, naming the exact device and terminal that owns it.
- Up to two aggregate prose `warnings[]` entries, each with its bucket's
  count baked in (issue #599 — not one line per net, so `warnings[]` does
  not scale with the affected net count on a large design): one for every
  `"gate"` hit combined, phrased as "almost certainly an unconnected input",
  since an undriven MOS gate is essentially never intentional; and one for
  every other terminal kind combined (`"source"`/`"drain"`/`"body"`, or the
  literal terminal letter for a drawn resistor/capacitor/diode/bipolar
  device), phrased as a weaker "confirm these nets have no other intended
  connectivity", since a single-terminal source/drain/body tie can be a
  legitimate deliberately-unterminated dummy's diffusion tie.

`terminal_kind` is derived from the owning device's own terminal set: a
device with a `"g"` terminal (the one terminal name no other recognised
device class in this repo's decks uses) is treated as MOS-like, and its
`"g"`/`"s"`/`"d"`/`"b"` terminals map to `"gate"`/`"source"`/`"drain"`/
`"body"`; every other device (drawn resistor/capacitor `"a"`/`"b"`/`"w"`,
diode `"a"`/`"c"`, bipolar `"c"`/`"b"`/`"e"`/`"s"`) reports the literal terminal
key verbatim.

**Known non-detection**: this only flags a net with **exactly one** device
terminal. A gate driven by nothing but tied to one *other* gate (two
floating gates shorted together, `device_count == 2`) is not detected —
that pattern still passes `klt drc` and this diagnostic alike, since neither
tool traces DC bias paths transitively across the whole netlist.

### Dead metal (issue #676)

Geometry on the deck's routing stack — its `metals` and `vias` levels — that
joins **no** extracted net. No via lands on it, no same-layer wiring touches
it, so nothing in `nets[]` mentions it and it is invisible to this report, to
`klt lvs`, and to a resimulation of the written netlist. The only way to find
it before this diagnostic existed was to render the raw geometry and eyeball
it against the extracted nets.

It cuts both ways, which is why it is reported rather than warned about
quietly:

- **Deliberate** dead metal is common and legitimate — artwork, a logo, a
  fill or density trick, a bond-pad blank. A reviewer should be *told* that
  non-functional geometry is present, not have to discover it.
- **Accidental** dead metal is the symptom of a connection you meant to make
  and did not (or of an extraction that quietly dropped it): a routing stub
  that never reached its via, an island left behind by an edit.

Surfaced two ways:

- The top-level `dead_metal[]` array (see "JSON schema" below), one entry per
  connected **cluster** — not per drawn polygon — with the layer, bounding
  box, drawn-shape count and area, so a human can go look at it.
- A single aggregate prose `warnings[]` entry with the cluster and shape
  counts baked in (issue #599 — not one line per cluster, so `warnings[]`
  does not scale with the amount of dead geometry).

**XY overlap between adjacent layers is not connection.** The netted side of
the comparison comes from the extracted connectivity graph, which joins two
metal levels only through a declared via layer — so a met2 wire passing
directly over a live met1 wire, with no via between them, is still dead metal.
A naive `Region.interacting()` check across adjacent layers gets exactly this
wrong.

**A labelled floating cluster is not dead.** A power strap, seal ring, bond
pad or RDL segment that carries a pin label survives extraction as a real,
named, pinned net (see "Device-free labelled nets" behaviour in issue #539) —
its geometry *does* join an extracted net, so it never appears here, however
few devices it touches.

**Known interaction — dummy devices.** A device suppressed by the deck's
`dummy` marker (see "Dummy devices: the `dummy` marker layer") produces no
device, so its source/drain routing joins no net unless the layout ties it
off to a rail. A dummy left deliberately untied therefore *does* show up here
— correctly, since that geometry genuinely is absent from the netlist — but
cross-check `dummy_devices_dropped` before treating it as a routing bug.

**Known interaction — a recognised device's own internals.** Geometry a device
abstraction consumed is not dead metal, and is not reported. A recognised
sg13g2 inductor's winding is cut out of TopMetal1/TopMetal2, and the TopVia2
footprint that joined the cut metal at *both* levels is cut with it (issue
#10235) -- left in, it landed on nothing, and a block with inductors carried
hundreds of guaranteed rows for the devices' own spiral-to-underpass vias,
burying the one real floating via among them. The exclusion follows the
recognised winding and nothing else: a via that lands on it from one side
only, a floating via under the same `IND` marker, and everything under a
marker no entry recognised stay eligible, as does the part of any via that
leaves the winding for other routing. See "Spiral inductor devices".

**Scope: the routing stack only.** Device-forming layers (poly, diffusion,
well, tap) are deliberately out of scope — unnetted geometry there has its own
sharper diagnostics (`unmodelled_poly`, `single_terminal_nets`,
`unbiased_pmos_body_nets`), and the deck's own well/substrate regions are not
"routed" in a sense this comparison could judge. Geometry on a layer the deck
does not read at all is a different failure class again — see
`ignored_layers` above.

#### Committing the report: `--omit-dead-metal` (issue #5545)

`dead_metal[]` is one entry per *cluster*, and on an `--abstract-cells` run
over a standard-cell block that is one entry per *instance*: abstraction
erases a matched cell's device-recognition layers but deliberately keeps its
`contact`/`metals`/`vias` (the parent still has to reach the cell's pins), so
every abstracted cell's own internal wiring now joins no surviving net and is
correctly reported as dead. On a block of ~12k instances that is ~13.5k
entries — several megabytes of rows nothing downstream reads, re-diffed in
full every time the report is regenerated. The aggregate `warnings[]` line
already carries the number a reader acts on.

`--omit-dead-metal` (request field `omit_dead_metal`) is the opt-in
compaction, mirroring `klt erc --omit-antenna-tables`:

```bash
klt extract block.gds --deck sky130 --abstract-cells 'sky130_fd_sc_hd__*'     --omit-dead-metal --format json -o block.spice
```

- `dead_metal` is `[]` — still a list, never `null`, so a reader iterating it
  needs no new branch.
- `dead_metal_omitted` is `true`.
- `dead_metal_summary` carries the real counts, computed from the full
  per-cluster list before it was dropped.
- The aggregate `warnings[]` line keeps its cluster count, shape count and
  layer set, and changes only its tail: it names `dead_metal_summary` and
  says to re-run without the flag for the per-cluster list.
- Everything else — the written netlist, `devices[]`, `nets[]`, every other
  field, and the exit code — is identical to the unflagged run.

`dead_metal_summary` and `dead_metal_omitted` are **always present**, on
every report, flag or no flag: `dead_metal_summary` is byte-identical with
and without `--omit-dead-metal` (a zeroed summary with an empty `by_layer` on
a layout with no dead metal), and `dead_metal_omitted` is `false` unless the
flag was given. Detection is not skipped — the flag drops the rows, it does
not make extraction cheaper.

Both `--check` modes handle a flagged report. Cheap mode compares the
layout, deck and netlist hashes, and `--check <report> --rerun` replays the flag
from the committed `dead_metal_omitted`, so a report committed with
`--omit-dead-metal` reruns with it and shows no drift.

This is additive and opt-in: no `schema_version` bump, and a run without the
flag emits exactly the `dead_metal[]` and `warnings[]` it did before — the
same contract `klt erc --omit-antenna-tables` set.

### Committing the report: `--omit-nets` (issue #12481)

`nets[]` is one row per extracted net. On an `--abstract-cells` run over a
routed standard-cell block every device sits inside an abstracted cell, so
nearly every row is an anonymous `$N` net with `device_count: 0`, and once
`--omit-dead-metal` has dropped `dead_metal[]` the rows are most of what is
left. `$N` numbers move whenever the layout does, so a report committed as
a provenance record re-diffs every row each time it is regenerated. The
written netlist carries the same connectivity, and the report pins it with
`netlist_sha256` and `netlist_normalized_sha256`.

`--omit-nets` (request field `omit_nets`) is the opt-in compaction, shaped
like `--omit-dead-metal`:

```bash
klt extract block.gds --deck sky130 --abstract-cells 'sky130_fd_sc_hd__*' \
    --omit-dead-metal --omit-nets --format json -o block.spice
```

- `nets` is `[]` — still a list, never `null`: `klt signoff` recognises an
  extract report by `device_count` plus a `nets` list, and a reader
  iterating the rows needs no new branch. **Every** row is dropped, named
  nets and pins included.
- `nets_omitted` is `true`.
- `net_count` and `pin_count` keep the real counts. This is the one
  exception to `net_count == len(nets)`: read the counts, and check
  `nets_omitted` before concluding from an empty `nets` that a layout has
  no nets.
- Everything else is identical to the unflagged run: the written netlist,
  `netlist_sha256`, `netlist_normalized_sha256`, `devices[]` with their
  terminal-to-net maps, `warnings[]`, `metrics`, `parasitics.nets[]` under
  `--parasitics`, every other field, and the exit code. The rows are dropped
  last, after everything computed from them.

`nets_omitted` is **always present** on a default-engine report, `false`
unless the flag was given. A report written before the field existed, or by
`--engine klayout-runset`, has no such key, which means the same as `false`.

What goes with the rows is the per-net detail only they carry: `pin`,
`pin_index`, `device_count`, `net_id`, `structural_id`,
`label_positions_um` and, under `--safe-spice-names`, `spice_name`
(`safe_spice_names.nets` still lists every renamed net). A flow that reads
the pin list or probes a net by `structural_id` should keep the rows; the
port order is also in the written `.SUBCKT` header.

The flag has the restrictions `--omit-dead-metal` has. `--engine
klayout-runset` builds its own report and refuses it by name (exit 1).
`--backend batch` forwards it from a request document, and refuses the
command-line form like every flag outside the forwarded set.

Both `--check` modes handle a flagged report:

- Cheap mode compares the layout, deck and netlist hashes, none of which
  reads the rows. `--check <report> --netlist <file>` verifies the netlist
  byte for byte.
- `--check <report> --rerun` replays the flag from the committed
  `nets_omitted` (a JSON `true`; anything else reruns with the rows), so
  the fresh report is compact too and `fresh.nets_omitted` is `true`.
- The `--rerun` comparison renames each anonymous net by its device
  attachments before diffing (see "Field classes" below). It normally
  reads the names to rename from `nets[]`. In a compact report it reads
  them from `devices[].nets` instead. The result is the same:
  a net attached to a device that is only renumbered in `devices[]`,
  `single_terminal_nets[]` or `unbiased_pmos_body_nets[]` is not drift,
  even when several are renumbered and `single_terminal_nets[]`, listed by
  raw net name, changes order. A terminal moved to another net, a changed
  `net_count`, or an alias that does not follow from the net it is filed
  under (see "Field classes") is. Each `--safe-spice-names` alias is checked
  where it stands, in a `spice_name` or in `safe_spice_names.nets`; the same
  text elsewhere, such as a cell called `n_2`, is not an alias and is not
  renamed.
- A full report that predates `nets_omitted` still reruns as `match`: the
  comparison treats a missing key and `false` alike.

`--abstract-cells` itself is not replayed by `--rerun` (see "Full mode"
below), so a report made with it drifts there with or without the rows. Use
cheap mode for those.

This is additive and opt-in: no `schema_version` bump, and a run without the
flag emits exactly the `nets[]` it did before, plus `nets_omitted: false`.

### Nets joined to the substrate (`nets[].substrate_globals`, issue #11145)

A net that reaches a drawn substrate tap (a p+ tap outside every n-well) is
tied to the substrate, whatever it is labelled: `VSS` on an ordinary tapped
layout, for example. It keeps its own label, and its ground capacitor still
returns to the synthesized `vsubs` node, which the netlist writes as a separate
node. When no second label shares the substrate, nothing else in the report
shows the join.

`--parasitics` therefore reports it, read from the extracted connectivity and
not from any net name:

- Every `parasitics.nets[]` entry has a `substrate_globals` list. It names the
  substrate globals the net is joined to (`["vsubs"]`, or `["vsubs_iso0"]` for
  a tap inside an isolation island), and is `[]` for every other net. A tap
  inside an n-well ties the well, not the substrate, and is not listed.
- `warnings[]` gains **one** entry per run when any net is joined, giving the
  count and naming up to five of them.
- The ground capacitor is **flagged, not omitted**. `capacitance_ff`, the
  totals and the netlist cards are the same as before. To remove the card for
  one net, use `--parasitic-variant drop-c-ground:<net>`.

A net labelled with the substrate global's own name (`vsubs`) is the capacitors'
return node. It has no ground capacitor, no `nets[]` entry and no warning. A
second label on the substrate (`merged_net_labels`) is not needed for the
marking and does not replace it. ASAP7 FinFET extraction connects no drawn
substrate tap, so every entry there reports `[]`.

### Substrate DC reference (issue #1263, node scope: issue #1503)

Every ground capacitor `--parasitics` injects hangs off the deck's
`substrate_net` (`vsubs` for both sky130 and gf180mcu). That net is
*synthesized* — KLayout's `connect_global` mints it, and any
`<substrate_net>_iso<n>` per-isolated-region variant (see
"Per-isolated-region NMOS substrate scoping"), out of nothing; no layout can
draw a label for it. So
nothing in the layout gives it a defined DC value, and a testbench that
`.include`s the extracted file and `X`-instantiates its `.SUBCKT` (the
convention documented under "Verified compatible with `klt sim`'s netlist
convention" below) used to hand ngspice a node whose only connections were
capacitors:

```
Warning: singular matrix:  check node xdut.vsubs
Warning: Dynamic gmin stepping failed
Warning: True gmin stepping failed
Warning: source stepping failed
```

ngspice's gmin/source-stepping recovery sometimes still returns *a* number,
but not a reproducible one — so the failure mode was a silently
untrustworthy post-layout result rather than a hard error. Being a promoted
pin did not help either: `make_top_level_pins()` promotes the substrate net
like any other named net *when* it already existed at promotion time (e.g. a
MOS body terminal strapped it during device extraction) — but the net this
section is about is minted by `--parasitics` itself, *after* pin promotion
already ran, so it was never a pin-promotion candidate in the first place.

**`--parasitics` writes a DC tie, and gives each net exactly one scope.** For
every synthesized substrate identity in the extraction — the deck's
`substrate_net` *and* each `_iso<n>` variant — one large shunt resistor to
SPICE's global ground node `0` is written **inside** the `.SUBCKT` body (issue
#1263 — it gives the node a defined DC value, so the DC solve converges even
when nothing else touches it). How a testbench reaches the net depends on
whether it is a port:

| The net is | When | `.GLOBAL` card | The testbench reaches it through |
|---|---|---|---|
| a `.SUBCKT` port (`scope: "port"`) | a pin was promoted for it, e.g. a MOS body terminal sits on it | none | the node the instance line connects to that port |
| not a port (`scope: "global"`) | no pin was promoted for it, e.g. a cell with no device | written once, before the first `.SUBCKT` | the top-level node of the same name |

A port:

```spice
.SUBCKT sky130_fd_sc_hd__inv_1 A VGND VPB VPWR Y vsubs
...
CY Y vsubs 2.3966e-16
Rvsubs_dctie vsubs 0 1e+12
.ENDS sky130_fd_sc_hd__inv_1
```

`Xdut a vgnd vpb vpwr y 0 sky130_fd_sc_hd__inv_1` grounds that instance's
substrate; a named node in the last position drives it.

Not a port (issue #1503):

```spice
* extracted by klt extract --deck sky130
.GLOBAL vsubs

.SUBCKT TOP AGR VIC
...
CAGR AGR__par vsubs 2.9498e-16
Rvsubs_dctie vsubs 0 1e+12
.ENDS TOP
```

Without the card, a top-level `vsubs` and the instance's flattened `x1.vsubs`
are two distinct nodes, so a testbench could not reach the substrate at all.
With it they are one. Verified end to end by
`tests/test_extract.py::test_parasitics_substrate_global_net_reaches_x_instantiated_testbench`,
which pulses the top-level `vsubs` node through an `X`-instantiated DUT and
measures the coupled voltage on a net that connects to `vsubs` only through its
own parasitic capacitor.

**Never both (issue #11838).** ngspice resolves a `.global` name **ahead of**
a subcircuit's formal ports, so a card for a net that is also a port would
silently override whatever the instance line connects the port to, with no
warning. The same precedence applies to cards this file does not contain:

- A testbench that declares `.global vsubs` itself overrides the port: the
  substrate follows the top-level `vsubs` node whatever the instance line says.
  Drop that declaration to use the port.
- A `.GLOBAL` card covers the whole deck. A testbench that includes a
  port-less extraction beside a port-bearing one gives the second one's port
  the same override. `klt pex` with several `--top` values handles this (see
  [`pex.md`](pex.md#the-combined-netlist)); a hand-assembled deck has to
  rename that formal port in one file.
- Within one written file, a child or `--abstract-cells` stub pin spelled like
  a global net would be overridden too. Its formal name is written
  `<name>__port` (with more `_` if that is taken). Instance lines bind
  positionally, so the connection is unchanged. The main deck's extract
  report includes `global_port_renames` when this happens. It maps each
  lowercased subcircuit name to its original port names (case-folded) and
  their written aliases. A replacement definition you supply for the stub
  must not name a formal after the global net.

Design notes, and what this does *not* change:

- **Why `.GLOBAL` at the top of the file, not inside the `.SUBCKT` body.**
  ngspice's own `.global` semantics say the card may appear anywhere and
  applies netlist-wide regardless of position — so writing it once, before
  the first `.SUBCKT`, keeps the written file's own `.GLOBAL` card in the
  conventional top-level position most PDK-extracted netlists use, while
  still covering every circuit and instantiation in the file. (Earlier
  revisions of this page said a `.global` card inside a `.SUBCKT` body was
  disallowed; issue #1503 resolves that by placing it outside the body
  instead of relaxing the rule.)
- **The pin interface is untouched.** No pin is created, promoted, or
  demoted; `pin_count`, the `.SUBCKT` header, `net_count`, `device_count`,
  `devices[]` and `nets[]` are all byte-identical to what they were before
  issue #1263 (a top-of-file `.GLOBAL` directive is not a pin declaration).
  In particular `klt pex`'s
  `pin_count_mismatch` / `flat_dut_mismatch` diagnostics read exactly the
  same interface they always did.
- **It is idempotent with a hand-authored tie.** A testbench that already
  supplies its own `.global vsubs` + `Vsubs vsubs 0 DC 0` (or ngspice's
  blanket `.options rshunt=1e12`) keeps working unchanged — 1 Tohm in
  parallel with an ideal source draws ~1.8 pA at a 1.8 V rail, a duplicate
  `.global vsubs` declaration is itself harmless (ngspice tolerates
  re-declaring the same name global), and the shunt card lives in the
  subcircuit's own namespace so there is no instance-name collision.
  Existing testbenches do **not** need to remove their workaround — unless
  they want a `vsubs` *port* to decide the substrate node (see above).
- **It is harmless where nothing floats.** On a node with a real DC path a
  1 Tohm leak is below every simulator tolerance — the same property that
  makes ngspice's own `.options rshunt` safe. Verified by
  `tests/test_extract.py::test_parasitics_substrate_dc_tie_is_harmless_where_nothing_floats`,
  which A/Bs the identical extraction with and without the shunt card.
- **It is a DC anchor, not an AC ground.** 1 Tohm against a fraction of a
  femtofarad is an RC time constant of ~0.1 s, so within any realistic
  transient the substrate node still *floats in AC* by default. A
  measurement that needs `vsubs` held at a real 0 V reference (e.g. any
  coupling-capacitance measurement, where a floating substrate node would
  create its own aggressor→victim path through two series capacitors) must
  still tie it explicitly in the testbench — `Vvsubs vsubs 0 DC 0`, as this
  page's own examples do. For a port, that line reaches the instances whose
  port is connected to `vsubs` (or connect the port to `0` directly); for a
  global net it reaches every instantiation from one place.
- **It is not a parasitic.** `parasitics.r_count` /
  `parasitics.total_resistance_ohm` count *extracted* resistance only and do
  not include these cards; they are reported separately in
  `parasitics.substrate_dc_tie` (below). A consumer that cross-checks
  "`R` cards written" against `r_count` must exclude the devices named
  there.
- **The chosen node scope is reported in JSON, not just inferable from the
  SPICE text.** `parasitics.substrate_dc_tie.nets[].scope` and
  `node_scope` are the machine-readable surface for this — see the field
  table below. Both describe the flat netlist; a `--subcircuit` slice decides
  its cards from its own pins.

### Substrate tie value (`--substrate-tie-ohms`, issue #3089)

**By default the tie above leaves the substrate capacitively floating in
transient analysis.** The `1e12` ohm shunt only gives the DC solve a
reference; with a time constant of ~0.3 s against a cell's femtofarad
substrate capacitance, nothing holds the node during a transient, so
net-to-substrate capacitors couple switching nets onto it and any device
bulk wired to it moves with it. A free-running oscillator measured with the
default versus a 1 mohm tie shifted its frequency by -6.2 % to +7.4 %
depending on the PVT corner — the same order as the parasitic effect being
measured, so which part of a post-layout delta is layout and which is this
modelling choice cannot be told from the netlist alone.

`--substrate-tie-ohms <ohms>` (requires `--parasitics`; `>= 0`, finite) sets
the tie value for every synthesized substrate net:

```
klt extract cell.gds --deck sky130 --parasitics --substrate-tie-ohms 1e-3
```

writes `Rvsubs_dctie vsubs 0 0.001`. `0` requests a **hard tie** (substrate
node DC-fixed at ground). SPICE has no zero-ohm resistor (ngspice rejects or
clamps it), so a hard tie is written as a 1 mohm resistor (the same value
the measurement above used); `parasitics.substrate_dc_tie.mode` is `"hard"`
and `resistance_ohm` is `0.001`. Tying to a net other than ground is not
supported.

The chosen tie and its consequence are stated in the written netlist's
`--parasitics` header comment (a `* - substrate tie: …` line) and in
`parasitics.substrate_dc_tie.resistance_ohm`/`mode`. Omitting the flag is
byte-identical to before it existed, apart from that additive header line
and `mode` field. `klt pex` forwards the flag.

### Substrate spreading resistance between taps (`--substrate-spreading`, issue #2561)

The DC tie above is one shunt to ground per *synthesized substrate net*.
Nothing in that model carries a distance-dependent impedance **between two
tap locations on the same net**: draw two substrate taps 20 µm apart, strap
them on metal, and the extracted netlist says they are perfectly shorted —
through silicon as well as through the strap. That is wrong, and for
substrate-coupling questions (a noisy digital tap injecting into an analog
tap's local bulk potential) it is wrong in the direction that hides the
problem.

`klt extract --parasitics --substrate-spreading <net>` puts a number on it:

```bash
klt extract block.gds --deck sky130 --parasitics \
    --substrate-spreading VSUBRING --format json
```

```
substrate_spreading: net=VSUBRING  taps=2  pairs=1  R=254240.1275557032..254240.1275557032 ohm  (rho=10.0 ohm-cm, two-terminal estimate, not a network solve)
```

#### Scope: a two-terminal *estimate*, not an N-terminal network solve

**This does not close issue #2515**, which asks for the general case: a
resistive network between arbitrary tap sets, solved with the finite
substrate shared between every terminal. Read the caveats before using a
number from this block:

- **Two contacts is the whole model.** The closed form below is derived for
  exactly two circular contacts on a semi-infinite half-space. On a net with
  more than two taps, *every pair* is reported and the block sets
  `pairwise_approximation: true`. Each pair is individually a valid
  two-terminal estimate; the **set** of them is not a network. They are not
  simultaneously realisable, because each is computed as though the other
  taps were absent, so the current sharing between three or more taps in the
  same bulk is unmodelled. (Issue #2561 allowed either rejecting an
  over-two request or reporting every pair; every pair is reported, because
  rejecting would make the capability useless on real geometry — a
  substrate tie is normally a ring or a row of taps, never exactly two.)
- **No solver is involved and none could be reused.** `klt mom`'s PEEC
  resistance path restricts every conductor to a bar-shaped box whose
  current flows along one axis (see `docs/cli/mom.md` → "The
  bar-shaped-conductor MVP restriction"); current spreading radially out of
  a contact into bulk has no such axis, so it is out of that solver's scope
  by construction, not merely untested. A true volumetric N-terminal solve
  belongs to the open FEM epic #708.
- **Nothing is injected into the netlist.** This is a *reported* number
  only: no `R` card is written, `parasitics.r_count` /
  `total_resistance_ohm` are unchanged, and `parasitics.substrate_dc_tie`
  is untouched. The block quantifies the impedance the written model omits;
  it does not silently change what you simulate.

#### The closed form

For two circular contacts of radii `a1`/`a2`, centre-to-centre separation
`d`, on a semi-infinite half-space of resistivity `rho`:

```
R = rho/(4*a1) + rho/(4*a2) - rho/(pi*d)
```

The two self terms are Holm's classic constriction (spreading) resistance —
the `d → ∞` limit, where the pair is just two independent contacts in
series. The third is the mutual term: far from a contact its current
distribution is indistinguishable from a point source, whose half-space
potential is `rho*I/(2*pi*r)`, so each contact depresses the other's
potential by `rho*I/(2*pi*d)`. Full derivation:
`src/klayout_tools/substrate_resistance.py`'s module docstring.

Drawn taps are rectangles, not discs. Each connected tap cluster (merged
first, so two abutting drawn boxes are one contact) is reduced to the
**equal-area disc**: `a = sqrt(area/pi)` from the cluster's true polygon
area, positioned at its bounding-box centre.

#### Accuracy regimes, reported per pair

Each pair carries a `regime` and an `exceeds_half_space_depth` flag rather
than a bare number:

| `regime` | When | What you get |
|---|---|---|
| `far_field` | `d >= 5 * (a1 + a2)` | The validated regime. `tests/test_substrate_resistance.py::test_point_source_mutual_term_is_within_one_percent_in_far_field` integrates the exact half-space Green's function over the real disc current density at exactly this threshold and measures the point-source truncation error at **under 1 %** of the mutual term (which is itself a small correction to the total). |
| `near_field` | `a1 + a2 <= d < 5 * (a1 + a2)` | Still reported — it remains far better than the shorted-to-zero value the model has otherwise — but the mutual term is no longer 1 %-accurate, so treat it as order-of-magnitude. A note saying so is attached to the pair. |
| `overlapping` | `d < a1 + a2` | `resistance_ohm: null`. The two-disc derivation assumes two disjoint equipotential contacts. **Zero separation** is likewise refused, not clamped: the mutual term diverges there, while two coincident contacts are physically one contact whose resistance to itself is zero — returning either would be an artefact the caller could not tell from a physical answer. |

`exceeds_half_space_depth: true` is an independent flag, set when
`d > 0.5 * substrate_thickness_um`: beyond that the wafer's back surface —
which the semi-infinite half-space assumption ignores entirely — starts to
matter. The value is still reported, with a note.

#### Provenance: the resistivity is cited, never invented

`rho` comes from the curated PDK stackup's substrate entry (issue #2560),
and the block echoes `resistivity_ohm_cm`, `substrate_thickness_um`,
`pdk_family` **and that entry's full `source` string** — which, for both
curated families today, states in as many words that 10 ohm-cm is a textbook
typical value for a lightly-doped p-epi layer rather than a figure the open
PDK itself publishes. The reported ohms are therefore traceable back to a
judgeable input instead of an opaque constant. Read that `source` before
quoting a number from this block in a design decision.

A deck whose PDK family has no curated stackup, or a curated one that states
no resistivity (asap7, issue #10062), reports `resistivity_ohm_cm: null` and
every `resistance_ohm: null`, with the tap geometry still reported and a
warning naming the gap. **No default resistivity is substituted** — that
would produce exactly the opaque constant this feature exists to replace.

#### Order of magnitude: why the numbers look large

A single sky130 tap contact is a fraction of a micrometre across. In
10 ohm-cm silicon, `rho/(4*a)` for `a ≈ 0.2 µm` is over 100 kΩ *per
contact*, and two such contacts in series dominate the pair regardless of
how far apart they are. That is real physics, not a unit slip: it is
precisely why production layouts tie the substrate with tap **arrays** and
continuous guard rings rather than isolated contacts. A pair of large,
many-contact tap rings reduces to a much smaller equal-area-disc resistance.

#### Other behaviour worth knowing

- **Requires `--parasitics`.** Given without it, that is an error, not a
  silent no-op — the block is reported inside `parasitics`.
- **A name matching no net, or a net with no drawn substrate tie, is an
  error.** An empty block would read as "the resistance is negligible"; an
  error reads as "nothing was measured", which is what actually happened.
- **The tap layer is the one extraction already uses.** Contacts are read
  off the `tap_substrate` region — the deck's `tap` layer outside every
  `nwell`, or the `tap_nplus`/`tap_pplus`-derived equivalent for a family
  that draws no dedicated tap mask (see "Deriving a tap region with no
  dedicated tap layer") — the same geometry that resolves the NMOS body
  terminal. No separate detection path.
- **One label, several islands.** As with `--mom-net`, a name shared by
  several electrically distinct nets measures the lowest-`net_id` one and
  says so in `warnings`.
- **Tap count is capped at 32** (496 pairs). Above that the 32
  largest-area taps are paired and `truncated: true` plus a warning is set —
  pairwise reporting is quadratic, and it is an approximation regardless.

### JSON `parasitics` block

`--parasitics` adds a top-level `parasitics` field (an additive, independently
optional field — `null` when the flag is omitted). The existing
`device_count` / `net_count` / `devices[]` / `nets[]` keep their exact
schematic-equivalent meaning whether or not the flag is given; the parasitic
R/C are **not** counted as devices and the internal/leg nodes are **not**
counted as nets.

**Breaking shape change, `schema_version` 1 -> 2 (issue #592):** each
`nets[]` entry's `internal_node` field is replaced by `hub_net` and a new
`terminals[]` array, and `r_count` now counts every emitted resistor (one or
more per net) rather than always equalling `c_count`. See
`docs/json-contract.md`.

**Additive fields, no `schema_version` bump (issue #760):**
`nets[].coupled[]`, `cc_count`, `total_coupling_capacitance_ff`, and
`overlap_pairs_without_coefficient[]` are new; no documented field is renamed
or retyped, and `c_count` keeps its meaning. The `model.coupling` *value*
changes (it no longer reads `"not modelled"`) — an additive behavior change
per `docs/json-contract.md`'s pre-1.0 caveat, recorded in `CHANGELOG.md`
rather than versioned, the same treatment issue #547's material R/C value
change got. Values of `nets[].capacitance_ff` and `total_capacitance_ff` move
(crossover charge relocates to the new coupling term) without their
definitions changing.

**Additive field, no `schema_version` bump (issue #11236):**
`coefficient_file` (`{name, path, sha256}`) is present only when
`--parasitics-file` was given; it names the file whose tables produced every
R and C in the block. See "Parasitic coefficients from a file" above.

**Additive field, no `schema_version` bump (issue #12122):**
`resistance_temperature` is present only when `--resistance-temperature-c` was
given; every resistance in the block is then the value at that temperature. See
"Parasitic resistance at a temperature" above.

**Additive field, no `schema_version` bump (issue #798):** `mom_crosscheck`
is new (`null` unless `--mom-net` was given). When `--mom-net` names a net,
that net's `capacitance_ff` (in both `nets[]` and the written SPICE, and
therefore also in `total_capacitance_ff`) becomes the `klt mom`-solved value
instead of the lumped-RC one — a material value change, but strictly
opt-in and per-net, and recorded in `CHANGELOG.md` per the same
pre-1.0-caveat precedent issue #547's R/C value change and issue #760's
`model.coupling` value change already established. `--mom-net` omitted (the
default) leaves every field byte-identical to before this feature existed.

**Additive field, no `schema_version` bump (issue #811):**
`mom_crosscheck.net_id` is new — it names the net *object* the solve
measured, so a `--mom-net` label shared by several distinct islands is no
longer ambiguous in the report. No documented field is renamed or retyped,
and single-island nets (every `--mom-net` value with one match) report
exactly the same numbers as before.

**Additive fields, no `schema_version` bump (issue #976):** `critical_nets`
and `nets[].coupled[].lateral_levels` are new; no documented field is
renamed or retyped. `--critical-net` omitted (the default) leaves every
field byte-identical to before this feature existed — `critical_nets` is
simply `[]` and every `lateral_levels` is `[]`. The `model.coupling` *value*
changes again (it now also describes the `--critical-net`-scoped lateral
case), the same "additive behavior change, recorded in `CHANGELOG.md`"
treatment issue #760's own `model.coupling` change got.

**Additive fields, no `schema_version` bump (issue #977):**
`distributed_rc` and `nets[].rc_model`/`nets[].segments[]` are new; no
documented field is renamed or retyped. `--distributed-rc` omitted (the
default) leaves every field byte-identical to before this feature existed —
`distributed_rc` is simply `false`, every `rc_model` is `"lumped"`, and
every `segments` is `[]`. **Given**, a distributed net's own
`nets[].terminals[]` entry *shape* changes (see "Distributed (multi-segment)
RC ladder for critical nets" above) — a per-net, per-flag shape difference
rather than a global rename, so `nets[].terminals[]`'s documented meaning is
otherwise unchanged for every non-distributed net (still the overwhelming
majority of any run). The `model.resistance` *value* changes (it now also
describes the `--distributed-rc` ladder case), the same "additive behavior
change, recorded in `CHANGELOG.md`" treatment `model.coupling`'s own changes
got.

**Additive fields, no `schema_version` bump (issue #988):** `l_count`,
`total_inductance_nh`, `nets[].inductance_nh`, and `mom_rlc_override` are
new; no documented field is renamed or retyped. `--mom-rlc-net` omitted (the
default) leaves every field byte-identical to before this feature existed —
`l_count` is simply `0`, `total_inductance_nh` is `0.0`, every
`nets[].inductance_nh` is `0.0`, and `mom_rlc_override` is `null`. **Given**
`--mom-rlc-resistance-ohm`/`--mom-rlc-capacitance-ff`, the named net's
`resistance_ohm`/`capacitance_ff` (in `nets[]`, the written SPICE, and
therefore also `total_resistance_ohm`/`total_capacitance_ff`) become the
substituted values instead of the lumped-RC ones — a material value change,
but strictly opt-in and net-scoped, recorded in `CHANGELOG.md` per the same
pre-1.0-caveat precedent issue #798's own `--mom-net` swap already
established.

**Additive field, no `schema_version` bump (issue #1263, extended by issue
#1503):** `substrate_dc_tie` is new — no documented field is renamed or
retyped, and every existing count/total keeps its exact meaning (the tie
cards are *not* counted in `r_count`/`total_resistance_ohm`). The written
SPICE gains one `R<net>_dctie <net> 0 1e+12` card per synthesized substrate
net inside the `.SUBCKT` body, plus (issue #1503) one `.GLOBAL <net> ...`
card written once, before the first `.SUBCKT` — both additive behavior
changes recorded in `CHANGELOG.md` rather than versioned, per the same
pre-1.0 caveat issue #547's R/C value change established. `substrate_dc_tie`
also gains the additive `node_scope` field. Issue #11838 then limits the
`.GLOBAL` card to nets that are not ports, adds `nets[].scope`, and lets
`node_scope` (until then always `"global"`) also read `"port"` or `"mixed"`.
See "Substrate DC reference" above.

**Additive fields, no `schema_version` bump (issue #2764):** the
`integrity` summary and each `nets[]` entry's inline `integrity` block are
new — no documented field is renamed or retyped, every existing count,
total and verdict keeps its exact meaning, and the diagnostics are
**status values, not exceptions**: an agent branches on them, and a
reported finding never changes `status` or adds a warning. See "Parasitic
network integrity" below.

**Additive field and a corrected value, no `schema_version` bump (issue
#9314):** each `nets[]` entry gains `spice_name` — the written deck's
spelling of that entry's net, beside the unchanged bare-label `net`. One
label drawn on several disconnected nets is written as the distinct nodes
`NAME`, `NAME$1`, `NAME$2`, ... (`NAME_1`, ... under
`--safe-spice-names`), and `spice_name` names each entry's own node, so a
reader attaching the report's per-net R/C to the deck no longer collapses
those nets. For those nets `hub_net` becomes the deck's spelling of the hub
node the same way (it was the bare label for every one of them, while the
deck carried several). A net whose label is drawn **once** keeps the
`hub_net` it always had — the report's own spelling, so a consumer joining it
to the logical net name keeps its join — even where the writer escapes the
label (`A-B` is written `A\x2dB`) or the safe-name pass renames it (`A_B`);
the deck's spelling of such a net is `spice_name` alone. A net whose label is
plain and unique is unchanged apart from the new field. `terminals[].leg_net`,
`segments[]` and `coupled[].net` keep the report spelling they had (see the
`hub_net` row below).

**Additive field, no `schema_version` bump (issue #9407):**
`leg_resistance_spread` is new and **present only when at least one group is
flagged** -- a lumped star whose same-model/W/L, same-role leg terminals
differ by more than 1.5x (see "Leg-resistance spread across matched
devices" above for the grouping rule and the field table). No documented
field is renamed or retyped and no extraction number moves; a run with
nothing to flag carries neither the field nor its `warnings` entry, so its
output is byte-identical to before this feature existed. A consumer must
treat the key as optional.

**Additive field, no `schema_version` bump (issue #11145):** each `nets[]`
entry gains `substrate_globals` (see "Nets joined to the substrate" above),
and a run with a non-empty one carries one new `warnings[]` entry. No
documented field is renamed or retyped, no extraction number or netlist card
moves, and `model_revision` is unchanged.

```json
"parasitics": {
  "r_count": 6,
  "c_count": 4,
  "cc_count": 1,
  "l_count": 0,
  "total_resistance_ohm": 3050.7818,
  "total_capacitance_ff": 5.400116,
  "total_coupling_capacitance_ff": 0.171301,
  "total_inductance_nh": 0.0,
  "nets": [
    {
      "net": "Y",
      "net_id": 42,
      "spice_name": "Y",
      "resistance_ohm": 1169.7827,
      "capacitance_ff": 1.910204,
      "inductance_nh": 0.0,
      "hub_net": "Y",
      "by_layer": [
        { "layer": "metal0", "resistance_ohm": 526.291, "capacitance_ff": 1.203102 },
        { "layer": "metal1", "resistance_ohm": 643.4917, "capacitance_ff": 0.707102 }
      ],
      "terminals": [
        {
          "device": "$1",
          "terminal": "D",
          "leg_net": "Y__t0",
          "resistance_ohm": 526.291
        },
        {
          "device": "$2",
          "terminal": "D",
          "leg_net": "Y__t1",
          "resistance_ohm": 643.4917
        }
      ],
      "coupled": [
        {
          "net": "A",
          "capacitance_ff": 0.171301,
          "levels": [[0, 1]],
          "lateral_levels": []
        }
      ],
      "integrity": {
        "open": {
          "status": "not_applicable",
          "reason": "lumped model: terminal legs attach to the hub by construction; no distributed segments to check connectivity over",
          "disconnected_count": 0,
          "disconnected_terminals": [],
          "details_truncated": false
        },
        "islands": { "count": 0, "details": [], "details_truncated": false, "reason": null },
        "orphan_nodes": { "count": 0, "details": [], "details_truncated": false, "reason": null },
        "suspicious_resistors": { "count": 0, "details": [], "details_truncated": false, "reason": null },
        "short_candidates": { "count": 0, "details": [], "details_truncated": false, "reason": null },
        "capacitance": {
          "status": "pass",
          "declared_ff": 1.910204,
          "computed_ff": 1.910204,
          "delta_ff": 0.0,
          "reason": null,
          "tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 }
        }
      },
      "substrate_globals": []
    }
  ],
  "metals_without_coefficient": [],
  "overlap_pairs_without_coefficient": [],
  "unmodelled_overlaps": [],
  "unmodelled_overlap_by_layer_pair": {},
  "mom_capacitor_metal": null,
  "critical_nets": [],
  "distributed_rc": false,
  "mom_rlc_override": null,
  "substrate_dc_tie": {
    "resistance_ohm": 1000000000000.0,
    "nets": [{ "net": "vsubs", "device": "Rvsubs_dctie", "scope": "global" }],
    "node_scope": "global"
  },
  "substrate_spreading": null,
  "integrity": {
    "short_threshold_ohm": 1.0,
    "cap_tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 },
    "max_detail_items": 20,
    "nets_checked": 1,
    "nets_with_findings": 0,
    "open_nets": 0,
    "island_components": 0,
    "orphan_nodes": 0,
    "suspicious_resistors": 0,
    "short_candidates": 0,
    "capacitance_mismatches": 0
  },
  "model": {
    "capacitance": "net-to-ground for every net's own (non-coupled) area/perimeter, plus net-to-net for the vertical-overlap coupling `coupling` describes below -- a coupled net pair gets a direct capacitor between their two hub nodes, not just capacitors to the deck's ground/substrate net",
    "coupling": "vertical overlap (crossover) unconditionally -- where one net's conductor on an adjacent metal level sits directly over another *distinct* net's conductor, that overlap area is charged between the two nets instead of to ground (issue #760) -- plus lateral (same-layer, sidewall) coupling, but only for a net pair naming one of the caller's declared `--critical-net` nets (issue #976): facing-edge length within that layer's own minimum-spacing lookback is charged between the two nets, *additively* (not deducted from either net's substrate fringe term, unlike the vertical case -- a known simplification). Any same-layer pair with neither side named `--critical-net`, and fringe shielding in general, are still not modelled",
    "resistance": "single lumped series resistance per net, counted from the sheet resistance of the net's conductor fragments (poly and the metal stack) only -- contact and via (cut) resistance is not part of the written star or ladder, although a terminal's own contact or via stack sits in series with its leg: each net's `cut_landings[]` lists the landings left out with the deck's per-cut ohms (`null` where it curates none), `unlisted_cut_count` counts the net's other cuts, and `--resistance-graph` prices the landings between conductor roles it models into its terminal-pair matrix (issue #10571). The total is distributed as a star across that net's device terminals (issue #592) -- not a per-segment, distributed RC ladder, *unless* `--distributed-rc` names this net via `--critical-net` (issue #977, Epic #709 Phase 2b): then the net's terminals are ordered along their approximate physical spread and its total R/C is broken into a chain of per-segment resistors (segment length proportional to inter-terminal distance) with a ground capacitor at each terminal node (proportional to its adjacent segment length/2), instead of one star hub -- still an approximation (terminal position is a device-placement proxy, not true per-segment routing geometry), but a strictly finer-grained one than the single-hub star",
    "frequency": "quasi-static -- one frequency-independent R and C per net; no skin effect, no distributed transmission-line behavior"
  }
}
```

| Field                  | Type            | Description                                                                                     |
| ---------------------- | --------------- | ------------------------------------------------------------------------------------------------- |
| `r_count`              | integer         | Total number of parasitic resistors emitted across every net — one per `terminals[]` entry (star topology, issue #592), or exactly one for a net with no device terminal (the pre-#592 Γ-shunt fallback). `>= c_count` whenever any net has more than one terminal. Does **not** include the substrate DC-tie resistors (issue #1263) — those are counted in `substrate_dc_tie.nets[]` instead. |
| `c_count`              | integer         | Number of **ground** capacitors emitted — always one per `nets[]` entry, unchanged since issue #216. Coupling capacitors are *not* counted here; see `cc_count`. |
| `cc_count`             | integer         | Number of **coupling** capacitors emitted (issue #760) — one per distinct coupled net pair. `0` when the layout has no inter-net vertical overlap, or the deck curates no overlap coefficients. |
| `l_count`              | integer         | Additive field (issue #988). Number of series inductors emitted — `0` unless `--mom-rlc-net`/`--mom-rlc-inductance-nh` was given, in which case `1` (this feature adds at most one net's worth). |
| `total_resistance_ohm` | number          | Sum of each net's *total* series resistance (ohms) — the same value as summing `nets[].resistance_ohm`, not `nets[].terminals[].resistance_ohm` (which sums back to the same per-net total, modulo the negligible per-leg minimum-resistance clamp). |
| `total_capacitance_ff` | number          | Sum of the emitted ground capacitances (femtofarads).                                             |
| `total_coupling_capacitance_ff` | number | Sum of the emitted coupling capacitances (femtofarads), each pair counted **once** (issue #760). Summing `nets[].coupled[].capacitance_ff` instead double-counts, since every pair is reported from both endpoints. |
| `total_inductance_nh`  | number          | Additive field (issue #988). Sum of `nets[].inductance_nh` (nanohenries) — `0.0` unless `--mom-rlc-net`/`--mom-rlc-inductance-nh` was given. |
| `nets`                 | array\<object\> | One entry per net carrying parasitics, sorted by `net` for deterministic output. See below.       |
| `metals_without_coefficient` | array\<object\> | Metal stack levels the deck declares for connectivity but its `PARASITICS.metals` table has no coefficient for (issue #547). See below. Empty for both shipped decks. |
| `conductors_without_capacitance_coefficient` | array\<object\> | Additive field (issue #12312): declared conductor layers (diffusion, poly, `sub_metals`, metals) with no ground capacitance model in the deck. The built-in `sg13g2` deck lists diffusion on Activ (1/0). |
| `overlap_pairs_without_coefficient` | array\<object\> | Adjacent metal-level pairs the deck declares but its `PARASITICS.metal_overlaps` table has no vertical-overlap coefficient for (issue #760). See below. Empty for both shipped decks. |
| `cross_layer_pairs_without_coefficient` | array\<object\> | Additive field (issue #11237), **present only when a critical-net selection was requested**: conductor role pairs — `"poly"` against a metal level, or two metal levels — whose side-by-side coupling the deck's `PARASITICS.cross_layer_sidewalls` table has no coefficient for. See below. Every pair is listed for each built-in deck. |
| `unmodelled_overlaps` | array\<object\> | Additive field (issue #10570). One finding per net pair and non-adjacent level pair whose conductors overlap with no metal drawn between them, at or above 10 µm² — geometry the coupling pass does not charge. `[]` when there is none. See "Non-adjacent metal overlap" above. |
| `unmodelled_overlap_by_layer_pair` | object | Additive field (issue #10570). `{"<lo>/<hi>": {"count", "area_um2"}}` for every non-adjacent level pair with any exposed overlap, listed or not. `{}` when there is none. |
| `critical_nets`        | array\<string\> | The `--critical-net` request, echoed back verbatim (issue #976). `[]` when the flag was never given. Once the list uses a selector (a glob, `--critical-net-all`, a `probe:` name or a `literal:` escape): the resolved concrete names, sorted. |
| `critical_net_probes`  | object          | Additive field (issue #10207), **present only when a `--critical-net probe:<name>` selector was given**: `{<probe name>: {"net": <that selector's spelling>, "net_id": <the probed net's `nets[].net_id`}}`. See "Selecting a net by probe" above. |
| `parasitics_nets`      | array\<string\> | The `--parasitics-net` request, echoed back verbatim (issue #1700) — the nets the ground R/C pass was scoped to. `[]` when the flag was never given, i.e. a full-layout pass. Once the list uses a selector: the resolved concrete names, sorted. See "Scoping the ground R/C pass to named nets" above. |
| `parasitics_net_probes` | object         | Additive field (issue #10207), **present only when a `--parasitics-net probe:<name>` selector was given**: the same `{<probe name>: {"net", "net_id"}}` shape as `critical_net_probes`. |
| `distributed_rc`       | boolean         | `true` only when `--distributed-rc` was given (issue #977). `false` otherwise, `--critical-net`-only runs included. |
| `resistance_paths`     | array\<object\> | Additive field (issue #2765), **present only when `--resistance-path` was given** (absent otherwise). One shortest-series-path-resistance result per query, in request order — see "Point-to-point series resistance over a distributed ladder (`--resistance-path`)" above for the entry shape and status values. |
| `model`                | object          | Machine-readable declaration of the parasitic model's own scope — static text, the same regardless of the file/deck (issue #728). See "Parasitic model scope (`parasitics.model`)" below. |
| `model_revision`       | integer         | Additive field (issue #2957). Revision of the R/C extraction model itself, bumped by a code constant whenever a change alters the R or C values extracted from identical input. Compare it across klt versions to tell "tool bumped, model unchanged" from "model changed". `1` = 0.6.0 and earlier; `2` = 0.7.0 onward (series-R squares counted per conductor fragment rather than per merged net, #2392); `3` = issue #9516 onward (coupling keyed by `net_id`, so overlap between two nets sharing a label is a coupling capacitor rather than ground capacitance); `4` = issue #9918 onward (a lumped star with both MOS gate and non-gate terminals puts the measured dead-end gate poly on the gate legs only, so a non-gate leg carries the metal and the through poly; `resistance_ohm` and `by_layer[]` are unchanged); `5` = issue #11781 onward (on `sg13g2`, a recognised MiM capacitor's TopMetal1 landing over its own Metal5 plate carries no ground area term — see "Recognised MiM capacitors are not double-counted" below); `6` = issue #12312 onward (on `sg13g2`, GatPoly carries ground, sidewall and poly-to-metal overlap capacitance, and a metal's ground area term over another net's exposed poly moves to coupling). Present only with `--parasitics`; `schema_version` is unchanged. |
| `mom_capacitor_metal`  | object \| null  | Additive field (issue #11794). Whether recognised MoM capacitors' own metal is included in or excluded from interconnect RC; `null` when none touches a measured net and `--parasitics-exclude-mom-cap-metal` is not given. See ["MoM capacitor metal under `--parasitics`"](#mom-capacitor-metal-under---parasitics-issue-11794). |
| `mom_crosscheck`       | object \| null  | Additive field (issue #798). `null` unless `--mom-net <net>` was given, in which case it is the swap-and-measure report for that one net — see "`klt mom` cross-check for one net" above and the field list below. |
| `mom_rlc_override`     | object \| null  | Additive field (issue #988). `null` unless `--mom-rlc-net <net>` was given, in which case it is the substitution report for that one net — see "Substitute a caller-supplied `klt mom` R/L/C for a critical net" above and the field list below. |
| `substrate_dc_tie`     | object          | Additive field (issue #1263, extended by issue #1503). The DC reference written for every synthesized substrate net — see "Substrate DC reference" above and the field list below. Always present (never `null`); `nets` is `[]` when this extraction synthesized no substrate identity at all. |
| `substrate_spreading`  | object \| null  | Additive field (issue #2561). `null` unless `--substrate-spreading <net>` was given, in which case it is the **two-terminal closed-form** bulk-resistance estimate between that net's substrate taps — see "Substrate spreading resistance between taps" above and the field list below. Reported only; nothing is injected into the netlist, and this is **not** the N-terminal network solve issue #2515 tracks. |
| `integrity`            | object          | Additive field (issue #2764). The emitted RC network's own integrity summary — the check settings in force and aggregate counts across every net. Each net's per-net diagnostics ride inline on its `nets[].integrity` entry. See "Parasitic network integrity" below. |

`substrate_dc_tie`:

| Field | Type | Description |
|---|---|---|
| `resistance_ohm` | number | The resistance actually written on every tie card: `1e12` by default, or the `--substrate-tie-ohms` value (issue #3089). For `--substrate-tie-ohms 0` it is `0.001` (the hard-tie floor, see below). Not deck- or net-dependent. |
| `mode` | string | Additive (issue #3089). `"shunt"` (a positive `--substrate-tie-ohms`, including the `1e12` default) or `"hard"` (`--substrate-tie-ohms 0`). |
| `nets` | array\<object\> | One entry per tied net, sorted by net name: `{"net", "device", "scope"}` — `net` is the substrate net's node name exactly as the written netlist spells it (the deck's `substrate_net`, or a `<substrate_net>_iso<n>` variant), and `device` is the emitted card's full instance name (e.g. `"Rvsubs_dctie"`), so a consumer cross-checking written `R` cards against `r_count` can exclude them by name. `scope` (additive, issue #11838) is `"port"` when the net is a `.SUBCKT` port (including one `--tie-declared-pins` appends), `"global"` when it is declared `.GLOBAL`. A multi-`--top` `klt pex` report adds `deck_node` to an entry whose node the combined netlist spells differently from `net` (see [`pex.md`](pex.md#the-combined-netlist)). |
| `node_scope` | string | Additive field (issue #1503). The scope every `nets[]` entry shares: `"port"` or `"global"`, or `"mixed"` when they differ (a combined multi-`--top` report, or an isolated-region `_iso<n>` net that is a port beside a `substrate_net` that is not). `"global"` when `nets` is `[]`. It was always `"global"` before issue #11838, when a port net was declared `.GLOBAL` too and its port connection had no effect. See "Substrate DC reference" above. |

`substrate_spreading` (non-`null` only when `--substrate-spreading` was given):

| Field | Type | Description |
|---|---|---|
| `model` | string | Always `"two_contact_half_space"` — names the closed form, so a consumer can tell this estimate apart from any later N-terminal network solve (issue #2515), which will carry a different discriminator rather than silently redefining this one. |
| `net` | string | The `--substrate-spreading` value, echoed back. |
| `net_id` | integer | The `cluster_id` of the net island actually measured — the lowest, when one layout label is shared by several electrically distinct nets (same tie-break `--mom-net` uses, issue #811). |
| `pdk_family` | string \| null | The curated stackup family the resistivity came from (`"sky130"`, `"gf180mcu"`, or `"sg13g2"`/`"sg13cmos5l"` with IHP's published 50 Ω·cm bulk figure). `null` for a deck whose family has no curated stackup; `"asap7"` for an asap7 deck, whose entry states no resistivity. |
| `resistivity_ohm_cm` | number \| null | The substrate resistivity used (issue #2560). `null` for an uncurated family or one that publishes none (asap7) — **no default is substituted**, and every `pairs[].resistance_ohm` is then `null` too. |
| `substrate_thickness_um` | number \| null | The curated substrate's own thickness (`z1_um - z0_um`), used only to flag pairs whose separation leaves the semi-infinite half-space assumption (`exceeds_half_space_depth`). Not consumed by the formula itself. |
| `source` | string \| null | The curated stackup substrate entry's full `source` prose, verbatim — what makes the reported ohms traceable rather than opaque. For both curated families it states that the resistivity is a textbook typical value rather than a figure the open PDK publishes. **Read it before quoting a number from this block.** |
| `taps` | array\<object\> | One entry per substrate-tap contact cluster on this net, sorted by `(x_um, y_um)` for deterministic indices: `{"x_um", "y_um", "area_um2", "radius_um"}`. `radius_um` is the equal-area disc radius `sqrt(area_um2/pi)`; position is the cluster's bounding-box centre. |
| `tap_count` | integer | `len(taps)` — the number of contacts actually paired up (after any truncation). |
| `taps_total` | integer | The number of contacts found before truncation. Equals `tap_count` unless `truncated`. |
| `truncated` | boolean | `true` when the net had more than 32 tap contacts and only the 32 largest-area ones were paired. A `warnings` entry always accompanies it. |
| `pairs` | array\<object\> | One entry per contact pair: `{"a", "b", "separation_um", "resistance_ohm", "regime", "exceeds_half_space_depth", "notes"}`. `a`/`b` index into `taps`. `resistance_ohm` is `null` for an `overlapping` pair or an uncurated family. See the regime table above. |
| `pair_count` | integer | `len(pairs)` — `tap_count * (tap_count - 1) / 2`. |
| `pairwise_approximation` | boolean | `true` whenever more than two taps were found. Each pair is a valid two-terminal estimate; the set of them is **not** a network solve, because each pair is computed as though the other taps were absent. `false` is the genuinely two-terminal answer. |
| `min_resistance_ohm` / `max_resistance_ohm` | number \| null | The extremes across the pairs that produced a value. Both `null` when none did. |
| `warnings` | array\<string\> | Non-fatal notes: an uncurated family, truncation, a single-tap net, a shared net label. `[]` in the clean two-tap case. |

`mom_crosscheck` (present only when `--mom-net` was given):

| Field | Type | Description |
|---|---|---|
| `net` | string | The `--mom-net` value, echoed back. |
| `net_id` | integer | Additive field (issue #811). Which net *object* was solved — the same `net_id` (KLayout's `Net.cluster_id`) the matching `nets[]` entry carries. `net` alone does not identify one: a label shared by several un-strapped islands resolves to the lowest-`net_id` island, and this field says which. |
| `lumped_rc_capacitance_ff` | number | The net's ground capacitance **before** the swap — what `--parasitics` alone would have reported. |
| `mom_capacitance_ff` | number | The `klt mom`-solved value — also what `nets[].capacitance_ff` for this net (and the written SPICE `C` card) now carry. |
| `delta_ff` | number | `mom_capacitance_ff - lumped_rc_capacitance_ff`. |
| `delta_pct` | number \| null | `100 * delta_ff / lumped_rc_capacitance_ff`; `null` in the degenerate case `lumped_rc_capacitance_ff == 0.0`. |
| `background_permittivity` | number | The relative permittivity assumed for the z-gap derivation (3.9, SiO₂ — see the method description above). |
| `panel_size_um` | number | The discretisation panel size the solve used. |
| `panel_count` | integer | Total panel count across both synthesized conductors (informational, mirrors `klt mom`'s own `panel_count`). |
| `ground_pad_factor` | number | How far beyond each net shape's own bbox the synthesized ground plate extends, as a multiple of that shape's implied z-gap (`3.0` — see the method description above). |
| `method` | string | One-line prose description of the cross-check method, for a human reading the JSON without this doc open. |
| `warnings` | array\<string\> | Cross-check-specific caveats (always includes the metals-only scope note above); also mirrored into the top-level `warnings[]`. |

`mom_rlc_override` (present only when `--mom-rlc-net` was given):

| Field | Type | Description |
|---|---|---|
| `net` | string | The `--mom-rlc-net` value, echoed back. |
| `matched_net_count` | integer | How many net *objects* sharing this net name were substituted (usually `1`; `> 1` only for un-strapped same-labelled islands). |
| `previous_resistance_ohm` | number | The sum of the matched net object(s)' series resistance **before** the swap — what `--parasitics` alone would have reported. |
| `previous_capacitance_ff` | number | The sum of the matched net object(s)' ground capacitance **before** the swap. |
| `resistance_ohm` | number \| null | The `--mom-rlc-resistance-ohm` value, echoed back — `null` when that flag was omitted (this component kept its lumped-RC value). |
| `capacitance_ff` | number \| null | The `--mom-rlc-capacitance-ff` value, echoed back — `null` when that flag was omitted. |
| `inductance_nh` | number \| null | The `--mom-rlc-inductance-nh` value, echoed back — `null` when that flag was omitted (no inductor was added). |
| `method` | string | One-line prose description of the substitution, for a human reading the JSON without this doc open. |

Each `nets[]` entry:

| Field            | Type            | Description                                                                                          |
| ---------------- | --------------- | ------------------------------------------------------------------------------------------------------ |
| `net`            | string          | The schematic-equivalent net name. **Not guaranteed unique across `nets[]`** — two electrically distinct nets can carry the identical layout label (e.g. separate un-strapped `VGND` islands nothing straps together); use `net_id` to disambiguate (issue #765). |
| `net_id`         | integer         | Additive field (issue #765). A stable identifier, unique across every entry in this response, that disambiguates same-named entries — the net object's own KLayout cluster id. Build `{entry["net_id"]: entry}` instead of `{entry["net"]: entry}` if the layout may have same-labelled distinct nets (real layouts routinely do — 105 out of 908 distinct `VGND`/`VPWR`/... labels on the `gcd` corpus). |
| `spice_name`     | string          | Additive field (issue #9314). The **written deck's** spelling of this entry's net — the node its cards name, where `net` is the bare layout label. Equal to `net` for a plainly labelled, uniquely named net; a label drawn on several disconnected nets is reported as the distinct nodes the deck carries (`NAME`, `NAME$1`, `NAME$2`, ... — KLayout's own write-time disambiguation, issue #1540; `NAME_1`, ... under `--safe-spice-names`), and a label the writer escapes or the safe-name pass renames follows the deck (`A-B` is `A\x2dB`, or `A_B` under the flag). Read off the writer and the safe-name pass themselves, so it is the node the deck's own `R`/`C` cards carry. Present with or without `--safe-spice-names`; on a flagged report it is the `nets[]` entry's own `spice_name` for the same `net_id`, including for a label the writer escapes at its head (`!EN`, `-EN`, `[EN]`, `/EN`; issue #9333): the node the deck carries and `nets[].spice_name` are the one spelling (`_EN` for `!EN`). |
| `resistance_ohm` | number          | The net's total computed series resistance (ohms) — the star's total "budget", distributed across `terminals[]`. |
| `capacitance_ff` | number          | The net's total lumped **ground** capacitance (femtofarads), hung off `hub_net` — with any area coupled to another net on an adjacent metal level already removed (issue #760, see `coupled[]`). Can be `0.0` for a net whose whole area term moved to coupling; the entry (and its hub) still exists. |
| `inductance_nh`  | number          | Additive field (issue #988). This net's series inductor (nanohenries) — `0.0` unless `--mom-rlc-net`/`--mom-rlc-inductance-nh` named this net. |
| `hub_net`        | string          | The hub node — the star's centre (or, for a distributed net, the ladder's middle leg — see "Distributed (multi-segment) RC ladder for critical nets" above). The hub is the net itself whenever the net has at least one device terminal (the common case — the pin/subcircuit connectivity that already lived on `net` stays there, at zero resistance from the hub). Only a fresh `<net>__par`-style node (or a collision-suffixed variant) when the net has **no** device terminal to fan a star out to. **For a net whose label is drawn on several disconnected nets** it is spelled **the way the written deck spells it** (issue #9314), so it addresses the node the deck actually has — the node the net's ground `C` card and any coupling `cc_*` card attach to: `NAME$1` on the second of two nets labelled `NAME` (`NAME_1` under `--safe-spice-names`), where before issue #9314 every such entry said the bare label; for a star net it equals `spice_name`. **For a net whose label is drawn once** it keeps the report spelling it always had — `net` itself (or the `<net>__par` node's report spelling) — even where the deck spells that differently; read the deck's node off `spice_name`. `terminals[].leg_net` and `segments[].net_a`/`.net_b` keep the report spelling, with the deck's `$<n>` once the label repeats (issue #9557): a leg of the second of two nets labelled `NAME` is `NAME$1__t0`, named after the node the deck gives *its* net, so it folds back onto that net and not onto the first one; a terminal left on the hub by `--parasitic-variant drop-r` or the ladder's middle leg reports the bare `NAME`. `coupled[].net` is the bare label. The leg names are also what `--resistance-path FROM/TO` takes — under `--safe-spice-names`, `safe_spice_names.nets` maps each of them to its deck spelling (`NAME_1__t0`; the `$<n>` is the deck's own, so beside a drawn `name$1` the safe-name alias steps the second `NAME` to `NAME$2`, and its leg is `NAME$2__t0`). |
| `rc_model`       | string          | Additive field (issue #977). `"lumped"` (the star/Gamma-shunt model above, every net unless the next field applies) or `"distributed"` (the `--distributed-rc` ladder — see "Distributed (multi-segment) RC ladder for critical nets" above). |
| `segments`       | array\<object\> | Additive field (issue #977). The ladder's per-segment resistors, in node order: `{"net_a", "net_b", "resistance_ohm"}`. `[]` unless `rc_model == "distributed"`. |
| `pin_order`      | integer \| null | Additive field (issue #3937). For `rc_model == "distributed"`, the `order` of the terminal whose `leg_net` is the net's own name (the subcircuit pin) — the ladder's middle node, `N // 2`; the ends are `order` 0 and N-1. `null` for `"lumped"`. |
| `terminals`      | array\<object\> | One entry per device terminal moved onto its own leg net. For `rc_model == "lumped"`: `{"device", "terminal", "leg_net", "resistance_ohm"}` — `device` is the owning device's `expanded_name()`, `terminal` its terminal name (e.g. `"D"`, `"G"`, `"A"`), `leg_net` the fresh internal node that terminal now connects to (`<net>__t<i>`, or a collision-suffixed variant; `<net>$<n>__t<i>` for a label drawn on several nets — issue #9557), and `resistance_ohm` that leg's own series resistance back to `hub_net` (on a net whose legs mix MOS gates with non-gate terminals the dead-end gate poly sits on the gate legs only — issue #9918, see "The model: a star topology"). For `rc_model == "distributed"` the shape differs (issue #977): `{"device", "terminal", "leg_net", "order", "capacitance_ff"}` — `order` is the terminal's 0-based position in the ladder's node sequence and `capacitance_ff` its own per-node ground capacitance; resistance lives on `segments[]` instead (between adjacent nodes), not per terminal. **Empty** for the no-device-terminal fallback case above. |
| `coupled`        | array\<object\> | This net's vertical-overlap coupling counterparts (issue #760), `{"net", "capacitance_ff", "levels"}`, sorted by counterpart `net`. `capacitance_ff` is the pair's total coupling capacitance summed over every contributing level pair; `levels` lists the contributing `[lower_metal_index, upper_metal_index]` deck-`metals` index pairs. **Empty** when the net has no inter-net crossover. Each pair appears on both endpoints' lists — see `total_coupling_capacitance_ff`. |
| `by_layer`       | array\<object\> | Additive field (issue #1701). This net's `resistance_ohm`/`capacitance_ff` totals broken down by contributing conductor: `{"layer", "resistance_ohm", "capacitance_ff"}` per role/level with non-zero geometry on this net. See below. |
| `cut_landings`   | array\<object\> | Additive field (issue #10571). The contact/via landings this net's star leaves unpriced: `{"lower_role", "upper_role", "cut_count", "ohm_per_cut"}` per landing type, sorted by role pair -- `[]` when the net has none. A count and the deck's per-cut ohms, never a term of `resistance_ohm`. See below. |
| `unlisted_cut_count` | integer | Additive field (issue #10571). The net's cuts that `cut_landings` does not list, such as a well tap or a MiM top-plate via. The star leaves them out too. `0` with an empty `cut_landings` means the net has no cuts. See below. |
| `substrate_globals` | array\<string\> | Additive field (issue #11145). The substrate globals a drawn substrate tap joins this net to: the deck's `substrate_net` (`vsubs`) and/or an isolation island's `vsubs_iso<n>`. `[]` for a net that is not joined. When non-empty, do not read `capacitance_ff` as this net's capacitance against the substrate. See "Nets joined to the substrate" above. |
| `resistance_ohm_top_cell` | number \| `null` | Additive field (issue #1704). This net's series resistance attributable to geometry drawn directly in the top cell (as opposed to inside an instantiated sub-block) — `null` unless `--parasitics-top-cell-only` was given. See "Top-cell-only hierarchy split" below. |
| `capacitance_ff_top_cell` | number \| `null` | Additive field (issue #1704). This net's ground capacitance attributable to geometry drawn directly in the top cell — `null` unless `--parasitics-top-cell-only` was given. See "Top-cell-only hierarchy split" below. |
| `delay_ps` | number \| `null` | Additive field (issue #9674), **present only under `--parasitics-delay`**. The worst (largest) Elmore driver-to-sink delay on this net, in picoseconds — an **estimate**; see "Driver-to-sink delay" below. `null` when it cannot be computed for this net (no requested driver on it, more than one, no sink, or a network Elmore does not describe), with a `warnings[]` entry saying which. |
| `delay_model` | string \| `null` | Additive field (issue #9674), only under `--parasitics-delay`. `"elmore_star"` or `"elmore_ladder"` — the emitted topology the delay was taken on; `null` when `delay_ps` is. |
| `delay_driver` | string \| `null` | Additive field (issue #9674), only under `--parasitics-delay`. The requested `DEVICE.TERMINAL` found on this net; `null` when `delay_ps` is. |

**Recognised MiM capacitors are not double-counted (issue #3021).** For the two plate nets of a recognised `CapacitorDevice`, the plate overlap lying under that capacitor's top-plate marker is excluded from `coupled[]`: the device's own `C` already is the capacitance there. Only overlap outside the marker (unit gaps, plate margins) remains as parallel parasitic coupling. What happens to the excluded area's ground term depends on the deck (below). Layouts without a recognised capacitor are unchanged; no JSON field is added.

**The bottom plate shields the landing on `sg13g2` (issue #11781).** For `cap_cmim` and `rfcmim`, the area of a plate net's TopMetal1 that lies inside the `MIM` marker *and* over the Metal5 plate does not see the substrate, so it is removed from that net's ground **area** term (`capacitance_ff`, its `by_layer[]` row and the written shunt `C` card alike). No coupling element replaces it — the device already is that capacitance. Three limits apply:

- The **perimeter** (fringe) term is unchanged: the landing's whole drawn perimeter is still charged, edges over the plate included.
- Only the landing level (TopMetal1) is shielded by this rule. TopMetal2 over the capacitor is treated as it is anywhere else.
- The Metal5 plate keeps its own ground term.

`capacitance_ff_top_cell` (`--parasitics-top-cell-only`) is computed before this deduction, as it is before the coupling ones, so it still counts the covered area.

The result does not depend on whether `--parasitics-net` also names the bottom-plate net, nor on where the coefficients come from (`--deck sg13g2 --parasitics-file` included). On the `sky130` and `gf180mcu` MiM stacks the excluded area still stays on both nets' ground term, so the upper plate metal there is charged to substrate even over its own bottom plate.

Two device terminals on the same net now sit in series through their two
`terminals[]` legs (`leg_a --Ra--> hub_net <--Rb-- leg_b`) — the
terminal-to-terminal resistance is `Ra + Rb`, strictly positive whenever
both legs are, unlike the pre-#592 topology where it was always exactly
zero.

### Per-layer breakdown (`nets[].by_layer`, issue #1701)

`resistance_ohm`/`capacitance_ff` above are scalar totals, summed across
every conductor role that contributed to the net — useful for driving a
device model or a lumped SPICE card, but not enough for a caller composing a
hierarchical netlist from separately-extracted sub-blocks to attribute a
net's R/C to a specific layer (e.g. to avoid double-counting the metal a
shared sub-block already reported). `by_layer` exposes exactly the
per-role/per-metal-level terms already summed into those totals — no new
computation, just retained intermediates from the same Pass 1/3 measurement
`--parasitics` always runs:

```json
"by_layer": [
  { "layer": "poly", "resistance_ohm": 412.3, "capacitance_ff": 0.0821 },
  { "layer": "metal0", "resistance_ohm": 87.1, "capacitance_ff": 1.2033 },
  { "layer": "metal1", "resistance_ohm": 0.0, "capacitance_ff": 0.4108 }
]
```

- `layer` — `"diffusion"`/`"poly"` for the two non-metal roles (present only
  when the deck curates a `ParasiticsDeck.diffusion`/`.poly` coefficient),
  or `"metal<i>"` (0-based, matching `deck.metals`' own indexing — index `0`
  is the deck's bottom-most metal level) for a metal level. Non-metal roles
  are listed first (in `diffusion`, then `poly` order), followed by metal
  levels in ascending index order.
- A role/level with **no** geometry on this net is omitted entirely — so a
  net entirely on one metal level gets a single-entry list, matching this
  field's own "expose what was measured" scope.
- Metal `capacitance_ff` is the **effective** (post-coupling-deduction) term
  — the same one folded into the net's scalar `capacitance_ff` above, not
  the raw pre-deduction area — so a level whose entire area moved to a
  coupling `C` card (see "Vertical-overlap coupling capacitance" above) can
  report `0.0` capacitance here even though the level has real geometry (its
  `resistance_ohm`, unaffected by coupling, stays non-zero).
- **Invariant**: summing `by_layer[].resistance_ohm`/`.capacitance_ff` across
  one net's list reproduces that net's own `resistance_ohm`/`capacitance_ff`
  totals (modulo ordinary floating-point rounding) — the property that makes
  the breakdown trustworthy for the double-counting-avoidance use case above.
- **Not adjusted by `--mom-net`/`--mom-rlc-net`.** Those flags substitute a
  matched net's `resistance_ohm`/`capacitance_ff` in place with a value this
  lumped-RC model did not compute (a `klt mom` field solve, or an opaque
  caller-supplied override — see their own sections below); `by_layer` for
  that net keeps reporting the pre-substitution lumped-RC decomposition, so
  the invariant above does not hold for a net named by either flag.

### Cut landings left out of the star (`nets[].cut_landings`, issue #10571)

`resistance_ohm` and `by_layer[]` count the sheet resistance of a net's
conductor fragments. **Nothing in the written star or ladder carries the
resistance of a contact or via stack**, although a terminal's own contact or
via stack sits in series with its leg and each deck curates a per-cut value
for most landing types (the `cuts`, `poly_contact` and `diffusion_contacts`
rows of "Via/contact cut resistance and interconnect-resistance corners"
above). On a short net the omission is the larger part of the path: in the
GF180MCU clock inverter, `ZN`'s two device terminals read `2 x 0.4657 ohm`
of metal in the written netlist, while the three source/drain cuts their
legs sit behind are one 6.3 ohm and two 5.2 ohm cuts.
`parasitics.model.resistance` says so, and every `parasitics.nets[]` entry
carries two additive fields that quantify it. `cut_landings` lists the cuts
by type, and `unlisted_cut_count` counts the cuts the list leaves out:

```json
"cut_landings": [
  { "lower_role": "nfet_sd", "upper_role": "metal0", "cut_count": 1, "ohm_per_cut": 6.3 },
  { "lower_role": "pfet_sd", "upper_role": "metal0", "cut_count": 2, "ohm_per_cut": 5.2 }
],
"unlisted_cut_count": 0
```

The `cut_landings[]` entry fields:

| Field | Type | Description |
|---|---|---|
| `lower_role` | string | The lower conductor role (`poly`, `nfet_sd`, `pfet_sd`, a named sub-metal or `metal<i>`). |
| `upper_role` | string | The upper conductor role (a named sub-metal or `metal<i>`). A cut between two named levels uses the declaring level as its upper role. |
| `cut_count` | integer | Cuts of this landing type on the net. One merged cut-layer polygon is one cut. |
| `ohm_per_cut` | number \| `null` | The deck's per-cut resistance for this role pair at the selected corner (`CutRC.nominal_ohm`, after `--deck-option parasitic_corner=...` is applied). `null` when the deck curates no value for the pair. |

- **One entry per landing type, sorted by `lower_role` then `upper_role`.**
  A landing type is a role pair: `poly->metal0` is the poly contact (sky130
  `licon`, gf180mcu `pc`), `nfet_sd`/`pfet_sd->metal0` a MOS source/drain
  contact, and `metal<i>->metal<i+1>` an inter-metal via. The list is a
  count and a unit price, not a resistance: no `resistance_ohm` term is
  derived from it, `resistance_ohm`, `by_layer[]`, `terminals[]` and the
  written SPICE are unchanged, and `model_revision` stays at its value.
- **A landing is a cut that overlaps a conductor on both sides.** The
  conductors are the metal levels, named sub-metals, MOS source/drain and
  poly. Poly counts even where the deck curates no poly sheet resistance:
  `sg13g2` has none but prices the poly contact at 15 ohm, so its gate nets
  list their contacts at that price, and `sg13cmos5l`, which prices neither,
  lists them at `null`.
- **`unlisted_cut_count` counts every other cut on the net.** Examples are a
  well tap, a contact to a device layer other than MOS source/drain, a MiM
  top-plate via, a cut with an absent landing conductor, a cut that only
  abuts its conductor, and on `asap7` each `V0` contact and source/drain
  trench contact, which land on local interconnect. The star leaves these
  out as well, and the count carries no price even where the deck has one
  for the cut layer. The `cut_count` values plus `unlisted_cut_count` add up
  to all the contact and via cuts on the net.
- **One merged cut-layer polygon is one cut.** That is the unit
  `--resistance-graph` prices (one landing polygon carries one cut's
  resistance), so a via bar drawn as a single rectangle counts once, and so
  do two cut squares that touch; squares drawn apart count one each.
- **Three states read apart.** `ohm_per_cut: null` is an **unpriced
  landing**: the cut is real and left out, but the deck curates no value for
  its role pair -- sky130 and `sg13cmos5l` curate no `diffusion_contacts`, so
  every MOS source/drain contact on them is listed unpriced. `ohm_per_cut:
  0.0` is a **priced zero**: the deck publishes 0 ohm for the pair at the
  selected corner (gf180mcu's `lrhc` and `lrlc`), reported as `0.0` and never
  as `null`. `[]` is a **net with no landings**. Read it with
  `unlisted_cut_count`: when that is `0` too, the net has no cuts and the
  star leaves nothing out; otherwise it has cuts, none of them a landing.
- **Reading a count: cuts in parallel and cuts on branches.** `cut_count`
  counts physical cuts; the series resistance they represent depends on where
  they sit. Cuts of one landing type side by side share the current and
  combine in parallel. Cuts of different types, or on different branches of
  the net, combine in series with each other. The list cannot say which from
  a count alone, so it reports a count and a unit price per type and the
  reader supplies the topology. For `ZN` above, the two `pfet_sd` cuts sit on
  one shared drain (parallel, `5.2 / 2 = 2.6 ohm`) and the `nfet_sd` cut is
  on the other branch in series, so the path between the two device
  terminals misses `6.3 + 2.6 = 8.9 ohm`, not `6.3 + 2 x 5.2 = 16.7 ohm`.
  For a terminal-to-terminal path that crosses every cut of the net, those
  two sums are the bounds: no less than each type's cuts all in parallel, no
  more than every cut in series. A via stack shared by several terminal legs
  is counted once, on the net, because it belongs to no single leg.
- **Where `--resistance-graph` uses the prices.** The graph prices each
  landing it models -- a cut between two conductor roles it meshes -- with
  the same deck value, and solves the parallel and series combinations
  geometrically, so its `pair_resistance_ohm` is the number to compare with
  a hand-summed inventory. On `ZN`, re-pricing the cuts to ideal inside the
  same graph moves the device-to-device pair by 8.93 ohm: the 8.9 ohm above
  plus mesh rounding. The graph models MOS source/drain diffusion as a role
  only on a deck that curates `diffusion_contacts`; on one that does not
  (sky130) it stops at the source/drain contact and makes it a `via@`
  terminal, while `cut_landings` still lists that contact, unpriced. It
  stops at a poly contact in the same way on a deck with no poly sheet
  resistance (`sg13g2`, `sg13cmos5l`).
  `--resistance-graph-r-cut` overrides the graph's prices only and never
  changes `cut_landings`, which always reports the deck's values.
- **`klt pex` does not carry the inventory.** Its report copies
  `parasitics.model`, whose text names these two fields, but not `nets[]`.
  Run `klt extract --parasitics` on the same layout to read them.

### Top-cell-only hierarchy split (`--parasitics-top-cell-only`, issue #1704)

A net's `resistance_ohm`/`capacitance_ff` above are a single scalar covering
its *whole* conductor, even when that conductor spans a hierarchy — part
drawn inside an instantiated sub-block, part drawn directly in the top cell
to join blocks together. A caller who has already extracted a sub-block
separately (e.g. via a recursive `klt gen-compose`/`klt extract` build) has
no way to subtract that sub-block's own R/C back out of a composed
top-level net's total, because nothing distinguishes "this R/C came from
inside an instance" from "this R/C was drawn directly in the top cell."
`--parasitics-top-cell-only` (requires `--parasitics`) closes that gap for
the **ground** R/C terms:

```
klt extract top.gds --deck sky130 --parasitics --parasitics-top-cell-only --format json
```

- **What it adds.** Two additive fields on every `parasitics.nets[]` entry:
  `resistance_ohm_top_cell`/`capacitance_ff_top_cell` — this net's ground R/C
  attributable to geometry drawn directly in the top cell, using the exact
  same per-role coefficients (`cap_area_ff_um2`/`cap_perim_ff_um`/
  `sheet_res_ohm_sq` + `_n_squares`) `resistance_ohm`/`capacitance_ff`
  already apply, just to a geometrically-split portion of the net's own
  shapes. `null` on every entry unless this flag is given.
- **The split, precisely.** For each curated conductor role (poly,
  diffusion, each metal level), a mask is built once — independent of net
  count *and* instance count — from the merged union of that role's
  *drawn* layer across every instance placed (directly or transitively)
  under the top cell. A net's top-cell share is `net_region -
  instance_drawn`: **subtraction**, not intersection with an "own-drawn"
  mask, so any top-cell/instance overlap (a top-level strap routed over a
  std cell's own pin is the *normal* case, not a corner case) is charged to
  the **instance** side. That is deliberate: the whole point is "let a
  caller subtract what it already extracted separately for the sub-block,"
  and only this bias keeps that arithmetic sound.
- **Ground terms only.** This is Pass 1 (per-net ground R/C) only — it does
  not attribute *coupling* capacitance (vertical-overlap or
  `--critical-net`'s lateral pass) to a source cell. A coupled pair's own
  `capacitance_ff` is unaffected by this flag.
- **Exact in area, not exactly additive in perimeter.** A net lying wholly
  on one side of the instance boundary (fully top-cell-drawn, or fully
  inside one instance) is exactly additive: `capacitance_ff_top_cell`/
  `resistance_ohm_top_cell` are either `0.0` or equal to the net's own
  `resistance_ohm`/`capacitance_ff` totals. A net whose conductor genuinely
  *crosses* the boundary is geometrically cut by the split — area is exact
  across a cut, but perimeter is not: cutting a shape adds `2 x (cut-line
  length)` to the combined perimeter of the resulting pieces relative to the
  uncut shape. Since both the fringe-C term and the `_n_squares` sheet-R
  approximation are perimeter-sensitive, `resistance_ohm_top_cell` plus the
  complementary (unreported) instance-side share can come out **larger**
  than the net's own `resistance_ohm`/`capacitance_ff` scalar total for a
  spanning net — expected, not a bug, and proportional to the number and
  length of boundary crossings.
- **Off by default.** Omitting the flag leaves every `parasitics.nets[]`
  entry, the written SPICE, and `parasitics.top_cell_only` (`false`) exactly
  as before this feature existed — purely additive.

| Field | Meaning |
|---|---|
| `parasitics.top_cell_only` | `true` only when `--parasitics-top-cell-only` was given (`false` otherwise) — distinguishes a run whose `nets[].resistance_ohm_top_cell`/`.capacitance_ff_top_cell` are real computed splits from one where they are `null` because the flag was never asked for. |

### Terminal-aware resistance graph (`--resistance-graph`, issue #2982)

`resistance_ohm` is a series sum over a net's fragments (see "Squares are
counted per connected fragment"); it cannot express parallel structure or
the resistance *between two named terminals*. Because the sum runs over
**every** fragment of the net, a tree-routed net (one trunk, several stub
arms to different terminals) is charged the sum of all arms — including
arms that end on terminals carrying no DC current (e.g. MOS gates) — so the
lumped total can overstate the two-terminal path by multiples; the
`pair_resistance_ohm` matrix below is the cross-check for exactly that
case. `--resistance-graph` (requires
`--parasitics`) additionally builds the geometry-derived resistor graph of
`docs/design/extract-fidelity-roadmap.md` Stage 3.D (graph builder
`extract_resistance_graph.build_resistance_graph`, DC solve
`terminal_resistance_matrix`) for each net and reports the result next to the
legacy scalar. It is **diagnostic and opt-in**: it never changes
`resistance_ohm`, `terminals[]`, `by_layer`, the `--distributed-rc` ladder or
the written SPICE.

```
klt extract top.gds --deck sky130 --parasitics --resistance-graph --format json
```

The graph pass costs more than plain parasitic extraction. On
2026-12-25, `klt extract blocks/gf180-comparator/output/comparator.gds
--deck gf180mcu --parasitics --format json` took the following wall times
(one run per row, pinned to one CPU on a shared host).

| Additional flags | Nets visited | Wall time |
| --- | ---: | ---: |
| None | 20 | 1.8 s |
| `--resistance-graph` | 20 | 3.1 s |
| `--resistance-graph --parasitics-net vdd` | 1 | 1.9 s |

The last two rows took 278 s and 132 s on the same host when each terminal was
solved iteratively from zero (before issue #11174). Large nets cost the most;
here `vdd` has 18 terminals, 2,399 nodes and 3,962 edges. Use
`--parasitics-net NET` or `--parasitics-net-pattern GLOB` to build graphs only
for the selected nets.
`klt pex` currently has no equivalent graph selector.

Each `parasitics.nets[]` entry gains one key, `resistance_graph` (absent
without the flag — output is byte-identical to a run that never had it):

```json
{
  "status": "ok",
  "terminals": ["via@0.0850,0.0850", "via@4.9150,0.0850"],
  "pair_resistance_ohm": [[0.0, 376.47], [376.47, 0.0]],
  "legacy_resistance_ohm": 376.47,
  "nodes": 3,
  "edges": 2,
  "diagnostics": [],
  "selected_resistance_ohm": 376.47,
  "resistance_source": "graph",
  "resistance_source_reason": "two_terminal_graph"
}
```

| Field | Meaning |
|---|---|
| `status` | `ok`; `skipped` (fewer than two terminals, `too_few_terminals`); or `unsupported` (no graph — see `diagnostics`). `skipped`/`unsupported` nets keep the legacy scalar exactly. |
| `terminals` | Terminal names, sorted. `via@x,y` is a contact/via where current leaves the modelled conductor (µm, centre of the cut); `device@x,y` is a device card terminal's port -- a device-body cut edge (a fragment edge strictly inside the role's drawn layer), a MOS face on a deck with diffusion contacts, or, on a net admitted by contact grouping, the group of one-sided contacts one card terminal owns (issue #10135), named after the group's first contact. `plate@x,y` is a MiM capacitor plate's attachment to a modelled conductor (issue #10577), named after the centre of its first rectangle: a bottom plate attaches over its device's plate overlap on the declared `bottom_plate` metal, a top plate where the `top_plate_via` cuts on its own plate land on `top_plate_via_metal`. `pin:<name>@x,y` is a promoted pin at its drawn anchor. `[]` when `unsupported`. |
| `pair_resistance_ohm` | `T x T` symmetric effective resistance between terminals, ohms, `0.0` diagonal, `null` for two terminals in different connected components (with `terminals_disconnected`). `[]` unless `ok`. |
| `legacy_resistance_ohm` | The unchanged series-sum `resistance_ohm` of the same net, as a cross-check. |
| `pair_sheet_resistance_ohm` / `pair_cut_resistance_ohm` | Issue #11573 (additive): the two parts of every `pair_resistance_ohm` entry, same `T x T` shape and `null` placement. A pair resistance is the power a unit current dissipates, so it splits exactly along the graph's edges by the solved current distribution: `in_plane` edges (conductor sheet resistance, port and landing attachments included) give the sheet part, `via` edges (the deck's per-cut values, `--resistance-graph-r-cut` when given) the per-cut part. The two add up to the pair value to rounding. On a meshed, multi-path net the split is each kind's share of the dissipation under that pair's excitation -- not a count of squares. A reduced `--resistance-network` resistor is a Kron-reduction artifact with no split of its own; the pair matrix it came from does. |
| `terminal_details[]` | Issue #11573 (additive): one `{name, site, roles}` per `terminals[]` entry, in the same order. `roles` are the conductor roles the port's patches sit on. `site` is `resistor_body_edge` (a drawn resistor's port on its body's cut edge, on the head conductor: every ampere to it crosses that head, and its contact when the per-cut part is non-zero), `resistor_contacted_end` (the port on the conductor the head's own contact lands on: head poly and contact are left to the device card), `device_face` (a MOS, gate or capacitor-plate face), `via` (a one-sided contact), `pin` (a promoted pin), `plate`, or `declared_port` under `--resistance-port`. |
| `selected_resistance_split_ohm` | Issue #11573 (additive): `{sheet_ohm, cut_ohm}` -- the parts of `selected_resistance_ohm` when `resistance_source` is `graph`, else `null`. |
| `selected_resistance_ohm` / `resistance_source` / `resistance_source_reason` | Scalar selection (issue #2983, see below). `resistance_source` is `"graph"` or `"legacy"`; `selected_resistance_ohm` is the number a caller wanting the topology-aware scalar should read (never `null`). |
| `nodes` / `edges` | Counts only; full node/edge lists are not part of this output. |
| `diagnostics` | `{code, message, detail}` as produced by the builder/solver: `sheet_resistance_unknown`, `via_resistance_unknown`, `unsupported_geometry`, `graph_too_large`, `graph_time_budget_exceeded` (only with `--resistance-graph-max-net-seconds`), `singular_system`, `terminals_disconnected`, `floating_component`, `too_few_terminals`, `unattached_port`, `spreading_mesh_reduced`. An `ok` net can carry the last one: its values may read high (see the limits below). |

**Drawn-resistor terminal convention (issue #11573).** A drawn resistor's
body is cut out of its conductor, so the graph finds the device at the
body's cut edge -- the `resistor_body_edge` site -- and every ampere reaching
that port crosses the device's own head poly and its contact. A compact
model whose card already carries that end term would count it twice. So for
every `ResistorDevice` whose card value carries the model's end term (the
deck entries with `fixed_offset_ohm` / `end_term_ohm_um`: sky130
`res_high_po`, sg13g2 / sg13cmos5l `rsil`, `rppd`, `rhigh`; issues #518,
#2652) the port sits instead at the **contacted end**: on the conductor the
head's own contact lands on (`resistor_contacted_end`). The port covers
the cuts on the local overlap of head and routed conductor. On a shared
head conductor, each cut belongs to the uniquely nearest device face;
an equidistant cut stays part of the routing. Contacts on a separate,
more distant overlap stay on the path. This rule also identifies Metal1
landings on decks such as SG13G2 that omit poly sheet resistance.

A modelled body face with no attributable head contact keeps its body-edge
port. Resistors with no deck end term (for example sky130 `res_generic_po`)
use the body-edge convention and expect an `rsh`-only card or a bare
resistance. When a terminal sits at a contacted end, the extract report
records the convention in `parasitics.model.resistor_terminal`. By default
the deck correction is applied to the extracted device resistance.
With `--defer-resistor-fixed-offset`, the port stays at the contacted end
and the report marks the correction as deferred. The unbound card contains
the body resistance, and its downstream consumer supplies the end term. `selected - legacy` is not a measure of
the duplicated term (the legacy sum counts head poly differently): read the
split and the sites instead.

**Boundary conditions and limits.**

- A net with one device face and one promoted top-level pin can use the pin
  as its second terminal. Its `pin:<name>@<x>,<y>` entry gives the drawn
  anchor in µm. The solver attaches it across the shorter conductor span
  through that point on the pin's own layer. On a pad with equal spans,
  it uses a two-database-unit square centered on the anchor. Multiple
  distinct matching label locations or missing conductor geometry leave
  the single-device net on the legacy resistance.
- When two geometry ports belong to the same card terminal, the graph also
  adds a uniquely located promoted pin as a separate port. PEX network
  mode can tie the owned ports and reduce the graph to the card and pin.
- A contact or via with a side on the conductor's outline attaches along
  that side (Stage 3.D4's end-edge ports). One wholly inside a conductor (a
  strap's contact/via array) attaches by its whole footprint, which becomes
  pieces of its own in the mesh. A net with thousands of such landings may
  exceed the decomposition or node caps and report `graph_too_large`, keeping
  the legacy scalar; the `--resistance-graph-max-*` flags below raise those
  caps.
- Where a contact, landing or port is narrower than the conductor it sits on,
  and where a narrow wire opens into a wide shape with no contact at the
  junction, the mesh is graded so the current's spread into the wide metal is
  resolved (issues #10682 and #10694). The first piece beside the contact, or
  beside each corner of the junction, is as wide as the contact or the wire
  (half that for a contact attached along a side), and each further piece is
  twice the last. For two 0.22 µm contacts near opposite corners of a 10 × 10 µm
  plate the graph gives 3.36 squares, against 7.33 without grading; for a
  0.22 µm wire entering the middle of such a plate's side, 11.56 against 32.44.
  Uniform meshes converge to about 2.9 and 11.3, so a graded value still reads
  somewhat high: by about 15 % for the contacts, and by more for contacts only
  a few widths apart. A port that crosses its whole conductor adds no lines, so
  a straight strip between full-width end ports is still exactly `Rs * L / W`.
  A bend or a T between parts of one width adds none either: a junction is
  graded only where the width changes.
- Grading adds at most 32768 mesh cells divided by the net's terminal count, and
  never more than 4096. When it would exceed that or any cap below, all of the
  net's polygons get the same coarser grading (first pieces 2, 4, 8 or 16 times
  as wide), and none if that does not fit either. A polygon near its own cell cap
  can be coarser than the rest. A net that fits the caps without grading
  therefore still solves.
- A net whose grading was coarsened or dropped keeps `status: ok` and carries a
  `spreading_mesh_reduced` diagnostic: **its resistances may read high**, by
  several times where grading was dropped. Its `detail` holds
  `coarsened_polygons` and `ungraded_polygons` (counts), `scale` (the coarsest
  grading used, `null` when no polygon is graded), `max_added_cells` (the net's
  limit from the previous point) and `limits`, the limits that caused it:
  `max_added_cells`, `max_cells`, `max_nodes` or `max_edges`. The last three are
  the `--resistance-graph-max-*` flags below; `max_added_cells` has no flag.
- The graph uses each landing's per-cut resistance at the selected extraction
  corner (nominal by default). The deck supplies `poly_contact` for poly-to-first-metal
  contacts, `diffusion_contacts` for MOS source/drain contacts, and `cuts` for
  adjacent metals. For example, sky130 uses 152 Ω for its nominal poly-to-li1
  contact. `--resistance-graph-r-cut OHM` overrides every landing
  uniformly, including an explicit zero for an ideal cut. An uncharacterized
  landing, such as any via level on `sg13cmos5l`, reports
  `via_resistance_unknown` and falls back to the legacy estimate. The same
  deck values are reported per net, without the graph, by
  `nets[].cut_landings[]` in every `--parasitics` run (see "Cut landings
  left out of the star" above).
- GF180 uses the following GF180D Magic extraction rows, in Ω per cut. The
  source is `gf180mcuD/libs.tech/magic/gf180mcuD.tech` at Ciel
  `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`, lines 3350–3358,
  3399–3407 and 3448–3456.

  | Landing | Magic row | Nominal | High R (`hrhc`, `hrlc`) | Low R (`lrhc`, `lrlc`) |
  | --- | --- | ---: | ---: | ---: |
  | Poly2–M1 | `pc` | 8.0 | 15 | 0 |
  | N+ MOS source/drain–M1 | `ndc` | 6.3 | 15 | 0 |
  | P+ MOS source/drain–M1 | `pdc` | 5.2 | 15 | 0 |
  | M1–M2 through M4–M5 | `m2c`, `m3c`, `via3`, `via4` | 4.5 | 15 | 0 |

  The graph uses Magic’s 8 Ω nominal Poly2 value. The electrical specification
  gives 5.9 Ω typical for a 0.22 × 0.22 µm salicided poly contact and agrees
  with the two nominal diffusion values. Each contacted MOS diffusion is
  equipotential up to its device face. All edges where a source or drain meets
  its gate form one graph terminal. Two devices sharing diffusion each retain
  their own terminal. Each physical cut connects M1 to that diffusion, and the
  MOS model supplies the junction capacitance.
  [GF180 electrical specifications §5.2](https://gf180mcu-pdk.readthedocs.io/en/latest/analog/spice/elec_specs/elec_specs_5_2.html)
- SG13G2 uses the following IHP-Open-PDK Magic extraction rows, in Ω per cut.
  The source is `ihp-sg13g2/libs.tech/magic/ihp-sg13g2-extract.tech` at
  IHP-Open-PDK `5cccb161f7492697cfa52eb14dc03beb00bdca9e` (v0.3.0), nominal
  `variants (),(lvs)` block, lines 90–97. The typical ITF
  (`sg13g2_typ.itf`) carries the same values as `RPV`. High-R and low-R cut
  rows are not curated.

  | Landing | Magic row | Nominal |
  | --- | --- | ---: |
  | GatPoly–Metal1 (`Cont`) | `pc` | 15 |
  | MOS source/drain–Metal1 (`Cont`) | `alldiffcont` | 17 |
  | Metal1–Metal2 through Metal4–Metal5 | `via1`, `via2`, `via3`, `via4` | 9 |
  | Metal5–TopMetal1 (`TopVia1`) | `via5` | 2.2 |
  | TopMetal1–TopMetal2 (`TopVia2`) | `via6` | 1.1 |

  Magic's `metal6` and `metal7` are TopMetal1 and TopMetal2. The deck curates
  no poly or diffusion sheet resistance, so a contact onto poly alone is where
  current leaves the modelled conductor: a terminal on Metal1, not a landing.
  Only the source/drain row reaches a graph landing. Each contacted MOS
  diffusion is equipotential up to its device face, as on GF180.
- Terminals come from geometry (landings onto an unmodelled role,
  device-body cut edges and capacitor plate attachments), not from
  `terminals[]` device pins, which carry only a per-device position.
- Both the builder's size caps (nodes, edges, 64 terminals) and non-Manhattan
  geometry yield `unsupported`, never an exception.

**Scalar selection (issue #2983).** `resistance_ohm` is *never* replaced, by
this flag or any other: it stays the legacy series sum, byte-identical by
default. The selected value is reported only in the additive
`selected_resistance_ohm`, with `resistance_source` saying where it came from:

- `"graph"` when the net has **exactly two** entries in `terminals`, `status`
  is `ok`, `pair_resistance_ohm[0][1]` is a number, and the recorded ownership
  permits two distinct endpoints. `resistance_source_reason` is
  `two_terminal_graph`.
- `"legacy"` otherwise, with `selected_resistance_ohm == legacy_resistance_ohm`
  and the reason one of `graph_status_unsupported`, `graph_status_skipped`
  (fewer than two terminals), `terminal_count_not_two` (three or more terminals:
  keep the full `pair_resistance_ohm` matrix rather than a unique scalar),
  `terminal_mismatch` (both ports belong to a single unshared card terminal, a port
  has conflicting owners, or a MiM capacitor plate has no identified
  attachment to a modelled conductor), `shared_diffusion_region` (one or both
  ports belong to a diffusion region that several card terminals share, so
  the star has no scalar to take, as described below under "Shared diffusion
  regions"), `pair_resistance_unavailable`
  (disconnected pair), or `declared_ports` (a net measured between
  `--resistance-port` ports, below). The graph's own
  `diagnostics` still say why the graph was unsupported or disconnected.

A cross-level net whose landing types the deck curates solves on those
nominal per-cut values (issue #6917); a landing the deck does not curate keeps
the net on `legacy`, never on an assumed ideal via. The caller-supplied
`--resistance-graph-r-cut OHM` (request key `resistance_graph_r_cut`; `0` is
an ideal via, must be finite and `>= 0`, requires `--resistance-graph`)
overrides every landing uniformly. With a finite per-cut value, a strapped
conductor (two levels joined at both ends) selects a resistance no larger
than the single level alone, and a single-landing series conductor selects
the sum of the two levels plus the via; overlap without a landing adds no
path.

**Ladder.** `--distributed-rc` keeps redistributing the legacy
`resistance_ohm` total; it does not consume `selected_resistance_ohm`, so the
ladder is not topology-correct for a strapped net. Graph-aware ladders are out
of scope here. `klt extract`'s own netlist always stays on the legacy scalar;
[`klt pex --resistance-graph`](pex.md) (issue #4037) is the consumer of
`selected_resistance_ohm`, writing it as the lumped R for `graph`-sourced nets
(and rejecting the `--distributed-rc` combination).

**Reduced terminal networks (issue #6899, internal).** For nets with three
or more terminals there is no unique scalar, and `klt pex
--resistance-network` (which sets `run_extract`'s internal
`emit_resistance_network` — there is deliberately no public `klt extract`
flag) can write a terminal-equivalent network. The mapper reserves device
faces, one-sided diffusion contacts and capacitor plate attachments using
the extracted card and terminal IDs. Several faces or contacts on one
terminal share one potential. A
modeled cut between two conductors remains an edge with its cut resistance.
Unclaimed one-sided landings on a grouped net are internal nodes. A
promoted pin on that net needs a unique label site and retains its own node.
Remaining device terminals use the existing one-to-one placement match.
For a leg with several owned ports, its `terminals[].graph_terminals` lists
the full group and `graph_terminal` names its representative.

Two cases are resolved before the reduction (issue #10576):

- **Coincident card terminals.** Card terminals with a pair resistance of
  exactly `0.0` are one electrical node, for example two parallel MOS fingers
  on one diffusion stripe. They are written on one node, so their
  `terminals[]` entries report the same `leg_net`. A card terminal 0 ohm from
  the pin stays on the net itself. If every terminal coincides, the network
  has no resistor (`resistor_count` `0`). Ports 0 ohm apart that disagree
  about their resistance to a third port keep the star with
  `singular_system`.
- **Isolated device faces.** A `device@` face may be the only port on its
  conductor, such as gate poly past the channel. When its card terminal owns
  another face on the conductor that holds all the other ports, the isolated
  face is left out and the connected face is the representative.
  `graph_terminals` still lists both. `pair_resistance_ohm` keeps the `null`
  pairs and `diagnostics` keeps `terminals_disconnected`. A disconnected
  group with a whole card terminal, several ports, an unowned port, a pin or
  a `via@` contact keeps the star with `pair_resistance_unavailable`.

**Shared diffusion regions (issue #12535).** Fingers drawn on one active
bar share the diffusion between two gates: that region is the drain of one
card and the source of the next, and the extractor gives both terminals the
same polygon. On a deck without curated diffusion contacts (sky130) each
contact on the region is a port, and both cards own it. The region is
treated as one card terminal's contacts are: its contacts share one
potential, and every card terminal on the region is written on that node, so
their `terminals[]` entries report the same `leg_net` and the same
`graph_terminals`. Two fingers sharing a drain region therefore write one
resistor from the pin to the node holding both cards, and the shared path
carries both fingers' current. A net with a shared region always gets its pin
as a port of its own, however few contacts it has; a pin that cannot be
located keeps the star with `terminal_mismatch`. A region whose contacts
reach separate conductors keeps the `null` pairs between them and the star
(`pair_resistance_unavailable`). A solved two-port graph, such as one region
and the pin, reports `resistance_source_reason` `shared_diffusion_region`
and is written as a network all the same. If the two ports are the only
contacts on an internal shared region, both cards share one node and
`resistor_count` is `0`.

To verify sharing, the extractor checks that every terminal claiming a
contact has the same diffusion polygon, polarity and set of contacts.
A threshold marker can put the two gates in different extraction passes
without changing their common diffusion. A port with several owners for
any other reason has conflicting owners. Examples are a contact that lands
on two separate active islands and a gate face that two gates claim.

Conflicting owners, an unmatched face, a tied placement or a placement
beyond the graph's span keep the star with `terminal_mismatch`.

A pin net with several labels gets a second graph with one port per label
position (issue #10720). When it maps and reduces, it becomes the net's
`resistance_graph` and each position is written as its own `.SUBCKT` pin.
Otherwise the net keeps its ordinary graph and joined pin. `nets[]` and
`pin_count` still count the net once, under its joined name. See
[pex.md](pex.md) for the pin list, the `network.pin_labels` report and the
refusal reasons. `klt extract --parasitics` itself always writes the joined
pin.

**Capacitor plates (issue #10577).** A MiM capacitor plate is a card
terminal the graph otherwise gives no port, which sent its whole net back to
the star. A plate now attaches where its own extracted geometry meets a
modelled conductor, as one `plate@x,y` port its card terminal owns. A bottom
plate attaches over its device's plate overlap on the declared
`bottom_plate` metal, an equipotential over that area. A top plate is no
graph conductor: it attaches where the `top_plate_via` cuts on its own
plate land on `top_plate_via_metal`. The attachment must lie on one
connected piece of that conductor and decompose into rectangles. A plate
on a metal without a sheet resistance, or one whose attachment fails
either check, leaves the plate without a port; so does one attachment
shared by two cards. A solved graph then reports `terminal_mismatch` and
the net keeps the legacy star -- on a two-terminal net too, so an open
landing beside the plate is never matched to the plate by distance. (A
skipped or unsupported graph keeps its own status reason, as before.) A
two-terminal net whose plate does attach writes the solved pair as its
scalar.

The graph report retains the full `pair_resistance_ohm` matrix. Reduction
applies the terminal ties and selects the retained pairs. For `T` retained
terminals the network has at most `T(T-1)/2` resistors. A grounded DC solve
checks the resulting resistors against those pairs to 1e-6 relative
tolerance. Any other disconnected graph (`pair_resistance_unavailable`) or
inaccurate reduction (`singular_system`) keeps the legacy network. On a net
that contact grouping admitted (next section) each card terminal already is
one graph port, so no tie remains to apply and the matrix is sized to the
grouped terminals.
Ground capacitance splits equally across the emitted nodes. The additive
`resistance_graph.network` block reports `written`
(`reduced`/`scalar`/`legacy`), `resistor_count` and `fallback_reason`,
including `mom_rlc_override` and `parasitic_variant`. PEX aggregates
those outcomes in its graph coverage counts. The mode requires
`--resistance-graph`, cannot be combined with `--spef` (the SPEF writer
models the star/ladder only), and is refused under `--engine klayout-runset`.

When the writer keeps the legacy star, `resistance_graph.legacy_star_comparison`
gives the whole-net series sum and the largest solved resistance between two
graph terminals, naming both terminals. A skipped or unsupported graph, or
even one disconnected pair, makes the comparison `null`. It is also `null`
when the writer used a reduced network or a scalar.

**Raising the build caps (`--resistance-graph-max-*`, issue #6964).** A net
over any builder cap is `graph_too_large` and keeps the legacy scalar -- which
is what happens to a power rail with 65 or more terminals (the terminal cap is
checked before any geometry is examined) or to a poured polygon whose
Manhattan decomposition needs more than 4096 mesh cells. Four flags raise
those caps for one run, each changing only its own limit. `klt pex` passes
them through (see [pex.md](pex.md)).

| Flag | Default | Applies to |
| --- | ---: | --- |
| `--resistance-graph-max-terminals N` | 64 | Terminals per net. |
| `--resistance-graph-max-cells N` | 4096 | Mesh cells per merged conductor polygon: the grid of every vertex x line by every vertex y line, port edges and grading lines included, so the count grows with the *product* of the two. Each cell becomes a graph node. |
| `--resistance-graph-max-nodes N` | 5000 | Nodes per net: one per mesh piece plus one per port. |
| `--resistance-graph-max-edges N` | 20000 | Edges per net: in-plane piece edges plus one per port attachment and per via landing. |

Each takes a positive integer and requires `--resistance-graph`. With no flag
the builder's own constants apply (`MAX_GRAPH_TERMINALS`,
`DEFAULT_MAX_DECOMPOSITION_CELLS`, `MAX_GRAPH_NODES`, `MAX_GRAPH_EDGES`) and
the report is byte-identical to a run made before the flags existed. A
`graph_too_large` diagnostic names the cap that was exceeded and the value
that was applied -- `65 terminals exceed the 64 cap`, `... decomposing it
needs up to 4669 mesh cells, over this build's 4096-mesh-cell cap`, `4 piece
nodes exceed the 3 cap`, `6 nodes / 5 edges exceed the 5000 / 4 caps` -- so
the message says which flag to raise. The node cap is then checked a second
time on the assembled graph (pieces plus ports, together with the edge cap),
which is why a large polygon usually takes `-max-cells` together with
`-max-nodes` and `-max-edges`.

**Bounding run time per net (`--resistance-graph-max-net-seconds`, issue
#11175).** The four caps bound size, not time: raising one to admit a single
large net admits every net of that size, however long it then takes to solve.
`--resistance-graph-max-net-seconds SECONDS` gives each net a wall-time budget.
It takes a positive number (fractions allowed), requires `--resistance-graph`
and has no default, so without it nothing is bounded and the report and
netlist are byte-identical to a run made before the flag existed. `klt pex`
passes it through (see [pex.md](pex.md)).

The budget covers everything done for one net: its ports, every graph build and
every solve, and, under `klt pex --resistance-network`, the later reduction of
its graph and the solve that verifies the result. The next net starts a new
one. Checks run for each gate and device terminal while the ports are prepared,
during the build, between node eliminations in the factorisation, between
terminal injections, as the pair matrix fills and during the reduction. A net stops at the first check after its time
is spent, so one long step between checks can overrun the budget. A net that
runs out reports:

- `status: "unsupported"` with one `graph_time_budget_exceeded` diagnostic,
  `detail` `{"max_net_seconds": <seconds>}`;
- empty `terminals` and `pair_resistance_ohm`, and `nodes` / `edges` of `0`,
  however far the build had got;
- `resistance_source: "legacy"`, so the netlist keeps the legacy R, and
  `resistance_source_reason: "graph_status_unsupported"`. `klt pex` reports
  `fallback_reason: "graph_time_budget_exceeded"`.

The other nets are still solved and the report is still produced.

**Which nets are skipped can vary between hosts**, and between runs on one
loaded host, because the budget is measured in wall time. Where the report must
be reproducible, leave the flag unset or set it well above the slowest net.
The exception is `klt pex --attach`, which repeats the submitted run's choices
(see [pex.md](pex.md)).

To see which net a long run is on, read the progress heartbeat on stderr (see
`--progress` above):

```
klt extract: parasitics_compute still running (60s in stage, 74s total) -- resistance graph on net 'VPWR': 212 terminals, 8812 nodes
```

Before the graph's ports are known the line counts the net's `device
terminals` instead. A run too short for a heartbeat prints no net name.

**The terminal cap counts contacts and faces per card terminal (issue #10135).** On a deck
without curated diffusion contacts (sky130) a MOS source or drain is not a
graph conductor, so each of its one-sided contacts is a `via@` terminal of its
own: a contacted parallel-finger net carries hundreds of terminals where its
netlist has a few cards, and the terminal cap refused it before the
card-terminal grouping of `--resistance-network` could reduce it. When the
raw count exceeds the cap, one-sided contacts and device faces with the same
unambiguous card-terminal owner share one `device@x,y` port. Its patches
retain all the attachment locations. The contacts on a diffusion region that
abutting fingers share (issue #12535) are one port too, owned by every card
terminal on the region: a region counts once, however many cards it serves.
Pins and unowned landings count individually. An external pin that cannot be
located still keeps the legacy star, including when grouping leaves only two
graph terminals.

- The adjusted count meets the cap: the net is built and solved with that
  many terminals, so neither the pair matrix nor the solve is sized to the
  raw count, and the other three caps apply to the grouped graph as before.
- The adjusted count is still over the cap: the net is `graph_too_large` as
  before, and the configured cap is what a caller must raise.
- Conflicting owners (for example, one contact landing on two separate
  active islands) keep the raw count. Card terminals on one shared diffusion
  region are not conflicting owners. A card or a shared region whose contacts
  reach separate conductors keeps those contacts separate, preserving the
  disconnected pairs.
- If the candidate count already exceeds the cap, extraction still checks the
  proposed ties against conductor connectivity, so that the refusal names the
  count a raised cap must meet, however far over it is (issue #11991). The
  check solves no pair matrix, so the terminal cap does not apply to it. It
  cuts each polygon on its own vertex grid only, without the contact and
  grading lines of the real mesh, so a net whose graph is over the cell cap
  can still be counted. The cell, node, edge and per-net time limits do apply.

In every examined case the terminal-cap diagnostic's `detail` adds
`raw_terminals` and `adjusted_terminals` beside `terminals` (the count the
cap compared) and `max_terminals`: `{"terminals": 4, "max_terminals": 3,
"raw_terminals": 6, "adjusted_terminals": 4}` for a net still refused, and
`{"terminals": 5, "max_terminals": 3, "raw_terminals": 5,
"adjusted_terminals": null, "adjusted_terminals_reason":
"conflicting_owners"}` when conflicting owners made the adjusted count
unavailable. A net with no owned contacts or faces (for example, a rail of
unowned landings) keeps the two-key `detail`, `terminals` being both counts. Under
the cap nothing is grouped and the report is unchanged.

`adjusted_terminals_reason` is present exactly when `adjusted_terminals` is
`null`:

| `adjusted_terminals_reason` | Meaning | What to do |
|---|---|---|
| `conflicting_owners` | A contact or face is claimed by several card terminals that do not share one diffusion region: they reach it through different diffusion polygons, or they do not claim the same contacts. Nothing is grouped. | The terminal cap applies to `raw_terminals`. |
| `build_limit` | The connectivity check was over a build cap, named in `adjusted_terminals_limits` (`max_cells`, `max_nodes`, `max_edges`). | Raise the named cap and run again. |
| `unsupported_geometry` | A conductor polygon has no exact decomposition into rectangles. | The net has no graph at any cap. |

**Choosing caps for a net with hundreds of card terminals.** No default cap
grows with the net. To have such a net reduced:

1. Run once at the defaults with `--resistance-graph`. Take the largest
   `adjusted_terminals` of the nets you want. Abutting fingers count one
   terminal per diffusion region, not per card: 100 gates on one active bar
   with four contacts per region have 201 and 205 raw ports on their drain and
   source nets and need 51 and 52 terminals, which the default cap admits.
2. Set `--resistance-graph-max-terminals` to that number, not to
   `raw_terminals`.
3. Raise the other three caps in the same run. The terminal cap is checked
   first, so its refusal does not say whether the mesh will also be over
   another cap. `--resistance-graph-max-cells 65536
   --resistance-graph-max-nodes 65536 --resistance-graph-max-edges 262144`
   admits every row of the table below. All caps apply to every net of the run,
   and a larger cell cap can let another net take a finer mesh around its
   contacts.
4. Add `--resistance-graph-max-net-seconds` to bound what one net may cost. A
   net that runs out keeps the legacy star
   (`graph_time_budget_exceeded`); see "Bounding run time per net" above.

```bash
klt pex block.gds --deck sky130 --top BLOCK --extract-only \
  --resistance-graph --resistance-network \
  --resistance-graph-max-terminals 201 --resistance-graph-max-cells 65536 \
  --resistance-graph-max-nodes 65536 --resistance-graph-max-edges 262144 \
  --resistance-graph-max-net-seconds 600
```

A net with `T` terminals emits at most `T(T-1)/2` resistors. Measured with
those options on the parallel-finger fixture `_wide_parallel_fingers(N)` of
`tests/test_extract_resistance_graph_admission.py` (sky130, `N` fingers with
four contacts per source and drain face, so nets `D` and `S` have `4N + 1` raw
ports and `N + 1` card and pin terminals; the whole run, both nets):

| `N` | `T` (`D`, `S`) | `T(T-1)/2` | Resistors written (`D` / `S`) | Wall time | CPU time |
|---:|---:|---:|---:|---:|---:|
| 105 | 106 | 5565 | 1891 / 1545 | 5.6 s | 4.5 s |
| 200 | 201 | 20100 | 3791 / 3065 | 18 s | 14 s |
| 300 | 301 | 45150 | 5791 / 4665 | 59 s | 38 s |

Times are from one run each on a shared 16-thread host at a load average of 37
to 53, so read them as upper figures for these layouts. `--extract-only`
compares nothing, so the command above exits `4` (`nothing_checked`) after
writing the netlist. These are small, regular cells. A real block with wide
rails has many more mesh pieces per terminal, so use the table for the order of
growth, not as a prediction.

**Cost of raising them.** The defaults are resource bounds, not accuracy
limits: raising them costs time and output size, never a different model.

- *Polygon grid.* A polygon's candidate cell count is
  `(x lines - 1) * (y lines - 1)`. A strap's cut array adds two lines per
  row and per column of cuts, so doubling the cuts on each axis quadruples the
  cells; a polygon over the cap is refused before it is decomposed. Raise
  `--resistance-graph-max-cells` for it, and `--resistance-graph-max-nodes`
  with it, since every cell is a node.
- *Graph size.* A mesh of `n` pieces has about `2 n` in-plane edges (each
  piece has at most four neighbours and each edge is shared), plus one edge
  per port attachment and per via landing; `--resistance-graph-max-nodes` and
  `--resistance-graph-max-edges` bound the assembled graph of one net.
- *Terminal matrix.* `pair_resistance_ohm` is `T x T`, quadratic in the
  terminal count, from `sum(T_c - 1)` unit injections per net over its
  terminal-bearing components (64 for a 65-terminal connected rail, one for a
  two-terminal net). Each net's graph is factorised once and every injection
  is then a substitution (issue #11174), so solve time is mostly the
  factorisation and depends little on the terminal count. Factorisation time
  and memory grow faster than the node count, and depend on the shape: narrow
  conductors stay sparse, while several wide levels joined by a dense via
  lattice fill in and cost the most. On a net with both sheet and via edges
  the split (issue #11573) also reads the voltage at both ends of every cut,
  so the substitution runs over the whole factorisation and that is what is
  held in memory: proportional to the fill, 19 to 34 entries per node on the
  via lattice of issue #11173 from `N = 10` to `40`. That is a little more
  than the small terminal block on a net with a handful of vias, and far less
  than the filled block over every cut end on a net with thousands. The cut
  ends are eliminated with the rest of the net rather than kept for last
  (issue #11173), so a net with many vias and few terminals costs the
  factorisation of its shape and no more; keeping them made a block that
  fills in, cubic in the via count. Three or more terminals never select a
  scalar (`terminal_count_not_two`); the matrix is the result.
- `klt extract` adds no field for the caps: the diagnostics above carry the
  applied values. `klt pex` records all four effective caps under
  `extraction.resistance_graph.caps` when any cap flag was given.

### Declared measurement ports (`--resistance-port`, issue #10675)

The graph finds its own terminals at contacts, device faces and pins. A rail
that only passes through a cell has none of these, so its graph is
`too_few_terminals`. `--resistance-port` names the places to measure between.
It is repeatable, needs at least two ports on a net, and requires
`--resistance-graph`.

This draws a 10 × 1 µm GF180 Metal1 rail and measures it from edge to edge:

```bash
klt draw --cell-name RAIL -o rail.gds --params '{"shapes": [{"layer": [34, 0], "rect_um": [0, 0, 10, 1]}], "labels": [{"layer": [34, 10], "text": "VDD", "at_um": [5, 0.5]}]}'
klt extract rail.gds --deck gf180mcu --top RAIL --parasitics --resistance-graph \
  --resistance-port name=west,net=VDD,layer=metal0,edge=left \
  --resistance-port name=east,net=VDD,layer=metal0,edge=right --format json
```

`parasitics.nets[].resistance_graph` for VDD then contains the following. The
rail is 10 squares of 0.090 Ω:

```json
{
  "status": "ok",
  "terminals": ["west", "east"],
  "pair_resistance_ohm": [[0.0, 0.9], [0.9, 0.0]],
  "resistance_source_reason": "declared_ports",
  "declared_ports": [
    {"name": "west", "layer": "metal0", "edge": "left", "edge_um": 0.0},
    {"name": "east", "layer": "metal0", "edge": "right", "edge_um": 10.0}
  ]
}
```

With `box=0:0:1:1` and `box=9:0:10:1` in place of the two edges, the result is
0.72 Ω: the 8 squares between the inner faces of the boxes.

| Key | Meaning |
|---|---|
| `name` | The port's name in the report. Unique across the run. |
| `net` | The net, spelled as in `parasitics.nets[].net`. |
| `layer` | The conductor role, spelled as in `by_layer[].layer`: `poly`, `diffusion`, or `metal<i>`. `i` counts from 0 at the deck's lowest metal, so GF180 Metal1 is `metal0`. |
| `box` | `x0:y0:x1:y1` in micrometres, in the top cell's frame, with `x1 > x0` and `y1 > y0`. It is rounded to the database grid. A coordinate beyond the grid's signed 32-bit range (about ±2.1 m at 1 nm) is an error (exit 1). |
| `edge` | `left`, `right`, `bottom` or `top`, in place of `box`. |
| `terminals` | `<device>.<terminal>` selections joined by `+`, in place of `layer`, `box` and `edge` (issue #10676): ties same-net MOS source or drain terminals into one port through their own contacts. See "Tie device terminals into one port" below. |

A request document carries the same ports as a `resistance_ports` array, with
`box` as four numbers:
`{"name": "west", "net": "VDD", "layer": "metal0", "box": [0, 0, 1, 1]}`.

Exactly one of `box`, `edge` and `terminals` is given. `layer` belongs to the
first two; `terminals` reaches the net through the devices' own contacts.

**What a port covers.**

- A box port holds all of the net's metal on that layer inside the box at one
  potential. Metal of any other net in the box, or against its border, is not
  part of the port. A box that only touches the net's metal along a side
  covers none of it. Only the covered metal counts: growing a box into empty
  space changes nothing.
- An edge port is the net's metal on that layer that ends on the cell edge,
  all tied together. The cell edge is that side of the bounding box of all
  metal drawn in the top cell, on every level the deck has a sheet resistance
  for. Wells, implants and boundary markers do not move it. `edge_um` reports
  the coordinate used. Use a box for a rail that stops short of the edge.
- A box port still ties its metal while two other ports are being measured. A
  full-width box in the middle of a rail removes its own length from the
  end-to-end value.
- Ports that cover exactly the same metal, such as two names on one edge, are
  one electrode. It is modelled once: the resistance between the names is 0 Ω,
  and each reads the same value to every other port. Both names stay in the
  report.

**Order.** `terminals`, `declared_ports` and the rows and columns of
`pair_resistance_ohm` follow the order in which the net's ports were given.
Without declared ports `terminals` stays sorted by name.

**What changes in the report.** On a net with declared ports they are the only
terminals. The net's contacts, device faces and pins carry no current in the
measurement and do not count towards `--resistance-graph-max-terminals`. The
declared ports do, including ports that miss the metal or share an electrode: a
net with more of them than the cap reports `graph_too_large`. Vias
between modelled conductors keep their cut resistance, at the corner selected
by `--deck-option parasitic_corner=…`. The measurement is not the net's lumped
resistance, so `selected_resistance_ohm` keeps the legacy scalar with the
reason `declared_ports`. The written SPICE and every other net are unchanged.
`klt pex` does not take this flag. `--resistance-subcircuit` writes the solved
network as a standalone deck; see "Declared-port resistor network export".

**Time budget.** `--resistance-graph-max-net-seconds` covers a net with
declared ports like any other. Over budget, its report is the
`graph_time_budget_exceeded` one: it has no `declared_ports`, and
`resistance_source_reason` is `graph_status_unsupported`.

**MOS diffusion.** Source and drain diffusion is not a path between ports. The
graph models it without sheet resistance, so it would short the rail above it.
Metal joined only through such diffusion reports `null`.

**Ports that miss.** A port that reaches none of the net's metal is an
`unattached_port` diagnostic naming the port, net, layer and selector. It keeps
its place in `terminals` with `null` pairs. If fewer than two ports reach
metal, the status is `skipped` with `too_few_terminals`. When several separate
nets share the name, each entry reports the ports that miss its own metal. An
unknown layer, or a net with no `parasitics.nets[]` entry, is an error
(exit 1). The deck's substrate net has no entry.

**Accuracy.** A box port narrower than its conductor is meshed like a contact:
the mesh is graded around it, within the limits given above, and a
`spreading_mesh_reduced` diagnostic says when it was cut back. A full-width port
on a straight rail is exact. Where current spreads from a small port into wide
metal, the result still reads somewhat high: between 1 µm boxes in opposite
corners of a 10 × 10 µm plate the graph gives 2.56 squares, where a 0.125 µm
mesh gives 2.38. Where the conductor changes width with no port or contact at
the junction the mesh is not graded (issue #10694), and the error is larger:
full-width ports at the far ends of a 10 × 10 µm square that opens into a
10 × 1 µm wire give 15.6 squares, where a 0.125 µm mesh gives 11.6.

**Tie device terminals into one port** (issue #10676). A rail that feeds a
row of fingers has one terminal per device, and more of them than a small
`--resistance-graph-max-terminals` admits. A box over the row is not the
answer: it ties every same-net metal inside it, cannot pick by device, and
stops at the metal, so the contact cuts are left out. `terminals=` names the
device terminals to tie instead of a place, in place of `layer`, `box` and
`edge`: `name=row,net=RAIL,terminals=$1.S+$2.S` holds the source of `$1` and
the source of `$2` at one potential, each through its own contacted diffusion
and contact cut. Nothing else is tied, so the measurement reads the parallel
combination of the selected contacts. Quote the flag in a shell: `$1` is
otherwise a variable.

The names come from the report. `parasitics.nets[].terminals[]` lists every
card on the net as a `device` and `terminal` pair, and `device` is that
card's `devices[].name`. A row on shared active mixes `S` and `D`, so name
each terminal rather than a kind. This draws two GF180 NMOS whose source pads
reach a Metal2 rail through one Via1 each, and reads the rail's terminals:

```bash
klt draw --cell-name ROW -o row.gds --params '{
  "shapes": [
    {"layer": [22, 0], "rect_um": [0, 0, 1.4, 1.0]}, {"layer": [32, 0], "rect_um": [-0.2, -0.2, 1.6, 1.2]},
    {"layer": [30, 0], "rect_um": [0.56, -0.3, 0.84, 1.7]}, {"layer": [30, 0], "rect_um": [0.4, 1.35, 1.0, 1.95]},
    {"layer": [33, 0], "rect_um": [0.13, 0.39, 0.35, 0.61]}, {"layer": [34, 0], "rect_um": [0.03, 0.29, 0.45, 0.71]},
    {"layer": [33, 0], "rect_um": [1.05, 0.39, 1.27, 0.61]}, {"layer": [34, 0], "rect_um": [0.95, 0.29, 1.37, 0.71]},
    {"layer": [33, 0], "rect_um": [0.59, 1.54, 0.81, 1.76]}, {"layer": [34, 0], "rect_um": [0.49, 1.44, 0.91, 1.86]},
    {"layer": [35, 0], "rect_um": [0.14, 0.4, 0.34, 0.6]},
    {"layer": [22, 0], "rect_um": [3, 0, 4.4, 1.0]}, {"layer": [32, 0], "rect_um": [2.8, -0.2, 4.6, 1.2]},
    {"layer": [30, 0], "rect_um": [3.56, -0.3, 3.84, 1.7]}, {"layer": [30, 0], "rect_um": [3.4, 1.35, 4.0, 1.95]},
    {"layer": [33, 0], "rect_um": [3.13, 0.39, 3.35, 0.61]}, {"layer": [34, 0], "rect_um": [3.03, 0.29, 3.45, 0.71]},
    {"layer": [33, 0], "rect_um": [4.05, 0.39, 4.27, 0.61]}, {"layer": [34, 0], "rect_um": [3.95, 0.29, 4.37, 0.71]},
    {"layer": [33, 0], "rect_um": [3.59, 1.54, 3.81, 1.76]}, {"layer": [34, 0], "rect_um": [3.49, 1.44, 3.91, 1.86]},
    {"layer": [35, 0], "rect_um": [3.14, 0.4, 3.34, 0.6]},
    {"layer": [36, 0], "rect_um": [-1, 0.3, 5, 0.7]}
  ],
  "labels": [
    {"layer": [36, 10], "text": "RAIL", "at_um": [0, 0.5]},
    {"layer": [34, 10], "text": "D1", "at_um": [1.16, 0.5]}, {"layer": [34, 10], "text": "G1", "at_um": [0.7, 1.65]},
    {"layer": [34, 10], "text": "D2", "at_um": [4.16, 0.5]}, {"layer": [34, 10], "text": "G2", "at_um": [3.7, 1.65]}
  ]}'
klt extract row.gds --deck gf180mcu --top ROW --parasitics --resistance-graph --format json \
  | jq '.parasitics.nets[] | select(.net == "RAIL") | .terminals | map({device, terminal})'
```

```json
[
  {"device": "$1", "terminal": "S"},
  {"device": "$2", "terminal": "S"}
]
```

Both sources are on the rail, so the row ties `$1.S` and `$2.S`. Measured
from the rail's west edge:

```bash
klt extract row.gds --deck gf180mcu --top ROW --parasitics --resistance-graph \
  --resistance-port name=rail,net=RAIL,layer=metal1,edge=left \
  --resistance-port 'name=row,net=RAIL,terminals=$1.S+$2.S' --format json \
  | jq '.parasitics.nets[] | select(.net == "RAIL") | .resistance_graph | {status, terminals, pair_resistance_ohm, declared_ports}'
```

```json
{
  "status": "ok",
  "terminals": ["rail", "row"],
  "pair_resistance_ohm": [[0.0, 5.8458], [5.8458, 0.0]],
  "declared_ports": [
    {"name": "rail", "layer": "metal1", "edge": "left", "edge_um": -1.0},
    {
      "name": "row",
      "terminals": [
        {"device": "$1", "terminal": "S"},
        {"device": "$2", "terminal": "S"}
      ]
    }
  ]
}
```

`declared_ports[].terminals` lists the members the port tied on that net, in
the order given. Without the tie the same two ports read the bare rail, the
contacts and all diffusion left out, as the MOS paragraph above says.

- A tie is one terminal. The selected terminals' own faces do not count
  towards `--resistance-graph-max-terminals`, and no matrix over the
  individual fingers is solved; the mesh, node and edge caps still apply to
  the whole graph, selected diffusion and contacts included.
- Each selected terminal attaches the way it does in ordinary extraction:
  its contacted diffusion at zero sheet resistance up to the face, and its
  contact cuts, at the corner selected. Diffusion under a terminal nobody
  selected is left out, so it cannot short the rail; a finger on the net
  that is not named reads as no connection at all.
- Adjacent cards share a diffusion. Selecting one of such a pair reaches the
  other's contacts too, because they are the same conductor: `$2.D` alone
  and `$2.D+$3.S` tie the same metal and read the same value.
- A terminal named by more than one port ties them all; those names read
  0 Ω apart, like two boxes on the same metal.
- A tie reaches a MOS `S` or `D` on the port's own net through a curated
  diffusion contact (GF180, SG13G2) or a `sub_metals` cut with
  `"joins": "diffusion"`. Use `--resistance-graph-r-cut` to price the
  sub-metal landings. An unknown device or terminal, a terminal on another
  net, a gate, or a selection without a diffusion contact (as on the
  built-in sky130 deck) raises an error (exit 1) naming the selection.
- When several separate nets share the name, each ties the selections on its
  own metal. A port that finds none on a net keeps its place with `null`
  pairs and an `unattached_port` diagnostic, like a box that misses. If a
  selected terminal attaches on none of the measured islands, extraction
  exits 1 and names the port and terminal.

A request document carries the members as strings or objects:
`{"name": "row", "net": "RAIL", "terminals": ["$1.S", {"device": "$2", "terminal": "S"}]}`.

### Declared-port resistor network export (`--resistance-subcircuit`, issue #10677)

A testbench cannot `.include` the port report: it is JSON, and the written
netlist carries each net's lumped star, not the solved port-to-port network.
`--resistance-subcircuit PATH` writes that network as a standalone SPICE deck
of resistor-only `.SUBCKT` blocks, to instantiate in series with the schematic
cell. It requires `--resistance-port` (and so `--resistance-graph`), and is
additive: the netlist, the `parasitics` block and every other field are what
the same run gives without it.

```bash
klt draw --cell-name RAIL -o rail.gds --params '{"shapes": [{"layer": [34, 0], "rect_um": [0, 0, 10, 1]}], "labels": [{"layer": [34, 10], "text": "VDD", "at_um": [5, 0.5]}]}'
klt extract rail.gds --deck gf180mcu --top RAIL --parasitics --resistance-graph \
  --resistance-port name=west,net=VDD,layer=metal0,edge=left \
  --resistance-port name=east,net=VDD,layer=metal0,edge=right \
  --resistance-subcircuit vdd_rail.spice --format json
```

The report gains a `resistance_subcircuit` block (its `path` is a
`{path, scope}` envelope like `spef_path`), and `vdd_rail.spice` holds:

```spice
* klt extract --resistance-subcircuit: the declared ports' resistor network (issue #10677)
* one .SUBCKT per net; pins in --resistance-port declaration order
* see docs/cli/extract.md, section: Declared-port resistor network export
.SUBCKT VDD_RAIL west east
R1 west east 0.9
.ENDS VDD_RAIL
```

```json
{
  "path": {"path": "vdd_rail.spice", "scope": "repo"},
  "sha256": "…",
  "subcircuits": [
    {
      "net": "VDD",
      "name": "VDD_RAIL",
      "pins": ["west", "east"],
      "status": "written",
      "reason": null,
      "message": null,
      "resistors": [{"a": "west", "b": "east", "resistance_ohm": 0.9}],
      "instance_line": "XVDD_RAIL west east VDD_RAIL"
    }
  ]
}
```

**Formal pin order.** Each block is `.SUBCKT <net>_RAIL` followed by that
net's ports in declaration order. `subcircuits[].instance_line` gives an
`X` card with one node per pin in that order, followed by the subcircuit
name. Replace the node names with the corresponding nodes in your testbench.

**In series with the schematic cell.** Include the deck beside the cell's own
netlist and wire the rail between the supply and the cell's pin. Here the rail
layout's extracted deck (`rail.spice`, `.SUBCKT RAIL`) stands in for the
schematic cell's netlist; the two definitions coexist because the export's
name carries the `_RAIL` suffix, and a name that would still equal a
subcircuit of this extraction is not written (`name_collision`). The 1 kΩ load
then reads the rail's 0.9 Ω in series: it reads 3.7167 V, where a shorted
rail would read 3.72 V.

```spice
* tb.spice: the rail network in series with the cell
.include "vdd_rail.spice"
.include "rail.spice"
VDD vdd_src 0 3.72
XVDD_RAIL vdd_src vdd_cell VDD_RAIL
XDUT vdd_cell RAIL
RLOAD vdd_cell 0 1k
.op
.control
run
print v(vdd_cell)
.endc
.end
```

Run it with `ngspice -b tb.spice`. For a block with more ports, supply a node
for every pin. To leave a pin floating, give it a unique node with no other
connections.

**What the deck holds.** One block per net that has declared ports, in
`parasitics.nets[]` order, and plain `R<n> <a> <b> <value>` cards at 12
significant digits: no device, capacitor or model reference, and no resistor
floor (the PEX emission's 1 mΩ minimum would fail a 0.5 mΩ segment; ngspice
accepts the small card). The cards are the Kron reduction of the net's
`pair_resistance_ohm`, verified after rounding: a deck reproduces every pair
value within 1e-6 relative, each pair measured with the other pins floating.
Writing each pair value as one resistor would not — a three-port series chain
would read its outer pair through the parallel path the third card adds.

- **Two names on one electrode** (0 Ω apart) stay two pins, joined by a `0` card.
- **Ports on several nets** give one block per net in the same file.
- **The first line is a comment.** SPICE reads a file's first line as its
  title, so the deck opens with its `*` header; `.include` it whole.

**Not written.** A net whose matrix is not complete and solved gets no block,
nothing stands in for it, and its `subcircuits[]` entry says why:

| `reason` | The measurement |
|---|---|
| `pair_resistance_unavailable` | A `null` pair: a port reached no metal (`message` quotes its `unattached_port` diagnostic), or metal joined only through diffusion. `status` alone reads `ok`. |
| the graph's first diagnostic code, e.g. `too_few_terminals`, `graph_too_large` | The graph is `skipped` or `unsupported`; `message` is that diagnostic's text. |
| `singular_system` | The matrix is degenerate: not a valid resistance matrix, or ports 0 Ω apart that disagree about a third port. |
| `rounded_verification_failed` | The cards at 12 digits no longer reproduce every pair within 1e-6. |
| `name_collision` | The block's name is also a subcircuit of this extraction, or another exported net's: SPICE is case-insensitive and keeps only the first definition of a name. |

Each such net also appends one line to `warnings[]`. When no net qualifies,
no file is written and `path` and `sha256` are `null`. The run still exits `0`
with the measurement report, as an `unattached_port` does without the flag.

**Port names.** A pin name has to be one SPICE token that stays distinct:
letters, digits and underscores, starting with a letter or underscore, and not
`gnd`. SPICE is case-insensitive, `0` and `gnd` are global ground whatever the
instance connects (ngspice-47 reads a formal pin named `gnd` as node 0), and
whitespace splits a name in two. A name that breaks the rule, or two on one net
that differ only by case, is refused by name (exit 1) before any geometry is
read. The measurement alone keeps accepting these names; `A` on one net and
`a` on another are fine, as pins of different blocks.

**Where it cannot run.** The runset engine refuses the flag by name, and so
does `--backend batch` (the runner returns no extra deck): use `--backend
local`. `--no-netlist` is allowed, since the deck is written from the report,
not sliced from the netlist. `PATH` must not be the netlist's own path, which
the same run writes first. Like `--subcircuit`, the flag is not replayed by
`--check --rerun`, so a committed report from a run with it shows drift under
`--rerun`; use cheap `--check`.

### Switch on-resistance between two ports (`--on-resistance-port`, issue #12011)

For a multi-finger switch, `--on-resistance-*` answers one question: with the
channels of the selected MOS classes conducting, what resistance is there between
two physical ports on two different nets, and where does it come from? The
channels are solved together with the routing of both nets, so a finger far from
a port carries less current than a near one. It requires `--parasitics` (which
supplies the sheet, via and contact resistances) and is off by default: without
these flags the report and netlist are unchanged.

It is a DC, linear, layout-level estimate. It does not derive a channel
resistance from a gate bias, run a compact model, or claim silicon calibration.

This draws an 80-finger SKY130 switch and measures it
(see [`examples/on-resistance/`](../../examples/on-resistance/README.md); run
from the repository root):

```bash
python3 examples/on-resistance/switch_array.py --fingers 80 -o switch.gds
klt extract switch.gds --deck sky130 --parasitics -o switch.spice \
  --on-resistance-port name=A,net=S,layer=metal1,box=0:-1.600:0.3:-0.600 \
  --on-resistance-port name=B,net=D,layer=metal1,box=48.960:2.600:49.260:3.600 \
  --on-resistance-channel class=nfet,ohm_um=2000,contact_ohm=150 \
  --on-resistance-current 0.1 --format json
```

| Flag | Meaning |
|---|---|
| `--on-resistance-port` | Given exactly twice. `name=ID,net=NET,layer=ROLE,box=X0:Y0:X1:Y1`, or `edge=SIDE` in place of `box`; the keys, coordinates (µm) and box/edge coverage are those of [`--resistance-port`](#declared-measurement-ports---resistance-port-issue-10675). The two ports are on distinct nets; the port current enters the first and leaves the second. `layer` is a modelled conductor (`poly`, `metal<i>` or a sub-metal), not `diffusion`, and `terminals=` is not accepted. |
| `--on-resistance-channel` | Repeatable, one per class: `class=CLASS,ohm_um=VALUE[,contact_ohm=VALUE]`. `ohm_um` is the width-normalized on-resistance in **Ω·µm**: a finger of width `W_um` is a resistor of `ohm_um / W_um` Ω. It is positive and finite. `contact_ohm` is the resistance in Ω of **one** source/drain diffusion contact cut. |
| `--on-resistance-current` | The port current in **A**, positive and finite, at which peak loads are stated. |
| `--on-resistance-max-nodes` | Node cap of the network (default 500000). The same number caps mesh cells per polygon; edges, channels included, are capped at four times it. |

A request document carries `on_resistance_ports` (the flag's spec strings or
objects), `on_resistance_channels` (spec strings or
`{"class", "ohm_um", "contact_ohm"}` objects), `on_resistance_current` and
`on_resistance_max_nodes`.

**Selecting classes.** `CLASS` is the device class as in `devices[].class`, with
one refinement: a voltage or threshold flavour has its own on-resistance, so it
is selected as `<class>_<flavour>`. On sky130, `nfet` is the 1.8 V core device
only, and `nfet_lvt`, `nfet_hvi` and `nfet_nvt` are separate classes (the
netlist and `devices[]` call all of them `nfet`). Every device that is not
selected is left **open**, whatever its gate is connected to. A selected class
with no device in the layout is refused, and the diagnostic lists the classes
there are.

**Supported geometry.** Planar MOS devices whose source and drain are each one
diffusion region, including diffusion shared between fingers. A selected device
conducts when its source and drain are on the two port nets (or both on one of
them). A selected device that reaches a third net stays open
(`open_channels.dead_end`); if selected devices join two different
source/drain regions of the port nets *through* a third net, the measurement is
refused. That covers a series stack between the ports, and also a branch that
could carry current around part of one port's own routing. Asymmetric-drain
MOS are refused when selected. Devices and conductors that another option or a dummy marker
removes from extraction (`--abstract-cells`, for one) are not part of the
measurement. Only sky130 is tested.

**Model assumptions.** `model` in the report names the ones that change what the
number means.

- **Channel.** `ohm_um / W_um`, constant. No bias, temperature or body
  dependence beyond what you put in the coefficient.
- **Diffusion is ideal (0 Ω/sq).** One source/drain region is one node, so no
  source/drain sheet resistance is included, and fingers that share a region
  share that node. Add its effect to `ohm_um` or `contact_ohm` if it matters.
  The port nets' diffusion is routing whether or not the channels beside it are
  selected, so a region with two or more contacts can carry current between
  them. A drain extension of an asymmetric MOS is left out.
- **Contacts.** The resistance per diffusion contact cut comes from the parasitics
  deck, or from `contact_ohm`, which overrides it. A requested class prices
  every contact on its polarity's diffusion, even when it contributes zero
  conducting fingers. Classes of the same polarity must agree on the override.
  Where neither gives a value for a selected channel's diffusion the
  result is `contact_resistance_unknown`: a missing term is never a short. Other
  diffusion without a value (a polarity with no selected channel) is left out
  and reported as `passive_diffusion_omitted`; the value then **may read high**.
  `contact_ohm=0` declares the contacts ideal. The mesh also treats a cut
  edge below 1e-9 Ω as ideal. In both cases `unresolved_loads` names the
  affected cut type, and its peak current and location are `null`.
- **Routing.** Poly on a port net conducts through a MOS gate at the same
  sheet resistance as the rest of the strap. The deck's coefficients apply
  to poly, sub-metals, metals and vias (`--deck-option parasitic_corner=…`
  selects the corner). These layers use the same mesh as the
  [resistance graph](#terminal-aware-resistance-graph---resistance-graph-issue-2982)
  does. A mesh reported as `spreading_mesh_reduced` **may read
  high**. Other nets, substrate and self-heating are not modelled.
- **Ports.** Each port holds the conductor it covers at one potential. It must
  reach exactly one conductor polygon (`ambiguous_port`), so a selector can
  never tie two pieces of metal that the layout joins only through resistance.

**Report.** `on_resistance` is added to the extract report. When `status` is
`unsupported`, `resistance_ohm`, `voltage_v`, `contributions_ohm`, `balance`,
`network` and `open_channels` are `null`, the lists are empty and `diagnostics`
says why; the command still exits 0, so check `status`. Malformed flags, a net
name no net has, and missing `--parasitics` are errors (exit 1).

| Field | Meaning |
|---|---|
| `status` | `ok` or `unsupported`. |
| `resistance_ohm` | Port-to-port resistance, Ω. |
| `current_a`, `voltage_v` | The stated port current (A) and the voltage it drops (V). |
| `contributions_ohm` | `{channels, conductors, cuts}`, Ω: the shares of `resistance_ohm`. |
| `ports[]` | `{name, net}`, plus `layer` and `box_um` or `edge`/`edge_um` when solved. |
| `model` | `{channel, diffusion, gate_poly, unselected_channels, current_density_basis}`. The `gate_poly` value `poly_sheet` uses the deck's poly sheet resistance across the gate. |
| `channels[]` | Per selected class: `class`, `ohm_um`, `contact_ohm_per_cut`, `contact_source` (`caller`, `deck` or `null` when no contact is on that diffusion), `count`, `total_width_um`, `resistance_ohm` (its share), `peak_current_a` (largest finger current), `peak_current_density_a_per_um` (finger current over finger width, the largest) and `peak_at_um` (that finger). A class with no finger between the ports has `count` 0 and `null` peaks. |
| `open_channels` | `{unselected, dead_end}`: devices on the port nets that were left open. |
| `conductors[]` | Per routing layer: `layer`, `sheet_res_ohm_sq`, `resistance_ohm`, `peak_current_density_a_per_um`, with the cross section it was found on: `peak_width_um`, `peak_current_a` (the current through that one mesh interface, not the whole wire) and `peak_at_um`. |
| `cuts[]` | Per cut type: `cut`, `lower`, `upper`, `ohm_per_cut`, `source` (`deck` or `caller`), `count`, `resistance_ohm`, `peak_current_a` (largest absolute current through one physical cut) and `peak_at_um`. Both peak fields are `null` if the mesh treated any cut of this type as ideal. |
| `unresolved_loads[]` | `{element, reason}`: loads this model cannot determine. |
| `balance` | `{contribution_sum_ohm, relative_error, tolerance}`. |
| `network` | `{nodes, edges, excitations}`; `excitations` is always 1. |
| `diagnostics[]` | `{code, message, detail}`, below. |

Current density is current per unit **width** (A/µm); no metal thickness is
assumed. The width is that of the mesh interface or port face the current
crosses. Crowding under a port or a cut footprint is not solved.

**Contributions.** Each element's share is its dissipation `I²r` divided by the
square of the port current, so `contributions_ohm` and the per-entry
`resistance_ohm` values add up to `resistance_ohm`. The report checks that sum
against the solved port voltage; a relative difference above **1e-6** gives
`status: unsupported` with `dissipation_balance_failed`. The recovered branch
currents must also balance at each electrical node after ideal connections are
merged. A mismatch above **1e-6** of the port current gives
`current_balance_failed` and suppresses the measurement. The network is linear
and solved once, for 1 A, so another `--on-resistance-current` gives the same
resistance and proportionally scaled loads. No terminal-pair matrix is built.

| Diagnostic | Meaning |
|---|---|
| `contact_resistance_unknown`, `sheet_resistance_unknown`, `via_resistance_unknown` | Model data is missing. |
| `unattached_port`, `ambiguous_port` | A port covers no conductor, or more than one (or its net name identifies more than one net). |
| `ports_disconnected` | No conducting path joins the ports. |
| `channel_class_not_found`, `no_selected_channels` | Nothing of a selected class can conduct between the ports. |
| `series_channels_unsupported`, `unsupported_channel_geometry`, `conflicting_contact_resistance`, `unsupported_geometry` | Outside what this measurement models. |
| `graph_too_large` | A resource cap was exceeded; raise `--on-resistance-max-nodes`. |
| `singular_system`, `dissipation_balance_failed`, `current_balance_failed`, `non_finite_result` | The network could not be solved accurately enough, or a result (at this current or these coefficients) is outside the supported numeric range. |
| `uncontacted_diffusion`, `spreading_mesh_reduced`, `passive_diffusion_omitted` | Can accompany an `ok` result: selected diffusion with no contact (those channel ends are open), a coarsened mesh, or diffusion left out for want of a contact resistance (for the last two the value may read high). |

**Cost.** Run time and memory grow with the mesh, and `--parasitics` itself is
part of both. One recorded run of the whole command on 2000 fingers:

```bash
python3 examples/on-resistance/switch_array.py --fingers 2000 -o switch.gds
/usr/bin/time -v klt extract switch.gds --deck sky130 --parasitics -o switch.spice \
  --on-resistance-port name=A,net=S,layer=metal1,box=0:-1.600:0.3:-0.600 \
  --on-resistance-port name=B,net=D,layer=metal1,box=1220.160:2.600:1220.460:3.600 \
  --on-resistance-channel class=nfet,ohm_um=2000,contact_ohm=150 \
  --on-resistance-current 0.1 --format json
```

Intel Xeon Platinum 8488C, 16 logical CPUs, 30 GiB, Linux, shared and loaded
(load average 23–37), 2026-12-29: **38.5 s** wall, **552 MiB** peak RSS
(565220 kB). Result: `ok`, R = 83.897 Ω (channels 2.492, conductors 80.826,
cuts 0.579), 148096 nodes, 236160 edges, 1 excitation,
`spreading_mesh_reduced`. The contact and channel values are illustrative.

`--check --rerun` does not replay `--parasitics` or these flags; use `--check`.

### Load-vector DC solve (`--load-solve`, issue #12099)

`--resistance-graph` answers every terminal pair of a net: an `N × N` matrix
from `N − 1` injections. A static current pattern on a supply or ground rail
asks something smaller, one load vector. `--load-solve CASE.json` solves that:
it holds the reference ports at their voltages, injects each load's current
and reports the voltage at every load. No matrix is built, and there is no
terminal cap.

It requires `--parasitics` and not `--resistance-graph`, and it solves only the
net the case names. It adds the `load_solve` block to the report; the
`parasitics` block and the written netlist are unchanged.

This is a 100 × 1 µm GF180 Metal1 ground rail with a 0 V pad at its left end
and 1 mA returning into it at x = 40 µm:

```bash
klt draw --cell-name RAIL -o rail.gds --params '{"shapes": [{"layer": [34, 0], "rect_um": [0, 0, 100, 1]}], "labels": [{"layer": [34, 10], "text": "VSS", "at_um": [50, 0.5]}]}'
cat > case.json <<'JSON'
{
  "net": "VSS",
  "ports": [{"name": "pad", "layer": "metal0", "edge": "left"}],
  "loads": [
    {"name": "load", "layer": "metal0", "box": [39.999, 0, 40.001, 1], "current_into_net_a": 0.001}
  ]
}
JSON
klt extract rail.gds --deck gf180mcu --top RAIL --parasitics --load-solve case.json --format json
```

The report's `load_solve` is 40 squares of 0.090 Ω at 1 mA:

```json
{
  "status": "ok",
  "net": "VSS",
  "ports": [{"name": "pad", "voltage_v": 0.0, "current_into_net_a": -0.001, "status": "ok"}],
  "terminals": [{"name": "load", "current_into_net_a": 0.001, "voltage_v": 0.00359991, "status": "ok"}],
  "conservation": {
    "terminal_current_into_net_a": 0.001,
    "port_current_into_net_a": -0.001,
    "residual_a": 0.0,
    "unsolved_current_into_net_a": 0.0
  },
  "solver": {"method": "direct", "iterations": 0, "residual": null},
  "nodes": 5,
  "edges": 4,
  "diagnostics": []
}
```

#### The load case

| Key | Meaning |
|---|---|
| `net` | The net, spelled as in `parasitics.nets[].net`. |
| `ports` | The reference ports, at least one. Each is a place plus `voltage_v` (volts, default `0`). |
| `loads` | The load terminals, at least one. Each is a place plus `current_into_net_a` (amperes, required). |
| `limits` | Optional object; see "Limits". |

A **place** is `name`, `layer` and one of `box` or `edge`, or `terminals`, with
the meanings given under
["Declared measurement ports"](#declared-measurement-ports---resistance-port-issue-10675),
and without `net`. `box` is four numbers in micrometres. Names are unique
across `ports` and `loads`. A `terminals` entry is named by its selection when
it gives no `name`, so one device terminal per load reads
`{"terminals": "$1.S", "current_into_net_a": 1e-6}`.

- **Sign.** Every current is the current **into the net**. A load drawing from
  a supply rail is negative; one returning current to a ground rail is
  positive. Voltages share the reference of `voltage_v`, so a supply rail held
  at `1.8` with negative loads reads below `1.8`.
- **A place is one potential.** A box load ties all the net's metal inside the
  box together, so its current leaves an equipotential patch, not a point. In
  the example a box from x = 39 to 41 would read the voltage at x = 39. Keep
  boxes narrow where that matters. Boxes that cover common metal are tied to
  each other and read one voltage.
- **Device terminals** (`terminals`) reach a MOS `S` or `D` through its
  diffusion contact, on the same decks as a `--resistance-port` tie: GF180,
  SG13G2, or a `sub_metals` cut with `"joins": "diffusion"`. On other decks,
  place each load with a `box`.

#### The network

The conductors, mesh and cut resistances are those of `--resistance-graph`, at
the corner selected by `--deck-option parasitic_corner=…` or from
`--parasitics-file`. MOS diffusion is modelled only under the terminals a load
or port selects. Three differences matter:

- `--resistance-graph-r-cut` and the `--resistance-graph-max-*` flags do not
  apply.
- A cut with no resistance value makes the whole net `unsupported`
  (`via_resistance_unknown`). The built-in sg13cmos5l deck does this on a rail
  with a Metal1 to Metal2 via; `--parasitics-file` can supply the value.
- A `spreading_mesh_reduced` diagnostic means the mesh around small contacts
  was coarsened to stay within a budget, so voltage drops may read high.

#### Result

| Field | Meaning |
|---|---|
| `status` | `ok`; `incomplete` (some load or port has no voltage); `not_converged`; or `unsupported` (nothing is solved, or ports at different voltages are shorted together). |
| `ports[]` | `name`, `voltage_v`, `current_into_net_a` (what the port delivers), `status`. The current is `null` when the port is not solved, or when several ports share one electrode, which has no defined split. |
| `terminals[]` | One entry per load, in case order: `name`, `current_into_net_a`, `voltage_v`, `status`. |
| `conservation` | `terminal_current_into_net_a` (solved loads), `port_current_into_net_a`, `residual_a` (their sum) and `unsolved_current_into_net_a` (loads with no voltage, outside the balance). `null` when nothing is solved. |
| `solver` | `method` (`direct` or `iterative`), `iterations`, `residual` (`null` for `direct`). `null` when nothing is solved. |
| `nodes`, `edges` | Size of the network. |
| `diagnostics[]` | `{code, message, detail}`. |

A load or port without a voltage reads `voltage_v: null` (a port keeps the
`voltage_v` you gave it) and is never left out. Its `status` says why:

| `status` | Meaning |
|---|---|
| `unattached` | It reaches none of the net's metal (`unattached_port`). |
| `no_path_to_port` | Its part of the net has no conducting path to any reference port. |
| `not_converged` | The iterative solve on its part of the net hit its iteration cap. |
| `conflicting_port_voltage` | Its part of the net shorts ports held at different voltages. |
| `not_solved` | Nothing was solved: the network is `unsupported`, or a reference port is unattached (`reference_port_unattached`). |

The run still exits `0`: **gate on `load_solve.status`**. A malformed case, an
unknown net, layer, device or terminal, or a terminal on another net is an
error (exit `1`). `--check --rerun` does not replay this flag, so use cheap
`--check` on a committed report that has it.

#### Limits

`limits` holds integers:

| Key | Default | Meaning |
|---|---|---|
| `max_nodes` | 2,000,000 | Network nodes; edges get four times as many. Over it the run is `unsupported` with `graph_too_large`. |
| `max_mesh_cells` | `max_nodes` | Mesh cells of one conductor polygon. |
| `max_direct_work` | 300,000,000 | Link updates the direct sparse elimination may make before the iterative (conjugate gradient) solver runs instead. `0` goes straight to the iterative one. |
| `max_iterations` | the solver's own | Cap on the iterative solver. |

### Curated-coefficient gaps: `metals_without_coefficient` (issue #547)

The per-deck `PARASITICS.metals` table (see "The coefficients are curated
per-PDK-family" above) is index-aligned with the extraction deck's own
`metals` stack, but the two tuples are curated independently — a deck can
declare more metal levels for connectivity than it has sourced RC
coefficients for. `_compute_parasitics` walks `PARASITICS.metals`
index-aligned against the extraction deck's `metals`, so any level past the
end of the shorter tuple (or an explicit `None` entry) silently contributes
zero resistance and capacitance to every net's reported parasitics — the
level is invisible in the number, not merely approximate. This was gf180mcu's
shape until issue #547: `PARASITICS.metals` had one entry (Metal1) against a
5-level `EXTRACTION_DECK.metals` stack, so `--parasitics` on gf180mcu reported
the R and C of Metal1 geometry only, with Metal2 through Metal5 contributing
exactly zero and no signal anywhere in the response saying so.

`metals_without_coefficient` surfaces this gap the same way `ignored_layers`
surfaces geometry the connectivity graph never reads: one entry per gap,
`{"metal_index": int, "layer": int, "datatype": int}` (`metal_index` is
0-based, matching both tuples' shared indexing — index 0 is the deck's
bottom-most metal level, e.g. gf180mcu's Metal1), sorted by `metal_index`.
Empty when every declared metal level has a coefficient — true for both
shipped decks today. A non-empty list is also mirrored as a prose entry in
top-level `warnings[]`, e.g. `"'gf180mcu' deck's PARASITICS.metals has no R/C
coefficient for Metal3, Metal4 -- ..."`, so a caller checking only
`warnings[]` still sees it.

The two kinds of gap differ in geometry, for curated decks and
`--parasitics-file` alike. An explicit `None` (`null` in a file) level with
shapes on it is still a conductor (issue #11236): it is a plate for the
coupling terms, the cuts into it are listed in `cut_landings`, and under
`--resistance-graph` a net that uses it is `unsupported` with
`sheet_resistance_unknown`, so `terminals` and `pair_resistance_ohm` are `[]`
and the legacy scalar is selected. The star still has a leg for every device
terminal. A level past the end of the tuple is not a conductor to any of these:
a cut into it is where current leaves the modelled conductor. No shipped deck
has either kind of gap, and a coefficient file cannot express the second.

### Curated-coefficient gaps: `conductors_without_capacitance_coefficient` (issue #12312)

`conductors_without_capacitance_coefficient` lists each declared conductor
whose ground capacitance model is absent, in layer-role order. Diffusion uses
the deck's bound active layer, followed by poly, each named `sub_metals` level
and each indexed metal level. A wiring-only coefficient file with no active
binding skips diffusion. The built-in `sg13g2` deck reports this gap.

```json
"conductors_without_capacitance_coefficient": [
  {"role": "diffusion", "layer": 1, "datatype": 0}
]
```

A model whose coefficients are an explicit `0.0` is a model and is not listed;
an absent or `null` one is. It is present on every `--parasitics` report, with
or without a critical-net selection, and is a deck-level statement that does
not depend on the layout. It reports substrate (ground) models only: a listed
conductor has no ground entry from that layer, and an unlisted one can still
lack a coupling term (see the pair lists above and below). Like the
cross-layer list it is not mirrored into `warnings[]`.

### Curated-coefficient gaps: `overlap_pairs_without_coefficient` (issue #760)

The vertical-overlap coefficient family (`PARASITICS.metal_overlaps`) gets the
same treatment, for the same reason: entry `i` is the coefficient between
`metals[i]` and `metals[i+1]`, so a fully-populated table has `len(metals) - 1`
entries, and a shorter tuple (including the empty-tuple default a deck starts
from) or an explicit `None` entry means that adjacent pair silently
contributes **zero** coupling capacitance. Unlike the `metals` gap, the area
is not lost — it stays charged to ground exactly as it was before this
feature existed — but the crossover between those two levels is invisible in
the output, and a caller reading `model.coupling` would otherwise reasonably
assume it had been accounted for.

`overlap_pairs_without_coefficient` reports one entry per gap,
`{"lower_metal_index", "upper_metal_index", "lower_layer", "lower_datatype",
"upper_layer", "upper_datatype"}` (0-based indices into the deck's `metals`
tuple; pair index 0 is between the bottom two levels), sorted by
`lower_metal_index`. Empty for both shipped decks — each curates one
`defaultoverlap` coefficient per adjacent pair its stack declares — and
trivially empty for a deck with fewer than two metal levels. A non-empty list
is mirrored into top-level `warnings[]` the same way.

### Curated-coefficient gaps: `cross_layer_pairs_without_coefficient` (issue #11237)

The cross-layer lateral coupling family (`PARASITICS.cross_layer_sidewalls`)
gets the same treatment, gated on the only runs its pass makes: the field is
present only when a critical-net selection was requested. It names each
uncurated pair among the roles the pass can couple. These are the poly and
metal roles with a ground coefficient or a row in `cross_layer_sidewalls`. One entry per gap,
`{"role_a", "role_b", "layer_a", "datatype_a", "layer_b", "datatype_b"}`
(roles in canonical order, `"poly"` first as the lowest conductor, then
ascending metal indices; the list sorted the same way). A deck-level
statement independent of the layout, like its two siblings — and unlike
them it is **not** mirrored into `warnings[]`: every built-in deck leaves
every pair uncurated, so a warning would fire on every `--critical-net`
run. sky130 lists 21 pairs (poly and six metal levels); a deck that curates
a row drops that pair from the list.

### Driver-to-sink delay and matched-set statistics (`--parasitics-delay`, `parasitics.set_statistics`, issue #9674)

`parasitics.nets[]` reports a net's lumped C and its per-terminal star-leg R,
but nothing that says how *late* a sink sees an edge, and nothing that compares
nets with each other — a matched bus could only be graded on "the Cs are
equal". Both gaps are closed by **report-only post-processing** of the numbers
above: no extraction value, existing field or written SPICE card changes (the
netlist hash is identical with and without the flag).

```
klt extract bus.gds --deck sky130 --parasitics \
    --parasitics-net-pattern 'bus*' \
    --parasitics-delay XI0.M1.D --parasitics-delay XI1.M1.D --format json
```

**`--parasitics-delay DEVICE.TERMINAL`** (repeatable; requires `--parasitics`;
request field `parasitics_delay`) names the driving terminal in the same
spelling `parasitics.nets[].terminals[]` carries — `device` is the device's
`expanded_name()`, `terminal` its terminal name, split on the **last** `.` (so
`XI0.M1.D` is device `XI0.M1`, terminal `D`). A bus usually has one driver per
bit, so give one value per net; a net takes whichever requested driver is one
of its terminals. **A driver is never inferred.** A net the delay cannot be
taken on gets `delay_ps: null` and one `warnings[]` entry per reason. The warning
lists affected nets in sorted order, using device-terminal attachments to
identify anonymous nets when available. The possible reasons are:

- none of the requested drivers is a terminal of the net;
- more than one requested driver sits on the net (ambiguous);
- the driver is the net's only terminal (no sink);
- the net's network is neither the star nor the `--distributed-rc` ladder (the
  `klt pex --resistance-network` reduced network), or carries a
  `--mom-rlc-inductance-nh` series inductor an RC estimate does not describe.

**The model.** First-order **Elmore** delay — the first moment of the impulse
response, `T(sink) = Σₖ R(shared path to k and sink) · Cₖ` on the RC tree the
netlist actually carries, with the driving terminal as an ideal source (its own
capacitance is not charged through any resistor). Units: `ohm · fF = 10⁻³ ps`.
It is an **estimate**, flagged `parasitics.delay.estimate: true`, and inherits
this section's lumped-RC disclosure ("Engine: a first-order lumped reduction"
above): it is **not a field solve and not a SPICE transient**, there is no slew,
skew, higher moment or SDF output, and `0.69 · T` is the usual single-pole 50 %
step delay if you need one. `klt pex` is the tool for simulated deltas.

| `delay_model` | Applies to | Tree |
|---|---|---|
| `elmore_star` | `rc_model: "lumped"` nets | driver leg R → hub; hub carries the ground C plus coupling; one leg R to each sink. A star leg carries **no capacitance**, so **every sink of a star sees the same delay**, `R(driver leg) · C(hub)`. A hub-only terminal (`drop-r`, `drop-r-body`) *is* the hub. |
| `elmore_ladder` | `rc_model: "distributed"` nets (`--distributed-rc`) | the `segments[]` resistors between adjacent legs, one ground C per leg (`terminals[].capacitance_ff`), coupling on the middle leg (`pin_order`, the net's own hub). Sinks differ with their distance from the driver. |

Coupling to other nets counts as **grounded** at this net's hub — the neighbour
is held quiet (Miller factor 1); there is no switching-aggressor derating.
`--parasitic-variant drop-c-ground` and `drop-c-coupling` remove the capacitance
they did not emit, so the estimate describes the written network.

Additive fields, all **absent without the flag** (`docs/json-contract.md`):

| Field | Description |
|---|---|
| `parasitics.nets[].delay_ps` / `.delay_model` / `.delay_driver` | See the `nets[]` table above. |
| `parasitics.nets[].terminals[].delay_ps` | Each terminal's delay from the driver, picoseconds, in `terminals[]` order: `0.0` at the driver itself, `null` on a net the delay is `null` for. |
| `parasitics.delay` | `{"model": "elmore", "estimate": true, "unit": "ps", "drivers": [...]}` — the requested `DEVICE.TERMINAL` list, deduplicated, in the order given. |
| `parasitics.model.delay` | The model, named in words (`elmore_star` / `elmore_ladder`, an estimate, not a field solve), beside the other `parasitics.model` scope entries. |

**`parasitics.set_statistics`** is added whenever `--parasitics-net-pattern`
selected **more than one** net (with or without `--parasitics-delay`); it is
absent for a single matched net, for `--parasitics-net` exact names alone and
for a run with no pattern. It summarises the nets the patterns **matched in the
layout** (`net_count` of them), each in the same escaped spelling `nets[].net`
uses. Membership is by net, not by spelling: a matched net that emitted no
`nets[]` row (no ground-eligible geometry, e.g. a tie-off `VPB`, or a
same-labelled island beside a measured one) still counts once. It has no
measured value, so it is listed in every `excluded_nets` rather than silently
left out of `net_count`. A name given only with `--parasitics-net` is never a
member, even when a glob would match its spelling, and neither is a requested
name that no layout net carries:

```json
"set_statistics": {
  "net_count": 8,
  "adjacency": "natural-sorted net name (anonymous nets by attachment)",
  "c_ff":     {"min": 10.0, "max": 14.0, "spread": 4.0,
               "worst_adjacent_pair": {"nets": ["bus2", "bus10"], "net_ids": [4, 9], "delta": 3.2},
               "excluded_nets": []},
  "r_ohm":    { "...": "same shape" },
  "delay_ps": { "...": "same shape, or null without --parasitics-delay" }
}
```

- `c_ff` and `r_ohm` are each net's existing `capacitance_ff` (**ground** C, no
  coupling) and `resistance_ohm`; `delay_ps` is the worst-sink `nets[].delay_ps`
  above (which **does** include coupling as grounded C — they are different
  questions, so compare like with like).
- `spread` is `max − min`. `worst_adjacent_pair` is the neighbouring pair whose
  values differ most (`delta` is that difference, `net_ids` disambiguate
  same-labelled islands, a tie keeps the first). **Adjacent means neighbours in
  natural-sorted net-name order** — digit runs compare as numbers of any length
  (by significant digits, then spelling; never converted to an integer), so
  `bus2` precedes `bus10` — which is a naming convention, not a layout
  adjacency; it does not know which nets run side by side. An anonymous
  `\$<n>` net is ordered by the counter-free `$anon<…>` name built from its
  `<device>.<terminal>` attachments (the name the canonical view reports for
  it), not by its counter; a net with no device terminal keeps its raw name.
  Nets that share one label tie-break on their terminals and then their
  measured values, never on `net_id`, so a renumbering of islands or of
  anonymous nets cannot change which pair is reported.
- The canonical comparison view (`klt evidence canonicalize`, `--check --rerun`)
  drops the extraction IDs in each `worst_adjacent_pair.net_ids` and sorts
  `excluded_nets` by canonical name. The raw report keeps the IDs for lookup.
- A quantity a net does not have (`delay_ps` is `null`, or the net emitted no
  row) is left out: the statistics are over the nets that **do** have it,
  `excluded_nets` lists the rest, and adjacency pairs neighbours among the nets
  that remain. One measured value gives `spread: 0.0` and a `null`
  `worst_adjacent_pair`; a quantity no selected net has is `null`.

### Parasitic network integrity (`parasitics.integrity`, `nets[].integrity`, issue #2764)

Nothing before issue #2764 checked that the emitted RC network itself is
well formed: an extractor bookkeeping bug — a ladder split into islands, a
near-zero resistor bridging two nets, a negative or non-finite R, a
capacitor that no longer sums back to the net's declared total — silently
flowed into `klt sim` and surfaced only as a confusing simulation result.
Every `--parasitics` run therefore validates the network it just emitted
and reports the result as **per-net status values, not exceptions**: an
agent branches on them, and a finding never changes `status`, never adds a
warning, and never repairs the network.

**What is checked — and the model limit.** These diagnostics validate the
*generated RC model*: the `R`/`C`/`L` cards injection actually wrote and the
bookkeeping that produced them. A `pass` here does **not** certify that the
layout is free of geometric opens or shorts — a layout-level discontinuity
that the extractor measured faithfully is a good model of a bad layout, and
detecting that is layout signoff's job, not this report's. Conversely, a
finding is a defect in the emitted model (or the extraction that produced
it), not evidence about the silicon.

Connectivity is judged over the DC-conducting elements only — resistors and
inductors join nodes; **capacitors never do** (an open at DC is not bridged
by a coupling cap, and a legitimate capacitor endpoint is not automatically
an orphan). Node identity is the original net's circuit-scoped `net_id`
(`Net.cluster_id`), not its display name: two same-named nets (issue #765's
un-strapped `VGND` islands) keep distinct identities, and a resistor is a
cross-net candidate because its endpoints' *owners* differ, never because
their names do.

Top-level `parasitics.integrity`:

| Field | Type | Description |
|---|---|---|
| `short_threshold_ohm` | number | The cross-net short-candidate threshold in force (ohms). Default `1.0`. See the `short_candidates` semantics below. |
| `cap_tolerance` | object | The ground-capacitance reconciliation tolerances in force: `absolute_ff` (`1e-06` — below the report's own 6-decimal fF resolution) and `relative` (`1e-09`). |
| `max_detail_items` | integer | The cap on every `details` list (`20`). Counts are always complete even when a list truncates. |
| `nets_checked` | integer | Number of nets the checks ran on (== `len(nets)`). `0` on a run that injected nothing (the block is still present — schema stability). |
| `nets_with_findings` | integer | Nets with at least one finding (`open`, any island/orphan/suspicious/short count, a `mismatch` capacitance, or a `flagged` `poly_dominance` — an `expected` one is not a finding). `not_applicable` never counts as a finding. |
| `open_nets` | integer | Nets whose `open.status` is `"open"`. |
| `island_components` | integer | Total island components across all nets. A fully detached node is both an island and an orphan — the two definitions genuinely overlap, by design. |
| `orphan_nodes` | integer | Total orphan nodes across all nets. |
| `suspicious_resistors` | integer | Total malformed resistors across all nets. |
| `short_candidates` | integer | Total cross-net short candidates across all nets. |
| `capacitance_mismatches` | integer | Nets whose ground-capacitance reconciliation status is `"mismatch"`. |
| `poly_dominant_nets` | integer | Additive counter (issue #9918). Nets whose `poly_dominance.status` is `"flagged"` or `"expected"`: the poly term exceeds the metal term on a net that has at least one non-gate leg. Only the `flagged` ones — gate poly — also count in `nets_with_findings`. |

The summary carries no net names — per-net detail lives on the nets
themselves, so rerun canonicalization re-sorts it together with each entry.

Per net, `nets[].integrity`:

| Field | Type | Description |
|---|---|---|
| `open` | object | Terminal-connectivity status. `status` is `"pass"` (every required terminal in one DC component), `"open"` (some are not — `disconnected_count`/`disconnected_terminals[]` name them, first required terminal's component is the reference), or `"not_applicable"` (`reason` says why: a **lumped** net's star hangs every terminal leg off the hub by construction, so the model carries no measurable terminal-connectivity evidence — reported as `not_applicable`, never a pass; a net with no required terminals cannot support the check; a single required terminal is vacuously connected). Only a **distributed** net (over its emitted segment resistors) or a **reduced** net (issue #6899, over its emitted pair resistors) gets the real union-find. Zero/one-terminal behavior: zero terminals → `not_applicable`; one terminal → `pass`. |
| `islands` | object | Connected components of the net's DC graph containing none of its required terminals: `count` (always complete), `details[]` (capped at `max_detail_items`, each `{"nodes": [...]}` with sorted members, islands ordered by first member), `details_truncated`, `reason` (`null`; a no-required-terminals net reports `count: 0` with the reason instead — with no main body, every component would be an island and the count would carry no finding value). |
| `orphan_nodes` | object | Nodes of the net's universe with no element attached at all — same `{count, details[], details_truncated, reason}` shape, each detail `{"node": ...}`. A node attached even only by a capacitor is a legitimate capacitor endpoint, **not** an orphan. A fully detached node is both an orphan and (degenerately) an island. |
| `suspicious_resistors` | object | Malformed resistors this net emitted, diagnosed before any graph arithmetic so a malformed value can neither crash the checker nor leak into the JSON: `negative`, `zero`, `non_finite` (NaN/±Inf — the value serializes as `null`), `self_loop` (a resistor with both endpoints on one node). Each detail: `{"device", "node_a", "node_b", "resistance_ohm", "issues"}` with `issues` sorted, details sorted by device name. Intentional substrate DC ties are excluded. |
| `short_candidates` | object | Injected parasitic resistors whose endpoints resolve to **different owners** — a different original net, or the shared ground — at or below `short_threshold_ohm` (default `1.0`, comparison **inclusive**: exactly at the threshold is a candidate). Each detail adds `owner_a`/`owner_b` (net ids, or `"ground"`). Attributed to exactly the net that emitted the resistor — never double-reported. Ordinary within-net segments (including ones clamped to the extractor's `1e-3` Ω minimum), drawn functional resistors (which are not part of this network at all), and the `1e12` Ω substrate DC ties are never short candidates. |
| `capacitance` | object | Ground-capacitance reconciliation: `declared_ff` (the net's declared total) vs `computed_ff` (the sum of its emitted ground-capacitor values — each read back from the created device's own `C` parameter, so a capacitor whose emitted value went wrong is caught rather than the declared total being compared to a copy of itself — **each capacitor counted exactly once**; coupling capacitance is kept separate and never enters the sum), `delta_ff` = computed − declared, `status` (`"pass"` when `|delta| <= max(absolute_ff, relative × |declared|)`; `"mismatch"` otherwise — including when either side is non-finite, which also serializes its value as `null`; `"not_applicable"` only for a replacement model that declares itself incomparable, with its `reason`), plus the echoed `tolerance`. The current MoM substitutions stay checkable: they rewrite the declared entry *before* emission, so declared and emitted still describe the same capacitance. |
| `poly_dominance` | object | Additive (issue #9918). Whether poly dominates the series sum of a net that has terminals carrying current — the one check that reads the net's measured role terms (`by_layer[]`) rather than its emitted cards, and reports the measured condition whatever the emitted topology did with it. It applies to every net with a non-gate leg: `poly_resistance_ohm` (the net's `by_layer` poly term) exceeds `metal_resistance_ohm` (the sum of its `metal<i>` terms). `cause` says what that most likely is — `"gate_poly"` when the net also has a MOS gate leg (`gate_terminal_count` > 0: a gate lead or stub in the series sum, the possible error the star's gate split exists for) and `"resistor_routing"` when it has none (a poly resistor's node is poly-dominated by construction: expected). `status` follows the cause: `"flagged"` for `gate_poly`, a finding; `"expected"` for `resistor_routing`, reported and counted in `poly_dominant_nets` but not a finding, because a healthy extraction of a poly resistor trips nothing; `"pass"` when the poly term does not exceed the metal term (equality included; `cause` is `null`); `"not_applicable"` for a `reduced` net (its legs come from the solved resistance graph, not the lumped role sum), a net that emitted no leg resistor (`drop-r`, or no device terminal), a net with no non-gate leg (every leg is a gate, so the poly term is each leg's own lead resistance), or a non-finite role term (`suspicious_resistors` owns malformed values). `poly_dead_end_ohm` is the part of the poly term Pass 1 measured as dead-end gate branch (`null` when none was measured, e.g. a net with no gate leg); only a lumped star applies it, and the `reason` of a `flagged` net says which topology was written — the star's dead-end split, the distributed ladder that conserves the whole total with no correction, or a star that found nothing to move — with `--resistance-graph` named as the cross-check. `non_gate_terminals` lists each non-gate leg as `<device>.<terminal>` in emission order, capped at `max_detail_items` (`details_truncated`), while `non_gate_terminal_count` is always complete. `gate_terminal_count`, `non_gate_terminal_count` and `non_gate_terminals` are a census of the **legs the net emits**, not of its physical terminals: a terminal left on the hub with no leg (every terminal under `drop-r`, the body terminal under `drop-r-body`) is in none of them, so a net whose only terminals are a gate and a `drop-r-body` body is `not_applicable` (no non-gate leg), not a mixed-leg star. |

Example — a healthy lumped net (and the summary of a clean run) as emitted:

```json
"integrity": {
  "short_threshold_ohm": 1.0,
  "cap_tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 },
  "max_detail_items": 20,
  "nets_checked": 6,
  "nets_with_findings": 0,
  "open_nets": 0,
  "island_components": 0,
  "orphan_nodes": 0,
  "suspicious_resistors": 0,
  "short_candidates": 0,
  "capacitance_mismatches": 0,
  "poly_dominant_nets": 0
}
```

```json
"integrity": {
  "open": {
    "status": "not_applicable",
    "reason": "lumped model: terminal legs attach to the hub by construction; no distributed segments to check connectivity over",
    "disconnected_count": 0,
    "disconnected_terminals": [],
    "details_truncated": false
  },
  "islands": { "count": 0, "details": [], "details_truncated": false, "reason": null },
  "orphan_nodes": { "count": 0, "details": [], "details_truncated": false, "reason": null },
  "suspicious_resistors": { "count": 0, "details": [], "details_truncated": false, "reason": null },
  "short_candidates": { "count": 0, "details": [], "details_truncated": false, "reason": null },
  "capacitance": {
    "status": "pass",
    "declared_ff": 1.910204,
    "computed_ff": 1.910204,
    "delta_ff": 0.0,
    "reason": null,
    "tolerance": { "absolute_ff": 1e-06, "relative": 1e-09 }
  },
  "poly_dominance": {
    "status": "pass",
    "cause": null,
    "poly_resistance_ohm": 0.0,
    "metal_resistance_ohm": 38.2,
    "poly_dead_end_ohm": null,
    "gate_terminal_count": 0,
    "non_gate_terminal_count": 2,
    "non_gate_terminals": ["$3.D", "$4.S"],
    "details_truncated": false,
    "reason": null
  }
}
```

The `poly_dominance` block of a gate-bearing net the finding does flag —
a divider node with gate fingers and a resistor head on it, as in issue
#9918 (`poly_dead_end_ohm` is the part the star moved onto the gate legs):

```json
"poly_dominance": {
  "status": "flagged",
  "cause": "gate_poly",
  "poly_resistance_ohm": 1486.4095,
  "metal_resistance_ohm": 15.2381,
  "poly_dead_end_ohm": 1450.862,
  "gate_terminal_count": 4,
  "non_gate_terminal_count": 1,
  "non_gate_terminals": ["$5.A"],
  "details_truncated": false,
  "reason": "poly series R exceeds metal series R on a net with both MOS gate and non-gate legs; the star kept the measured dead-end gate poly (poly_dead_end_ohm) off the non-gate legs; poly that joins non-gate ports stays on the backbone -- cross-check with --resistance-graph"
}
```

and the far end of that resistor, which is poly-dominated by construction —
reported, counted in `poly_dominant_nets`, and not a finding:

```json
"poly_dominance": {
  "status": "expected",
  "cause": "resistor_routing",
  "poly_resistance_ohm": 50.61,
  "metal_resistance_ohm": 13.913,
  "poly_dead_end_ohm": null,
  "gate_terminal_count": 0,
  "non_gate_terminal_count": 1,
  "non_gate_terminals": ["$5.B"],
  "details_truncated": false,
  "reason": "poly series R exceeds metal series R on a net with no MOS gate leg: the poly is this net's own routing, in every terminal's path (expected for a poly resistor's node)"
}
```

`klt pex` propagates the same diagnostics as
`extraction.parasitic_integrity` — see [`pex.md`](pex.md)'s field table.

### Parasitic model scope (`parasitics.model`)

Before issue #728, nothing in the emitted netlist or JSON declared the
parasitic model's boundaries. A consumer could only infer scope by noticing
that every `C_*` card's second terminal was the same ground net, which reads
back indistinguishable from "the tool looked for coupling here and found
none." As of issue #760 that inference would also be *wrong* — some cards now
connect two signal nets — which is exactly why the declaration is a field
rather than a doc paragraph.

`parasitics.model` states the model's own boundaries machine-readably instead
— a fixed, four-key object present on every `parasitics` block (including the
all-zero case, when no net had eligible interconnect geometry to parasitize):

| Key           | Value (verbatim)                                                                                                                                          |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `capacitance` | `"net-to-ground for every net's own (non-coupled) area/perimeter, plus net-to-net for the vertical-overlap coupling `coupling` describes below -- a coupled net pair gets a direct capacitor between their two hub nodes, not just capacitors to the deck's ground/substrate net"` |
| `coupling`    | `"vertical overlap (crossover) unconditionally -- where one net's conductor on an adjacent metal level sits directly over another *distinct* net's conductor, that overlap area is charged between the two nets instead of to ground (issue #760) -- plus lateral (same-layer, sidewall) coupling, but only for a net pair naming one of the caller's declared `--critical-net` nets (issue #976): facing-edge length within that layer's own minimum-spacing lookback is charged between the two nets, *additively* (not deducted from either net's substrate fringe term, unlike the vertical case -- a known simplification). Any same-layer pair with neither side named `--critical-net`, and fringe shielding in general, are still not modelled"` |
| `resistance`  | `"single lumped series resistance per net, counted from the sheet resistance of the net's conductor fragments (poly and the metal stack) only -- contact and via (cut) resistance is not part of the written star or ladder, although a terminal's own contact or via stack sits in series with its leg: each net's `cut_landings[]` lists the landings left out with the deck's per-cut ohms (`null` where it curates none), `unlisted_cut_count` counts the net's other cuts, and `--resistance-graph` prices the landings between conductor roles it models into its terminal-pair matrix (issue #10571). The total is distributed as a star across that net's device terminals (issue #592) -- not a per-segment, distributed RC ladder, *unless* `--distributed-rc` names this net via `--critical-net` (issue #977, Epic #709 Phase 2b): then the net's terminals are ordered along their approximate physical spread and its total R/C is broken into a chain of per-segment resistors (segment length proportional to inter-terminal distance) with a ground capacitor at each terminal node (proportional to its adjacent segment length/2), instead of one star hub -- still an approximation (terminal position is a device-placement proxy, not true per-segment routing geometry), but a strictly finer-grained one than the single-hub star"` |
| `frequency`   | `"quasi-static -- one frequency-independent R and C per net; no skin effect, no distributed transmission-line behavior"`                                       |

The text is static — identical across every deck, cell, and run — so a
downstream flow can assert the exact model it is relying on instead of a human
inferring the model's limits by grepping capacitor terminals. Issue #728
anticipated exactly one use of that: "fail the run if
`parasitics.model.coupling != 'not modelled'`" once a coupling-aware increment
lands. Issue #760 **is** that increment, so such an assertion now starts
firing by design — the value no longer reads `"not modelled"`. A consumer that
wants "no coupling at all" must now either pin the full string or omit
`--parasitics`. The same four lines are also written as `*`-commented
header lines at the top of the SPICE netlist whenever `--parasitics` was
given, immediately after the existing `* extracted by klt extract --deck
<name>` line:

```
* extracted by klt extract --deck sky130
* parasitic model (--parasitics):
* - capacitance: net-to-ground for every net's own (non-coupled) area/perimeter, plus net-to-net for the vertical-overlap coupling `coupling` describes below -- a coupled net pair gets a direct capacitor between their two hub nodes, not just capacitors to the deck's ground/substrate net
* - coupling: vertical overlap (crossover) unconditionally -- where one net's conductor on an adjacent metal level sits directly over another *distinct* net's conductor, that overlap area is charged between the two nets instead of to ground (issue #760) -- plus lateral (same-layer, sidewall) coupling, but only for a net pair naming one of the caller's declared `--critical-net` nets (issue #976): facing-edge length within that layer's own minimum-spacing lookback is charged between the two nets, *additively* (not deducted from either net's substrate fringe term, unlike the vertical case -- a known simplification). Any same-layer pair with neither side named `--critical-net`, and fringe shielding in general, are still not modelled
* - resistance: single lumped series resistance per net, counted from the sheet resistance of the net's conductor fragments (poly and the metal stack) only -- contact and via (cut) resistance is not part of the written star or ladder, although a terminal's own contact or via stack sits in series with its leg: each net's `cut_landings[]` lists the landings left out with the deck's per-cut ohms (`null` where it curates none), `unlisted_cut_count` counts the net's other cuts, and `--resistance-graph` prices the landings between conductor roles it models into its terminal-pair matrix (issue #10571). The total is distributed as a star across that net's device terminals (issue #592) -- not a per-segment, distributed RC ladder, *unless* `--distributed-rc` names this net via `--critical-net` (issue #977, Epic #709 Phase 2b): then the net's terminals are ordered along their approximate physical spread and its total R/C is broken into a chain of per-segment resistors (segment length proportional to inter-terminal distance) with a ground capacitor at each terminal node (proportional to its adjacent segment length/2), instead of one star hub -- still an approximation (terminal position is a device-placement proxy, not true per-segment routing geometry), but a strictly finer-grained one than the single-hub star
* - frequency: quasi-static -- one frequency-independent R and C per net; no skin effect, no distributed transmission-line behavior
* - substrate tie: 1e+12 ohm to ground -- the substrate is capacitively floating in transient analysis (DC reference only); see --substrate-tie-ohms
```

so a reader of the raw netlist alone (not just the JSON) can see the model's
scope without cross-referencing `klt extract`'s JSON output. Omitted (no
header lines beyond the existing `* extracted by ...` line) whenever
`--parasitics` was not given, matching `parasitics` itself being `null` in
that case. Declaring the model's scope was item (1) of the near-term half of
the Method-of-Moments epic (#701), laid out in issue #728; issue #760 is the
next item, changing what the model computes rather than only what it declares.
*Lateral* coupling remains "Out of scope" below.

### Parasitic R/C instance names are sanitized, not literal net names

The ground `C` card (one per net) `--parasitics` injects into the written
SPICE is named after that net's own `net` value above (e.g. net `Y` gets a
`CY`), each coupling `C` card (one per coupled pair, issue #760) is named
`Ccc_<net_a>_<net_b>` from the same values (e.g. nets `A`/`Y` get a
`Ccc_A_Y`), and each of its star-leg `R` cards is named the same way with a `_t<i>` suffix
(e.g. `RY_t0`, `RY_t1` — one per `parasitics.nets[].terminals[]` entry; a net
with no device terminal falls back to a single unsuffixed `RY`, matching the
capacitor's naming) — but with every character outside `[A-Za-z0-9_]` mapped
to `_` first (issue #312). This matters because a net's name can carry
characters a SPICE reader treats as syntax rather than an opaque token — `$`
(KLayout's placeholder for an unlabelled/anonymous net, e.g. `$12`) and `|`
(this field's own join character when multiple text labels land on one net,
e.g. `Y|Y2` — see "Merged net labels" above, issue #696). ngspice does not
reject either: it silently splits the joined form into an extra positional
node, corrupting the card's arity and erroring against an unrelated node
instead of a clean syntax error.

The sanitization applies to the **instance name only** — a cosmetic handle
nothing downstream keys off of. The `net` field in the `parasitics.nets[]`
JSON above, the `hub_net` / `terminals[].leg_net` node names, and the
`.SUBCKT` pin interface are all unaffected and already carry the literal net
identity as the written netlist itself spells it (the same `\|`-joined form
KLayout's own `NetlistSpiceWriter` writes for merged-label node syntax, issue
#696, and the same backslash-escaped `\$N` form it writes for an anonymous
net's node syntax, issue #1162 — see "Merged net labels" above and
"Anonymous nets are backslash-escaped" below, respectively). If you need to
map an emitted `R`/`C` card back to the net it parasitizes, use
`parasitics.nets[].net` (or the netlist's own node names on that card), not
the sanitized instance name.

This holds even when `hub_net`/`leg_net` names a **synthesized** star/ladder
leg or hub net minted from a merged-label parent (e.g. parent net `Y|Y2`
producing a leg reported as `Y|Y2__t0`) — before issue #2150's fix, the
internal net `--parasitics` creates for that leg already had the `|`
baked into its real (pre-write) name, so `NetlistSpiceWriter` treated that
literal `|` as an unsafe character and hex-escaped it (`Y\x7cY2__t0`) instead
of leaving it alone, breaking the byte-identical guarantee for exactly this
one case. The internal net's real name now keeps the parent's original
comma (`Y,Y2__t0`) so the writer's own comma-\>`|` rewrite is the only place
`|` is introduced, matching the `spice_safe_net_name()`-derived JSON spelling
byte-for-byte.

### Anonymous nets are backslash-escaped

KLayout's own `NetlistSpiceWriter` backslash-escapes a leading `$` (`\$2`,
never a bare `$2`) wherever it writes an anonymous, unlabelled net's
`Net.expanded_name()` placeholder as an actual SPICE node reference — a
node token that merely *starts with* `$` is inline-comment syntax to ngspice
(and the wider SPICE3/HSPICE-descended dialect family), so a bare `$2` would
silently truncate the rest of its card. This escaping applies to **net-name
fields only**: `nets[].name`, `devices[].nets[...]`, and
`parasitics.nets[].net`/`.hub_net`/`.terminals[].leg_net` all carry this
same escaped `\$N` spelling for an anonymous net (issue #1162) — matching
the written netlist byte-for-byte, exactly like the `\|`-joined spelling
"Merged net labels" above already carries for a label-merged net. **Not
`devices[].name`** — a synthesized device instance name is never the first
token on its SPICE instance line (always preceded by a class letter like `M$1774`),
so the inline-comment hazard does not apply there; device names remain bare
`$<n>` without backslash escaping. **Before this fix, these JSON fields reported the *bare*, unescaped `$N` form** — a
caller that copied one of these fields verbatim into a hand-authored SPICE
card (a testbench, a `.save`/probe directive, a manual instantiation)
reproduced the exact silent-truncation hazard `NetlistSpiceWriter` itself
already avoids internally. A `--critical-net`/`--distributed-rc`/
`--mom-rlc-net`/`--mom-net` argument naming an anonymous net must use this
same escaped `\$N` spelling (matching what these fields now report) — an
unescaped `$N` argument matches no net.

**Disambiguated across same-labelled nets (issue #765).** Since `net` is not
guaranteed unique (see `net_id` above), two entries can sanitize to the
identical instance-name base — e.g. two un-strapped `VGND` islands both want
`RVGND`/`CVGND`. The first entry to reach a given base name keeps it
unsuffixed; every later entry sharing that base gets a `_dup<n>` suffix
(`RVGND`, `RVGND_dup1`, `RVGND_dup2`, ...), so every emitted `R`/`C` card has
a distinct instance name even when many nets share a label. This suffix is
assigned in `parasitics.nets[]` order (sorted by `(net, net_id)`), so it is
deterministic across runs of the same layout/deck but is **not** meaningful
on its own — use `net_id`, not the `_dup<n>` count, to identify which net an
instance name's card belongs to.

### Hierarchical net names are dot-free (issue #2145)

A net can arrive carrying an **instance path** in its name, joined with a
dot — `XBIAS.vb1`, `XS1.nh`. The two ways this happens today are
`--def-net-names` (issue #951), which replays `klt place-and-route`'s own
DEF net names onto the extracted nets, and a drawn label that spells the
same convention by hand. It is precisely the internal nodes of a composed,
routed cell — the set a `--parasitics` post-layout run wants to probe — that
get named this way.

`.` is **ngspice's own hierarchy separator**, so a node token containing one
is read as a path expression, not as a flat identifier:
`v(xdut.XBIAS.vb1)` parses as instance `xdut` → instance `XBIAS` → node
`vb1`. Since the flattened cell has no instance called `XBIAS`, the node
cannot be probed, `.meas`'d, or `.ic`'d by the very name the netlist wrote
for it — and the same token means one thing in the `.SUBCKT` pin list and
another wherever a node reference is parsed. Unlike the comma and
leading-`$` cases above, KLayout's `NetlistSpiceWriter` applies no escape of
its own here: a net named `XBIAS.vb1` was written verbatim.

**`klt extract` therefore renames the net itself, to `_`:**

| Original net name | Reported and written as |
|---|---|
| `XBIAS.vb1` | `XBIAS_vb1` |
| `XS1.nh,XS1.nt` (also label-merged) | `XS1_nh\|XS1_nt` |
| `VPWR` (no dot) | `VPWR` — unchanged |

The exact rule, so a consumer never has to re-derive it:

- **Only net/node tokens are rewritten.** SPICE dot-commands (`.SUBCKT`,
  `.ENDS`, `.GLOBAL`, `.model`, …) and numeric literals with a decimal point
  (`L=0.28U`, `3.99494e-16`) are a different lexical class entirely, written
  from different inputs, and are never touched.
- **Every dot in the name is replaced**, not only the first — `A.b.c`
  becomes `A_b_c`.
- **The rewrite composes with the other two** (`,` → `|`, leading `$` →
  `\$`) rather than replacing them; all three are applied to the same name.
- **One spelling everywhere.** The renamed net is what the written SPICE
  netlist, `nets[].name`, `devices[].nets[...]`, `merged_net_labels[].net`,
  `parasitics.nets[].net`/`.hub_net`/`.terminals[].leg_net`, the `--spef`
  output, and `klt lvs`'s `net_correspondence[]`/`mismatches[].net` all
  carry — the same cross-artifact join-by-name property the `,`/`$` rules
  already preserve. A simulated node name still maps back to the report by
  exact string match.
- **Collisions are resolved per netlist, not per name.** No rewrite that
  leaves dot-free names alone can be injective, so `a.b` can land on a
  pre-existing `a_b`, and `a.b_c` and `a_b.c` both want `a_b_c`. Within one
  circuit the first claimant keeps the unsuffixed spelling and each later
  one gets the smallest free `_<n>` suffix (`a_b_1`, `a_b_2`, …), so two
  distinct nets never share a name in one written netlist. Use `net_id`
  (`Net.cluster_id`), not the suffix, to identify a net.
- **It is disclosed, not silent.** Every run that renames at least one net
  appends a `warnings[]` entry naming the count and up to five
  `before -> after` examples.
- **CLI net-name arguments use the rewritten spelling.**
  `--critical-net`, `--distributed-rc`, `--mom-net` and `--mom-rlc-net` all
  match against the post-rename namespace — i.e. against exactly what
  `nets[].name` reports. (`--pins`/`--def-pins`/`--top-cell-pins` are
  matched *before* the rename, against the raw drawn-label text, the same as
  for the `,` case — see "Declared pins" above.)
- **`klt lvs` is unaffected in its matching.** `NetlistComparer` pairs nets
  by connectivity, never by name (see "Anonymous net numbering" above), so
  renaming a layout net changes what is *reported*, not what is *matched*.

A net whose name never contained a dot — the overwhelming majority — is
byte-identical to a run before this rule existed.

## Safe SPICE names (`--safe-spice-names`, issue #9207)

The three rules above make every name in the written deck *parse*: `\$6` for
an anonymous net, `A|B` for a merged-label net, `M$1` for a device instance.
None of them makes the name *addressable* from ngspice's control language, so
a `.control` block written outside `klt sim`/`klt pex` cannot compute on
them. Verified against ngspice-47 on the issue's own deck:

| Written as | `let x = ...` in ngspice 47 |
| --- | --- |
| anonymous net | `v(\$6)` → `Error: 6: no such variable.` (the `$` opens an inline comment) |
| merged labels | `v(A\|B)` → `PPerror: syntax error in line segment` (a bare `print v(A\|B)` resolves; `let`, arithmetic and `meas` on it do not) |
| device instance | `@m.x$1.m0[id]` → `Error: 1.m0[id]: no such variable.` |

Quoting does not help (`v("$6")`, `@m."x$1"."m0[id]"` and `v("A|B")` all
fail), and ngspice is not this repo's to change. `klt pex` never meets the
problem because it re-points one `.include` and touches pins only; a bench
that needs an internal node voltage or a device current has no path at all.

`--safe-spice-names` (request field `safe_spice_names`) opts in to one final
text pass over the written deck — after pin ties and pin order, before the
hash, so `netlist_sha256` covers the renamed deck — that renames every
**node and instance token** onto `[A-Za-z0-9_]+`:

- a leading `\$` or `$` becomes `n_`: the net `\$6` → `n_6`;
- every other character outside `[A-Za-z0-9_]` becomes `_`: the net `A|B` →
  `A_B`, the duplicate-net alias `Y$1` → `Y_1`, the device card
  `M$1` → `M_1` (an instance token starts with its class letter, so its `$`
  is never the leading character).

The rule is applied to what the card carries. `devices[].name` stays the bare
`$1`, and its `spice_name` is `_1`: the card token is the class letter
followed by `spice_name`, exactly as it follows `name` today
(`M$1` → `M_1`, `@m.m_1[id]`). A `--parasitics` deck renames its `__t<i>`
leg and hub nodes consistently with the net they join (`A|B__t0` →
`A_B__t0`), and the `.GLOBAL` line follows.

For a net the rule starts from its reported `name`, whatever the writer did
to the label on the way to the deck: a label `NetlistSpiceWriter` escapes at
its head (`!EN` is written `\!EN`, a leading `-EN` as `\\x2dEN`) takes the
one spelling the rule gives that name (`_EN`, `_EN_1` for a second net
labelled `!EN`), exactly as a `-` mid-label does. So the deck's node,
`nets[].spice_name` and `safe_spice_names.nets` always agree, and the block's
keys are report spellings only.

**Only name positions are rewritten**: the ports of a `.SUBCKT` header and
its `+` continuation lines, the nets of a `.GLOBAL` card, and on each element
card its instance token and its node tokens. Model names, parameters,
subcircuit names, the other dot-cards and `*` comment lines are never
touched — the deck is not regex-substituted as a whole — so the
`* device instance $1 ...` comments keep the original spelling as a
breadcrumb. Subcircuit instantiation is positional, so renaming a `.SUBCKT`'s
port names never changes how a parent netlist connects it.

**Collisions** — `A|B` beside an existing `A_B`, or two names that sanitize
alike — take the `_dup<n>` suffix the parasitic instance names already use
(see "Disambiguated across same-labelled nets" above): the already-safe name
keeps its spelling, the rename takes `A_B_dup1`, and the original name is
listed under `safe_spice_names.collisions`. Nets and instances are separate
namespaces, as in SPICE.

**The `$N` numbering caveat applies equally to renamed anonymous nets.**
`n_6` carries the same unstable counter `\$6` does (see "Anonymous net
numbering (`$N`) is NOT a stable cross-platform contract" above): it is
readable, not stable. An external bench should pin a probe on a labelled net
or on `nets[].structural_id`, and resolve that `structural_id` to the
current `spice_name` at run time, rather than hard-coding `n_6`.

```json
{
  "devices": [
    { "name": "$1", "spice_name": "_1", "class": "nfet",
      "nets": { "s": "VGND", "g": "A1", "d": "\$2", "b": "vsubs" }, "params": { "...": "..." } }
  ],
  "nets": [
    { "name": "\$2", "spice_name": "n_2", "pin": false, "device_count": 2, "...": "..." },
    { "name": "A1", "spice_name": "A1", "pin": true, "device_count": 1, "...": "..." }
  ],
  "safe_spice_names": {
    "nets": { "\$2": "n_2" },
    "devices": { "$1": "_1", "$2": "_2" },
    "instances": { "M$1": "M_1", "M$2": "M_2" },
    "collisions": []
  }
}
```

- `nets[].spice_name` / `devices[].spice_name` — the deck's spelling of that
  entry under the flag. Two distinct nets labelled `Y` both report
  `name: "Y"`. Their respective `spice_name` values (for example, `Y` and
  `Y_1`) identify the physical nodes even when both are internal.
  `parasitics.nets[].spice_name` carries the same deck spelling for each
  net, and `.hub_net` does for a label drawn on several nets (issue #9314);
  unlike the two fields above they are present on an unflagged report too,
  where they follow the writer's own `Y`/`Y$1` disambiguation.
- `safe_spice_names.nets` — every renamed node, report spelling → deck
  spelling: the `nets[]` entries plus every name only the deck carries
  (parasitic leg/hub nodes, duplicate-net aliases such as `Y$1`).
- `safe_spice_names.devices` — every renamed `devices[]` entry, `name` →
  `spice_name`.
- `safe_spice_names.instances` — every renamed card instance token as it
  stood on the card, before → after (`M$1` → `M_1`); this is the spelling an
  `@m.<inst>...` vector needs, subcircuit calls included.
- `safe_spice_names.collisions` — the original names (nets and instance
  tokens) that needed a `_dup<n>` suffix, sorted.

The fields and the block exist **only when the flag was given**: an unflagged
report and deck are byte-identical to before the flag existed, and
`netlist_normalized_sha256` is the same with and without it (the pass changes
spellings in the deck, never connectivity).

A testbench then reads `spice_name` straight into its control block. For the
series-NMOS fixture above, instantiated as `XDUT2` with the deck's model
names defined by the bench:

```
.control
run
print v(xdut2.n_2)
let mid = v(xdut2.n_2)
print @m.xdut2.m_1[id]
.endc
```

Each of those resolves where `v(xdut2.\$2)` and `@m.xdut2.m$1[id]` returned
"no such variable". The node must be *internal* to the instance: a
subcircuit port collapses onto the parent wire in ngspice and is probed under
the bench's own wire name whatever the deck calls it.

`klt pex` and `klt sim` are unaffected: they never pass the flag and touch
pins only. On `--backend batch`, set `safe_spice_names` in the request
document — the argv form forwards only a fixed flag set (see "Batch
backend").

**Refused by name** (exit 1, never silently ignored): `--no-netlist` (the
temporary deck is discarded), `--subcircuit`/`--subcircuit-output` (the sub-circuit
deck is written by its own pass, which does not rename), and
`--engine klayout-runset` (its deck is not written by this writer).

When `--spef` is also enabled, the SPEF file keeps its original net names.
For example, the merged label `A|B` can appear as `A\|B` in SPEF and `A_B` in
SPICE. Read `nets[].spice_name` when probing the SPICE deck.

`klt extract --check <report> --rerun` replays the flag from the presence of
the `safe_spice_names` block, so a flagged report reruns flagged and
reproduces the renamed deck and every `spice_name`; a report without the
block reruns unflagged, exactly as before.

## Verified compatible with `klt sim`'s netlist convention

Hard acceptance bar (Epic #153: "`klt extract` output feeds `klt sim`
unmodified"), verified directly against
[`docs/cli/sim.md`](sim.md) → "Netlist convention: a circuit body, not a
full deck" rather than asserted: the written SPICE file is a
`.SUBCKT <top> <pins…> … .ENDS <top>` circuit body with **no top-level
`.control`/`.end` card** — confirmed directly against KLayout's
`NetlistSpiceWriter` output (it never emits a top-level `.END` for a
single-circuit netlist) and exercised by `tests/test_extract.py`.

An extracted netlist is a *DUT* with no stimulus (nothing in a layout says
"this rail is 1.8 V"); it is consumed by `klt sim` the way any DUT is — a
thin testbench `.include`s the extracted file, instantiates the `.subckt`,
and adds the sources, and *that* testbench is the `klt sim` `netlist`.
`tests/test_extract.py`'s `test_extracted_netlist_feeds_klt_sim_unmodified`
exercises exactly this against a real sky130 corpus cell end to end (skipped
when `ngspice` is not installed).

That testbench supplies the `.model` cards for the deck's device-class names
(e.g. `.model nfet nmos level=1`) — the same convention applies to a drawn
resistor, which is written as `R$1 A B 289.2 res_generic_po L=6U W=1U`: the
extracted resistance plus the device-class name as a model token, plus the
device's own measured `L=`/`W=` geometry (issue #1927 — carried through so a
pre-extracted `layout.netlist` stays a faithful serialization of the same
`devices[].params.l_um`/`w_um` the JSON report already carries), so the
testbench adds a matching `.model res_generic_po r`. (Unrelated to
`--parasitics`, whose injected R/C elements are deliberately emitted as
*bare* `R`/`C` cards with no model token and no `L=`/`W=` — see "Drawn
resistors" below for the scope of the geometry suffix.) **One family needs no
testbench model under `--pdk`** (issue #10380): a sky130 drawn metal resistor
is written as `R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6 W=1`, the
`.model` name the PDK's own `sky130_fd_pr__model__r+c.model.spice` defines
and the bare-micrometre geometry its `.option scale=1.0u` expects (issue
#10429), so a testbench that `.lib`s `sky130.lib.spice` resolves it directly
(at the extracted value on every corner — see "SPICE model binding"); the bare
class token it used to carry (`res_generic_m1`) is defined nowhere in that
library, and ngspice stopped at load with `unknown parameter
(res_generic_m1)`. Without `--pdk` the token is still the class name, and
the testbench supplies the `.model` as for any other class above.

**Three-terminal (bulk-bearing) resistor classes are written as `X` calls,
not `R` cards (issue #1157).** A drawn-resistor class whose recognised
terminal set includes a bulk/tap node — sky130's `res_high_po`/
`res_xhigh_po`, gf180mcu's `ppolyf_u` family, sg13g2's `rsil`/`rppd`/
`rhigh` — has **three** nets, and ngspice's native `R` element accepts
exactly two: the KLayout-shaped `R$1 A B W 3248.27 res_high_po` card makes
ngspice consume `W` as the resistance position and abort with
`unknown parameter (res_high_po)`. Those classes are therefore written as

```
X$1 A B W res_high_po r=3248.27 L=6U W=1U
```

— same terminal order, the class name now as a **caller-suppliable
subcircuit name**, the extracted (offset-corrected, issue #521) resistance
on a declared `r=` parameter so it stays on the written card, and the same
`L=`/`W=` geometry suffix. The testbench supplies a matching 3-pin wrapper
subcircuit, declaring **every parameter the card carries** (ngspice rejects
an `X`-card parameter its subcircuit does not declare):

```
.subckt res_high_po a b w r=1 l=1 w=1
Rmain a b {r}        * or a real model computed from r / l / w
.ends res_high_po
```

This is a caller contract, not a resolved binding: `klt extract` cannot
know the caller's model, it only stops writing a card no simulator can
parse. (`klt lvs` re-reads these cards transparently — see
`docs/cli/lvs.md`; `klt extract --pdk` resolves the same classes to real
PDK subcircuits, see "SPICE model binding" above.) Two-terminal classes
keep the `R` card and the `.model <class> r` convention above.

**No substrate tie needs hand-authoring (issue #1263).** A `--parasitics`
extraction carries its own DC reference for the deck's synthesized substrate
net(s) — a `R<net>_dctie <net> 0 1e+12` card inside the `.SUBCKT` body — so a
testbench written from scratch around the extracted file does not have to add
`.global vsubs` / `Vsubs vsubs 0 DC 0` / `.options rshunt=1e12` just to get a
non-singular DC solve. Where the net is a `.SUBCKT` port, the instance line
binds it; where it is not, a `.GLOBAL` card (issue #1503) lets a top-level
node of the same name reach every `X`-instantiated copy. It is never both
(issue #11838): see "Substrate DC reference" under `--parasitics` above.

Two things this does **not** cover, which are still the testbench's job:

- an **AC** ground for the substrate net — 1 Tohm is a DC anchor, not a low
  impedance, so a measurement whose result depends on the substrate node being
  held at 0 V (any coupling measurement) must still drive it explicitly;
- any *other* floating node — an unconnected gate, a `klt gen-compose`
  generator port never wired through `connectivity[]` — for which ngspice's
  blanket `.options rshunt=1e12` remains the right remedy (see
  `examples/design-pipeline/09-sim.testbench.spice`).

See "Substrate DC reference" under `--parasitics` above for the full rules.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking
(renaming, removing, or retyping) a field is a breaking change**. New fields
may be added without breaking the contract, so consumers should ignore
unknown fields. See [`docs/json-contract.md`](../json-contract.md) for the
envelope shared across all `klt` commands (`schema_version`, error shape,
exit codes).

### `devices[]` is the device contract; the written deck's card form is not

The stable device contract is `devices[]` in this JSON envelope: each device's
class plus its `params` (e.g. `params.r_ohm`, `params.c_f`). The SPICE deck
written by `-o out.spice` is a *simulation artifact*, and its **card form can
change in any release, with or without `--pdk`** — the card prefix
(`R` vs an `X` subcircuit call), a trailing model name, and how parameters are
spelled (`r=` / `L=` / `W=`) are all outside the contract. No JSON field
describes the card form, deliberately: it varies per device class and per
`--pdk` binding, so one scalar could not.

Consumers should read device class and value from `devices[]`. A consumer that
matches cards in the written deck with a prefix regex will not error when the
form changes; it silently matches nothing and reports zero devices. If you
must parse the deck, expect to adapt per release and pin `klt --version` (or
`provenance`) alongside it. Examples of card-form changes, each recorded in
[`CHANGELOG.md`](../../CHANGELOG.md):

- **Resistors, 0.7.0** (#1157): a bulk-bearing drawn resistor (e.g. sky130
  `res_xhigh_po`) written without `--pdk` changed from a 3-net
  `R$1 A B W 12000 res_xhigh_po` card to a subcircuit call
  `X$1 A B W res_xhigh_po r=12000 L=6U W=1U`. Two-terminal classes keep the
  `R` card.
- **Capacitors, 0.5.0** (#1558): the `C` card stopped carrying the device
  class's name as a trailing 4th token
  (`C$1 a b 1.119e-13 cap_mim_1f0_m4m5_noshield` → `C$1 a b 1.119e-13`),
  because ngspice reads that token as a `.model` reference.

Card-form changes get a `CHANGELOG.md` line naming the device class and the
old and new form. This is the same kind of non-contract as the anonymous-net
numbering described in
[Anonymous net numbering (`$N`)](#anonymous-net-numbering-n-is-not-a-stable-cross-platform-contract-issue-1063).

```json
{
  "schema_version": 8,
  "file": { "path": "design.gds", "scope": "repo" },
  "deck": "sky130",
  "top": "ota_5t",
  "dbu_um": 0.001,
  "netlist_path": { "path": "design.spice", "scope": "repo" },
  "netlist_sha256": "4f1c...",
  "netlist_normalized_sha256": "9a0e...",
  "status": "extracted",
  "device_count": 2,
  "net_count": 6,
  "pin_count": 6,
  "device_counts": { "nfet": 1, "pfet": 1 },
  "metrics": {
    "extract__device__count": 2,
    "extract__net__count": 6,
    "extract__pin__count": 6
  },
  "ignored_layers": [{ "layer": 55, "datatype": 0, "shapes": 12 }],
  "device_recognition_only_layers": [],
  "device_classes": [
    "nfet",
    "pfet",
    "pnp",
    "sky130_fd_pr__model__cap_mim",
    "sky130_fd_pr__model__cap_mim_m4",
    "resistor"
  ],
  "devices": [
    {
      "name": "$1",
      "class": "nfet",
      "nets": { "s": "VGND", "g": "A", "d": "Y", "b": "vsubs" },
      "params": {
        "w_um": 0.65,
        "l_um": 0.15,
        "as_um2": 0.234,
        "ad_um2": 0.234,
        "ps_um": 1.6,
        "pd_um": 1.6
      }
    }
  ],
  "nets": [{ "name": "A", "pin": true, "device_count": 2 }],
  "nets_omitted": false,
  "warnings": [
    "1 layer (55/0) carrying 12 shapes is outside 'sky130' deck's connectivity graph -- this geometry is invisible to extraction, so a net routed only through it extracts as multiple disconnected nets instead of one, which will silently mismatch a downstream `klt lvs` reference netlist -- see ignored_layers[] for the full per-layer shape counts. See docs/cli/extract.md's 'ignored_layers' field documentation."
  ],
  "black_box_regions": [],
  "abstracted_cells": [],
  "unmodelled_poly": [],
  "merged_net_labels": [],
  "voltage_domain_warnings": [],
  "unsupported_devices": [],
  "unbiased_pmos_body_nets": [],
  "single_terminal_nets": [],
  "dead_metal": [],
  "dead_metal_omitted": false,
  "dead_metal_summary": {
    "clusters": 0,
    "shapes": 0,
    "area_um2": 0.0,
    "by_layer": []
  },
  "label_layers": null,
  "pdk": null,
  "parasitics": null,
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.29.8",
    "pdk": null,
    "deck": { "name": "sky130", "content_hash": "sha256:<hex>", "released": true },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  }
}
```

### Top-level fields

| Field              | Type                       | Description                                                                                          |
| ------------------ | -------------------------- | ------------------------------------------------------------------------------------------------------ |
| `schema_version`   | integer                    | Version of this command's JSON shape (currently `8`, per `docs/json-contract.md`). The `{path, scope}` envelope applies to `file` since version 4 (#2659), `spef_path` since 5 (#9586), `netlist_path` and `abstracted_cells[].lef_path` since 6 (#9595), `subcircuit.path` since 7 (#9639), and both runset `deck_file` fields since 8 (#9677). |
| `file`             | object                     | The input layout this run read and hashed, as the committable `{"path", "scope"}` envelope (issue #2659, `schema_version` 4 — it was the raw input path string through `schema_version` 3): `scope: "repo"` with a repo-relative POSIX `path` when the layout lives inside the repo the invocation resolved, `{"path": null, "scope": "external"}` when it does not. The producing host's absolute path is never echoed. This is the field `provenance.input.content_hash` covers, so it is also the one a consumer re-hashes to verify that hash against the artifact rather than against another claim — `klt signoff --manifest`'s `input_verified` gate resolves `scope: "repo"` against the repo root of the *evidence file's* own location, which is what lets a committed `klt extract` envelope be re-verified from any clone instead of only on the machine that wrote it. Same shape `klt sim`'s `netlist` and `klt pex`'s `layout` carry (issue #1261); see [`docs/json-contract.md`](../json-contract.md)'s "Path fields: envelope vs. plain string". |
| `deck`             | string \| `null`           | Extraction deck used (`"sky130"` / `"gf180mcu"`). `null` under `--engine klayout-runset` (the runset is the deck) and for a deck-less `--parasitics-file` run (issue #11236: the file is the deck, and `provenance.deck` pins it). |
| `top`              | string                     | Top cell the netlist was extracted from.                                                               |
| `dbu_um`           | number (float)             | Database unit in micrometres, same semantics as `klt layers`/`klt drc`.                                |
| `netlist_path`     | object \| `null`           | The written SPICE netlist (`--output`, or the computed default beside the input) as a `{"path", "scope"}` envelope since `schema_version` 6 (issue #9595; a plain absolute path string in `schema_version` <= 5 reports): `scope: "repo"` with a repo-relative `path` inside the checkout containing the input layout, `{"path": null, "scope": "external"}` outside it or in a git-ignored directory. `null` — not `{"path": null, "scope": "absent"}` — only when `--no-netlist` was passed. Issue #2659 had left it a plain string because the envelope degrades to `path: null` for a netlist written outside the layout's checkout, leaving no handle on the file; that loss is bounded the way it is for `spef_path`: the caller chose `-o` (or knows it defaults beside the layout), `--format text` prints the repo-relative path, and `netlist_sha256`/`netlist_normalized_sha256` bind the report to the written bytes whatever the scope. A default `--spef` report therefore passes `klt env-provenance lint-envelope` without a hand-rolled root-strip. **A caller chaining on the written netlist** (`klt sim`, `klt lvs`) takes the path it passed as `-o`, or `netlist_path.path` resolved against the layout's checkout; the Python `run_extract` return keeps the real path and a library caller emitting it applies `klayout_tools.extract_output_paths.scope_output_paths(report, layout)`. See [`docs/json-contract.md`](../json-contract.md)'s "Path fields: envelope vs. plain string". |
| `netlist_sha256`   | string \| null             | SHA-256 hex digest of the written netlist file. `null` only when `--no-netlist` was passed, for a report this client derives; under `--backend batch` the report is the runner's, passed through, so the key is always present but may be `null` independently of `--no-netlist` (i.e. with `netlist_path` set) when the runner omits it (e.g. a runner behind the client under a relaxed `batch.runner_version_check`). It is also the join to a later `klt lvs`: a request naming this report with `layout.extract_report` inherits the deck that wrote the netlist into `provenance.extraction_deck`, and refuses the report unless this digest is the compared `layout.netlist`'s (issue #11045 — see [`lvs.md`](lvs.md)). |
| `netlist_normalized_sha256` | string \| null | Additive (issue #3407). SHA-256 hex digest of the flat `devices[]`/`nets[]` connectivity with anonymous-net numbering normalized away (`net_id` dropped, each `\$N` net rewritten to its sorted `<device>.<terminal>` attachment list, `nets[]` re-sorted — the same canonicalization `--check --rerun` uses), serialized as sorted-key compact JSON. Pin this, not `netlist_sha256`, as cross-build evidence: it is unchanged when only the `$N` numbering differs, and changes on any real connectivity, device-parameter or net-name change. Covers the flat netlist only (not `--subcircuit` decks or `--parasitics` R/C elements). `null` exactly when `netlist_sha256` is, for a report this client derives; under `--backend batch` the report is the runner's, passed through, so the key is always present but may be `null` independently of `netlist_sha256` when the runner omits it (e.g. a runner behind the client under a relaxed `batch.runner_version_check`). Existing `netlist_sha256` values are unchanged. |
| `timing`           | object                     | Additive (issue #3181): wall-clock `stages` (seconds per stage), `total_seconds`, `unattributed_seconds`. A measurement, ignored by `--check --rerun`. |
| `status`           | `"extracted"`              | Never `"error"` — a failed run does not emit this envelope at all (see Exit codes).                    |
| `device_count`     | integer                    | `len(devices)`.                                                                                        |
| `device_count_scope` | string (optional) | `"selected_circuit"` for a curated ASAP7 circuit with child instances. |
| `instantiated_device_count` | integer (optional) | Total direct and descendant devices for that ASAP7 circuit, weighted by its placements. |
| `instantiated_device_counts` | object (optional) | Per-class instantiated counts for that ASAP7 circuit. The runset engine also emits its per-class census. |
| `net_count`        | integer                    | The number of extracted nets: `len(nets)`, except under `--omit-nets` (issue #12481), where `nets` is `[]` and this is still the real count. |
| `pin_count`        | integer                    | Number of `nets[]` entries with `pin: true`, counted before `--omit-nets` drops the rows.            |
| `device_counts`    | object\<string, int\>      | Per-device-class counts, keyed by `devices[].class`, keys sorted for determinism (`"nfet"`/`"pfet"`, and, on decks/layouts that have one, a bipolar class like `"pnp"`/`"bjt"`, a MiM-capacitor class like `"sky130_fd_pr__model__cap_mim"`/`"cap_mim_2f0_m4m5_noshield"`, and/or a drawn-resistor class like `"res_generic_po"`/`"ppolyf_u"`). What was actually **found**.  |
| `metrics`          | object                     | Declared-namespace re-keying of `device_count`/`net_count`/`pin_count`, plus `parasitics.*` when `--parasitics` was given (issue #1848). See below. |
| `dummy_devices_dropped` | integer               | Number of devices suppressed by the deck's optional `dummy` marker layer — MOS gates (issue #295), drawn resistors and bipolars (both issue #462), and junction diodes (issue #542) alike — deliberately non-functional dummy devices excluded from `devices[]`/`device_counts` before recognition. `0` when the deck declares no `dummy` layer or the layout draws none. See "Dummy devices: the `dummy` marker layer". |
| `ignored_layers`   | array\<object\>            | `(layer, datatype)` pairs carrying shapes in the input stream that this `--deck`'s connectivity graph does **not** read, each `{ "layer": int, "datatype": int, "shapes": int }` with its stream shape count, sorted by `(layer, datatype)`. Empty when every shape-bearing layer is one the deck reads. Geometry on such a layer is invisible to extraction, so a block routed on an undeclared metal level silently extracts as disconnected nets — a non-empty list with a material shape count is the signal that a downstream `klt lvs` mismatch is a deck-coverage gap, not a layout bug. The extraction-side analogue of `klt drc`'s `coverage.layers_in_stream_without_rules`. Does **not** catch a layer that is read for device recognition only, never as a `metals`/`vias` connectivity level — see `device_recognition_only_layers` below (issue #619). Every entry here already carries a material (`shapes > 0`) count — empty-layer entries are dropped before they reach this field — so a non-empty `ignored_layers` also appends a single aggregate prose entry to `warnings[]` (issue #666), naming the affected layer(s) and their total shape count, so a caller checking only `warnings[]` still sees it. |
| `device_recognition_only_layers` | array\<object\> | `(layer, datatype)` pairs carrying shapes in the input stream that this `--deck` **does** read (so they never appear in `ignored_layers` above) but only for a bipolar/capacitor/resistor/diode device-recognition role, never as a `metals`/`vias` connectivity level and never one of the deck's own MOS-core layers either (issue #619 — see "Device-recognition-only layers" below), each `{ "layer": int, "datatype": int, "shapes": int }` with its stream shape count, sorted by `(layer, datatype)`. Two nets joined only through such a layer will not merge, and — unlike a layer the deck never reads at all — this gap is invisible to `ignored_layers`, which can only tell "read" from "not read," not "read for connectivity" from "read for device recognition only." This is diagnostic context, not a warning: unlike `ignored_layers`, a non-empty list does **not** append to `warnings[]` (a deck's own marker/mask geometry is expected to be device-recognition-only by PDK design, not a coverage gap). Empty when every device-recognition layer is also a `metals`/`vias` level or one of the deck's own MOS-core layers, or the deck declares no `bipolars`/`capacitors`/`mom_capacitors`/`resistors`/`diodes` entries at all. |
| `device_classes`   | array\<string\>            | The device-class roles this `--deck` is structurally capable of recognising (`["nfet", "pfet"]` for a MOS-only deck; a deck that also declares a bipolar entry appends its class name, e.g. sky130's `[..., "pnp", ...]` or gf180mcu's `[..., "bjt", ...]` — see "Bipolar (BJT) device recognition" above; a deck that declares one or more MiM-capacitor entries likewise appends each one's class name, e.g. sky130's two `"sky130_fd_pr__model__cap_mim"`/`"sky130_fd_pr__model__cap_mim_m4"` or gf180mcu's one `"cap_mim_2f0_m4m5_noshield"` — see "MiM capacitor device recognition" above; a deck that declares one or more drawn resistors appends the single `"resistor"` role after those — see "Drawn resistors" above; and a deck that declares one or more junction diodes appends each one's class name last, e.g. gf180mcu's `"diode_nd2ps_06v0"`/`"diode_pd2nw_06v0"` — see "Junction diodes" above), independent of what this layout happens to contain. sky130 currently reports `["nfet", "pfet", <bipolar>, <capacitor…>, "resistor", <diode…>]` and gf180mcu `["nfet", "pfet", <bipolar>, <capacitor>, "resistor", <diode…>]`. Note the `"resistor"` role token is not a `devices[].class` label string (a deck's resistor class is named after the PDK device it models). What the deck **can find**, not what it found — see `device_counts` for that. A consumer that needs to know ahead of time whether a deck supports a given device class (e.g. before pairing it with a reference netlist for `klt lvs`) reads this instead of inferring "unsupported" from a zero count. It says what the deck can recognise, **not** what a layout must draw for one to be recognised — a minority of classes additionally need a device-recognition marker layer and/or per-terminal implant predicates; `klt deck devices` reports that set per class, and a layout one layer short of it now earns a `warnings[]` entry naming what is missing (see "Marker-gated and predicate-gated device classes" above). |
| `devices`          | array\<object\>            | One entry per extracted device, see below.                                                             |
| `nets`             | array\<object\>            | One entry per extracted net, see below. `[]` under `--omit-nets` (issue #12481) whatever the layout draws — see `nets_omitted`. |
| `nets_omitted`     | boolean                    | (issue #12481) Whether `--omit-nets` (request field `omit_nets`) was passed: `nets` above is `[]`, while `net_count` and `pin_count` keep the real counts. `false` for every other run, where `nets[]` is complete. Always present on a default-engine report; a report that predates the field, or a `--engine klayout-runset` one, has no key, which means `false`. `klt extract --check <report> --rerun` replays the flag from this field. See "Committing the report: `--omit-nets`". |
| `warnings`         | array\<string\>            | Non-fatal extraction notes (e.g. a gate shape touching no diffusion, the unmodelled-device-geometry heuristic below, a top-level pin promoted from a label found below the top cell — see "Top-cell-only pin promotion" — or a `--label-layer` override for a `metal<i>` role whose conductor the layout never draws, which names the role, the override and the absent conductor, issue #11715). Always present, empty when clean. |
| `black_box_regions` | array\<object\>           | One entry per black-box/abstract region excluded from connectivity (issue #293 — see "Black-box / abstract regions" above), each `{ "bbox_um": {"left", "bottom", "right", "top"}, "shapes_excluded": int }`. Always present, empty when the layout draws no reserved-annotation-layer (990-999) geometry — see "Reserved annotation layer" above. |
| `abstracted_cells` | array\<object\>            | One entry per distinct cell type matched by `--abstract-cells` (issue #620 — see "Cell-level (black-box + pins) abstraction" above), each `{ "cell": string, "instance_count": int, "pin_count": int, "resolution_source": "in_cell_labels" \| "request" \| "in_cell_labels+request" \| "lef_abstract", "lef_path": object \| null }`. `resolution_source` is `in_cell_labels` for pins read off labels the cell draws and `lef_abstract` for pins read off a `--abstract-cell-lef` `MACRO`; `request` (the request drew every label the cell resolves) and `in_cell_labels+request` (the file draws some too) belong to `klt lvs`'s `layout.abstract_cell_pins` (issue #9145, disclosed by issue #9929) and are never emitted here, as `klt extract` takes no declared pins. `lef_path` names the specific `--abstract-cell-lef` file for `"lef_abstract"` — or, for an `"in_cell_labels"` cell, the LEF a pin was merged from ("LEF merge", issue #3749) — as a `{"path", "scope"}` envelope since `schema_version` 6 (issue #9595; a plain string in <= 5 reports), anchored on the checkout containing the input layout and `{"path": null, "scope": "external"}` outside it; `null` when no LEF supplied the cell's pins. Always present, empty unless `--abstract-cells` matched at least one instantiated cell. |
| `unmodelled_poly`  | array\<object\>           | One entry per `poly` shape the unmodelled-device diagnostic flagged (issue #324 — see "Known limitation: unmodelled device geometry" below), each `{ "bbox_um": {"left", "bottom", "right", "top"}, "reason": "unmarked" \| "marked_unrecognised" }`. `reason` mirrors the two `warnings[]` cases below without requiring a consumer to parse the prose string. Sorted by `(left, bottom)` for deterministic output. Always present, empty whenever `warnings[]` carries no unmodelled-device entry. A deliberate poly underpass lands here too unless the deck declares `poly_interconnect` and the shape is marked with it — see "Declaring intentional poly interconnect" below (issue #1425). |
| `merged_net_labels` | array\<object\>          | One entry per net whose name is a merge of 2+ distinct labels (issue #470 — see "Merged net labels" below), each `{ "net": "<full joined name>", "labels": [str, ...] }` (`net` uses the same `\|`-joined spelling as `nets[].name` and the written netlist, issue #696; `labels` is `net` split on `\|`). A matching prose entry is also appended to `warnings[]` for every affected net. Always present, empty when no net carries multiple labels. |
| `split_net_labels` | array\<object\> | One entry per drawn label text carried by 2+ distinct extracted nets (issue #3920 — the inverse of `merged_net_labels`; see "Split net labels" below), each `{ "label": str, "nets": [int, ...], "count": int }` — `nets` lists the `net_id`s of `nets[]` (not names, which are identical across the split nets), `count` is `len(nets)`. A matching prose entry is appended to `warnings[]` per label. Always present, empty when every label names exactly one net. |
| `voltage_domain_warnings` | array\<object\>     | One entry per voltage-domain marker layer with **no** matching `mos_flavours` coverage (issue #552, narrowed by issue #1111 — see "Voltage-domain markers and per-flavour MOS binding" below) whose geometry overlaps extracted MOS device geometry, each `{ "marker": "<layer>/<datatype>", "description": str }`. A matching prose entry is also appended to `warnings[]`. Always present, empty for a deck that registers no such marker, a marker fully covered by `mos_flavours` (e.g. gf180mcu's `Dualgate` as of issue #1111 — see the linked section for what "covered" means), or a layout that draws none of the remainder overlapping MOS geometry. |
| `missing_flavour_markers` | array\<object\> | One entry per `mos_flavours` marker layer the deck declares that has **zero shapes anywhere in the layout** (issue #2417), each `{ "deck": str, "flavour": str, "marker": "<layer>/<datatype>" }`. With no marker geometry flavour selection never fires and every MOS device silently binds the deck's default flavour. A matching prose entry is appended to `warnings[]`. Only evaluated under `--pdk` (flavour selection changes the bound model name only when a PDK resolves the binding). Not raised when the marker is present but overlaps no MOS active area. Always present, empty for a deck with no `mos_flavours` or whose markers all have geometry. |
| `unsupported_devices` | array\<object\> | One entry per deck `unsupported_device_markers` layer that carries shapes in the extracted cell (issue #2919), each `{ "kind": str, "marker": "<layer>/<datatype>", "count": int, "bbox_um": {"left", "bottom", "right", "top"}, "description": str }`. `count` is the number of merged marker shapes and `bbox_um` bounds all of them. The deck cannot extract that device class, so those devices are **absent from the netlist** although `status` stays `"extracted"`; a matching prose entry is appended to `warnings[]`. Today only `gf180mcu` declares one: `MOS_CAP_MK` (166/5) with `kind: "mos_capacitor"` (`cap_nmos_*`/`cap_pmos_*`), and only for marker components the deck's MOS-capacitor recogniser could not classify (a recognised capacitor is in `devices[]`, not here). Treat a non-empty field as an incomplete netlist. Always present, empty for a deck that declares no such marker or a layout with no shapes on it. |
| `resistor_bend_approximations` | array\<object\> | Additive field (issue #9428): always a list, empty when no recognised resistor body with corners belongs to a class carrying no bend model -- one entry `{"device": str, "class": str, "bends": int}` per such device, whose `l_um` is the straight-bar `area / W` rather than a model-effective length. See "Folded (serpentine) bodies" above. |
| `unbiased_pmos_body_nets` | array\<object\>  | One entry per extracted PMOS device whose body (`"b"`) terminal ties to an anonymous, KLayout-synthesized net rather than a real, named one (issue #555 — see "Known gap: an anonymous PMOS body net has no DC bias path" above), each `{ "device": "<device name>", "net": "<anonymous net name>" }`. A single aggregate prose entry (count baked in, e.g. `"148 PMOS devices tie their body to..."`) is also appended to `warnings[]` when this field is non-empty — not one line per device (issue #599). Always present, empty when no PMOS device's body net is anonymous — i.e. every device whose `nwell` island a drawn or derived well tie reaches (issue #1084). Present regardless of `--parasitics`/`--pdk`. |
| `single_terminal_nets` | array\<object\>    | One entry per net with `device_count == 1` and `pin: false` (issue #596 — see "Single-device-terminal nets" above), each `{ "net": "<net name>", "device": "<owning device name>", "terminal": "<lower-cased terminal key>", "terminal_kind": "gate" \| "source" \| "drain" \| "body" \| "<literal terminal key>" }`. Up to two aggregate prose entries (one per `terminal_kind` bucket — `"gate"` vs. everything else — each with its bucket's count baked in) are also appended to `warnings[]`, phrased more strongly for the `"gate"` bucket — not one line per net (issue #599). Always present, empty when every net either has zero or 2+ device terminals, or is a declared pin. |
| `dead_metal`       | array\<object\>            | One entry per connected cluster of routing-stack (`metals`/`vias`) geometry that joins no extracted net (issue #676 — see "Dead metal" above), each `{ "role": "metal<i>" \| "via<i>", "layer": int, "datatype": int, "bbox_um": {"left", "bottom", "right", "top"}, "shapes": int, "area_um2": number }`, sorted by `(layer, datatype, left, bottom)`. `role`'s `<i>` indexes the deck's own `metals`/`vias` tuple (`0` = bottom-most level); `shapes` counts the drawn shapes on that stream layer the cluster covers (one entry per *cluster*, not per polygon). XY overlap between adjacent metal levels is **not** connection — only a same-layer touch or a via landing joins two shapes, so a wire passing over another with no via between them is still dead. A labelled floating cluster (power strap, seal ring, bond pad) survives as a real named net and never appears here. A non-empty list also appends a single aggregate prose entry to `warnings[]` (count baked in, issue #599). `[]` under `--omit-dead-metal` (issue #5545) whatever the layout draws — see `dead_metal_omitted` below. Always present, empty when every metal/via shape joins a net. A recognised inductor's own winding vias are cut from the stack before registration with its winding (issue #10235), so they never appear here. |
| `dead_metal_omitted` | boolean | (issue #5545) Whether `--omit-dead-metal` (request field `omit_dead_metal`) was passed: `dead_metal` above is `[]` and the aggregate dead-metal `warnings[]` line points at `dead_metal_summary` instead of at `dead_metal[]`. `false` for every other run, where `dead_metal[]`/`warnings[]` are unchanged. Always present. `klt extract --check <report> --rerun` replays the flag from this field. |
| `dead_metal_summary` | object | (issue #5545) The per-layer roll-up of the *same* detection `dead_metal` above reports: `{ "clusters": int, "shapes": int, "area_um2": number, "by_layer": [{ "role", "layer", "datatype", "clusters", "shapes", "area_um2" }, ...] }`, `by_layer` sorted by `(layer, datatype)` with one entry per distinct `(role, layer, datatype)`. **Identical with and without `--omit-dead-metal`** — it is what makes the flag safe to commit, since the counts a reader acts on survive the dropped rows. Always present; all-zero totals and an empty `by_layer` when there is no dead metal. |
| `matched_device_groups` | array\<object\>       | One entry per `--matched-group` declaration, in the order given (issue #1018 — see "Matched-device geometry check" above), each `{ "name": string, "instances": [string, ...], "unresolved_instances": [string, ...], "mismatched_fields": [{"field": string, "values": {"<instance name>": number, ...}}, ...] }`. `instances` echoes the declared member list verbatim; `unresolved_instances` (sorted) is the subset matching no extracted device; `mismatched_fields` lists every parameter that diverges across the group's resolved members (post-rounding equality — no numeric tolerance). A matching prose entry is also appended to `warnings[]` for a group with unresolved members and/or mismatched fields. Always present, empty (`[]`) when `--matched-group` was never given. |
| `pin_renames` | object \| `null`           | Additive field (issue #2854). `null` unless `--rename-declared-pins` was given, otherwise the declared-name rename report: `{ "declared": [string, ...], "declared_pins": [string, ...] \| null, "def_pins": [string, ...] \| null, "renamed": [{"from": string, "to": string}, ...], "findings": [{"severity", "code", "net", "message", ...}, ...] }`. `declared_pins`/`def_pins` echo each original argument separately (`null` for "flag not given", a list — `[]` included — for "flag given"; the echoes `--check --rerun` replays both demotion passes from, since the two sets are not interchangeable); `declared` is the union of `--pins`/`--def-pins` the renames resolved against — the rename pass's own matching set, retained for readers; `renamed` lists every `'joined name' -> 'declared name'` rename performed (sorted by `from`, names in the same `\|`-joined spelling `nets[].name` uses); `findings` carries the `error`-severity `declared_pin_short` (a net matching 2+ declared names — a short between interface pins, reported and never repaired) and the `warning`-severity `declared_pin_rename_collision` (a rename skipped because another net already carries the target name) entries, each mirrored into `warnings[]`. See "Renaming promoted pins to their declared name" above. |
| `safe_spice_names` | object                     | Additive field (issue #9207), present only under `--safe-spice-names`: `{"nets": {<report spelling>: <deck spelling>}, "devices": {<name>: <spice_name>}, "instances": {<card token before>: <after>}, "collisions": [str, ...]}` — every rename the final pass made, keys sorted, plus the original names that needed a `_dup<n>` suffix. Its presence is what `--check --rerun` replays the flag from. Absent (with every `spice_name`) on an unflagged run. See "Safe SPICE names" above. |
| `rename_declared_pins` | boolean                | Additive field (issue #2854). The effective `--rename-declared-pins` value — always present (`false` when the flag was not given), unlike `pin_renames`' null-unless-given convention, so `--check --rerun` replays the rename from it plus the `pin_renames.declared_pins`/`pin_renames.def_pins` echoes. |
| `probes` | array\<object\> | Additive field (issue #2986). One entry per `--probe`, in request order; always present, `[]` when none was given. Each entry is `{"name", "layer", "x_um", "y_um", "found", "net", "cluster_id"}`: `net` is the name as it appears in `nets[].name` and `cluster_id` is that net's `nets[].net_id`; both are `null` when `found` is `false`. On a FinFET layout that places child cells, `cluster_id` is negative and matches no `nets[]` row, `net` is not to be matched against `nets[].name`, and an unlabelled net has `net: null` with `found: true` (issue #10828). See "Point-to-net probes" above. |
| `pdk`              | object \| `null`           | `{"variant", "root", "version"}` when `--pdk`/`--pdk-root` were given and resolved; `null` otherwise. `root` is `{"path", "scope"}` (issue #1376, schema_version 3) -- not the raw `--pdk-root` argument -- via the same `{path, scope}` shape `klt env-provenance` and `klt pex`/`klt sim`/`klt size` use: `scope: "repo"` with a repo-relative `path` when the PDK install lives inside the invoking repo, `scope: "external"` with `path: null` otherwise (a PDK install almost always is). Committing this response as evidence (the normal use of `--format json`) no longer bakes the resolving machine's absolute PDK install path (and possibly a username) into the record; `provenance.pdk` below already carries the same PDK's reproducible identity (name/source/version) without a path. |
| `parasitics`       | object \| `null`           | Lumped RC summary when `--parasitics` was given; `null` otherwise. See "Parasitic (RC) extraction".     |
| `declared_pins`    | array\<string\> \| `null`  | Additive field (issue #3061). The `--pins` set as given — a sorted list (`[]` included), or `null` when the flag was not given. Always present, independent of `--rename-declared-pins`; `--check --rerun` replays `--pins` from it. |
| `def_pins`         | array\<string\> \| `null`  | Additive field (issue #3061). The `--def-pins` set as given — a sorted list (`[]` included), or `null` when the flag was not given. Always present; `--check --rerun` replays `--def-pins` from it. |
| `label_scope`      | string                     | Additive field (issue #9298), present only under `--label-scope`: the applied scope, `"top"` -- nets were named from the labels drawn directly in the top cell `top` only, sub-cell labels were ignored, and `warnings[]` carries the "extraction is flat" disclosure. `klt extract --check <report> --rerun` replays the flag from it. Absent on an unflagged run. See "Top-cell label scope" below. |
| `label_layers`     | object \| `null`           | Additive field (issue #2656). The `--label-layer` override this run read net/pin names through — `{"<role>": [layer, datatype] \| null, ...}`, keys sorted — or `null` when the flag was never given. The record of *which GDS purpose a run read names from*, which the `deck` name alone no longer answers once it can be overridden; `klt extract --check <report> --rerun` reads it back and replays the same purposes. See "Overriding a deck's label layers". |
| `spef_path`        | object \| `null`           | Additive field (issue #948). The written SPEF file as a `{"path", "scope"}` envelope when `--spef` was given (`schema_version` 5, issue #9586; a plain absolute path string in `schema_version` 4 reports): `scope: "repo"` with a repo-relative `path` inside the checkout containing the input layout, `{"path": null, "scope": "external"}` outside it. `null` when `--spef` was omitted. See "SPEF export".                       |
| `spef_content_hash` | string \| `null`          | Additive field (issue #9586). `sha256:<hex>` of the written SPEF file's bytes when `--spef` was given; `null` otherwise. Stable across checkouts at one klt version (the SPEF's `*DATE` is fixed, issue #1627; `*VERSION` names the klt version, so a pin bump moves the digest even when the parasitics did not — see "Comparing SPEFs across klt pins", issue #11544), and the same form `klt sta`'s `spef_content_hash` reports. **Same digest of the same bytes as `spef_sha256` (next row)**, differing only in the `sha256:` prefix: a deliberate dual encoding (issue #9611), not an accident. This prefixed form is for a consumer that cites the SPEF the way `klt sta` does, so a committed extract report and a committed STA report match; the bare-hex `spef_sha256` is the form `--backend batch` verifies against. Both are `null` when `--spef` was omitted. See "SPEF export". |
| `spef_sha256`      | string \| `null`           | Additive field (issue #9587). SHA-256 hex digest of the written SPEF bytes. **Same digest of the same bytes as `spef_content_hash` (previous row)**, without its `sha256:` prefix: a deliberate dual encoding (issue #9611), not an accident. This bare-hex form is the one `--backend batch` verifies the collected SPEF against, matching `netlist_sha256`; the `sha256:`-prefixed `spef_content_hash` is the form `klt sta` records. Both are `null` when `--spef` was omitted, and neither is removed or renamed without a `schema_version` bump. `null` exactly when `spef_path` is, for a report this client derives; under `--backend batch` the report is the runner's, passed through, so the key is always present but may be `null` independently of `spef_path` when the runner omits it (e.g. a runner behind the client under a relaxed `batch.runner_version_check`). The SPEF header's `*DATE` is a fixed placeholder, so repeated runs on one build give the same digest; like `netlist_sha256` it hashes written bytes, so do not pin it across `klayout` builds or klt pins (`*VERSION` names the klt version — "Comparing SPEFs across klt pins", issue #11544). `--backend batch` checks the SPEF it collects from the runner against it (see "Batch backend"). |
| `subcircuit`       | object \| `null`           | Additive field (issue #2245). The sliced sub-circuit deck when `--subcircuit` was given -- `{"cell", "path", "sha256", "pins": [{"name", "role"}, ...], "device_count", "net_count", "instance_line", "excluded_parasitics": {"r_count", "c_count", "l_count", "resistance_ohm", "capacitance_ff"}, "warnings": [...]}` -- `null` otherwise. `pins` is in the order the written `.SUBCKT` header declares them (`role`: `"boundary"` for a real port, `"parasitic"` for a reference node only a kept parasitic element needs); `device_count`/`net_count` count what that `.SUBCKT` carries, parasitic R/C/L included (unlike the top-level counts, which stay the schematic-equivalent whole-extraction figures); `excluded_parasitics` accounts for every element the boundary rule attributed to the parent deck. `path` is the written deck as a `{"path", "scope"}` envelope since `schema_version` 7 (issue #9639; a plain absolute path string in `schema_version` <= 6 reports): `scope: "repo"` with a repo-relative `path` inside the checkout containing the input layout, `{"path": null, "scope": "external"}` outside it or in a git-ignored directory — so a `--subcircuit` report passes `klt env-provenance lint-envelope`. **A caller chaining on the written deck** takes the path it passed as `--subcircuit-output` (or the default derived from its `-o`), or `subcircuit.path.path` resolved against the layout's checkout; `subcircuit.sha256` binds the report to the written bytes whatever the scope, and the Python `run_extract` return keeps the real path. See "Sub-circuit isolation". |
| `resistance_subcircuit` | object (optional) | Additive field (issue #10677), present only under `--resistance-subcircuit`: `{"path", "sha256", "subcircuits": [{"net", "name", "pins", "status", "reason", "message", "resistors": [{"a", "b", "resistance_ohm"}], "instance_line"}]}`. The standalone deck of the declared ports' resistor network, one resistor-only `.SUBCKT <net>_RAIL` per net with `--resistance-port` ports. `pins` lists the ports in declaration order. The `instance_line` card lists nodes in that order and ends with the subcircuit name. `status` is `written`, with `resistors` the cards as written (each pair value within 1e-6), or `not_written` with a `reason` and `message` and no block in the deck (also appended to `warnings[]`). `path` is the deck as a `{"path", "scope"}` envelope against the checkout containing the input layout, `null` with `sha256` when no net qualified. See "Declared-port resistor network export". |
| `provenance`       | object                     | Shared reproducibility block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) defined once in [`docs/json-contract.md`](../json-contract.md). Its `pdk` mirrors the resolved PDK as `{name, source, version}` (the richer `pdk` field above carries `root`); `deck` pins the extraction deck by name and `sha256:` content hash, plus a `released` tri-state signal (issue #1193, non-fatal) for whether that hash ships in any released `klayout-tools` version -- `false` flags an unreleased/dev-edited deck, `null` when unresolvable (e.g. the generated deck history table is missing) -- and an `options` key (issue #595) echoing `--deck-option`'s resolved mapping when non-empty (omitted entirely otherwise) -- see "Selecting a shared-geometry resistor flavour" below; `input` pins the input layout file (`path`, distinct from `netlist_sha256`, which hashes the *written* netlist) by `sha256:` content hash. |

The `devices[]`/`nets[]` report is a *convenience view* for agents that want
structure without re-parsing SPICE; the **netlist file at `netlist_path` is
the authoritative artifact**, and it is what a future `klt lvs` and `klt sim`
consume.

### `metrics` object

Introduced by issue #1848, adopting `klayout_tools.metrics`'s declared
metric namespace registry (issue #247 — see
[`../design/metric-namespace.md`](../design/metric-namespace.md) and
[`../json-contract.md`](../json-contract.md)'s "Declared metric namespace"
section) into `klt extract`'s own top-level payload, beyond the registry's
`klt layout-metrics` pilot and `klt drc`'s adoption (issue #1847). **Purely
additive**: a re-keying of this response's fixed, non-caller-supplied
numeric fields under their declared, METRICS2.1-style hierarchical names —
it never replaces or changes `device_count`/`net_count`/`pin_count`/
`parasitics.*`, which stay exactly as documented above. The three
non-parasitics entries are always present; the eight parasitics entries are
present only when `--parasitics` was given (i.e. exactly when `parasitics`
above is non-`null`).

| Key                                        | Source field                              | Description |
| ------------------------------------------- | ------------------------------------------ | ------------ |
| `extract__device__count`                    | `device_count`                             | Total extracted device count. |
| `extract__net__count`                       | `net_count`                                | Total extracted net count. |
| `extract__pin__count`                       | `pin_count`                                | Total promoted-pin net count. |
| `extract__resistor__count`                  | `parasitics.r_count`                       | Parasitic resistor device count. Present only with `--parasitics`. |
| `extract__capacitor__count`                 | `parasitics.c_count`                       | Parasitic ground-capacitor device count. Present only with `--parasitics`. |
| `extract__coupling__capacitor__count`       | `parasitics.cc_count`                      | Net-to-net coupling-capacitor device count. Present only with `--parasitics`. |
| `extract__inductor__count`                  | `parasitics.l_count`                       | Series-inductor device count (`--mom-rlc-net`/`--mom-rlc-inductance-nh`). Present only with `--parasitics`. |
| `extract__resistance__ohm`                  | `parasitics.total_resistance_ohm`          | Total parasitic resistance across every net, in ohms. Present only with `--parasitics`. |
| `extract__capacitance__ff`                  | `parasitics.total_capacitance_ff`          | Total parasitic ground capacitance across every net, in femtofarads. Present only with `--parasitics`. |
| `extract__coupling__capacitance__ff`        | `parasitics.total_coupling_capacitance_ff` | Total net-to-net coupling capacitance, in femtofarads. Present only with `--parasitics`. |
| `extract__inductance__nh`                   | `parasitics.total_inductance_nh`           | Total series inductance, in nanohenries. Present only with `--parasitics`. |

Every entry above declares `aggregator: "sum"` and `higher_is_better: null`
in the registry — each is a purely structural/physical count or total (a
bigger device/net/pin count, or a bigger total parasitic R/C/L, is not by
itself a "better or worse" outcome; it is a sizing/parasitics fact other
decisions act on), the same polarity reasoning
[`../design/metric-namespace.md`](../design/metric-namespace.md) applies to
`klt layout-metrics`' structural counts, applied identically here. None are
`critical` (unlike `klt drc`'s `drc__error__count`).

**Out of scope for this registry pass**: `device_counts` (the per-device-
class dict) and the other structural/diagnostic report shapes
(`parasitics.substrate_dc_tie`, `parasitics.metals_without_coefficient`,
`parasitics.overlap_pairs_without_coefficient`, etc.) are deliberately
**not** declared here. The registry's `{aggregator, higher_is_better,
critical}` tuple is defined for a single scalar value, not a dict keyed by
an open-ended, deck-defined device-class vocabulary or a list of gap
reports — the same reasoning issue #247 documented for `klt sim`'s
caller-supplied `measurements[].name` values staying permanently out of
scope (see [`../design/metric-namespace.md`](../design/metric-namespace.md)'s
"Follow-on work" section).

### `devices[]` entries

| Field    | Type                        | Description                                                                                    |
| -------- | --------------------------- | ------------------------------------------------------------------------------------------------ |
| `name`   | string                      | The device's instance name in the written netlist (e.g. `"$1"`, matching the `M$1 ...` line). **This field is deliberately NOT backslash-escaped** (contrast `nets[].name` below): a KLayout-synthesized `$<n>` anonymous-device name is never the first token on an instance line — always preceded by a class-letter prefix (`M$1774`, `R$22`, etc.) — so the leading-`$` ngspice inline-comment hazard that `spice_safe_net_name()` guards against in net-name fields does not apply to device names. See "Anonymous nets are backslash-escaped" for the full rationale. |
| `spice_name` | string (optional) | Additive field (issue #9207), present only under `--safe-spice-names`. The device's instance name as the written deck now spells it after the class letter: `$1` → `_1` (card `M_1`, vector `@m.m_1[id]`), or equal to `name` when it was already safe. `name` itself is unchanged. See "Safe SPICE names" above. |
| `class`  | string                      | The deck's device-class name (`"nfet"` / `"pfet"`, a declared bipolar class like `"pnp"` / `"bjt"`, a declared MiM-capacitor class like `"sky130_fd_pr__model__cap_mim"` / `"cap_mim_2f0_m4m5_noshield"`, a declared drawn-resistor class like `"res_generic_po"` on sky130 / `"ppolyf_u"` on gf180mcu — see "Drawn resistors" — or a declared junction-diode class like `"diode_nd2ps_06v0"` on gf180mcu, see "Junction diodes"). |
| `nets`   | object\<string, string\|null\> | Terminal → net-name map (same `\|`-joined spelling as `nets[].name` for a label-merged net, issue #696). MOS: `"s"`, `"g"`, `"d"`, `"b"`. CMOS5L MOS capacitor: `"g"`, `"sub"` (n-type) or `"g"`, `"nw"` (p-type). Bipolar: `"c"`, `"b"`, `"e"` (collector/base/emitter — see "Bipolar (BJT) device recognition" above), plus `"s"` (substrate) only for a deck entry declaring the optional four-terminal `substrate` layer, same section. MiM capacitor: `"a"`, `"b"` (the two plates — see "MiM capacitor device recognition" above). MoM capacitor (`cap_cmomi`/`cap_cmomf`, issue #1466): `"a"`, `"b"`, declared **equivalent** (order is arbitrary — see "MoM capacitor devices" above). Drawn resistor: `"a"`, `"b"` (the two heads), plus `"w"` for a resistor with a bulk terminal (gf180mcu's `ppolyf_u`, `npolyf_u` and `nplus_u`, tied to the deck's substrate global, a `pplus_u` body's Nwell net or a `ppolyf_u_<n>k[_6p0]_dw` body's DNWELL net, issues #8355 and #9403 — see "Drawn resistors"). Junction diode: `"a"`, `"c"` (anode/cathode — see "Junction diodes" above). `null` only if a terminal has no connected net at all (never observed for `s`/`g`/`d` in this deck's extraction; MOS `b`, bipolar `b` and a diode's `Nwell`-side terminal can be `null`-free but anonymous, see "Coverage"). |
| `params` | object\<string, number\>    | MOS: `"w_um"` / `"l_um"`, the extracted gate width/length in micrometres, plus `"as_um2"` / `"ad_um2"` (source/drain junction area, square micrometres) and `"ps_um"` / `"pd_um"` (source/drain junction perimeter, micrometres) — the same measured junction geometry a `--pdk`-bound `X` card's own `AS`/`AD`/`PS`/`PD` carry (issue #695), present here regardless of `--pdk` since `devices[]` is built from the extracted device objects before the netlist is written. CMOS5L MOS capacitor: `"w_um"` and `"l_um"` from the gate bounding box. Bipolar: empty (KLayout's `DeviceClassBJT3Transistor` reports area/perimeter parameters this field does not extract — see "SPICE model binding" above for how those measured values are still surfaced, via a `warnings[]` entry, when `--pdk` binds a `pnp` device onto a fixed-geometry target subcircuit). MiM capacitor: `"c_f"` (extracted capacitance, in **Farads**), `"area_um2"` (the plates' overlap area, in square micrometres), and `"perimeter_um"` (the plates' overlap perimeter, in micrometres, issue #512) — `c_f = area_um2 * area_cap + perimeter_um * perim_cap`, see "MiM capacitor device recognition" above (`perim_cap` defaults to `0.0` for a deck that has not set `CapacitorDevice.perim_cap_f_um`, reproducing the pre-#512 area-only formula bit-for-bit). MoM capacitor (`cap_cmomi`/`cap_cmomf`, issue #1466): `"w_um"` / `"l_um"` — the marker's own bounding-box height/width — plus `"mmin"` / `"mmax"` (issue #2435), the **inclusive, 1-based metal-index range** the device's fingers are drawn on (`1` = `Metal1`), measured from the drawn per-metal conductor geometry enclosed by the recognition marker and emitted as integers (dimensionless layer indices, hence no `_um`-style suffix); and deliberately **no** `"c_f"`/`"area_um2"`/`"perimeter_um"` key at all, since the real device's capacitance is supplied by the SPICE/Verilog-A model from `density[N]*active_area + Cfeed`, not computed by LVS extraction; see "MoM capacitor devices" above for the full JSON-contract decision. Drawn resistor: `"w_um"` / `"l_um"` for the resistive segment's own width/length, plus `"r_ohm"` — the extracted resistance, `l_um / w_um * sheet_rho + fixed_offset_ohm` (issue #518; `fixed_offset_ohm` defaults to `0.0` for a deck that has not set `ResistorDevice.fixed_offset_ohm`, reproducing the pre-#518 `l_um / w_um * sheet_rho`-only formula bit-for-bit — see "Drawn resistors" above). Junction diode: `"area_um2"` / `"perimeter_um"`, the recognised junction's own area/perimeter (issue #542) — no I-V model is extracted, see "Junction diodes" above. Under `--engine klayout-runset` (issue #11061) every other parameter the runset's class defines is added under its lowercased KLayout name, the value exactly as KLayout holds it — no unit inferred, none rescaled, none rounded — and an added name never overwrites one of the keys above; a curated-deck report names only these keys. See "Engine" above. |
| `instance_path` | array\<object\> | Additive field (issue #1666). The chain of GDS-level cell placements this device's recognition geometry sits inside, **outermost first**: `[{"cell": str, "array_index": [ia, ib] \| null}, ...]`. `array_index` is the element's 0-based position within its `CellInstArray` for a regular array, `null` for a plain single placement. `[]` means the geometry was drawn directly in the top cell, inside no placed sub-cell — the normal result for a flat design. This is the device-level counterpart to `nets[].label_positions_um`/`pin_index`: the only thing in the report that tells otherwise-identical devices from repeated copies of the same leaf cell apart. Resolved positionally after extraction (see "Per-device GDS instance attribution" above for why, and for the caveat that `[ia, ib]`'s axis is the GDS file's rather than your authoring order). |

`devices` is sorted by `name` for deterministic, diff-clean output.

### `nets[]` entries

| Field          | Type    | Description                                                                 |
| -------------- | ------- | ------------------------------------------------------------------------------ |
| `name`         | string  | The net's name, byte-identical to how the written netlist's `.SUBCKT`/instance lines reference it as a node — a labelled name, or an anonymous net's KLayout-synthesized `$N` placeholder backslash-escaped to `\$N` (issue #1162 — see "Anonymous nets are backslash-escaped" below) — a net two labels merged is `\|`-joined (e.g. `"Y\|Y2"`), not KLayout's own un-escaped, comma-joined `Net.expanded_name()` form (issue #696 — see "Merged net labels" below). |
| `spice_name`   | string (optional) | Additive field (issue #9207), present only under `--safe-spice-names`. The net's node name as the written deck now spells it: `\$6` → `n_6`, `A\|B` → `A_B`, or `Y_1` for a second physical net labelled `Y`. `name` itself is unchanged. For an anonymous net it carries the same unstable `$N` counter its `name` does (bookkeeping class, below), so pin a probe on `structural_id`, not on the number. See "Safe SPICE names" above. |
| `pin`          | boolean | Whether this net is promoted to a top-cell pin (a named net at the top level). |
| `device_count` | integer | Number of device terminals connected to this net.                             |
| `net_id`       | integer | Additive field (issue #1540). The net's KLayout `cluster_id` — unique across every net *object* in this circuit, unlike `name` (see "Net-name collisions from internally-repeated sub-cells" below). The same identity `parasitics.nets[].net_id` already reports for the identical "several distinct nets share one label" shape (issue #765/#811). |
| `structural_id` | string \| `null` | Additive field (issue #5735). This net's numbering-independent structural handle: the `$anon<...>` token the net's own sorted `<device>.<terminal>` attachment list derives — the exact identity `netlist_normalized_sha256` (issue #3407) and `klt extract --check <report> --rerun` already rewrite every anonymous `\$N` spelling to, now also emitted per net so a testbench probing an unlabeled internal node can pin its `meas`/`let` card to a token that survives a re-extraction. Two extractions of one GDS that differ only in anonymous-net numbering report the **same** value for a corresponding net; a genuine connectivity change reports a **different** one — exactly the equivalence `netlist_normalized_sha256` is defined by, and no stronger promise: the token is built from device *instance* names, which are themselves KLayout-synthesized `$<n>` spellings whose cross-build stability is asserted empirically, not contracted (see "Anonymous net numbering" above). `null` exactly when the net has no derivable structural identity: a **named** net (its `name` is the label a consumer already joins on; the "Net-name collisions" caveat below is why no unique per-net identity is minted for it) or an anonymous net with **zero** device terminals (nothing to disambiguate by — real floating geometry or a synthesized ground/substrate net). A consumer holding an older report maps an anonymous net to the current one by joining the two reports on `structural_id` directly — no `devices[]` re-derivation per re-extraction. `--check --rerun` strips the field alongside `net_id` before diffing — not because it is unstable (it is **content** class, per this table) but for backward compatibility: a report committed before the field existed lacks the key, so stripping is what keeps those reports from drifting against fresh ones and keeps `netlist_normalized_sha256` byte-identical. Present on top-level `nets[]` entries only; `parasitics.nets[]` is a different array and does not carry the field. |
| `pin_index`    | integer \| `null` | Additive field (issue #1540). Zero-based position of the promoted pin in `Circuit.each_pin()`, the order KLayout's `NetlistSpiceWriter` uses. An explicit `--pins` order can change the final top-level `.SUBCKT` header. Internal nets have `null`. |
| `label_positions_um` | array\<object\> | Additive field (issue #1540). Every drawn text-label shape naming this net, `[{"text": str, "x_um": number, "y_um": number}, ...]`, sorted by `(text, x_um, y_um)`; `[]` for a net with no drawn label. `(x_um, y_um)` is each label's anchor point in the top cell's own local coordinate frame — the mechanism a caller with independent floorplan knowledge (e.g. a known physical pin location from `klt place-and-route`'s DEF, or its own generator's placement record) uses to positively identify *which* of several identically-named entries it means, without guessing from `name` alone. |

Under `--omit-nets` (issue #12481) the list is empty and `nets_omitted` is
`true`; `net_count` and `pin_count` still count the rows that were dropped.

`nets` is sorted by `name` for deterministic output. Use `net_id` to identify a circuit net and `pin_index` to recover KLayout's original port order. If `--pins` supplies an explicit order, read the written top-level `.SUBCKT` header for its final port positions. See "Net-name collisions from internally-repeated sub-cells" below for the worked example these three fields exist for.

### Field classes: content, bookkeeping, tool metadata (issue #1559)

A consumer that commits a `klt extract --format json` report as evidence and
later needs to verify a freshly-produced report against it (`--check
--rerun` below, or a hand-rolled comparison) has to know which fields
reproduce byte-for-byte from the same input on any build and which do not.
Every field in this report falls into exactly one of four classes:

| Class | Meaning | Examples |
| ----- | ------- | -------- |
| **content** | Reproduces from the same input on any build; safe to compare strictly. This is what "did this extraction reproduce?" actually means. | `device_count`, `net_count`, `device_counts`, `metrics` (issue #1848 — a deterministic re-keying of already-content fields, so it reproduces exactly whenever they do), `devices[].class`/`.params`/`.instance_path` (cell names and array element keys come from the input layout's own instance tree, not from any extractor-assigned counter), `nets[].pin`/`.device_count`, `parasitics.nets[].resistance_ohm`/`.capacitance_ff`/`.by_layer[]` (issue #1701), `parasitics.nets[].resistance_ohm_top_cell`/`.capacitance_ff_top_cell` (issue #1704, `null` unless `--parasitics-top-cell-only` was given), `parasitics.nets[].delay_ps`/`.delay_model`/`.delay_driver`, `parasitics.nets[].terminals[].delay_ps` and `parasitics.set_statistics` (issue #9674 — derived deterministically from the numbers above), `parasitics.r_count`/`.c_count`/`.total_*`, `parasitics.integrity` and `parasitics.nets[].integrity` (issue #2764 — derived deterministically from the same emitted model the rest of the block reports; detail strings naming anonymous nets inherit those spellings' bookkeeping class), `warnings[]`, `netlist_normalized_sha256` (a hash *of* content, numbering normalized), `nets[].structural_id` (issue #5735 — the per-net `$anon<...>` identity derived from that same numbering-normalized content, so it reproduces exactly whenever `netlist_normalized_sha256` does; `null` for named and zero-terminal anonymous nets), `netlist_sha256` (a hash of the written bytes, which embed the bookkeeping `$N` spellings — stable only within one `klayout` build; prefer `netlist_normalized_sha256` for cross-build pins), `parasitics.mom_capacitor_metal` (issue #11794; its `net_id` values inherit the bookkeeping class below), `parasitics.unmodelled_overlaps[]` and `parasitics.unmodelled_overlap_by_layer_pair` (issue #10570 — pure geometry of the input layout; each `net_id` and anonymous name spelling inside inherits the bookkeeping class below). |
| **bookkeeping** | Extractor-internal identifiers with no meaning outside the one run that produced them — assigned inside the opaque native `l2n.extract_netlist()` call this repo does not control (see "Anonymous net numbering (`$N`) is NOT a stable cross-platform contract" above). **Explicitly not a contract**: must be normalized (not compared by raw value) before a committed/fresh pair is judged to have reproduced. | `nets[].net_id`, `parasitics.nets[].net_id` (KLayout's `cluster_id` counter — issue #765/#1540); an anonymous net's `$N`/`\$N` name spelling wherever it appears (`nets[].name`, `devices[].nets[...]`, `parasitics.nets[].net`/`.hub_net`/`.terminals[].leg_net`/`.segments[].net_a`/`.net_b`/`.coupled[].net` — issue #1063/#1162), together with its renamed `nets[].spice_name` and `parasitics.nets[].spice_name` (issue #9314 — a deck spelling, so it carries the same counter) and the matching `safe_spice_names` entries on a `--safe-spice-names` report (issue #9207 — `n_6` carries the same counter `\$6` does, and is canonicalized to the same structural identity, but only where the renaming rule gives that alias to that net: any other alias is compared as written, and a `_dup<n>` collision suffix is kept); `parasitics.nets[]`'s own list *order* (its extraction-time sort key is `(net, net_id)`, itself derived from the unstable spelling above, so two builds can legitimately produce the identical net set in a different order), and the order of `single_terminal_nets[]` for the same reason. |
| **tool metadata** | Legitimately varies with the build/toolchain, independent of the input's content. | `provenance.klt_version`, `provenance.klayout_version`, `provenance.pdk.version` (`_report_verify.VOLATILE_PROVENANCE_PATHS`, issue #1106). |
| **run-specific** | Describes the run or the machine, not the layout (issue #5182). Excluded from `--check --rerun` drift. Rather than hand-rolling a comparer that drops it, pipe the report through `klt evidence canonicalize --kind extract` (issue #5541), which emits exactly the `--rerun` view; the full list is in `docs/json-contract.md` "Run-specific fields". | `timing`, `provenance.pdk.ambiguous_sources`, `provenance.pdk.linked_trees`, `provenance.pdk.commit`. |

`klt extract --check <report> --rerun` (below) normalizes every
**bookkeeping** field before diffing (an anonymous net's committed and
fresh spelling are resolved to the same net by that net's own sorted
`<device>.<terminal>` attachment list, not by raw counter value — the same
"resolve by structural identity, not the raw counter" convention this
module's own `net_id`-keyed lookups already follow internally) and every
**tool metadata** path is excluded outright, so `status: "drifted"` is
reserved for genuine **content** drift. An `--omit-nets` report (issue
#12481) has no `nets[]` to list its anonymous nets, so their names are read
from `devices[].nets` instead; the attachment lists, and so the result, are
the same. A hand-rolled comparison outside
`--rerun` (e.g. `klt lvs` for connectivity-only equivalence, or a
consumer's own diff over two committed reports) should apply the same three
classes rather than rediscovering them field by field.

## `--check` / `--rerun`

A `klt extract --format json` report is often committed as evidence
alongside a design (e.g. as a `klt signoff` manifest citation, or as the
netlist `klt lvs` compared against a reference), but nothing previously let
a consumer *verify* that a committed report still reproduces against the
current input/deck/tool version without hand-rolling a normalize-and-diff.
This matters in particular because a curated deck (e.g. `decks/gf180mcu.py`)
is a plain Python module, not a data file — *any* byte change to it,
including a device-recognition change (e.g. to the substrate/well-tap
derivation described above), changes its content hash with no separate
"semantic vs. cosmetic" signal. `klt extract --check <report.json>` (issue
#1149) closes that gap, mirroring `klt drc --check`/`klt lvs --check`
(issue #1106) exactly:

```
klt extract --check design.extract.json                  # cheap mode (default)
klt extract --check design.extract.json --netlist published/design.spice
klt extract --check design.extract.json --rerun          # full mode
```

`--check` takes no `--deck`/`--top`/etc. (those are ignored) — the deck is
read from `<report.json>` itself, not given again on the command line, and so
is the input path unless you pass the positional `<file>` (below). The
honoured overrides are that positional `<file>`, `--netlist FILE` (cheap mode
only, below) and `--pdk`/`--pdk-root` (full mode only; PDK selection, "Full
mode" below). Cheap mode resolves no PDK.

**Both modes resolve the committed report's `file` from *this* checkout
(issue #2659).** Since `schema_version` 4 it is the `{path, scope}`
envelope, and a `scope: "repo"` entry is joined to the repo root discovered
from **the committed report's own directory** — not from the current working directory — so a report committed
beside its input verifies from any clone and from any cwd, the same
resolution `klt signoff`'s `input_verified` gate applies to the same shape.
A `scope: "external"`/`"absent"` `file` names no path by construction (the
absolute path is deliberately never emitted): cheap mode reports it as the
unverifiable `actual: null` an absent field gets, and `--rerun` as the same
clean "no `'file'` field to rerun" error.

**Reports outside every checkout.** A `scope: "repo"` `file` records a path,
but a report in a source export or tarball has no checkout root to resolve
it against. Without an explicit input, `--rerun` exits `1` with the usual
error envelope (issue #12427). The message reads `cannot resolve
the input '<path>' recorded by committed report <report>: the recorded path
is repo-scoped (scope: "repo")
and resolves against the checkout containing the report, but no git checkout
contains the report's directory (<dir>); run --rerun on a report kept inside
the checkout`. If the report is inside a checkout and the layout is missing,
the error names the file that was looked for.

The positional `<file>` overrides the recorded path. The layout's location
determines how the fresh report records it. An exported copy outside every
checkout has scope `external`, so even an identical copy gives `drifted`
(exit `3`) on `file.path` and `file.scope`. Pointing `<file>` at the original
layout in its checkout can give `match` (exit `0`) without moving the report
or changing the working directory.

In full mode, `netlist_path` is read only for
whether it is `null` (a `--no-netlist` report replays as census-only): the
re-run's own netlist always goes to a scratch directory, so whichever shape
the committed report recorded it in — the `{path, scope}` envelope of
`schema_version` 6 (issue #9595), the plain string of a <= 5 report, or `null`
— is carried into the embedded `fresh` report unchanged and is never itself
reported as drift. Re-running a committed `schema_version` 5 report is
`drifted` on `schema_version` (`5` → `8`) alone. A report predating #2659, whose `file` is a
bare path string, keeps resolving exactly as it always did — verbatim if absolute, against the current working
directory if relative.

**Explicit input (issue #2699).** When the report cannot locate its own
input — a `scope: "external"` run, or a grading clone laid out differently
from the producing one — supply the input yourself alongside `--check`:
`klt extract design.gds --check design.extract.json [--rerun]` (the
positional `<file>`). The explicit input **always overrides** the report's recorded
one (not only when that one is unresolvable), the same rule on `klt drc`,
`klt extract` and `klt lvs`; its hash is compared against the report's
recorded `provenance.input.content_hash` (the deck hash is unaffected), so a file that disagrees reports
`status: "drifted"` rather than being silently accepted. A relative path
resolves against the current directory. Without it nothing changes: the
`file`/`layout` field is resolved exactly as described above, and an
external-scope report still reports `actual: null` / the clean "no field to
rerun" error. In cheap mode, if you omit `<file>` and the check cannot
locate the layout to verify a recorded hash, the `provenance.input.content_hash`
row includes a `reason` naming the positional `<file>` (issue #11243).
Text output prints it under `[UNVERIFIABLE]`.

### Cheap mode (default)

Cheap mode hashes the input layout and deck against their recorded
`provenance` digests. It also compares the exact bytes of the written SPICE
netlist with `netlist_sha256`. Even an added comment changes this digest.
The extraction engine does not run.

A repo-scoped `netlist_path` resolves from the checkout containing the
report. A legacy string names the file directly (relative to the current
directory for a relative string). For a moved or external output, pass
`--netlist FILE` to check that file in place of the recorded path.

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "design.extract.json",
  "status": "match",
  "checks": [
    {
      "field": "provenance.input.content_hash",
      "expected": "sha256:<hex>",
      "actual": "sha256:<hex>",
      "match": true
    },
    {
      "field": "provenance.deck.content_hash",
      "expected": "sha256:<hex>",
      "actual": "sha256:<hex>",
      "match": true
    },
    {
      "field": "netlist_sha256",
      "expected": "<hex>",
      "actual": "<hex>",
      "match": true
    }
  ]
}
```

`--no-netlist` reports and older reports without a raw netlist digest get a
`netlist_sha256` row with `status: "not_checked"`, `match: false`, and a
`reason` explaining the omission. Text output labels it `[NOT CHECKED]`.
If the layout moved or the report lacks a usable path, pass the layout as
the positional `<file>` beside `--check` (issue #11243). When the report
records an input hash and you omit `<file>`, the `provenance.input.content_hash`
row includes this hint in `reason` if the check cannot hash the layout.
Text output prints it under `[UNVERIFIABLE]`.
The layout and deck determine the verdict in these cases — unless you passed
`--netlist FILE`. That file was named to be verified and nothing was compared
against it, so the `reason` also says the report records no digest to compare
`FILE` against, and the overall verdict is `unverifiable` (exit 4) whether or
not `FILE` exists. If a netlist digest was recorded but the file cannot be
read, the row gives the same status and the verdict is likewise `unverifiable`
(exit 4). In both cases another check that detects drift wins (exit 3).

A report with no recorded input or deck hash to compare against (e.g. one produced before
`provenance.input`/`provenance.deck.content_hash` existed) always renders
that check `match: false` — a missing baseline is never treated as a pass
(mirrors `klt signoff`'s `_grade_evidence()` "never a false pass"
discipline). A `provenance.deck.content_hash` mismatch here is exactly the
signal issue #1149 was filed to add: it means the curated deck's own source
changed since this report was committed, so the previously-recorded
`devices`/`nets` (and any downstream `klt lvs` comparison against them) can
no longer be trusted to still reproduce without re-running.

A report made with `--parasitics-file` (issue #11236) carries a fourth row,
`parasitics.coefficient_file.sha256`, comparing the recorded digest of the
coefficient file with the file's current one: a changed file is `drifted`,
a missing one `unverifiable`, like the layout and the netlist. When the run
had no `--deck` (the file was the deck), the `provenance.deck.content_hash`
row compares that same file instead of a curated deck's sources.

For a `--engine klayout-runset` report, `--check` compares the hash of
`deck_file` with `provenance.runset.content_hash`. It resolves a repo-scoped
path against the checkout containing the saved report, even when invoked
from another directory. A changed deck yields `drifted`. An external deck
has no recorded location, so its hash check is `unverifiable`. Reports
through schema version 7 store a string. An absolute string names the file
directly, and a relative string resolves from the current working directory.

For a report made with a deck module (issue #11060), `--check` hashes the
recorded `deck_file` against `provenance.deck.content_hash` — the same
field a built-in deck's check uses — and never imports the module. A
repo-scoped `deck_file` resolves from the checkout containing the saved
report; an external one is `unverifiable`.

### Full mode (`--rerun`)

Actually re-runs the extraction (`run_extract`) against the `file`/`deck`/
`top` the committed report itself names, plus the `--deck-option` values
the committed `provenance.deck.options_explicit` marks as **caller-pinned**
(issue #2394 — the silently-defaulted keys `provenance.deck.options` also
carries are deliberately *not* re-pinned, so a changed deck default shows up
as drift instead of being replayed over; a report predating
`options_explicit` replays every key it recorded, exactly as before),
writing the fresh netlist to a private temp
directory that is deleted afterward (issue #3061 — `--rerun` never modifies
the committed `netlist_path` file; `netlist_sha256` is still computed from
the fresh temp netlist, and the embedded `fresh.netlist_path` reports the
committed path). Diffs the fresh report against
the committed one, field by field, after normalizing every **bookkeeping**
field on both sides (issue #1559 — see "Field classes: content, bookkeeping,
tool metadata" above): `net_id` is stripped, every anonymous `$N` net-name
spelling is resolved to that net's own sorted `<device>.<terminal>`
attachment list, and `parasitics.nets[]` is re-sorted by the resulting
canonical name — so two builds that assign the identical net a *different*
placeholder number, or a different `net_id`, no longer report `status:
"drifted"` on that basis alone. `provenance.klt_version`/
`provenance.klayout_version`/`provenance.pdk.version` (**tool metadata**)
are likewise excluded from the diff — these legitimately vary between two
runs of identical inputs on different tool installs/PDK snapshots. Every
**content** field (including `device_count`, `devices`, `nets`, and the
hashes cheap mode also checks) is still load-bearing: normalization is a
pure relabeling for comparison purposes, never a value change, so a genuine
`resistance_ohm`/`capacitance_ff`/device-count/pin-connection difference
still surfaces as drift. The *embedded* `fresh` in the response below is
always the real, un-normalized report `--rerun` just produced — only the
diff computation itself uses the normalized view. Response shape:

```json
{
  "schema_version": 1,
  "mode": "rerun",
  "report": "design.extract.json",
  "status": "drifted",
  "drift": [
    { "field": "devices.0.nets.b", "committed": "vsubs", "fresh": "STIE" }
  ],
  "fresh": { "...": "the freshly produced klt extract report, full shape" }
}
```

`status` is `"match"` only when `drift` is empty. `fresh` embeds the
complete report `--rerun` just produced, so a consumer can inspect the
current state without a second invocation.

A report made with a deck module (issue #11060) replays it from the
recorded `deck_file` only once the file has hashed to the recorded
`provenance.deck.content_hash`. An edited module is never imported: the
response is `status: "drifted"` with that one `drift[]` entry, an additive
`not_rerun` reason, and **no `fresh`** (nothing was re-run). A module that
cannot be located is the clean `--deck-file not found` error (exit 1).

**Known limitation**: only `file`/`deck`/`top`, the caller-pinned subset
of `provenance.deck.options`, the `label_layers` echo (issue #2656), the
top-level `declared_pins`/`def_pins` echoes (issue #3061: `--pins`/
`--def-pins`, replayed independent of `--rename-declared-pins`; they win
over the `pin_renames` echoes, which stay the fallback for a report
predating them) and —
for a report that carries a `pin_renames` block — the declared-pin sets
(issue #2854: `rename_declared_pins` replayed together with the
`--pins`/`--def-pins` sets the `pin_renames.declared_pins`/`def_pins`
echoes record; a block without the separate echoes — an earlier build of
this unreleased feature, or a hand-edited report — replays its
`pin_renames.declared` union as `--pins` alone) are reconstructed from the
committed report, and so are `--omit-dead-metal` (issue #5545), replayed from
the report's own `dead_metal_omitted` echo, `--omit-nets` (issue #12481),
replayed from `nets_omitted`, `--safe-spice-names`
(issue #9207), replayed from the presence of the `safe_spice_names` block, and
the PDK selection with `--device-model` (issue #10892, next paragraph). Every other optional flag
(`--parasitics`, `--mom-net`, `--spef`, `--critical-net`,
`--distributed-rc`, `--def-net-names`, `--def-net-connections`,
`--net-names-from-lvs`, `--mom-rlc-*`, `--top-cell-pins`,
`--defer-resistor-fixed-offset`, `--abstract-cells`,
`--abstract-cell-lef`, `--matched-group`, `--subcircuit`/`--subcircuit-output`)
is never echoed anywhere in the response, so a report produced with any of them will
legitimately (and unhelpfully) show drift in the corresponding fields under
`--rerun`. Use cheap mode instead when any of these apply.

**PDK selection on the rerun (issue #10892).** A fresh run resolves a PDK
when `--pdk`/`--pdk-root` is given and records it as `pdk` and
`provenance.pdk`. `--rerun` used to rebuild the extraction with no PDK at all
and to drop the flags given beside `--check`, so a report produced *with* a
PDK always drifted: `pdk` and `provenance.pdk` read `null` on the fresh side,
and `missing_flavour_markers` with its `warnings[]` entry were missing (both
are computed only once a PDK resolves). The rerun now resolves the PDK for
its fresh run with this priority: the rerun invocation's own
`--pdk`/`--pdk-root` flags first, then the variant name the committed report
itself recorded (`provenance.pdk.name`). `$PDK_ROOT` and the standard search
locations are left to the same resolver a fresh run uses, and how the install
was found (`provenance.pdk.source`) is excluded from the diff as resolution
provenance. `$PDK` is deliberately not a tier. So the round trip closes:

```
# produce with the PDK resolved ...
klt extract design.gds --deck sky130 --pdk sky130A --format json > design.extract.json
# ... and re-verify in full mode with no extra flags (exit 0, "match")
klt extract --check design.extract.json --rerun --format json
```

Three rules keep the replay honest. A report produced with `pdk: null`
re-runs with no PDK at all — even on a host with `$PDK` set — and so still
matches. An explicit selection behaves exactly as on a fresh run: one that
resolves to nothing is the normal exit-1 error, and one naming the *other*
installed variant of the family drifts on `provenance.pdk.name` (exit 3). A
recorded variant that resolves nowhere on the checking host is that same
exit-1 error, never a silent PDK-less rerun; a report first given
`--pdk-root` therefore re-verifies with `--pdk-root` again or with `$PDK_ROOT`
pointing at the same install. `--device-model` is replayed together with the
PDK, from the report's own `device_models` echo (it only takes effect
alongside one). Cheap mode (`--check` without `--rerun`) never resolves a PDK;
it stays hash-only. The report holds no hash of the PDK's own files, so
`match` does not show that they are unchanged.

### Exit codes for `--check` / `--rerun`

Both modes return 0 for `match` and 3 for `drifted`. In cheap mode, a
recorded digest whose input is unavailable on this checkout gives its
`checks[]` entry `status: "unverifiable"`, `actual: null`, and `match: false`.
Text output marks that field `[UNVERIFIABLE]`. If every other input matches
or is also unavailable, the overall status is `unverifiable` (exit 4).
So is `--netlist FILE` against a report that records no `netlist_sha256`
(issue #10849): the file was named to be verified and nothing was compared,
so the row stays `[NOT CHECKED]` and the overall status is `unverifiable`
(exit 4). Without `--netlist` such a report keeps its layout and deck verdict.
A changed digest takes precedence (exit 3), with both field results visible.
A missing or unparseable report is a command error (exit 1).

Both modes accept plain JSON and gzip-compressed reports, such as
`report.json.gz`. Compression is detected by the file's contents, so a
compressed report renamed to `.json` also works. A damaged or truncated
gzip file exits `1` with a clean error naming the file, including the usual
error envelope under `--format json`.

## Exit codes

| Code | Meaning                                                                                          |
| ---- | --------------------------------------------------------------------------------------------------- |
| `0`  | Extraction succeeded, netlist written. Under `--check`: the committed report still holds (`status: "match"`). |
| `1`  | Failed to run — bad file, missing/unknown `--deck`, unresolvable PDK (when `--pdk`/`--pdk-root` given), a resolved PDK with no curated model-binding table entry for `--deck` (see "SPICE model binding" above), missing/ambiguous top cell, an unusable `--net-names-from-lvs` report (exit `1` with a documented `error.code` — see "Reference net names from an LVS report" above), or an engine error (e.g. device recognition producing a device with an unconnected terminal — most commonly a bipolar device-mark drawn exactly coincident with, rather than strictly enclosing, the terminal geometry it scopes; confirmed clean by this module's own test suite, issue #432). Under `--check`: a missing/unparseable committed report, or `--rerun` given without `--check`. |
| `2`  | Usage error from argparse, such as a missing argument or a bad `--format` value. |
| `3`  | Under `--check`, the comparison detected drift (`status: "drifted"`). This includes modified netlist bytes in cheap mode. |
| `4`  | Under cheap `--check`, every comparable hash matches (`status: "unverifiable"`) and an input or netlist with a recorded digest is unavailable, or `--netlist` names a file for a report that records no digest to compare it against. |

Outside `--check`, there is no "ran but found problems" outcome for a fresh
extraction; it either produces a netlist or it fails (matching `klt gen`'s
reasoning for omitting a `3` there) — exit code `3` is reachable only via
`--check`.

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `3` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit 1), a concise message is written to **stderr** and nothing is
written to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt extract:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "extract", "message": "unknown deck 'nope' (available: gf180mcu, sky130)" } }
  ```

## Cross-validation against magic (independent oracle)

`klt extract`'s device list, device parameters and connectivity are
cross-checked against **magic**'s `extract` -> `ext2spice` flow — a separate
extractor with its own open_pdks device recognition (issue #2014, pairing #1
of tracking issue #2007). On the same GDS bytes the two agree exactly, on both
sky130 and gf180mcu: device count, per-class counts, every
`w`/`l`/`as`/`ad`/`ps`/`pd` value, drain/gate/source nets, and net count —
and they react identically to seeded defects (an input-to-output short, a set
of deleted `licon1` cuts). `tests/test_extract_magic_oracle.py` is
real-binary-gated and skips without `magic`;
`.github/workflows/magic-oracle.yml` runs it for real on demand. Parasitic
extraction (`--parasitics`) is *not* covered by that pairing. See
[`docs/design/magic-oracle.md`](../design/magic-oracle.md) for the
methodology, the measured results, and the declared naming/scope differences.

## Out of scope

First-order lumped RC parasitics are available behind `--parasitics` (see
above, issue #217). The following remain out of scope:

- **Lateral (same-layer, sidewall) coupling capacitance.** `--parasitics`
  models capacitance to ground plus *vertical* (crossover) net-to-net
  coupling on adjacent metal levels (issue #760, see "Vertical-overlap
  coupling capacitance"). Two wires running side by side on the same level
  still couple by exactly zero, and each still charges its facing edge the
  full isolated-edge fringe term to substrate as though the neighbour were
  absent — both need the spacing-aware neighbour (halo) search the crossover
  pass deliberately avoids. Stage 2b/2c of
  `docs/design/extract-fidelity-roadmap.md`. Without `--parasitics`, no
  interconnect R/C is extracted at all. This gap is declared
  machine-readably in the output itself rather than only in this doc — see
  `parasitics.model` (issue #728, "Parasitic model scope").
- **Coupling across non-adjacent metal levels.** Overlap between a
  conductor and another net's conductors two or more levels away, with
  nothing drawn between them, gets no coupling element. Since issue #10570
  the report names that geometry in `parasitics.unmodelled_overlaps[]` and
  `parasitics.unmodelled_overlap_by_layer_pair` (see "Non-adjacent metal
  overlap").
- **Full distributed, per-segment RC (a PEX-style ladder).** `--parasitics`
  distributes each net's resistance as a coarse star from the net to each
  device terminal (issue #592 — see "Parasitic (RC) extraction" → "The
  model: a star topology"), so series resistance between two terminals on
  the same net now exists and is non-zero, modelling (coarsely) IR drop on a
  shared rail and series resistance in a matched or high-impedance path. It
  is not a per-segment measurement of the actual routed copper between two
  specific points — that full distributed model remains a credible future
  increment (issue #592's own deferred "Option 2").
- **Parasitic-extraction accuracy calibration.** The `--parasitics`
  coefficients are now sourced and cited from each PDK's public magic
  technology file (see "Parasitic (RC) extraction"), but they remain
  order-of-magnitude and uncalibrated to silicon; calibrating them against
  silicon is an explicit non-goal (#216 "Non-goals").
- **Resistor flavours beyond what's wired.** Each deck now declares more
  than one drawn-resistor device class (issue #222, extended by #299 --
  see "Drawn resistors"), but not every PDK flavour: sky130 models its
  generic, `rpm`, and `urpm` poly resistors (each with a *single* flat
  sheet-rho, not the official deck's five-way per-length device-class split
  — see the `res_high_po`/`res_xhigh_po` provenance note in
  `decks/sky130.py`) and, since issue #1621, its full `met1`..`met5` drawn
  metal-resistor family (`res_generic_m1`..`res_generic_m5`), but not its
  local-interconnect (`res_generic_l1`) or diffusion (`res_generic_nd`/
  `res_generic_pd`) resistors; gf180mcu models its unsalicided p+ poly
  resistor at both its base sheet-rho and its PDK-default `POLY_RES='1k'`
  high-sheet-rho variant (the `_2k`/`_3k` siblings are geometrically
  indistinguishable from `_1k` in a drawn layout — see `decks/gf180mcu.py`)
  and, since issue #1640, its drawn `Metal1`/`Metal2`/`Metal3` resistor
  family (`rm1`/`rm2`/`rm3`; `Metal4`'s `rm4` since issue #8354, 5LM
  stack only — see "Drawn resistors") plus its top-metal thickness flavour set
  (`tm6k`/`tm9k`/`tm11k`/`tm30k`, `METAL_TOP` default `9K`). `klt extract`
  also declares the unsalicided N+ poly and diffusion resistors
  `npolyf_u`/`nplus_u`/`pplus_u` (issue #9403), but `klt gen` draws none of
  them yet, nor the salicided or well resistors. Those remaining
  flavours are deliberately excluded rather than approximated — see "Drawn
  resistors".
  `klt gen` has no generator for sky130's new metal-resistor family yet
  either (issue #222/#299's `res_array` PCell is poly-body-only) — a layout
  containing one is now correctly extracted/LVS-comparable, but must be
  drawn by a means other than `klt gen` until that follow-up lands.
- **Gate-level Verilog output.** `--abstract-cells` (issue #620) emits a
  hierarchical **SPICE subcircuit** netlist only. A gate-level Verilog
  netlist (module instantiations, port-connected by name) is a deliberately
  deferred follow-up — see "Cell-level (black-box + pins) abstraction". The
  *opposite* direction — converting a `klt place-and-route` `verilog_path`
  gate-level Verilog netlist into SPICE for use as `klt lvs`'s reference —
  is not deferred: see `docs/cli/lvs.md`'s `reference.form:
  "gate-level-verilog"` (issue #1336).

Netlist comparison (`klt lvs`) is a separate command; this command only
produces the layout-side netlist half of that comparison.
