# `klt pdk`

Discover and resolve an installed PDK, and report its paths as structured
data. This is the one shared `PDK_ROOT` resolver that every downstream tool —
simulation, DRC, LVS, symbol lookup — imports (Python) or evaluates (shell/Tcl)
instead of re-implementing the lookup, usually twice, per repo.

```
klt pdk find        [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk list        [--pdk-root <dir>] [--format text|json]
klt pdk env         [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk check       [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk asap7-models [--cache-dir <dir>] [--from <url>] [--format text|json]
klt pdk cells       [--pdk <variant>] [--pdk-root <dir>] [--supply <volts>] [--format text|json]
klt pdk macros      [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk decks       [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk corners     [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk em-limits   [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk pcell-check [--pdk <variant>] [--pdk-root <dir>] [--format text|json]
klt pdk stackup     [--pdk <variant>] [--pdk-root <dir>] [--corner <name>] [--thickness curated|tech-lef] [--format text|json]
```

- `find` — resolve **one** install/variant and emit its paths.
  `--pdk` accepts the deck/family spelling for IHP installs (`sg13g2` →
  `ihp-sg13g2`, `sg13cmos5l` → `ihp-sg13cmos5l`); an exact directory-name match
  always wins and the reported `pdk`/`variant` is the resolved directory name.
- `list` — enumerate **every** install/variant discovered across the search order.
- `env` — the resolved paths as eval-able shell `export` lines.
- `check` — resolve one install/variant and exit non-zero if any of its
  asset directories contain a **dangling symlink** (issue #1406) — the
  scriptable CI gate for an install that looks complete on disk but ships
  part of its device library as unresolvable symlinks (e.g. a standalone
  `ihp-sg13cmos5l` clone missing the sibling `ihp-sg13g2` checkout its own
  xschem symbols symlink into).
- `asap7-models` — fetch the pinned ASAP7 RVT/TT Verilog cell models into the
  klt cache, SHA-256-check every file, and print a root usable as
  `request.pdk.root` for gate-level `klt functional-verification` (issue
  #8772).
- `cells` — per standard-cell digital library, its device flavor(s) and the
  nominal supply its `.lib` timing views are characterised at.
- `macros` — per hard-macro IP library (`libs.ref` entries named
  `*_fd_ip_*` or `lef`+`lib`, e.g. an SRAM/ROM compiler output), which views it ships.
- `corners` — per SPICE process corner, which curated device families skew
  vs. resolve to typical, and whether the corner is complete.
- `em-limits` — per routing/cut layer, the electromigration current-density
  limits declared across every tech LEF the variant ships, flagging any
  layer where the shipped tech LEFs disagree.
- `pcell-check` — attempt to import every KLayout PyCell package the
  resolved variant ships under `libs.tech/klayout/python/` and report which
  ones loaded vs. which are unavailable here and why (issue #1610) — the
  same probe `klt gen --list-pdk-pcells` computes, surfaced here so a
  caller checking PDK health does not need to invoke `klt gen` at all.
- `stackup` — the variant's process cross-section (issue #1609): per
  conductor/via layer its elevation, thickness, sheet (or per-cut)
  resistance and derived conductivity; per dielectric its z-range and
  relative permittivity. This is the z-axis information a GDSII/OASIS file
  does not carry and an external E&M/field solver requires.

The command is fully headless and safe to run in CI. Every subcommand except
`pcell-check` and `asap7-models` is pure filesystem probing (it does not load
the KLayout database module at all); `pcell-check` is the one exception that
loads `klayout.db` and imports the resolved variant's own Python PyCell
packages, the same way `klt gen --list-pdk-pcells`/`--pdk-pcell` already do,
in order to answer "does this actually import here" rather than merely
inspecting paths on disk. `asap7-models` is the one subcommand that may use
the network, and only when a pinned model is missing from the cache or no
longer matches its digest; a cache that verifies is returned offline.

## Scope

Two install layouts resolve today (issue #522 made the list explicit and
added the second one — see "PDK layouts: what resolves and what doesn't"
below for the full supported/unsupported table):

**1. open_pdks-layout installs (nested, possibly multi-variant)** — the
layout produced by open_pdks, [volare](https://github.com/efabless/volare),
and [ciel](https://github.com/fossi-foundation/ciel), and consumed by every
sky130/gf180mcu block repo:

```
<root>/<variant>/libs.tech/...      # ngspice, xschem, klayout, magic, netgen
<root>/<variant>/libs.ref/...       # standard-cell / device libraries
<root>/<variant>/SOURCES            # version stamp (open_pdks writes this)
```

A **variant** is an immediate subdirectory of an install **root** that
contains a `libs.tech/` directory (`sky130A`, `sky130B`, `gf180mcuA`–`D`) —
a root may hold more than one sibling variant.

**2. Flat, single-PDK installs (issue #522)** — IHP-Open-PDK's SG13G2, whose
own tree already ships `libs.tech/`/`libs.ref/` directly, with no per-family
variant nesting the way a multi-process open_pdks store has (there is only
ever one SG13G2). Both real-world `$PDK_ROOT` conventions resolve:

```
<root>/ihp-sg13g2/libs.tech/...     # PDK_ROOT at the IHP-Open-PDK clone root
<root>/ihp-sg13g2/libs.ref/...      # (matched by the nested probe above --
                                     #  "ihp-sg13g2" is just an ordinary variant)

<root>/libs.tech/...                # PDK_ROOT at the PDK's own directory
<root>/libs.ref/...                 # (the flat fallback: root treated as its
                                     #  own variant, named after its basename)
```

Fetch a pinned, checksum-verified release with
[`scripts/fetch-ihp-sg13g2.sh`](../../pdks/README.md); see `pdks/README.md`
for the explicit distinction from lambdapdk's bundled `ihp130` tree, which is
**not** SG13G2.

IHP-Open-PDK's SG13CMOS5L (issue #1399) is installed the identical flat way
(`<root>/ihp-sg13cmos5l/libs.tech/...`, same two `$PDK_ROOT` conventions
above) and resolves through the exact same code path — no PDK-specific
branch was needed for `find`/`list`/`env` themselves. Verified against a
real fleet-host install (commit `607e18d`, 2026-08-25); no dedicated fetch
script exists for it yet the way `fetch-ihp-sg13g2.sh` does for SG13G2.

**3. ASAP7 process tree (issue #2759)** — one narrowly scoped, structurally
probed shape, the lambdapdk ASAP7 layout:

```
<root>/asap7/base/setup/klayout/    # all three directories must exist
<root>/asap7/base/apr/
<root>/asap7/libs/
```

The same tree passed directly as `--pdk-root`/`$PDK_ROOT` also resolves (flat
form, variant named after the basename). The directory name alone never
qualifies a tree — an unrelated directory called `asap7` is rejected — and a
tree with `libs.tech/` is treated as open_pdks-shaped. Only existing assets
are mapped: `assets.klayout` -> `base/setup/klayout`, `assets.libs_ref` ->
`libs`; every other asset key is `null`. **Discovery does not imply DRC, LVS
or PCell support.** Other lambdapdk processes (including `ihp130`, which is
not SG13G2) are not discovered.

**ASAP7 note (#2758)**: the ASAP7 KLayout technology validated by
`tests/test_pdk.py -k asap7` is reached through explicit
`pdks/lambdapdk/lambdapdk/asap7/...` paths rather than through resolver
discovery; see
[`pdks/README.md`](../../pdks/README.md#asap7-klayout-technology-issue-2758)
for the pinned version, license and headless command. The resolver (#2759)
discovers the ASAP7 process tree but maps only the `klayout` and `libs_ref`
asset directories, so this validation is separate from that discovery.

**Out of scope**: the repo-local lambdapdk store fetched by
[`scripts/fetch-pdks.sh`](../../pdks/README.md) into `pdks/lambdapdk/` as a
whole — its `lambdapdk/<process>` nesting is not probed recursively (point
`--pdk-root` at a single supported ASAP7 process tree instead) — and any siliconcompiler `PathSchema` integration (see
[`docs/design/siliconcompiler-core-survey.md`](../design/siliconcompiler-core-survey.md)
section 3 for why: a different problem, solved more simply by this module
already).

## Resolution order

First hit wins. The winning step is reported in the payload as `resolved_via`
so a wrong answer is debuggable instead of mysterious. **The implementation and
this list are kept identical** (`src/klayout_tools/pdk.py`).

| Step | Source | `resolved_via` |
| ---- | ------ | -------------- |
| 1 | `--pdk-root <dir>` flag (library: `root=`) | `--pdk-root flag` |
| 2 | `$PDK_ROOT` environment variable | `PDK_ROOT environment variable` |
| 3 | ciel/volare stores: `~/.ciel`, then `~/.volare` | `search root: ~/.ciel` (or `~/.volare`) |
| 4 | shared PDK root `~/pdks` (the public pdks repo bootstrap, issue #2759) | `search root: ~/pdks` |
| 5 | `/usr/local/share/pdk`, `/usr/share/pdk`, `~/share/pdk` | `search root: <path>` |

- `--pdk-root` disables the search: it is the *only* candidate, and a root that
  holds no install is an error (it is not silently second-guessed).
- `$PDK_ROOT` is a *prepended* candidate, not a short-circuit: if it is unset,
  missing, or holds no supported-layout install, resolution **falls through** to
  steps 3–5. The failure message (when nothing resolves at all) names every
  candidate that was tried, including `$PDK_ROOT`, so a stale `$PDK_ROOT` is
  visible rather than mysterious.

### Variant selection

Within a resolved root, the variant is chosen as:

1. `--pdk <variant>` (library: `variant=`) — explicit, and **beats `$PDK`**.
2. `$PDK` — the OpenLane-ecosystem convention, when `--pdk` is not given.
3. Otherwise the first variant by sorted name (deterministic default).

If an explicit variant (`--pdk`/`$PDK`) is not present under a candidate root,
that root does not satisfy the request and resolution continues to the next
candidate.

### Version stamp

Read from the variant's `SOURCES` file (open_pdks writes one recording the
upstream commits it was built from). Non-empty lines are whitespace-normalised
and joined with `"; "`. When the file is absent, unreadable, or empty, `version`
is `null` — **never guessed**. Flat, single-PDK installs (below) ship no
`SOURCES` file at all, so `version` is always `null` for those today.

### Upstream commit (`commit`)

A tag-tarball install (`scripts/fetch-pdks.sh`, `scripts/fetch-ihp-sg13g2.sh`)
reports `version: "fetched:<tag>"`, which names a tag, not the commit behind
it. After the checksum passes, those scripts read the 40-hex commit id from the
tarball's pax global header (`git archive` writes it) and record it in a
`.fetched-commit` file beside `.fetched-version`. `klt pdk find` reports it as
`commit`: a 40-hex string, or `null` when no valid record exists (older
installs, tarballs without the header, other install kinds) — never guessed.
`version` is unchanged. The fleet-bundle `.pdk-store.json` is written outside
this repo (2AMLogic/2am) -- read, never written, here (issue #5318): when
`SOURCES`, `.fetched-version` and git give nothing, `version` falls back to
`store:<version>` from that file's string `version`. Both placements are
accepted (issue #5624): at the variant root (`<root>/<variant>/.pdk-store.json`,
where the fleet's provisioner writes it) and one level above the real
(symlink-resolved) variant dir (issue #5318's documented placement); the
nearest one wins, and a present-but-unusable stamp is never skipped in favour
of a farther one. It carries no commit; recording one is out of scope here.
What else it records — the bundle digest and what synced the tree — is
reported separately as `install` (see "Install provenance" under `klt pdk
find`, issue #8007).

## PDK layouts: what resolves and what doesn't

Issue #522's own framing — the resolver had only ever been exercised against
open_pdks-shaped installs, so nothing forced an explicit answer for anything
else — is now the standing convention this table exists to prevent
recurring: state it here, once, instead of letting the next person
rediscover a gap by failure.

| PDK / tree | Layout | `klt pdk find`/`list`/`env` | `klt drc` | `klt lvs` |
| ---------- | ------ | ---------------------------- | --------- | --------- |
| sky130, gf180mcu (open_pdks / volare / ciel) | open_pdks-layout (nested) | ✅ | ✅ curated deck (`sky130`, `gf180mcu`) | ✅ `"klayout"` engine (curated deck) or `"netgen"` engine |
| IHP-Open-PDK SG13G2 | open_pdks-layout (nested, `PDK_ROOT` at the clone root) or flat (`PDK_ROOT` at `ihp-sg13g2/` itself) | ✅ (issue #522) | ✅ curated deck (`sg13g2`, issue #905) — a starter subset, see below | ✅ `"klayout"` engine (curated deck, device coverage below) or `"netgen"` engine with a resolved `netgen_setup_file` (issue #522) and a `netgen` binary |
| IHP-Open-PDK SG13CMOS5L | flat (same shape as SG13G2 above) | ✅ (issue #1399) | ✅ curated deck (`sg13cmos5l`, issue #1408) — a starter subset, see below — or `klt drc --engine klayout` against the PDK's own native `ihp-sg13cmos5l.drc` via `drc_deck_file` (issue #1399) | ✅ `"klayout"` engine (curated deck, device coverage below) or `"netgen"` engine with a resolved `netgen_setup_file` and a `netgen` binary (issue #1399) |
| lambdapdk (`scripts/fetch-pdks.sh`, any process incl. its own `ihp130`) | `lambdapdk/<process>/{libs,base}` — no `libs.tech`/`libs.ref` marker at all | ❌ never resolved by this module — point tools at `pdks/lambdapdk/...` paths directly | ❌ | ❌ |
| Any upstream checkout that ships a `klt-pdk.json` (e.g. the public ASAP7 sources) | descriptor-declared (root or nested variant dir) | ✅ (issue #3782) — assets and Liberty exactly as the descriptor maps them | ❌ | ❌ |

### 4. Descriptor-declared tree (`klt-pdk.json`, issue #3782)

A plain upstream checkout that matches no structural layout above can declare
itself with an optional `klt-pdk.json` at the variant root (the `--pdk-root`
directory itself, or a named subdirectory of it). When present it wins over
`libs.tech/` and the ASAP7 shape, and nothing is guessed:

```json
{
  "schema_version": 1,
  "variant": "asap7",
  "assets": {"libs_ref": "asap7sc7p5t_28", "klayout": null},
  "liberty": {"asap7sc7p5t_28_R": {"tt": "LIB/asap7sc7p5t_28_R_TT_nldm.lib"}}
}
```

- `variant` (optional) names a flat root; defaults to the directory basename.
  A nested variant is always named by its directory.
- `assets` maps the same keys as `klt pdk find` (`ngspice`, `xschem`, `klayout`,
  `magic`, `netgen`, `libs_ref`) to root-relative directories; omitted or `null`
  keys stay `null` (no DRC/LVS support is implied).
- `liberty` maps `cell_library` → `corner` → root-relative `.lib`. `klt
  synthesize` / `place-and-route` / `post-route-sta` consult it before the
  `lib/<cell_library>__<corner>.lib` convention; unmapped libraries keep the
  convention. With several mapped corners, pass the corner explicitly.
- `liberty.<cell_library>.<corner>` may also be a **list** of `.lib` files (a
  library split into cell-group files; to publish such a merge as a file of
  your own, use [`klt liberty merge`](liberty.md#klt-liberty-merge), which
  needs no descriptor). klt compares their headers field by
  field: the `library (<name>)` name, lexical comments, and the free-text
  `date`, `revision` and `comment` attributes are ignored; every other header
  field must match exactly, and a difference (units, operating conditions,
  `default_max_transition`, ...) is an error naming the conflicting field
  and both files' values. Repeated top-level groups with the same name and
  arguments must match in body and occurrence count, in any declaration
  order. One exception (issue #6940): when each file
  declares exactly one `operating_conditions` group selected by its own
  `default_operating_conditions` and the group bodies agree, the group's
  name alone may differ between files — the merged header keeps the first
  listed file's spelling and default, so the input order picks the emitted
  name. A condition *content* difference, a default pointing at another
  name, more than one group per file, or retained cell text referencing the
  discarded name still refuses the merge. Every differing field between the
  first file and the offending one is reported in the same error (up to 10, then a count of
  the rest), long group values are shown around their first difference, and
  a group rename outside the exception above (`operating_conditions (typ)` vs
  `operating_conditions (slow)`) is reported once as the same group under a
  different name.
  A differing `default_max_transition` is refused
  with an explanation: an output pin without its own `max_transition` is
  limited by its source library's default. The error names a cell and output
  that inherit that limit when it finds one. To use the files together,
  supply a single plain `.lib` that preserves each output's original
  effective limit and set `liberty.<cell_library>.<corner>` to its
  root-relative path (a prepared cell group can carry an explicit pin
  `max_transition` wherever changing the shared header would otherwise
  change that output's limit). Matching files are merged into one
  content-addressed `.lib` under `$KLT_CACHE_DIR` (default
  `~/.cache/klt/liberty-merged`, never inside the PDK tree), and klt hands
  that single path to Yosys/OpenROAD/OpenSTA. A containerized
  `openroad`/OpenSTA can only read that path if its wrapper mounts the cache
  root (`$KLT_CACHE_DIR` itself when set, else
  `${XDG_CACHE_HOME:-$HOME/.cache}/klt`) — the wrapper
  `scripts/install-openroad-docker.sh` writes does (issue #5626); see
  [`place-and-route.md`](place-and-route.md) § "Installing OpenROAD".
  The merged header keeps the first file's definitions and adds any
  top-level `lu_table_template` or `power_lut_template` names it lacks.
  Same-name templates may differ in their direct numeric `index_N` values
  when every table using that template supplies its own values for every
  template axis. In that case the first definition is kept, including when
  the template is unused. Different template kinds, variables, axis names,
  or other content prevent the merge.
  An error such as `template 't' differs across members and a table in
  'b.lib' inherits index_2` names the file and the missing local axis.
  Use consistent template definitions or provide the intended grid on each
  referencing table.
  An optional library-level voltage group is unioned by name, not compared
  (issue #7809): when some files declare `input_voltage (NAME) { ... }` or
  `output_voltage (NAME) { ... }` and the others declare no group of that kind
  at all, the merged header carries the group once with its original body
  (appended after the first file's header when the first file lacks it) and
  the files without it are not compared against it. This is the shape of a
  split release where a later re-released cell group dropped the two default
  `default_VDD_VSS_input` / `default_VDD_VSS_output` groups. The two kinds are
  decided independently. Files that each declare the kind are still compared
  like any other header field, so a same-named group with a different body, a
  group under a different name, or a missing sibling group refuses and names
  the differing field. A file without the group whose cells reference its name
  (`input_voltage : NAME;` or `output_voltage : NAME;`) also refuses, naming
  the file and group, because the union would make that reference resolve.
  Every other missing header field (`nom_voltage`, `default_max_transition`,
  ...) still refuses. A duplicate cell name is also an error.
  A one-element list equals the string form. The place-and-route timing sweep uses these corner keys in
  descriptor order. Each list contributes one merged deck and a single report
  entry. Select keys with `pdk.sweep_corners`, or pass `[]` to skip the sweep.
- `views` (optional) maps `cell_library` → `{"cell_lef": path, "tech_lef":
  {"min"|"nom"|"max": path}, "gds": path, "verilog": [path, ...]}` (every key
  optional) for trees that do not use the open_pdks `lef/`, `techlef/`,
  `gds/`, `verilog/` naming. `klt place-and-route` consults the LEF/GDS keys
  before the convention; `klt functional-verification`'s `request.pdk`
  consults `verilog` (issue #7695): a **non-empty list** of behavioural-model
  files, prepended to the simulation sources **verbatim, in the declared
  order** — list a file before the files that depend on it. Unmapped
  libraries/keys keep the convention. A requested interconnect corner missing
  from a mapped `tech_lef` is an error naming the mapped corners (no fallback
  to `nom`). A `verilog` value that is not a list, is empty, or names a
  missing, absolute or root-escaping path is an error naming the file and
  field. CDL/SPICE views are not covered.
- Every path must be relative and stay under the root (`..`/absolute paths are
  rejected; symlinks the checkout ships are followed). A malformed descriptor,
  an escaping path, or a mapped `.lib` that does not exist is a
  `PdkNotFoundError` naming the file and field — never a silent fallthrough.

**Compressed Liberty policy.** `klt` never unpacks archives. Some upstream trees
ship Liberty only as `.7z`; extract it in the pinned flow (or a fetch script)
and point the descriptor at the plain `.lib`. When the mapped file is missing but
a sibling `.7z` exists, the error says so.

#### Assembling an ASAP7 root

From a klayout-tools checkout, initialize the two data submodules in an
[ASAP7 checkout](https://github.com/The-OpenROAD-Project/asap7).
Install 7-Zip (`7zz` or `7z` on PATH) for the upstream Liberty archives.

```sh
git -C "$ASAP7" submodule update --init asap7sc7p5t_28 asap7_pdk_r1p7
uv run python scripts/assemble-asap7-pdk-root.py --asap7 "$ASAP7" -o "$ROOT"
uv run klt pdk find --pdk asap7 --pdk-root "$ROOT" --format json
```

Choose a new output directory. The script publishes it after checking every
requested Liberty group and physical view. Its default selection is RVT at TT.
For several threshold voltages and corners, append `--vt RVT LVT --corner TT SS`.
The other supported selections are `SLVT`, `SRAM` and the fast corner `FF`.
For each selected flavour, use the library key `asap7sc7p5t_rvt`,
`asap7sc7p5t_lvt`, `asap7sc7p5t_slvt` or `asap7sc7p5t_sram` and the uppercase
corner key in requests. Pass the same root to synthesis, place-and-route and STA.

For gate-level simulation alone, `klt pdk asap7-models` needs no checkout:
it fetches the five pinned RVT/TT Verilog models, checks them against the
SHA-256 values klt ships, and prints a root with the same
`views.asap7sc7p5t_rvt.verilog` layout this script writes (see
[`klt pdk asap7-models`](#klt-pdk-asap7-models)).

Under `libs/<library>/`, `lef/`, `techlef/`, `gds/` and `lib/` hold regular
files. `klayout/tech/asap7.map` is the upstream APR layer map.
`klt-pdk-sources.json` records the superproject and two submodule commits,
SHA-256 digests of every consumed input (including the compressed archives),
every published view and the descriptor. It records working-tree bytes, so a
local edit remains distinguishable at the same checkout commit.

The upstream SIMPLE files have a 4000 ps default maximum transition while
the other cell groups specify 320 ps. The assembler writes an explicit
4000 ps limit on each SIMPLE signal pin that inherited it, then sets the
shared library default to 320 ps. Existing pin limits and timing tables are
preserved. The sidecar counts newly explicit limits. The shared Liberty
merger checks the remaining headers, cell names and timing-table templates.

At ASAP7 commit `d24f8b857ff74cf5b21ab18a7e1b11a3954c449b`, the
RVT SIMPLE file labelled FF declares the TT operating conditions. Selecting
RVT/FF there produces a header mismatch and leaves the output unpublished.
When a checkout includes the corrected `250407` RVT SIMPLE FF file, the
assembler aligns its operating-condition name and adds the reference
library's unused input/output voltage declarations. The corrected file and SEQ
reuse template names for different timing tables, so its templates and their
references receive unique names. Table contents, pin data and operating
conditions are preserved. The sidecar records each name change.

See [`../guides/pdk-family-port-checklist.md`](../guides/pdk-family-port-checklist.md)
for the SG13G2→CMOS5L differences (metal stack, capacitors, devices,
DRC/LVS source-shape) this port surfaced, and the general steps for adding
any new PDK family to this module's resolution and this repo's curated-deck
registry.

**How far the SG13G2 curated deck goes.** `klt drc`/`klt lvs` only ever run
*this repo's own* curated Python rule decks via KLayout's native `Region`
check primitives — a deliberate engine choice (see `docs/cli/drc.md`) that
never shells out to the standalone `klayout` DRC-DSL script runner, so
neither command can execute a foreign PDK's own `.drc`/`.lvs` ruleset
directly (SG13G2 ships `ihp-sg13g2/libs.tech/klayout/tech/drc/ihp-sg13g2.drc`
and a companion `.lvs` deck, neither in this repo's curated deck format).
Issue #905 compiled the first curated `klayout_tools.decks.sg13g2` module
from those sources — every rule carrying a `RuleProvenance` citation — so
both commands now run against SG13G2. Issue #1243 then extended the deck's
`metals`/`vias` connectivity stack (and the companion DRC rules) from its
original Metal1/Via1/Metal2 ceiling up through Metal5/TopMetal1/TopMetal2,
the prerequisite issue #1233 (MIM capacitors) and issue #1235 (metal
resistors) both independently blocked on. It remains a **starter subset**,
not a full transcription:

| Surface | Covered today | Not covered |
|---|---|---|
| DRC geometric rules | one connected Activ→TopMetal2 stack (Activ, GatPoly, Cont, Metal1, Via1, Metal2, Via2, Metal3, Via3, Metal4, Via4, Metal5, TopVia1, TopMetal1, TopVia2, TopMetal2 width/space/enclosure), the LV, HV and digital-HV NWell enclosure and external spacing rules for explicit and implicit N+ Activ, plus the 6.11 MIM plate pair's `MIM.c`/`MIM.d` enclosure rules (issue #2581) | the rest of the DRM (density, antenna, forbidden-pattern, wide-metal refinements, other `ThickGateOx`-scoped FEOL variants); `MIM.a`/`MIM.b`/`MIM.e`/`MIM.f`, which live only in the separate `sg13g2_maximal.drc` runset, and the `RECOMMENDED`-gated whole-chip `MIM.gR` area budget — see [`drc.md`](drc.md)'s "Coverage" section |
| LVS MOS devices | thin-oxide `sg13_lv_nmos`/`sg13_lv_pmos`, plus (issue #1231) the thick-oxide `sg13_hv_nmos`/`sg13_hv_pmos` flavour scoped to `ThickGateOx` (44/0) | RF MOS (`rfmos_*`), the `sg13_hv_svaricap` varactor |
| LVS other devices | drawn poly resistors `rsil` (7 Ω/sq), `rppd` (260 Ω/sq, issue #1231) and `rhigh` (1360 Ω/sq, issue #1235 — its upstream sheet-rho ambiguity resolved against a third citable source, `cornerRES.lib`'s `res_typ` corner); drawn metal resistors `res_metal1` (0.110 Ω/sq) and `res_metal2` (0.088 Ω/sq), issue #1235; antenna diodes `dantenna` (n+/p-substrate) and `dpantenna` (p+/NWell), issue #1234; MIM capacitors `cap_cmim` and `rfcmim` (1.5 fF/µm² area + 0.04 fF/µm perimeter, issue #1454) | metal resistors `res_metal3`..`res_topmetal2`², SiGe HBTs (`npn13G2`/`npn13G2l`/`npn13G2v`/`pnpMPA`)¹, `schottky_nbl1`³, `rfcmim`'s substrate terminal and RF parasitic network⁴, inductors, ESD devices |
| Parasitics (`--parasitics`) | nothing curated — every conductor role reports as an uncalibrated gap | all RC coefficients |

¹ SiGe HBTs are a different kind of gap from the rest of this row: issue
#1232 *investigated* recognising them (not merely deferred it) and found
SG13G2's own LVS deck extracts them through a custom Ruby
`CustomBJTExtractor` — with a compound, non-single-layer device marker and
terminal pins distinguished by drawn bounding-box/area filters — that this
engine's `BipolarDevice`/stock-`DeviceExtractorBJT3Transistor` model cannot
faithfully express. See `src/klayout_tools/decks/sg13g2.py`'s "SiGe HBTs —
investigated, declined" docstring section for the full finding. The marker
gap alone is closed: `BipolarDevice.marker` accepts a derived `LayerExpr`
(AND/NOT of drawn layers, nestable) since issue #2860.
Operator ruling 2026-10-08 (#2864): the PDK's own KLayout LVS runset (#2849)
is the accepted route for SG13G2 bipolars — runset-backed LVS recognises
them, the curated deck does not declare bipolars yet. Of the native gaps,
#2860, #2862 and #2863 have landed and only #2861 remains open, as a general
improvement; evidence acceptance conditions live in #2870.

² The remaining metal resistors (`res_metal3` and up) are a different kind
of gap from the rest of this row: their own recognition (populating
`EXTRACTION_DECK.resistors` for them) is **still not curated** — issue
#1233 (MIM caps) and issue #1235 (the remaining metal resistors) both
investigated and deferred it, since both land on levels (MIM caps on Metal5
with a TopMetal1 via; `res_metal3`..`res_topmetal2` as high as TopMetal2 —
`res_metal1`/`res_metal2` sit on Metal1/Metal2, already inside the stack,
which is why issue #1235 could recognise those two without waiting on the
extension) that were, at the time, above this deck's curated
Metal1/Via1/Metal2 stack — recognising either without a connectivity stack
reaching that far would produce a device whose plates/body connect to
nothing else in the extracted graph. Issue #1243 has since extended
`metals`/`vias` up through TopMetal2 (the shared prerequisite both issues
named), the same order sky130's own `met3`/`met4` MiM caps took (#619
extended the stack, #775 then wired the via) rather than gf180mcu's single
pass (whose stack already reached `Metal4` when its MiM cap was curated).
Issue #1454 has since taken the MIM-capacitor half of that follow-on
(`cap_cmim`/`rfcmim` now recognised, both plates wired into the extended
stack, `top_plate_via`/`top_plate_via_metal` set on the first pass);
`res_metal3`..`res_topmetal2` remain a standalone follow-on against the
already-extended stack, not a blocked one. See
`src/klayout_tools/decks/sg13g2.py`'s "MIM capacitors" docstring section
for the full history.

³ `schottky_nbl1` is likewise an *investigated, declined* gap (issue #1234):
it extracts upstream through the same stock `DeviceExtractorBJT3Transistor`
extractor `BipolarDevice` wires up, but its emitter terminal is a fixed-size
box synthesized from a bounding-box-size-filtered region and its collector
terminal a dynamic per-instance `.covering(...)` derivation — neither
expressible by `BipolarDevice`'s plain layer-intersection fields. (A size
filter now exists as `BipolarDevice.emitter_size`, #2861, but the
collector-derivation and synthesized-emitter gaps remain.) See
`src/klayout_tools/decks/sg13g2.py`'s "Schottky diode (schottky_nbl1) —
investigated, declined" docstring section for the full finding.

⁴ `rfcmim` is recognised (issue #1454) as its **2-terminal**
plate-to-plate core only. Upstream it is a 3-terminal device — a `mim_sub`
substrate terminal tied to the surrounding `ptap` ring, a `wfeed` parameter
read off the drawn feed width, and a full RF lumped network
(`lplate`/`lfeed`/`lskin`/`cox`/`csub`/`rsub`/`rmim`/`rskin` in
`capacitors_mod.lib`'s `.subckt cap_rfcmim`) wrapped around the same
`cmim_core` capacitor. `CapacitorDevice` models two plates and one
capacitance, so the substrate terminal and the parasitic network are a
documented approximation, not silently dropped: the plate-to-plate value
itself is identical in both flavours.

An unrecognised device class extracts as ordinary interconnect, so a design
using one will see it as a short (LVS `device.unmatched`), never as a wrong
device — see `src/klayout_tools/decks/sg13g2.py`'s own docstring for each
gap. Issue #524 (a second, independently hand-written SG13G2 deck to
cross-check this one against) remains open and unmerged.

`klt lvs`'s `"netgen"` engine is the one path that never needed a curated
deck at all (it compares two already-built SPICE netlists, layout-side
extraction supplied separately) — it resolves and can run against a real
SG13G2 install's own `libs.tech/netgen/ihp-sg13g2_setup.tcl` via
`netgen_setup_file()`, gated only by a local `netgen` binary (see
`docs/cli/lvs.md`'s `"netgen"` engine section and
`tests/test_lvs.py::test_netgen_engine_real_binary_against_sg13g2_shaped_install`).

**SG13CMOS5L's generic-engine paths (issue #1399)** were proved first,
ahead of any curated deck, against the PDK's own native decks: `klt drc
--engine klayout` resolves and runs the PDK's own `ihp-sg13cmos5l.drc` via
`drc_deck_file()`, and `klt lvs`'s `"netgen"` engine resolves and runs
against `ihp-sg13cmos5l_setup.tcl` via `netgen_setup_file()`, exactly as
described for SG13G2 immediately above, gated only by the respective
binary. Verifying this uncovered a real gap `drc_deck_file`/`lvs_deck_file`
never hit against sky130/gf180mcu: IHP-Open-PDK nests its native `drc/`/
`lvs/` directories one level deeper than open_pdks does
(`libs.tech/klayout/tech/drc/`/`libs.tech/klayout/tech/lvs/`, not
`libs.tech/klayout/drc/`/`libs.tech/klayout/lvs/` directly) — both
resolvers now fall back to that nested shape when the open_pdks-shaped
directory does not exist, generically, not as an SG13CMOS5L-specific
special case (see [`docs/cli/drc.md`](drc.md)'s "Deck resolution", and
`pdk.drc_deck_file`/`pdk.lvs_deck_file`'s own docstrings). `lvs_deck_file`
also gained a second, distinct fallback for the LVS deck's filename itself:
a real `ihp-sg13cmos5l` install's `sg13cmos5l.lvs` drops the variant's
`ihp-` vendor-prefix segment entirely (unlike sky130/gf180mcu's own
trailing-suite-letter-only fallback), generalized as "also try the variant
name with its leading, hyphen-delimited prefix segment stripped." See
`tests/test_pdk.py`'s SG13CMOS5L flat-layout section and
`tests/test_drc_klayout_engine.py`/`tests/test_lvs.py`'s SG13CMOS5L
real-binary smoke tests for the fixtures this verification produced.

**How far the SG13CMOS5L curated deck goes.** Issue #1408 (`Part of #1398`,
sub-issue #1400) then compiled the first curated `klayout_tools.decks.sg13cmos5l`
module, mirroring SG13G2's own #905 starting point: cmos5l's DRC/LVS rule
scripts are themselves literal symlinks into a sibling `ihp-sg13g2`
checkout for everything this deck currently transcribes (see
`src/klayout_tools/decks/sg13cmos5l.py`'s own docstring for the full
symlink-chain finding and the pinned commits involved), so `klt drc`/`klt
lvs` now also run `sg13cmos5l` through this repo's own curated `Region`/
`DeviceExtractor` primitives, the same as SG13G2. Like SG13G2's own history,
it is a **starter subset**, grown incrementally since #1408 by two
follow-ons (#1415 poly resistors, #1416 the HV MOS flavour):

| Surface | Covered today | Not covered |
|---|---|---|
| DRC geometric rules | one connected Activ→Metal1 stack (`Activ`, `GatPoly`, `Metal1` width/space — 6 rules; no `Cont` yet) | the rest of the DRM (density, antenna, forbidden-pattern, wide-metal refinements, `ThickGateOx`-scoped FEOL variants), and everything above `Metal1` (issue #1417) |
| LVS MOS devices | thin-oxide `sg13_lv_nmos`/`sg13_lv_pmos`, plus (issue #1416) the thick-oxide `sg13_hv_nmos`/`sg13_hv_pmos` flavour scoped to `ThickGateOx` (44/0) | RF MOS (`rfmos_*`) |
| LVS other devices | drawn poly resistors `rsil` (7 Ω/sq), `rppd` (260 Ω/sq) and `rhigh` (1360 Ω/sq), issue #1415 | well/substrate tap layers (issue #1414 — a PMOS body can never reach a supply net without one); metal resistors, diodes, bipolar devices; capacitors are not a gap at all — cmos5l has no MIM/MoM capacitor family (a "forbidden layer" for this process), confirmed against both its own forbidden-layer rule and every layer this deck declares (see the module's "No MIM capacitors" docstring section) |
| Parasitics (`--parasitics`) | nothing curated — every conductor role reports as an uncalibrated gap | all RC coefficients |

An unrecognised device class extracts as ordinary interconnect, exactly as
described for SG13G2 above — see
`src/klayout_tools/decks/sg13cmos5l.py`'s own docstring for the source
citations behind each covered rule/device and each declined/deferred gap.

**`klt pdk cells` is also not yet SG13G2-aware**, for a narrower reason: it
only reports `libs_ref` entries whose name contains `_fd_sc_` (the
open_pdks-family "foundry digital, standard cell" naming convention — see
"Which libraries are reported" below), and SG13G2's standard-cell library is
named `sg13g2_stdcell`, which does not match. `find`/`list`/`env` (this
issue's scope) are unaffected — the marker only gates `cells`'s own scan.

## `klt pdk find`

Resolves one install/variant.

```json
{
  "schema_version": 1,
  "root": "/usr/share/pdk",
  "variant": "sky130A",
  "version": "open_pdks 0fe599b; sky130 41c0908",
  "commit": null,
  "install": null,
  "store_layout": "flat",
  "resolved_via": "PDK_ROOT environment variable",
  "assets": {
    "ngspice": "/usr/share/pdk/sky130A/libs.tech/ngspice",
    "xschem": "/usr/share/pdk/sky130A/libs.tech/xschem",
    "klayout": "/usr/share/pdk/sky130A/libs.tech/klayout",
    "magic": "/usr/share/pdk/sky130A/libs.tech/magic",
    "netgen": "/usr/share/pdk/sky130A/libs.tech/netgen",
    "libs_ref": "/usr/share/pdk/sky130A/libs.ref"
  },
  "broken_symlinks": [],
  "has_pcell_library": true,
  "pcell_shim": "not_required",
  "ambiguous_roots": [],
  "alternative_variants": []
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `root` | string | Absolute install root. |
| `variant` | string | Resolved variant name. |
| `version` | string \| null | Version stamp from `SOURCES`, or `null`. |
| `commit` | string \| null | Additive (issue #3786): 40-hex upstream commit from `.fetched-commit` (written by `scripts/fetch-*.sh`), or `null`. |
| `resolved_via` | string | Which resolution step matched (see table above). |
| `layout` | string | Additive (issue #3782): the tree shape that matched — `open_pdks`, `asap7`, or `descriptor` (a `klt-pdk.json` was present). This is the *asset* layout; where the tree was placed is `store_layout`. |
| `install` | object \| null | Additive (issue #8007): what the nearest `.pdk-store.json` records about the install — `{sha256, version, via, synced}` — or `null` when there is no usable marker evidence. See "Install provenance" below. |
| `store_layout` | string \| null | Additive (issue #8007): the layout the tree was found in — `manager_family`, `legacy_manager` or `flat` — or `null` when it cannot be established. See "Install provenance" below. |
| `assets` | object | Tool area → absolute directory. |
| `broken_symlinks` | array | Dangling symlinks found under any resolved `assets` directory (issue #1406). `[]` when the install is clean. |
| `has_pcell_library` | boolean | The variant ships at least one Python package under `libs.tech/klayout/python/` (issue #1535) — the PDK's own KLayout PCell library. See below. |
| `pcell_shim` | string | Additive (issue #4236): `present`, `missing` or `not_required` — whether the vendored compat shim a shipped PyCell package imports (ihp-sg13g2's `pycell4klayout-api`) is on disk. `missing` means the package exists but cannot load. See below. |
| `ambiguous_roots` | array | Later candidate roots in the search order that **also** hold a variant of the resolved name (issue #2564) — `[{"root", "resolved_via"}]`, in search order, one entry per distinct install (identified by its variant directory itself, issues #10153 and #10161). `[]` for the common single-install case, and always `[]` when `--pdk-root` pinned the root (the search is disabled). See below. |
| `alternative_variants` | array | Additive (issue #3814): sorted names of the *other* variants in the chosen root when no variant was selected (no `--pdk`, no `$PDK`) and the first variant was taken as the default. `[]` when a variant was pinned or the root holds only one. See below. |
| `compatibility` | object | Additive (issue #2759): whether the install's version identity matches the one a klt technology package declares. See "Package compatibility" below. |
| `portable_paths` | boolean | Present only under `--portable-paths` (issue #11261), always `true`: the paths above were rewritten to the committable forms below. See "Committable paths". |

### Committable paths (`--portable-paths`, issue #11261)

By default the report names the producing host's directories: `root`, every
`assets.*` entry and each `broken_symlinks[].path` are absolute, so a report
saved as the PDK stamp of an evidence bundle fails `klt env-provenance
lint-envelope` (exit `3`) and cannot be committed as it stands. The
opt-in `--portable-paths` — the flag `klt drc`, `klt lvs` and `klt
place-and-route` already honour — rewrites the returned report only:

```bash
$ klt pdk find --pdk sky130A --portable-paths --format json > pdk-stamp.json
$ klt env-provenance lint-envelope pdk-stamp.json && echo committable
```

```json
{
  "root": "$PDK_ROOT",
  "variant": "sky130A",
  "resolved_via": "search root: ~/.ciel",
  "assets": {
    "ngspice": "$PDK_ROOT/sky130A/libs.tech/ngspice",
    "magic": null,
    "...": "..."
  },
  "broken_symlinks": [
    {"asset": "xschem", "path": "$PDK_ROOT/sky130A/libs.tech/xschem/sg13_hv_pmos.sym"}
  ],
  "ambiguous_roots": [
    {"root": "~/.volare", "resolved_via": "search root: ~/.volare"}
  ],
  "portable_paths": true
}
```

| Field | Portable form |
| ----- | ------------- |
| `root` | `$PDK_ROOT` |
| `assets.*` | `$PDK_ROOT/<relative>` for targets inside the store, `~/...` for external targets under `$HOME`, and `null` for other external or missing assets |
| `broken_symlinks[].path` | The dangling link's own location, using the same rules for its containing directory |
| `ambiguous_roots[].root` | `~/...` under `$HOME`, else `null`: another install's root, which `$PDK_ROOT` does not place; its `resolved_via` still names the search step |
| `resolved_via` (top level and per `ambiguous_roots[]` entry) | Unchanged, unless its search root is spelled as an absolute path: then `~/...` under `$HOME`, else the step alone (`search root`) |

On a `ciel` store, `<root>/sky130A` links into
`<root>/ciel/sky130/versions/<rev>/sky130A`. Both directories are inside
the store, so `assets.ngspice` keeps the short spelling
`$PDK_ROOT/sky130A/libs.tech/ngspice`. If `libs.tech/xschem` links to
`$HOME/shared/xschem` outside the store, `assets.xschem` reads
`~/shared/xschem`. A target outside both the store and home gives `null`.

Nothing else changes: the identity fields (`variant`, `version`, `commit`,
`install`, `store_layout`, `compatibility`, `version_expectation`) are
carried as is, `schema_version` stays `1`, exit codes and `--expect-version`
behave the same, and `--format text` prints the same portable values (a
`null` shadowed root as `-`). The report gains `portable_paths: true` and
passes `klt env-provenance lint-envelope` with an empty allow-list.

**Expanding `$PDK_ROOT`.** A reader expands each token against the root they
resolve the same variant to: `$PDK_ROOT` when set, else the install `klt pdk
find` resolves for the variant the token's path names. That is
`klayout_tools._report_verify.resolve_committed_path`, the rule `klt drc
--check` / `klt lvs --check` apply to their own tokens; a reader who already
holds the root only needs
`klayout_tools.pdk_root_token.expand_pdk_root_token(value, root)`. On the
shell, `eval "$(klt pdk env --pdk sky130A)"` exports the absolute `PDK_ROOT`
of the same install, and `$PDK_ROOT/<relative>` is then the asset's
directory.

**`klt pdk env` keeps absolute paths.** It exists for `eval`, so its two
`export` lines and its JSON payload are always the expanded host paths and it
takes no `--portable-paths`. `pdk list`, `pdk check` and the other `pdk`
subcommands are unchanged too.

### Package compatibility (`compatibility`, issue #2759)

```json
"compatibility": {
  "status": "mismatch",
  "package": "lambdapdk-asap7",
  "variant": "asap7",
  "expected": {"namespace": "lambdapdk-release", "value": "0.2.17"},
  "installed": {"namespace": "lambdapdk-release", "value": "0.2.16"},
  "source": "scripts/fetch-pdks.sh LAMBDAPDK_VERSION",
  "installed_source": ".fetched-version"
}
```

`status` is one of `match`, `mismatch`, `unknown` (the installed identity is
missing/empty/unreadable, or lives in a different namespace than the pin) and
`not_declared` (no verified pin exists for this variant — `expected` and
`installed` are `null`). Only identities in the **same namespace** are
compared; an open_pdks `SOURCES` stamp is never compared with a lambdapdk
release tag. Paths are not embedded; `source`/`installed_source` are labels.

Declared pins today:

- `lambdapdk-asap7`, expecting lambdapdk release `0.2.17` (the tag
  `scripts/fetch-pdks.sh` fetches), read from a `.fetched-version` file in the
  variant directory or up to two parent directories. **That is a
  wrapper-release identity, not an upstream ASAP7 revision.**
- `open_pdks-sky130` (`sky130A`) and `open_pdks-gf180mcu` (`gf180mcuD`)
  (issue #3427, epic #3420), expecting the `SOURCES` stamp
  `open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` — the single line a
  `ciel`-installed tree carries. A `volare` tree at the older `c6d73a3` build
  reports `mismatch`; a variant with no `SOURCES` file reports `unknown`. A
  short commit hash (7+ hex) in the stamp matches by prefix, and the
  `open_pdks <hash>` segment is found inside a multi-line stamp.

The pin's single source of truth is `pdks.families.*.open_pdks_commit` in
`docker/eda-sim/pdk-versions.json`. That manifest is not shipped in the wheel,
so `klayout_tools.pdk_compat.OPEN_PDKS_PIN` mirrors it and
`tests/test_pdk_compat_open_pdks.py` fails if the two diverge. A `mismatch` is
also recorded in the `provenance.pdk` block (`compatibility`, see
`docs/json-contract.md`). IHP has no verified pin and reports `not_declared`;
no pins are invented.

**Warning policy: warning-only.** `mismatch` and `unknown` appear in the JSON
and as a `compatibility:` line plus a stderr warning in `find`/`check` text
output; they never change discovery success or exit codes, and `pdk env`
output is unchanged. The comparison lives in
`klayout_tools.pdk_compat` (`check_compatibility`, `compare_identities`) for
later consumers that want to enforce.

### Asserting a pin (`--expect-version`, issue #3810)

`compatibility` only compares against the pins klt itself declares and never
changes an exit code. A downstream repo pinning its own open_pdks commit can
instead assert it on `find` and `check`:

```bash
klt pdk check --pdk sky130A --expect-version f6eeac7 --format json || exit 1
```

`--expect-version` takes an open_pdks commit (a bare hex SHA of 7+ chars,
matched by prefix, or an `open_pdks <sha>` stamp) compared with the installed
`SOURCES` stamp, or any other string compared exactly with a lambdapdk
`.fetched-version` marker. Identities in different namespaces (a SHA against a
lambdapdk tree) are `unknown`. With the flag, `--format json` adds an additive
`version_expectation` object (absent otherwise; no paths, no `schema_version`
change):

```json
"version_expectation": {
  "status": "mismatch",
  "expected": "c6d73a3",
  "installed": "open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
}
```

`status` is `match`, `mismatch` or `unknown` (the installed identity is
unreadable or in another namespace; `installed` is `null` when unreadable).
**Fail closed:** on `mismatch` or `unknown` the normal payload is still
emitted, one stderr line names both revisions, and the verb exits `6`. If
`check` also finds dangling symlinks, the lower code `4` wins. Without the
flag nothing changes.

A third identity namespace serves object-store installs (issue #5624). An
install provisioned from a bundle carries no `SOURCES`; its identity is the
string `version` (an upstream commit SHA) of the nearest `.pdk-store.json` --
accepted at the variant root or one level above the real variant dir, nearest
wins (see "Version stamp (`version`)" above). The installed identity is
resolved in this order: `SOURCES`, then `.fetched-version`, then the store
stamp, so an install carrying a real `SOURCES` stamp behaves exactly as
before. A bare hex pin against a store install names the store's commit (both
are SHAs), so it resolves into the store namespace and matches by the same
7+ hex prefix rule — `--expect-version <sha>` works on precisely the installs
a fleet provisions. An explicit `open_pdks <sha>` stamp against a store
install stays `unknown` (different namespaces, by design), and a store
install against a lambdapdk `.fetched-version` string is compared exactly in
the store namespace.

### Asserting a bundle (`--expect-bundle-sha256`, issue #5624)

`check` (not `find`) additionally accepts a content-integrity pin:

```bash
klt pdk check --pdk sky130A --expect-bundle-sha256 64-hex-digest || exit 1
```

The nearest `.pdk-store.json` records the provisioned bundle’s SHA-256 digest
in its `sha256` field. The field must contain exactly 64 ASCII hexadecimal
digits. Comparison with the supplied pin is case-sensitive. With the flag,
JSON output includes a `bundle_expectation` object with the same fields as
`version_expectation`, and text output includes a `bundle_expectation:` line.
A match exits `0`. A mismatch or an absent, unreadable, or malformed digest
exits `6`, with one stderr line per failed expectation. An unusable recorded
digest yields `status: "unknown"` and `installed: null`. Both expectation
flags may be given together. Dangling symlinks take precedence with exit `4`.

**Limitation — the stamp is trusted, the tree is not rehashed.** This
compares the install's *recorded* bundle hash, so it detects "provisioned
from a bundle other than the one my pin names" — the mis-bundling failure
this issue was filed over. It cannot detect in-place edits to already-
unpacked files: an unpacked tree cannot be hashed back to its tar bytes
reproducibly, so recorded-stamp comparison is the honest ceiling for a local
check. It also cannot detect upstream relative symlinks that were
*materialized* into regular files during bundling — that would need to know
which paths upstream holds as symlinks at the declared revision, which no
local signal provides. A faithful bundle and a symlink-materialized one are
different bundles with different hashes, so pinning the hash of the bundle
you verified is what makes this leg bite.

### Several installs of one variant (`ambiguous_roots`, issue #2564)

A host that has followed the tooling's own migration ordinarily carries
**both** a `volare`-managed (`~/.volare`) and a `ciel`-managed (`~/.ciel`)
install of the same variant — two different `open_pdks` builds under one
name. Resolution is unchanged and remains strict first-match-wins (`~/.ciel`
is checked first), but the fact that the choice was ambiguous is no longer
discarded:

```json
"ambiguous_roots": [
  { "root": "/home/u/.volare", "resolved_via": "search root: ~/.volare" }
]
```

This matters because the failure it exposes is silent and produces a
*plausible* result: a caller that verified `~/.volare` against a pinned
`open_pdks` commit, then ran a verb that resolved `~/.ciel`, gets a record
naming the pin with a simulation behind it that read a different build. The
only prior trace was `resolved_via`, which nobody had reason to suspect.

- Only candidates **after** the winner are probed. The resolution loop
  returns at the first root holding the effective variant, so an earlier
  candidate either held nothing at all or did not hold that name.
- A second install counts only when it holds the **resolved variant's own
  name**. A sibling `sky130B` next to the chosen `sky130A` is an unrelated
  PDK, not a competing build.
- Installs are identified by **their variant directory itself** (its device and
  inode, `os.stat`), never by a path string. A `$PDK_ROOT` naming the very
  store directory the search would have reached anyway is one install found
  twice, not two conflicting ones — and so is a `$PDK_ROOT` naming the
  symlink-resolved directory a PDK manager's `<root>/<variant>` link points
  at (`<root>/<family>/versions/<rev>`), the spelling a client that resolves
  symlinks before pinning passes
  ([#10153](https://github.com/2AMLogic/klayout-tools/issues/10153)), or one
  that differs from a search root only in letter case on a case-insensitive
  filesystem such as macOS's default, where the two spellings are the same
  directory
  ([#10161](https://github.com/2AMLogic/klayout-tools/issues/10161)). A
  genuinely separate install is still reported — once, under the first root
  that reaches it, even when later roots alias it or its version stamp equals
  the chosen install's. A copied tree is separate: identity is the
  directory's own inode, never its contents.
- **The remedy is to pin the root** — `--pdk-root` (or a request-level
  `models.pdk_root` for [`klt sim`](sim.md)), which disables the search
  entirely and is therefore always unambiguous. `$PDK_ROOT` narrows the
  search to one first candidate but does not disable it, so it still reports
  any other install it skipped.

Callers that surface this to a human render it via
`klayout_tools.pdk.ambiguity_warning(report)` — a pure formatter returning a
one-line warning (naming the root read, every root skipped, and the remedy) or
`None` when unambiguous. A root under the user's home directory is shown as
`~` — the form the `resolved_via` labels already use — so the line never
names the user who ran it; a root elsewhere stays absolute
([#8975](https://github.com/2AMLogic/klayout-tools/issues/8975)). `klt sim`
prints it to stderr; see [`sim.md`](sim.md)'s "Model library resolution".

The trailing remedy sentence defaults to `pdk.AMBIGUITY_REMEDY` ("pin the root
explicitly (--pdk-root, or a request's models.pdk_root)…"). A caller whose
backend refuses those pins passes its own with the keyword-only
`remedy=` argument
([#5449](https://github.com/2AMLogic/klayout-tools/issues/5449)); the
chosen/skipped-root half of the line is identical either way. `klt sim
--backend batch` is the only caller that does so today.

### Silent default among several variants (`alternative_variants`, issue #3814)

With no `--pdk` and no `$PDK`, `find` takes the first variant in sorted order.
A root holding `gf180mcuA`–`gf180mcuD` therefore resolves to `gf180mcuA` — the
choice itself is unchanged, but it is no longer silent:

```json
"alternative_variants": ["gf180mcuB", "gf180mcuC", "gf180mcuD"]
```

The field is `[]` whenever the variant was explicitly selected (`--pdk` /
`$PDK`) or the root holds a single variant. In text mode `klt pdk find`
prints a one-line warning to stderr (rendered by
`klayout_tools.pdk.alternative_variants_warning(report)`) only when the field
is non-empty; the exit code stays `0`. The remedy is to set `$PDK` or pass
`--pdk`.

### Install provenance (`install`, `store_layout`, issue #8007)

Two additive fields on `klt pdk find` — and on `provenance.pdk`, see
[`docs/json-contract.md`](../json-contract.md) — say what placed a resolved
tree and where it sits. Both are read from the tree, never inferred: `~/.ciel`
is a search root, not evidence that a version manager ran there, and a tool
found on `PATH` says nothing about what placed a tree.

- `install` is what the nearest `.pdk-store.json` records:
  `{sha256, version, via, synced}`. The marker is looked for at the variant
  root first and then one level above the real (symlink-resolved) variant
  directory, and only the nearer one is read: a present-but-unusable marker is
  not skipped in favour of a farther one. `sha256` is the recorded bundle
  digest (exactly 64 hex digits, case preserved) and `version` the marker's
  own version string; the top-level `version` is unchanged and a present
  `SOURCES` file still supplies it. A fact the marker does not carry as a
  non-empty string is `null`. `install` itself is `null` when there is no
  usable evidence — no marker, or one that is unreadable, oversized,
  malformed, not an object, or names none of the four — so an install without
  a marker reports its placing tool as unknown rather than implying one.
- `store_layout` is the layout the tree was found in. It follows an enabled
  symlink and measures the resolved tree from the first of the conventional
  stores (`~/.ciel`, `~/.volare`) and the searched root that holds it in a
  version-manager shape:

  | Value | Shape |
  | ----- | ----- |
  | `manager_family` | `<root>/<manager>/<family>/versions/<commit>/<variant>` |
  | `legacy_manager` | `<root>/<family>/versions/<commit>/<variant>` |
  | `flat` | no version-manager shape: the root itself, a real `root/<variant>` directory, or a link to a plain directory |

  A store is asked before the searched root because that is where a manager's
  layout is defined: `$PDK_ROOT` often holds only the enabled links, or sits
  inside the store. If the tree sits in a `versions/<commit>/` directory and
  neither root identifies the manager layout, the value is `null`. This can
  happen when the search starts at a custom store's revision directory.

`resolved_via` (JSON) / `source` (`provenance.pdk`) stays the search step and
`layout` the asset layout; neither changes. Text output prints a
`store_layout:` line and an `install:` block after `resolved_via:` —
`install: none (no usable .pdk-store.json: placing tool unknown)` without
evidence — with `null` facts and an unknown layout shown as `-`.

For `klt sim --backend batch` the worker reports its own evidence in
`environment.remote.worker_environment.pdk` (see
[`sim.md`](sim.md) "Worker-observed environment"), so two hosts at one
revision can show their respective recorded bundles.

### PCell libraries (`has_pcell_library`, issue #1535)

`has_pcell_library` is `true` when the resolved variant ships at least one
importable Python package under `assets["klayout"]/python/` — the directory a
PDK stages its own KLayout PyCell (Python PCell) library in, and the one its
own KLayout autoload macro puts on `sys.path`. Verified against three real
installs: sky130A (`python/cells`, `python/import_netlist`) and ihp-sg13g2
(`python/sg13g2_native_pcell_lib`, `python/sg13g2_pycell_lib`, …) are `true`;
gf180mcuD, which ships no `python/` at all, is `false`.

It reports only that a *package is present on disk*, never that it can be
imported here — a PDK's PyCell package routinely needs a third-party module
klt has no dependency on (sky130A's `cells` needs `gdsfactory`; ihp-sg13g2's
chain reaches `cni`). Use [`klt gen --list-pdk-pcells`](gen.md#pdk-shipped-pcells---list-pdk-pcells----pdk-pcell)
to find out which packages actually load and what cells/parameters they
expose, and `klt gen --pdk-pcell <library>/<cell>` to instantiate one.

#### `pcell_shim` (issue #4236)

`pcell_shim` is a cheap filesystem check (no imports) that tells a repo whether
the PDK's PyCell packages are usable before it tries to load them. It is
`not_required` when no shipped package needs a vendored compat shim (sky130A,
gf180mcuD), `present` when each required shim directory has content, and
`missing` when one is absent or empty. It covers `sg13g2_pycell_lib` and
`sg13cmos5l_pycell_lib`; the latter reaches the shim through a symlink into the
sibling `ihp-sg13g2` tree (issue #11790). The ihp-sg13g2 release tarball omits git
submodules, so a `fetched:<version>` install reports `missing` for
`sg13g2_pycell_lib` (its `pycell4klayout-api` shim): `has_pcell_library` is
`true` but the package cannot load. The `reason` `klt gen --list-pdk-pcells` /
`klt pdk pcell-check` print then names the source to populate it from
(<https://github.com/IHP-GmbH/pycell4klayout-api>, at the revision the PDK
release pins). The text output of `klt pdk find` prints a `pcell_shim: missing`
line in that state.

**`assets` keys are always present.** Each of `ngspice`, `xschem`, `klayout`,
`magic`, `netgen` (under `libs.tech/`) and `libs_ref` (`libs.ref/`) maps to its
absolute directory when that directory exists on disk, or `null` when the
install does not ship it. Consumers should ignore keys they don't need and
tolerate additional keys added in future (additive) versions.

### Dangling symlinks (`broken_symlinks`, issue #1406)

Some upstream PDKs ship parts of their device library as **symlinks that
assume a sibling checkout**, not real files. IHP-Open-PDK's
`ihp-sg13cmos5l` is the reported case: its own `README.md` documents the
intended install shape as a *combined* checkout,
`IHP-Open-PDK/{ihp-sg13g2,ihp-sg13cmos5l}` cloned side by side, and most of
`libs.tech/xschem/sg13cmos5l_pr/*.sym` (every MOS device, the PNP, every
resistor — only the two MoM-cap symbols are real files) is a *relative*
symlink into a sibling `ihp-sg13g2` checkout. A standalone
`ihp-sg13cmos5l` clone (or a resolver that only ever fetches that one PDK
directory) does not provide that sibling, so those symlinks never resolve —
`xschem` fails to open them entirely, not merely to the wrong target. The
corresponding `libs.tech/ngspice/models/*.lib` files follow the same
pattern.

The failure is **silent-until-use**: `ls` shows every expected filename (the
install "looks complete"), and nothing in `find`/`list`/`env`'s own resolved
paths distinguishes a dangling symlink from a real file — the break only
surfaces when a downstream tool actually tries to open one.

`find_pdk()` (and therefore `klt pdk find`/`env`, which share its payload)
now walks every resolved `assets` directory and reports every dangling
symlink it finds as `broken_symlinks`:

```json
"broken_symlinks": [
  {
    "asset": "xschem",
    "path": "/pdk/ihp-sg13cmos5l/libs.tech/xschem/sg13cmos5l_pr/sg13_hv_pmos.sym"
  }
]
```

Each entry names the `assets` key the dangling link was found under and its
absolute path. Only genuinely **unresolvable** links are reported — a
relative symlink that *does* resolve (e.g. open_pdks' own generic
`setup.tcl` → `<variant>_setup.tcl` symlink alongside a netgen setup script,
see `netgen_setup_file` below) is normal and intentional, not flagged.
`find`/`env` still resolve and report the install even when
`broken_symlinks` is non-empty (the install *is* found, and most of it may
still work) — use `klt pdk check` (below) when you need a hard CI gate on
this condition instead of just visibility.

### Resolving the netgen LVS setup **file** (library API, issue #343)

`assets["netgen"]` (above) resolves the containing directory only. A caller
that wants to hand a netgen setup script to `klt lvs`'s `"netgen"` engine
(`options.netgen_setup` — see [`docs/cli/lvs.md`](lvs.md)) needs the specific
**filename** inside it, which `klayout_tools.pdk.netgen_setup_file(variant=,
root=)` resolves (library-only, no dedicated `klt pdk` subcommand): it
prefers the variant-named file open_pdks stages (`<variant>_setup.tcl`, e.g.
`sky130A_setup.tcl`), falling back to the generic `setup.tcl` symlink
open_pdks also creates alongside it, and returns `None` when the variant
ships no netgen asset directory, or that directory has neither file.

```python
from klayout_tools import pdk

setup = pdk.netgen_setup_file(variant="sky130A")  # -> ".../netgen/sky130A_setup.tcl"
```

## `klt pdk list`

Enumerates every install and variant across the full search order. An empty
result is **success (exit 0)**, not an error.

```json
{
  "schema_version": 1,
  "installs": [
    {
      "root": "/usr/share/pdk",
      "resolved_via": "PDK_ROOT environment variable",
      "variants": [
        { "name": "sky130A", "version": "open_pdks 0fe599b", "has_pcell_library": true, "pcell_shim": "not_required" },
        { "name": "sky130B", "version": null, "has_pcell_library": true, "pcell_shim": "not_required" }
      ]
    }
  ]
}
```

`has_pcell_library` carries the same meaning as
[`klt pdk find`'s own field](#pcell-libraries-has_pcell_library-issue-1535).

## `klt pdk env`

Emits the resolved install as shell `export` lines so an interactive simulator
or schematic-editor session provably uses the same install the automated
tooling picked:

```bash
eval "$(klt pdk env)"
eval "$(klt pdk env --pdk sky130B)"
```

```
$ klt pdk env
export PDK_ROOT=/usr/share/pdk
export PDK=sky130A
```

### `env` output stability (design decision)

The project's JSON contract says text renderings are unstable — but
`eval "$(klt pdk env)"` needs a stable text form. **Decision: the JSON payload
stays authoritative (`klt pdk env --format json` emits the same object as
`klt pdk find`), and the default text output of `env` is a documented,
frozen exception** to the "text is unstable" rule. Specifically:

- Exactly two lines, in this order: `export PDK_ROOT=<root>` then
  `export PDK=<variant>`.
- Values are shell-quoted (`shlex.quote`), so a root containing spaces
  round-trips safely through `eval`.
- These two `export` lines are a stable contract; scripts may rely on them.
  Any *additional* exports would be added below, never inserted between or
  ahead of these two.

Use `--format json` when you want the full asset map for scripting; use the
default text form only for `eval`.

`env` takes no `--portable-paths`: both of its forms carry the expanded host
paths on purpose, since a shell cannot `eval` `$PDK_ROOT`. For a committable
report of the same install, run
[`klt pdk find --portable-paths`](#committable-paths---portable-paths-issue-11261).

## `klt pdk check`

Resolves one install/variant (the same paths `find` emits, see
`broken_symlinks` above) and additionally **exits non-zero when any of its
asset directories contain a dangling symlink** — the scriptable CI gate
`find`/`env` deliberately don't provide (they still resolve and report an
install with dangling symlinks, since the install *is* found and most of it
may still work).

```
$ klt pdk check --pdk-root ~/ihp-sg13cmos5l
root: /home/user/ihp-sg13cmos5l
variant: ihp-sg13cmos5l
broken_symlinks: 13
  [ngspice] /home/user/ihp-sg13cmos5l/libs.tech/ngspice/models/sg13_hv_pmos.lib
  [xschem] /home/user/ihp-sg13cmos5l/libs.tech/xschem/sg13cmos5l_pr/sg13_hv_pmos.sym
  ...

$ echo $?
4
```

```json
{
  "schema_version": 1,
  "root": "/home/user/ihp-sg13cmos5l",
  "variant": "ihp-sg13cmos5l",
  "version": null,
  "resolved_via": "--pdk-root flag",
  "assets": { "...": "..." },
  "broken_symlinks": [
    { "asset": "xschem", "path": ".../sg13cmos5l_pr/sg13_hv_pmos.sym" }
  ]
}
```

`--format json` emits the exact same payload `find` does (`check` adds no new
fields — it only changes the exit-code contract). A clean install prints
`broken_symlinks: none` in text form and exits `0`.

## `klt pdk osdi`

Verify the ngspice OSDI libraries declared by the resolved install's
`libs.tech/ngspice/.spiceinit`. The verifier reads its static `osdi` and
`pre_osdi` lines in declaration order. It resolves `$PDK_ROOT/$PDK` against
the variant selected by `klt pdk find`, including a flat install. It hashes
each declared file, so a deleted model remains visible. A PDK without OSDI
requirements returns an empty set. An SG13G2 install needs a readable setup
with declarations.

```sh
klt pdk osdi --pdk ihp-sg13g2 --format json
klt pdk osdi --pdk ihp-sg13g2 --expect sim/osdi-pins.json --load-probe --format json
```

The following fields describe the host running this command:

| Field | Meaning |
|---|---|
| `identity.variant` | Resolved PDK variant. |
| `identity.models[]` | One row per declared library with `name`, portable `path` and `scope`, `present`, and the SHA-256 hex digest of its bytes. External files have `path: null`; missing files have `present: false` and `sha256: null`. |
| `expectation` | With `--expect`, differences in `missing_from_pins`, `extra_pins`, and `digest_mismatches`. All three arrays are empty on a match. Otherwise this field is null when no pins were requested. |
| `load_probe` | With `--load-probe` and a nonempty set, the resolved ngspice's `engine_version`, `engine_build.binary_sha256` (with `binary_kind` and, for a launcher script, `launcher_target` / `launcher_target_sha256`, as `klt sim` reports them -- "Which file `binary_sha256` covers" in [sim.md](sim.md)), and per-model `name`, `loaded`, new registered `devices` and failure `reason`. Otherwise null. |

Digest-only verification works without ngspice. The optional probe starts
ngspice with `-n -b` in a fresh directory and home. It compares each
one-model `pre_osdi` and `devhelp` run against a no-model baseline.
A zero simulator exit with a loader error or no newly registered device
fails verification.

**Migrate a chip preflight.** Keep `build-osdi.sh` as the explicit build
recipe. Once the chip's pinned KLT includes this command, replace its
`build-osdi.sh --check` invocation with the second command above and
capture the resulting `identity` block. A prebuilt install needs no build
manifest. To create a pin file, review a trusted installation's digests and
export the complete basename-to-digest map:

```sh
klt pdk osdi --pdk ihp-sg13g2 --format json > approved-models.json
jq '.identity.models | map({(.name): .sha256}) | add // {}' approved-models.json > sim/osdi-pins.json
```

Compare pins for the target platform since compiled model bytes can differ.
A successful check exits 0. Failures exit nonzero and place a JSON error on
stderr. `osdi_model_missing` retains the incomplete identity,
`osdi_pin_mismatch` includes the differing names, and `osdi_load_failed`
includes per-model probe results. `osdi_setup_unreadable`,
`osdi_model_unreadable`, and `osdi_invalid_expectation` identify unreadable
declarations, unreadable model bytes and malformed pins respectively.
For evidence from the host that actually ran a simulation, see
[simulation OSDI provenance](sim.md#local-osdi-preflight-and-runner-evidence).

## `klt pdk asap7-models`

Fetch the pinned ASAP7 RVT/TT behavioural Verilog cell models and print a
descriptor root for gate-level simulation (issue #8772). The five models
(`AO`, `INVBUF`, `OA`, `SEQ`, `SIMPLE`) are downloaded from the standard-cell
repository revision klt pins, every file is checked against the SHA-256 klt
ships for it, and a root is published only when all five match.

```sh
klt pdk asap7-models [--cache-dir <dir>] [--from <url>] [--format text|json]
```

The root lands under the klt cache root — `$KLT_CACHE_DIR` when set, else
`${XDG_CACHE_HOME:-~/.cache}/klt` — at
`pdk-models/asap7sc7p5t_rvt-tt-<standard-cell commit[:12]>`:

```
<root>/
  klt-pdk.json             # views.asap7sc7p5t_rvt.verilog, in compile order
  klt-pdk-sources.json     # pinned revisions, input and output digests
  libs/asap7sc7p5t_rvt/verilog/asap7sc7p5t_{AO,INVBUF,OA,SEQ,SIMPLE}_RVT_TT_*.v
```

That is the `views.asap7sc7p5t_rvt.verilog` layout and order
[the ASAP7 assembler](#assembling-an-asap7-root) publishes, without its
Liberty and physical views: this root is the simulation models only. Unlike
the assembler, which records whatever bytes an initialized checkout holds,
this command checks the bytes against a pin. `klt functional-verification`
consumes the root through the unchanged
[`request.pdk` descriptor route](functional-verification.md#gate-level-cell-models-requestpdk):

```json
{"variant": "asap7", "root": "<root>", "cell_library": "asap7sc7p5t_rvt"}
```

```json
{
  "schema_version": 1,
  "root": "/home/u/.cache/klt/pdk-models/asap7sc7p5t_rvt-tt-f970bd3c3292",
  "variant": "asap7",
  "cell_library": "asap7sc7p5t_rvt",
  "revision": "f970bd3c3292b79ae4d022a3ec80533534614066",
  "asap7_commit": "d24f8b857ff74cf5b21ab18a7e1b11a3954c449b",
  "cached": 4,
  "fetched": 1,
  "models": [
    {
      "path": "libs/asap7sc7p5t_rvt/verilog/asap7sc7p5t_AO_RVT_TT_201020.v",
      "sha256": "fdaceb42503410b3d329b54443c4957bc4a6cafb2f84743c53a10c2055e87515",
      "status": "cached"
    },
    "… four more rows …"
  ],
  "pdk": {
    "variant": "asap7",
    "root": "/home/u/.cache/klt/pdk-models/asap7sc7p5t_rvt-tt-f970bd3c3292",
    "cell_library": "asap7sc7p5t_rvt"
  }
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `root` | string | Absolute path of the published root — the `request.pdk.root` value. |
| `variant` | string | The descriptor's `variant`: `asap7`. |
| `cell_library` | string | The one library the descriptor maps: `asap7sc7p5t_rvt`. |
| `revision` | string | The pinned standard-cell repository commit the models are fetched from. |
| `asap7_commit` | string | The ASAP7 superproject commit that selects `revision` — where the pin was derived from, not something this command checks. |
| `cached` | integer | Models taken from the existing root because their bytes still matched. |
| `fetched` | integer | Models downloaded this run and matched. |
| `models` | array | The five models in compile order. `path` is root-relative, exactly as `klt-pdk.json` lists it; `sha256` is the pin the bytes were checked against; `status` is `cached` or `fetched`. |
| `pdk` | object | The `request.pdk` block to paste into a request: `{variant, root, cell_library}`. |

**Bytes are checked on acquisition and on every reuse.** Each run re-hashes
the five cached models, the descriptor (`klt-pdk.json`), and the provenance
sidecar (`klt-pdk-sources.json`). When several processes share an empty
cache, one process downloads and publishes the models. The others reuse that root.
The command fetches any missing or changed model again and stages the
complete set beside the root. It publishes the root after every file
matches its pin. A verified root can be reused offline. If a model cannot
be restored, the command exits `1` and names the file in `error.file`.

**A transient fetch failure is retried within the same run** (issue #11414).
Each model is fetched on its own, and when the failure is one the upstream
may recover from -- `HTTP 429`, any `HTTP 5xx`, a connection that was reset,
refused or timed out, or closed before the response was complete
(`RemoteDisconnected`, or `IncompleteRead`, which includes a body shorter than
its `Content-Length`) -- only that model is fetched again,
after a wait of 1, 2, 4 and 8 seconds: at most five attempts per model, and
no wait after the last. Any other failure ends the run at the first attempt
without a wait: another `HTTP 4xx`, a missing `file://` file, a response
over 8 MiB, or bytes that do not match the pin. When the attempts run out the
command exits `1` with `asap7_model_fetch_failed` describing the final
attempt, and nothing is published: a cold cache stays empty and a damaged
one is left as found. A model verified earlier in a failed run is not kept
for the next one, which fetches it again.

| `error.code` | Meaning |
| --- | --- |
| `asap7_model_fetch_failed` | A model could not be downloaded, after the retries a transient failure gets. `error.reason` is a path-free cause of the final attempt: `HTTP 404`, `HTTP 503`, `ECONNREFUSED`, `TimeoutError`, `ENOENT` or `too_large`. |
| `asap7_models_cache_error` | The model cache could not be written. `error.reason` carries the filesystem error, such as `EACCES` or `ENOTDIR`. |
| `asap7_model_digest_mismatch` | The downloaded bytes are not the pinned model; `error.expected` and `error.actual` carry both digests. |
| `asap7_models_bad_source` | `--from` is not an `https://`, `http://` or `file://` URL base — a usage error, exit `2`. |

`--from` fetches `<url>/<model file>` from a mirror, or from a local
`file://` directory holding the `Verilog/` files, instead of the pinned
upstream. The expected digests never change with it: a mirror serving other
bytes is rejected exactly as a corrupted cache is. `--cache-dir` publishes
somewhere other than the klt cache root. Both are exposed for tests and
air-gapped mirrors; a consumer needs neither.

The pins — the five names, their digests, and the revisions they were taken
at — live in `src/klayout_tools/pdk_asap7_models.py` and ship inside the
installed package, so a consumer's recorded klt version identifies the pin:

| File under `Verilog/`, in compile order | SHA-256 |
| --- | --- |
| `asap7sc7p5t_AO_RVT_TT_201020.v` | `fdaceb42503410b3d329b54443c4957bc4a6cafb2f84743c53a10c2055e87515` |
| `asap7sc7p5t_INVBUF_RVT_TT_201020.v` | `8804a647af1e2161c13fffcaef9ec50786494534872ec50adaae593967a3b459` |
| `asap7sc7p5t_OA_RVT_TT_201020.v` | `d98d028cdc47061912c4dffe12af420b65d3ce3f89f728c5a03d9819967b77b4` |
| `asap7sc7p5t_SEQ_RVT_TT_220101.v` | `6e63ff4b5587097a76bf395c6f2383035368d5c8d95dbf551ba324d3a9537fde` |
| `asap7sc7p5t_SIMPLE_RVT_TT_201020.v` | `849946d9b648ef58f39a97027de5e7f24051f6ef4fded598dec861e3257ea4b6` |

## `klt pdk cells`

An open PDK's standard-cell libraries encode a track height and voltage class
in their *name* (`sky130_fd_sc_hd`, `sky130_fd_sc_hvl`) but not the underlying
device model each library's cells are built from. `klt pdk cells` answers
that directly — per standard-cell digital library, the device flavor(s) its
cells instantiate and the nominal supply its `.lib` timing views are
characterised at — instead of grepping the library's SPICE view by hand.

```
$ klt pdk cells --pdk sky130A
pdk: sky130A

library           devices                                                              supplies
----------------  -------------------------------------------------------------------  -------------------------------------------------
sky130_fd_sc_hd   nfet_01v8/pfet_01v8_hvt                                              1.8V @ tt_025C_1v80
sky130_fd_sc_hvl  nfet_01v8/nfet_05v0_nvt/nfet_g5v0d10v5/pfet_01v8_hvt/pfet_g5v0d10v5  2.64V @ tt_025C_2v64_lv1v80 (+ 2.97V, 3.3V)

$ klt pdk cells --pdk gf180mcuD
pdk: gf180mcuD

library                  devices               supplies
-----------------------  --------------------  -------------------------------------------
gf180mcu_fd_sc_mcu9t5v0  nfet_06v0/pfet_06v0  1.8V @ tt_025C_1v80 (+ 3.3V, 5V)
```

```json
{
  "schema_version": 1,
  "pdk": "sky130A",
  "root": "/usr/share/pdk",
  "libraries": [
    {
      "name": "sky130_fd_sc_hd",
      "device_flavors": ["nfet_01v8", "pfet_01v8_hvt"],
      "device_flavors_status": "ok",
      "nominal_supply_v": 1.8,
      "nominal_corner": "tt_025C_1v80",
      "supplies_v": [1.8],
      "voltage_class": "core"
    },
    {
      "name": "sky130_fd_sc_hvl",
      "device_flavors": [
        "nfet_01v8", "nfet_05v0_nvt", "nfet_g5v0d10v5",
        "pfet_01v8_hvt", "pfet_g5v0d10v5"
      ],
      "device_flavors_status": "ok",
      "nominal_supply_v": 2.64,
      "nominal_corner": "tt_025C_2v64_lv1v80",
      "supplies_v": [2.64, 2.97, 3.3],
      "voltage_class": "io"
    }
  ]
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `pdk` | string | Resolved variant name (same resolution as `find`/`env`). |
| `root` | string | Absolute install root. |
| `libraries` | array | One entry per standard-cell digital library found (see "Which libraries are reported" below). |
| `libraries[].name` | string | The `libs.ref` entry's directory name. |
| `libraries[].device_flavors` | array of string | Sorted, deduplicated nfet/pfet device model *suffixes* its cells instantiate, read from `spice/<lib>.spice`'s instance lines. An optional `<family>_fd_pr__` prefix is stripped when present (sky130's `sky130_fd_pr__nfet_01v8` shape) — the prefix repeats the PDK family and adds no information; gf180mcu's instance lines name the bare flavor with no prefix at all (`nfet_06v0`) and are matched directly. `[]` when the library ships no `spice/` view, no instance line at all, or (see `device_flavors_status`) every instance line failed to parse. |
| `libraries[].device_flavors_status` | `"ok"` \| `"unknown"` | `"unknown"` when the `spice/` view has SPICE instance lines (`X<n> ...`) but none matched the device-flavor parser — a loud signal that this library's device-naming convention is not recognised, so an empty `device_flavors` cannot be silently mistaken for "this library has no devices". `"ok"` otherwise (parsed successfully, or the library genuinely ships no instance lines). |
| `libraries[].nominal_supply_v` | float \| null | The **lowest** of `supplies_v` (below) — the library's nominal, baseline/minimum-operating-point `.lib` timing view (its `nom_voltage` Liberty attribute). Preserved for backward compatibility; it is *not* necessarily the library's only characterised supply — see `supplies_v`. `null` when the library ships no `lib/` directory or no parseable `.lib` file. |
| `libraries[].nominal_corner` | string \| null | The nominal view's Liberty operating-condition name (its `default_operating_conditions`, e.g. `tt_025C_1v80`), always bare — never `<name>__<corner>` or `<name>_<corner>` — even for a library whose `.lib` file's own `default_operating_conditions` attribute already carries a leading `<name>__` prefix (e.g. gf180mcu's `gf180mcu_fd_sc_mcu9t5v0`) or a leading `<name>_` prefix (e.g. IHP's `sg13g2_stdcell`, issue #1790); that prefix is stripped. `null` alongside `nominal_supply_v`. |
| `libraries[].supplies_v` | array of float | **Every** distinct supply (volts) the library's nominal-corner `.lib` views are characterised at, sorted ascending — e.g. `[1.8]` for a single-supply library, or `[1.8, 3.3, 5.0]` for a library separately, fully characterised at multiple voltages (e.g. gf180mcu's `gf180mcu_fd_sc_mcu9t5v0`). `[]` alongside a `null` `nominal_supply_v`. See "Nominal supply selection" below. |
| `libraries[].voltage_class` | `"core"` \| `"io"` \| null | `"core"` when `nominal_supply_v <= 2.5`, `"io"` above that. A documented heuristic threshold — not a field the PDK itself declares. `null` when `nominal_supply_v` is `null`. |
| `libraries[].corners` | array of string | Sorted names of the liberty corners the library ships under `lib/` — exactly the names `request.pdk.corner` / `pdk.corners` accept (e.g. `tt_025C_1v80` for open_pdks-shaped libraries, `typ_1p20V_25C` for IHP's `sg13g2_stdcell`); the `<name>__` / `<name>_` filename prefix is stripped and `_ccsnoise` views are excluded. `[]` when the library ships no `lib/` directory. |
| `libraries[].corner_points` | array of object | One `{name, process, temperature_c, supply_v}` per `corners` entry, in the same order, parsed from the open_pdks-style name (`ss_n40C_3v00` -> `"ss"`, `-40`, `3.0`; `n` marks a negative temperature). A name the parser does not recognise (e.g. IHP's `typ_1p20V_25C`) yields `null` for `process`, `temperature_c` and `supply_v` — never a guess. `[]` when `corners` is `[]`. Additive: `corners` is unchanged. |
| `libraries[].compatible` | boolean | **Present only when `--supply` is given.** See "Compatibility verdict (`--supply`)" below. |
| `supply_v` | float | **Present only when `--supply` is given.** Echoes the caller-stated supply. |
| `any_compatible` | boolean | **Present only when `--supply` is given.** `true` when at least one library is compatible; the CLI's exit code is derived from this. |

### Which libraries are reported

Only `libs_ref` entries whose name contains `_fd_sc_` — the open_pdks
"foundry digital, standard cell" naming convention (`sky130_fd_sc_hd`/`_hvl`;
`gf180mcu_fd_sc_mcu*`) — **or** `_stdcell` — IHP-Open-PDK's own convention
(`sg13g2_stdcell`, `sg13cmos5l_stdcell`), which does not use `_fd_sc_` at all
(issue #1790) — are reported. This is a **deliberate** filter, not an
accident of the glob used to walk `libs_ref`:

- **`sky130_fd_pr`** (primitive devices) is excluded — it ships no `.lib`
  timing views, so it isn't a "standard-cell library" in the sense this
  command answers for.
- **`sky130_fd_io`** (I/O pad cells) is excluded — its `.lib` views are
  per-pad-type, multi-supply-corner files (`sky130_ef_io__gpiov2_pad_*.lib`),
  not the single-corner-per-`.lib`-file shape a digital standard-cell library
  ships; it answers a different question ("what supply does this I/O pad
  drive/tolerate") than "what voltage domain is this logic library built on".
- **`sky130_sram_macros`** (SRAM macros) is excluded — it is a macro library,
  not a standard-cell library, even though it ships both `spice/` and `lib/`.
- **`*_fd_ip_*`** (hard-macro IP libraries — e.g. an SRAM/ROM compiler output)
  are excluded for the same reason as `sky130_sram_macros` above. This is not
  a silent gap: [`klt pdk macros`](#klt-pdk-macros) is the dedicated sibling
  command for discovering these.

An empty `libraries` list (a variant with no `_fd_sc_`- or `_stdcell`-named
`libs_ref` entry) is a **successful result**, not an error.

### Nominal supply selection

A library may ship more than one `.lib` view at the typical-process,
room-temperature (`tt`, 25°C) corner, for either of two reasons:

- **A split/multi-rail library** — e.g. `sky130_fd_sc_hvl` ships `tt_025C`
  views at 2.64V, 2.97V, and 3.3V (with and without a low-voltage rail),
  because it supports more than one I/O-class supply configuration.
- **A library separately, fully characterised at multiple voltages** — e.g.
  gf180mcu's `gf180mcu_fd_sc_mcu9t5v0` is characterised at 1.8V, 3.3V, and
  5.0V (issue #537).

`supplies_v` reports **every** distinct voltage among these views, sorted
ascending — this is the field to check (or match `--supply` against) when a
library is characterised at more than one supply. `nominal_supply_v` /
`nominal_corner` report the **lowest** of them (deterministically tie-broken
by filename when voltages are equal) as a single-value "nominal" pick,
preserved for backward compatibility: the library's baseline/minimum
operating point, not necessarily its only characterised supply. A library
with only one `tt`/25°C view (e.g. `sky130_fd_sc_hd`) reports a
single-element `supplies_v` and that view's `nom_voltage` directly as
`nominal_supply_v`.

### Compatibility verdict (`--supply`)

```
$ klt pdk cells --pdk sky130A --supply 1.8
...
supply 1.8V: compatible library found
$ echo $?
0

$ klt pdk cells --pdk sky130A --supply 5.0
...
supply 5V: NO MATCH
$ echo $?
3
```

`--supply <volts>` adds a `compatible` bool to every library entry — `true`
when **any** entry of that library's `supplies_v` is within 2%/0.01V of the
stated supply (a tolerance so a caller-stated `1.8` matches a library
characterised at `1.8000000000`) — and an `any_compatible` bool at the top
level. Matching is against the library's **full** `supplies_v` set, not only
its single `nominal_supply_v` pick: `klt pdk cells --pdk gf180mcuD --supply
3.3` reports `gf180mcu_fd_sc_mcu9t5v0` compatible even though its
`nominal_supply_v` is 1.8 — the library is separately characterised at 3.3V
too (issue #537; previously this false-negatived because only the lowest
supply was compared). **Exit code `3`** when `any_compatible` is `false`,
distinct from `1` (no PDK install resolved) and `2` (argparse usage error) —
the same non-clean/non-error exit-code pattern `klt drc` uses for "ran fine,
found violations" — so this can gate CI rather than being a manual check
(`klt pdk cells --pdk sky130A --supply 1.8 || exit 1` in a block repo's
decision-record check).

### Shipped liberty corner sets

The corner set a library offers is exactly the `.lib` files the PDK ships;
`klt` cannot widen it. As of ciel gf180mcu build `f6eeac7dad08` (2026-10-27),
both `gf180mcu_fd_sc_mcu7t5v0` and `gf180mcu_fd_sc_mcu9t5v0` (variant
`gf180mcuD`) ship these 15 corners:

| process | temperature | 1.8 V family | 3.3 V family | 5.0 V family |
| ------- | ----------- | ------------ | ------------ | ------------ |
| `ff` | -40 C, 125 C | 1.98 V | 3.60 V | 5.50 V |
| `ss` | -40 C, 125 C | 1.62 V | 3.00 V | 4.50 V |
| `tt` | 25 C only | 1.80 V | 3.30 V | 5.00 V |

Not shipped: skewed `fs`/`sf` process corners; `tt` at -40/125 C; `ss`/`ff`
at 25 C; and the 3.3 V family is bracketed at 3.00/3.60 V (about -9 %/+9 %)
rather than +/-10 %. A 5-process x 3-temperature x +/-10 % matrix therefore
cannot be expressed through `pdk.corners`. The set is a property of the
installed PDK and changes with the PDK commit; regenerate this table from
`corner_points` after a PDK upgrade rather than trusting it.

To list what a requested matrix is missing, diff it against `corner_points`:

```
$ klt pdk cells --pdk gf180mcuD --format json | jq -c --argjson want \
    '[{"process":"fs","temperature_c":25,"supply_v":3.3},
      {"process":"tt","temperature_c":125,"supply_v":3.3}]' '
    .libraries[] | select(.name == "gf180mcu_fd_sc_mcu7t5v0")
    | .corner_points as $have
    | [$want[] | select(. as $w | $have
        | any(.process == $w.process and .temperature_c == $w.temperature_c
              and .supply_v == $w.supply_v) | not)]'
[{"process":"fs","temperature_c":25,"supply_v":3.3},{"process":"tt","temperature_c":125,"supply_v":3.3}]
```

### Design choice: live-parsed, not a curated table

Unlike `klt pdk corners` (below) and the still-unimplemented `klt pdk
device`/`klt pdk corner <name>` (proposed in
[`docs/design/pdk-device-corner-metadata-spike.md`](../design/pdk-device-corner-metadata-spike.md),
which recommends owning a curated per-release table because primitive-device
and process-corner metadata require synthesising knowledge no single shipped
file states), `klt pdk cells` **live-parses** the shipped `spice/`/`lib/`
files at call time. A standard-cell library's device flavor and nominal
supply are each stated directly, verbatim, in exactly one file the PDK ships
(`spice/<lib>.spice`'s instance lines; the nominal `.lib` view's
`nom_voltage` attribute) — a curated table here would just be a stale copy of
what the install already says, and would silently drift on a PDK upgrade
instead of reflecting what is actually installed. Reflecting the real,
installed state is the point of `--supply` being usable as a CI gate.

## `klt pdk macros`

`klt pdk cells` only reports **standard-cell digital** libraries
(`*_fd_sc_*`) — it deliberately excludes hard-macro IP libraries
(`libs.ref` entries named `*_fd_ip_*`, e.g. an SRAM/ROM compiler output),
the same way it excludes `*_fd_pr`/`*_fd_io`/`*_sram_macros` (see "Which
libraries are reported" above). `klt pdk macros` is the dedicated sibling
command that surfaces those: a downstream SRAM/ROM-compiler or I/O-macro
workflow otherwise has no CLI-surfaced way to discover them and is forced
back to raw filesystem inspection under a resolved `libs_ref`.

```
$ klt pdk macros --pdk sky130A
pdk: sky130A

library              views
--------------------  -----------------------------------
sky130_fd_ip_sram_1k  gds/lef/lib/spice/verilog
```

```json
{
  "schema_version": 1,
  "pdk": "sky130A",
  "root": "/usr/share/pdk",
  "macros": [
    {
      "name": "sky130_fd_ip_sram_1k",
      "views": {
        "gds": true,
        "lef": true,
        "lib": true,
        "spice": true,
        "cdl": false,
        "verilog": true
      }
    }
  ]
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `pdk` | string | Resolved variant name (same resolution as `find`/`env`/`cells`). |
| `root` | string | Absolute install root. |
| `macros` | array | One entry per hard-macro IP library found (see "Which libraries are reported" below). |
| `macros[].name` | string | The `libs.ref` entry's directory name. |
| `macros[].views` | object | A bool per view kind (`gds`, `lef`, `lib`, `spice`, `cdl`, `verilog`) recording whether that view subdirectory exists under the library entry. |

### Which libraries are reported

A `libs_ref` entry is reported when its name contains `_fd_ip_` (the
open_pdks "foundry digital, IP" hard-macro convention) **or** it structurally
ships both `lef/` and `lib/` views (e.g. IHP's `sg13g2_sram`). Standard-cell
digital libraries (`*_fd_sc_*`, `*_stdcell`), primitive-device libraries
(`*_fd_pr`, `sg13g2_pr`) and I/O-pad libraries (`*_fd_io`, `sg13g2_io`) are
excluded — they are `klt pdk cells`'s domain (or neither command's), not
this one's.

An empty `macros` list (a variant with no hard-macro `libs_ref` entry)
is a **successful result**, not an error — mirroring `klt pdk cells`'s
empty-`libraries` convention.

### View detection

`views` reports whether each view **subdirectory** exists under the library
entry (`gds/`, `lef/`, `lib/`, `spice/`, `cdl/`, `verilog/`) — a presence
check, not content parsing. Unlike `klt pdk cells`, this command does not
extract device flavors or a nominal supply from a hard-macro IP library's
views: there is no PDK-wide-consistent convention across hard-macro IP
(an SRAM compiler's `.lib`/`.spice` shape differs from a standard-cell
library's) to extract from the way `klt pdk cells` extracts from
`spice/<lib>.spice`/`lib/*.lib`.

## `klt pdk decks`

Lists the KLayout DRC deck files a variant ships under
`libs.tech/klayout/drc/` (or the flat-install `tech/drc/`), and the LVS
runsets under `libs.tech/klayout/lvs/` (or `tech/lvs/`), with the `-rd`
globals each one consumes. `is_default` marks the DRC deck
`klt drc --engine klayout --pdk <variant>` runs for a zero-option run (no
`--deck-var`); the siblings (for sky130A, `sky130A_mr.drc`, the "maximal
rules" runset) are otherwise invisible. One opt-in selects one for an
individual run: `klt drc --deck-var feol=true` on sky130A runs
`sky130A_mr.drc` with `beol`/`offgrid` defaulted on (issue #9294, see
[`drc.md`](drc.md#pinning-the-klayout-application)). `is_default` stays on
`sky130A.lydrc` for that run, because it names the zero-option deck, not the
deck every run uses. A sibling passed via `--deck-file` without the globals it
gates on silently runs zero rules (`coverage_unknown`, issue #1302).

```
$ klt pdk decks --pdk sky130A
pdk: sky130A

deck             kind   default  globals
---------------  -----  -------  -------------------------------------------------------
sky130A.lydrc    lydrc  yes      -
sky130A_mr.drc   drc             beol, feol, floating_met, offgrid, seal*, sram_exclude, thr*
...
* = no default detected; supply with `klt drc --deck-var name=value`
```

```json
{
  "schema_version": 1,
  "pdk": "sky130A",
  "root": "/usr/share/pdk",
  "decks": [
    {
      "path": "/usr/share/pdk/sky130A/libs.tech/klayout/drc/sky130A_mr.drc",
      "name": "sky130A_mr.drc",
      "kind": "drc",
      "is_default": false,
      "globals": [
        {"name": "feol", "required_by_caller": false, "default": "false"},
        {"name": "thr", "required_by_caller": true, "default": null}
      ]
    }
  ]
}
```

- `kind` — `lydrc` (`*.lydrc`), `drc` (`*.drc`), `helper` (`*.rb.drc`,
  Ruby helper scripts that merely carry the `.drc` extension; listed but not
  scanned, `globals: []`), or `lvs` (`*.lvs`, the directly-runnable LVS
  runset). Other files in the directories (Python drivers, `*.lylvs`
  wrappers, `rule_decks/` fragments) are not listed.
- **LVS entries.** `decks[]` lists the DRC entries first, then one `kind:
  "lvs"` entry per runset; `is_default` on an LVS entry marks the runset
  `klt lvs --engine klayout-runset --pdk <variant>` runs, and is independent of
  the DRC `is_default` (a variant can have an LVS default and no DRC one).
  Exactly one entry carries it: it is the path the resolver returns, so an
  alias symlink to that runset is listed but not flagged. A
  caller that only wants DRC decks must filter on `kind`. `schema_version`
  stays `1`: no existing field changed, and `kind` gained one member. LVS
  globals are verdict-affecting (an unset `simplify`/`combine`/
  `implicit_connect` yields a well-formed but wrong `mismatch`), so read the
  defaults. The variables `klt lvs --engine klayout-runset` sets itself
  (`input`, `schematic`, `report`, `top`, `topcell`) are not listed.
- `globals` — name-sorted. `$input`, `$report` (supplied by `klt`) and
  `$top_cell` (read under `if $input`) are never listed, nor are Ruby's own
  globals. A global assigned under `if not defined? $x`, `... unless defined?
  $x` or `||=` is `required_by_caller: false` with its literal `default`; any
  other `$name` mentioned outside a comment is `required_by_caller: true`.
  **LVS entries only** also detect a global read through a deck-level
  `<helper>?($x)` / `<helper>?($x, default: V)` call (default `false` / `V`;
  a receiver-qualified call such as `File.exist?($f)` is not a helper) or as
  `CONST = $x || '<literal>'`, matched on the code before any trailing `#`
  comment. DRC entries keep reporting those globals as required. Literal
  `require`/`load` includes are followed.
- **This is a heuristic line scan, not a Ruby parser.** A missing entry is not
  proof a deck ignores a variable, and a defaulted global (e.g. `feol`
  defaulting to `"false"`) can still silently disable whole rule groups —
  read the defaults, not just the `required_by_caller` flag.
- A variant with neither a `drc/` nor an `lvs/` directory is a successful empty
  `decks` list.
  Library: `klayout_tools.pdk.drc_decks(variant, root)`.

## `klt pdk corners`

`klt pdk find` resolves the `ngspice` asset directory but stops there —
nothing tells a caller *which* SPICE process corners a PDK actually ships, or
whether a named corner (`ss`, `ff`, ...) actually skews every device family
it should. Discovering that today means opening the golden model deck and
reading `.LIB` section headers by hand — and the corner set is not uniform: a
PDK can define a corner for MOSFETs but leave resistors, diodes, or a
capacitor family bound to the *typical* section under that same corner name,
with nothing surfacing the gap (issue #538). `klt pdk corners` answers this
directly, for every corner the resolved variant ships at once.

```
$ klt pdk corners --pdk gf180mcuD
pdk: gf180mcuD
status: ok
model_lib: /usr/share/pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice

corner   complete  families
-------  --------  ----------------------------------------------------------------------------------------------------------
typical       yes  mos=typical bjt=typical diode=typical resistor=typical mim_cap=typical mos_cap=typical
ff            yes  mos=03v3:skewed,06v0:param,06v0_nvt:param bjt=param diode=param resistor=param mim_cap=param mos_cap=param
ss            yes  mos=03v3:skewed,06v0:param,06v0_nvt:param bjt=param diode=param resistor=param mim_cap=param mos_cap=param
fs             no  mos=03v3:skewed,06v0:param,06v0_nvt:param bjt=- diode=- resistor=- mim_cap=- mos_cap=-
sf             no  mos=03v3:skewed,06v0:param,06v0_nvt:param bjt=- diode=- resistor=- mim_cap=- mos_cap=-
```

The table lists each flavour's skew when flavours in a family differ. A dash
beside a flavour means the corner omits it. When the flavours agree or the
family has no per-flavour data, the table shows the family-level skew.

```json
{
  "schema_version": 1,
  "pdk": "gf180mcuD",
  "root": "/usr/share/pdk",
  "status": "ok",
  "resolved_via": "curated family-prefix grouping (mos/bjt/diode/resistor/mim_cap/mos_cap) + live scan of sm141064.ngspice",
  "model_lib": "/usr/share/pdk/gf180mcuD/libs.tech/ngspice/sm141064.ngspice",
  "corner_names": ["typical", "ff", "ss", "fs", "sf"],
  "corners": [
    {
      "corner": "ss",
      "sections": [
        { "family": "mos", "section": "ss", "skew": "skewed",
          "devices": [
            { "flavour": "03v3", "section": "ss", "skew": "skewed" },
            { "flavour": "06v0", "section": "ss", "skew": "param" },
            { "flavour": "06v0_nvt", "section": "ss", "skew": "param" }
          ] },
        { "family": "bjt", "section": "bjt_ss", "skew": "param" },
        { "family": "diode", "section": "diode_ss", "skew": "param" },
        { "family": "resistor", "section": "res_ss", "skew": "param" },
        { "family": "mim_cap", "section": "mimcap_ss", "skew": "param" },
        { "family": "mos_cap", "section": "moscap_ss", "skew": "param" }
      ],
      "family_count": 6,
      "complete": true
    },
    {
      "corner": "fs",
      "sections": [
        { "family": "mos", "section": "fs", "skew": "skewed" },
        { "family": "bjt", "section": null, "skew": null },
        { "family": "diode", "section": null, "skew": null },
        { "family": "resistor", "section": null, "skew": null },
        { "family": "mim_cap", "section": null, "skew": null },
        { "family": "mos_cap", "section": null, "skew": null }
      ],
      "family_count": 6,
      "complete": false
    }
  ]
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `pdk` | string | Resolved variant name (same resolution as `find`/`cells`/`macros`). |
| `root` | string | Absolute install root. |
| `status` | `"ok"` \| `"unsupported"` \| `"no_model_deck"` | Which kind of answer this is — see "[`status`: telling the empty answers apart](#status-telling-the-empty-answers-apart)" below. Additive (issue #10180); the exit status is `0` for all three. |
| `resolved_via` | string | How the corner/family grouping was obtained — see "Design choice" below. Always explains an empty `corners` list too, in prose (unsupported PDK family, no `ngspice` asset, or the expected model deck filename is missing); `status` is the machine-readable form. |
| `model_lib` | string \| null | Absolute path to the golden model deck the corners were scanned from. `null` when nothing resolved, and for `ihp-sg13g2`, which keeps one deck per device family — each section entry names its own (`corners[].sections[].model_lib`). |
| `corner_names` | array of string | The available top-level corner names, in the order they were scanned. |
| `corners` | array | One entry per corner (see below). |
| `corners[].corner` | string | The corner name. |
| `corners[].sections` | array of `{family, section, skew}` | One entry per curated device family for this PDK — see "Which families are curated" below. Deliberately kept structurally consistent with `docs/design/pdk-device-corner-metadata-spike.md` section 2.2's proposed `{family, section}` shape; `skew` is an additive field, and so is `model_lib` on `ihp-sg13g2`. |
| `corners[].sections[].family` | string | The curated device-family token (`mos`, `bjt`, `diode`, `resistor`, `mim_cap`, `mos_cap` for gf180mcu; `mos`, `resistor_cap` for sky130; `mos_lv`, `mos_hv`, `resistor`, `mim_cap`, `bjt`, `diode` for sg13g2 — see below). |
| `corners[].sections[].section` | string \| null | The section name this family actually resolves to for this corner, or `null` when the PDK ships no section for this family at this corner at all (unlisted) — on sg13g2, when the family's own deck does not declare this corner's name, so selecting it binds nothing for the family. |
| `corners[].sections[].skew` | `"typical"` \| `"skewed"` \| `"param"` \| null | `"skewed"` — the section differs from the family's typical section by which underlying model it includes. `"param"` — the section includes the *same* underlying model as typical, but overrides it with different `.param` values. `"typical"` — the section is the typical section itself, or (at a non-typical corner) resolves right back to an unchanged copy of it. `null` alongside `section: null`; on sg13g2 also for a named section whose deck has no typical section to compare it with. |
| `corners[].sections[].model_lib` | string \| null | **`ihp-sg13g2` only** (issue #10180). Absolute path to the installed corner deck this family's sections are read from — the file to name in `.lib '<model_lib>' <section>`. Present on every entry, including one with `section: null` (the deck to pick this family's section from); `null` when the install lacks that family's deck. Absent for gf180mcu and sky130, whose single deck is the top-level `model_lib`. |
| `corners[].family_count` | integer | `len(sections)`. |
| `corners[].complete` | boolean | **The acceptance-critical field.** `false` when, at a non-typical corner, one or more families are either unlisted (`section: null`) or present but never actually moved off typical (`skew: "typical"`) — both are the same silent-typical bug, one by omission and one by an unmoved section. A section that could not be classified (`skew: null`) has not been shown to move, so it is `false` too. `true` at the typical corner requires only that every family have a section (every family reporting `"typical"` there is correct, not a gap). |

### `status`: telling the empty answers apart

An empty `corners` list exits `0` whatever the reason, so a caller that
checks only the exit status cannot tell "this PDK declares no corners" from
"this command cannot answer for this PDK" (issue #10180). `status` says
which, and is present on every report:

| `status` | Meaning | `corners` |
| -------- | ------- | --------- |
| `"ok"` | The PDK family has a supported grouping and its installed model deck was scanned. | What the deck declares. `[]` only when the deck declares no corner section at all — a real answer about the install. |
| `"unsupported"` | The variant resolved, but its PDK family has no supported corner grouping (see "Which families are curated"). | Always `[]`, and **not** an answer about the PDK: read its model libraries directly. |
| `"no_model_deck"` | The family is supported, but the install has no `ngspice` asset directory or none of the expected model decks, so there was nothing to scan. | Always `[]`; the install is incomplete for simulation. |

`resolved_via` gives the same reason in prose (which family, which deck
filename was expected, and where).

### Which families are curated

`klt pdk corners` recognises three PDK families by variant name
(`sky130A` → `sky130`, `gf180mcuC` → `gf180mcu`, `ihp-sg13g2` → `sg13g2`)
and returns an **empty** `corners`/`corner_names` result (not an error —
`status` says which kind and `resolved_via` explains why) for anything else
(`status: "unsupported"`), or for a recognised family whose variant ships no
`ngspice` asset directory or no model deck at the expected filename
(`status: "no_model_deck"`):

- **gf180mcu** (`sm141064.ngspice`) — six families, matching
  `docs/design/pdk-device-corner-metadata-spike.md` section 2.1's
  `device_class` taxonomy: `mos` (bare section names — `typical`/`ff`/`ss`/
  `fs`/`sf`), `bjt` (`bjt_*`), `diode` (`diode_*`), `resistor` (`res_*`),
  `mim_cap` (`mimcap_*`), `mos_cap` (`moscap_*`). Only `mos` ships `fs`/`sf`
  cross-corners; every other family reports `section: null` there.
- **sky130** (`sky130.lib.spice`) — two families, `mos` and `resistor_cap`,
  derived from the leading path component of each `.lib <corner>` block's
  own `.include` lines (`corners/...` vs. `r+c/...`) rather than a curated
  name prefix — sky130 groups every family into a single block per corner,
  so there is no cross-block naming convention to curate the way gf180mcu's
  `bjt_ss`/`mimcap_ss`/... grouping requires. `resistor_cap` (not
  gf180mcu's separate `resistor`/`mim_cap`) reflects what sky130's own deck
  states: one shared `r+c/` include set covers both, never split further.
  `corner_names` reports every `.lib` block the deck defines, including
  cross-product (`sf_ll`, ...), mismatch (`*_mm`), and Monte-Carlo (`mc`)
  variants — a block using neither the `corners/` nor `r+c/` include
  convention (`mc`) reports both families as `section: null`.
- **sg13g2** (`ihp-sg13g2`; `libs.tech/ngspice/models/corner*.lib`) — six
  families, each with a corner deck of its own: `mos_lv` (`cornerMOSlv.lib`),
  `mos_hv` (`cornerMOShv.lib`, which also carries the HV varicap),
  `resistor` (`cornerRES.lib`), `mim_cap` (`cornerCAP.lib`), `bjt`
  (`cornerHBT.lib`) and `diode` (`cornerDIO.lib`). See the next section for
  how a corner reads when the decks are separate.

### One corner deck per device family (`ihp-sg13g2`)

sky130 and gf180mcu put every family's sections in one deck. IHP-Open-PDK's
SG13G2 does not: a section name only means something together with the deck
it is read from. Both MOS decks declare `mos_ss`; `cornerRES.lib` declares
`res_bcs`/`res_wcs` and no `mos_*` section at all. So here a **corner is one
section name**, and `corner_names` lists every distinct name the installed
decks declare, in deck order — family-specific names such as `res_bcs`
included. Each corner's `sections` list shows which families that name binds
and which it leaves unselected:

```json
{
  "corner": "mos_ss",
  "sections": [
    { "family": "mos_lv", "section": "mos_ss", "skew": "param",
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerMOSlv.lib" },
    { "family": "mos_hv", "section": "mos_ss", "skew": "param",
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerMOShv.lib" },
    { "family": "resistor", "section": null, "skew": null,
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerRES.lib" },
    { "family": "mim_cap", "section": null, "skew": null,
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerCAP.lib" },
    { "family": "bjt", "section": null, "skew": null,
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerHBT.lib" },
    { "family": "diode", "section": null, "skew": null,
      "model_lib": "/pdks/ihp-sg13g2/libs.tech/ngspice/models/cornerDIO.lib" }
  ],
  "family_count": 6,
  "complete": false
}
```

Reading it:

- **Bound, moved off typical** — `mos_lv` and `mos_hv` (`skew: "param"`).
  The two are selected separately, one `.lib '<model_lib>' mos_ss` each.
- **Bound to the typical model** — `skew: "typical"`: what `mos_lv` and
  `mos_hv` report at `mos_tt`, and what a non-typical name reports if its
  section restates the typical one.
- **No section selected** — `section: null`: `mos_ss` supplies no resistor,
  capacitor, HBT or diode binding. `model_lib` still names the deck to pick
  that family's section from (`res_typ`, `res_bcs`, `res_wcs`, ...).

On IHP-Open-PDK v0.3.0 no section name is declared by all six decks, so every
corner reports `complete: false`, the typical ones included: a full process
corner is always composed from one section per deck, and `complete` says no
single name does it for you. Which `res_*`/`cap_*`/`hbt_*` section belongs
with `mos_ss` is a design decision the decks do not state, so `klt pdk
corners` does not pair them.

`<section>_mismatch` and `<section>_stat` are model variants of a corner
(per-instance mismatch, global process statistics), not other corners. Each
is compared with the same variant of the family's typical section —
`mos_ss_mismatch` with `mos_tt_mismatch` — so `mos_tt_mismatch` reports
`"typical"` rather than `"skewed"` for having swapped in the mismatch model.
The typical section per family (`mos_tt`, `res_typ`, `cap_typ`, `hbt_typ`,
`dio_tt`), the deck filenames and those two suffixes are the curated part,
checked against v0.3.0; every other name is read from the install.

### Design choice: curated grouping + live scan (issue #538)

`docs/design/pdk-device-corner-metadata-spike.md` section 3 ("Wrap or
build?") argues that *which* sections belong to the same named corner is PDK
convention a shipped file does not state as data, and recommends owning that
grouping in a curated, per-release table rather than guessing it from a
naming pattern at call time. `klt pdk corners` follows that recommendation
for the grouping — see `_GF180MCU_FAMILY_PREFIXES` /
`_SKY130_INCLUDE_FAMILIES` in `src/klayout_tools/pdk.py` and `_FAMILY_DECKS`
in `src/klayout_tools/pdk_corners_sg13g2.py` — but does not
go as far as the spike's full "hand-curated, version-pinned table" for the
*skew classification*: whether a given, curated-grouping-resolved section
actually differs from its family's typical section is derived by comparing
the section's parsed content against the family's typical section **live**,
against the real installed file, the same "reflect the real, installed
state" argument `klt pdk cells` makes above for the parts of this problem a
shipped file *does* state directly (per-section include tokens and `.param`
values) — so this half of the answer never drifts silently against an
upgraded PDK. A CI-validation harness that checks the curated grouping
itself against a release (the spike's own open question) is not built here.

Family-level skew is classified **per curated family**: a family reported
`"skewed"` means *some* of its devices moved off the typical section for that
corner — not that *every* device did. gf180mcu's own deck, for example, keeps
its `nfet_06v0`/`pfet_06v0` flavors' *include tokens* pointing at the same
`_t`-suffixed (typical-named) sub-library inside every corner's section while
its `nfet_03v3`/`pfet_03v3` flavors switch to `_s`/`_f`-suffixed sub-libraries,
both inside the single curated `mos` family. The tokens alone, however, do not
decide what a flavour's model actually receives: each corner section also
overrides `.param` values those `_t` sub-libraries **consume**, so a flavour
whose tokens are unchanged can still be process-skewed (measured on the real
gf180mcuD deck, 2026-11-15: 20 of each section's 22 `.param` values differ
from `typical`'s, and the `06v0`/`06v0_nvt` sub-libraries consume them —
issue #5663).

To resolve that finer question, gf180mcu's `mos` section entries carry an
additive `devices` list (issue #3794) — one `{flavour, section, skew}` per
device flavour (`03v3`, `06v0`, `06v0_nvt`, …, derived from the section's
`.lib '<file>' <model>_<flavour>_<suffix>` include tokens; tokens without a
separable flavour — gf180mcuD's `fets_mm` mismatch lib, its `noise_corner`
noise lib — are *not* device flavours and are not listed, issue #5663), each
classified against that flavour's own typical-corner evidence:

- `"skewed"` — the flavour's include tokens differ from its typical corner's
  (token evidence always wins);
- `"param"` — with identical tokens, a visible use of a differing parameter
  in any referenced sub-library establishes skew. The scanner matches both
  the include file and the named section to the deck it read. If some bodies
  remain unresolved and none of the visible bodies consumes a differing
  parameter, a matching parameter prefix (such as `nfet_06v0_vth0` for
  `06v0`) also establishes skew.
- `"typical"` — identical tokens and either no differing parameters or a
  complete set of referenced bodies that consume none of those parameters.
- `"unknown"` — parameters differ and the available bodies and parameter
  prefixes leave the flavour undecided. Ambiguous parameter assignments
  also give this result. `klt sim` lists these devices under
  `environment.corner_coverage.unknown_devices`.
- `null` — the typical corner ships the flavour but the section does not.

For gf180mcuD, `ff`/`ss`/`fs`/`sf` report `03v3` as `"skewed"` and
`06v0`/`06v0_nvt` as `"param"`. Family-level `skew` and `complete` keep their
meaning; other families and sky130 carry no `devices`. `klt sim` surfaces the
unmoved flavours as
[`environment.corner_coverage`](sim.md#environmentcorner_coverage-issue-3794-unknown_devices-issue-5663).

**Schema note (issue #5663):** `devices[].skew` grows from
`"typical" | "skewed" | null` to also report `"param"` and `"unknown"`, and
`"typical"` narrows: the same deck now yields `"param"` where it wrongly
yielded `"typical"` (the old answer was factually wrong about the deck — the
sub-libraries provably consume the differing `.param` values). Per
`docs/json-contract.md`'s pre-1.0 caveat this is a bug fix plus an additive
value with **no `schema_version` bump** — the field's documented purpose
("which device flavours each corner actually skews") is unchanged — but a
consumer pinning on `"typical"` will see different output for the same PDK.

## `klt pdk em-limits`

`klt pdk find` resolves an install's `libs_ref` asset but stops there — the
only machine-readable electromigration current-density limits open_pdks-layout
installs ship at all are the `DCCURRENTDENSITY`/`ACCURRENTDENSITY` entries in
each standard-cell library's own tech LEF (`libs.ref/*/techlef/*.tlef`); there
is no dedicated EM section in the DRC decks or the ngspice model files.
Worse, a real install can ship **disagreeing** answers for the same physical
layer across its different tech LEF files (issue #1215: a real gf180mcuD
install's `_fd_sc_mcu9t5v0`/`mcu7t5v0` and `_osu_sc_gp9t3v3`/`gp12t3v3`
families report 1.19µm/1.5/2.2 mA/µm vs. 0.99µm/1.21/1.82 mA/µm for the same
top-metal layer — a 24% disagreement on the top-metal EM budget, with
identical sheet resistance in both), and gives **no** current density at all
for the diffusion/poly contact layer (`CON`) — usually the tightest EM
constraint in a power-device stack. `klt pdk em-limits` parses every tech LEF
the resolved variant ships, reports per-layer DC/AC limits, flags any layer
where the shipped files disagree, and returns the conservative (lower) value
by default — with an explicit "not shipped" result for a cut layer (like
`CON`) that declares no current density at all, rather than silently omitting
it.

```
$ klt pdk em-limits --pdk gf180mcuD
pdk: gf180mcuD
tech_lef_count: 8

layer   type     dc_current_density              ac_current_density
------  -------  -------------------------------  -------------------------------
CON     CUT      not shipped                      not shipped
Metal1  ROUTING  0.67                              1
Metal2  ROUTING  0.67                              1
Metal3  ROUTING  0.67                              1
Metal4  ROUTING  0.67                              1
Metal5  ROUTING  1.21 (DISAGREE: 1.21, 1.5)         1.82 (DISAGREE: 1.82, 2.2)
Via1    CUT      0.18                              0.28
Via2    CUT      0.18                              0.28
Via3    CUT      0.18                              0.28
Via4    CUT      0.18                              0.28

disagreements (conservative value shown above): Metal5
```

```json
{
  "schema_version": 1,
  "pdk": "gf180mcuD",
  "root": "/usr/share/pdk",
  "sources": [
    {
      "cell_library": "gf180mcu_fd_sc_mcu9t5v0",
      "corner": "nom",
      "tech_lef": "/usr/share/pdk/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef"
    }
  ],
  "layers": [
    {
      "name": "Metal5",
      "type": "ROUTING",
      "dc_current_density": {
        "shipped": true,
        "agrees": false,
        "conservative": 1.21,
        "values": [
          {
            "cell_library": "gf180mcu_fd_sc_mcu9t5v0",
            "corner": "nom",
            "tech_lef": "/usr/share/pdk/gf180mcuD/libs.ref/gf180mcu_fd_sc_mcu9t5v0/techlef/gf180mcu_fd_sc_mcu9t5v0__nom.tlef",
            "value": 1.5
          },
          {
            "cell_library": "gf180mcu_osu_sc_gp9t3v3",
            "corner": "nom",
            "tech_lef": "/usr/share/pdk/gf180mcuD/libs.ref/gf180mcu_osu_sc_gp9t3v3/techlef/gf180mcu_osu_sc_gp9t3v3__nom.tlef",
            "value": 1.21
          }
        ]
      },
      "ac_current_density": { "shipped": true, "agrees": false, "conservative": 1.82, "values": ["..."] },
      "thickness_um": { "shipped": true, "agrees": false, "values": ["..."] },
      "resistance_rpersq": { "shipped": true, "agrees": true, "values": ["..."] }
    },
    {
      "name": "CON",
      "type": "CUT",
      "dc_current_density": { "shipped": false, "agrees": null, "conservative": null, "values": [] },
      "ac_current_density": { "shipped": false, "agrees": null, "conservative": null, "values": [] },
      "thickness_um": { "shipped": false, "agrees": null, "values": [] },
      "resistance_rpersq": { "shipped": false, "agrees": null, "values": [] }
    }
  ],
  "disagreements": ["Metal5"]
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `pdk` | string | Resolved variant name (same resolution as `find`/`cells`/`corners`). |
| `root` | string | Absolute install root. |
| `sources` | array of `{cell_library, corner, tech_lef}` | Every tech LEF this command parsed. **Not** filtered to `_fd_sc_`-named libraries (see "Which libraries are scanned" below) — every `libs_ref/<lib>/techlef/<lib>__<corner>.tlef` file the install ships, whatever `<lib>`'s naming convention. |
| `layers` | array | One entry per `ROUTING`/`CUT` layer seen in **any** parsed tech LEF, name-sorted. |
| `layers[].name` | string | The LEF layer name (e.g. `Metal5`, `Via1`, `CON`). |
| `layers[].type` | `"ROUTING"` \| `"CUT"` | The layer's declared LEF `TYPE`. |
| `layers[].dc_current_density`, `layers[].ac_current_density` | object | `{shipped, agrees, conservative, values}` — see below. Unit is layer-`type`-dependent per the LEF spec: mA per micron of wire width for a `ROUTING` layer, a flat mA-per-cut current for a `CUT` layer (`Via*`/`CON`) — this command does not normalise between them, matching what the shipped LEF text itself states. |
| `layers[].thickness_um`, `layers[].resistance_rpersq` | object | `{shipped, agrees, values}` (no `conservative` — see below) — context for *why* a current-density disagreement might exist (issue #1215's own observation: the two disagreeing gf180mcu families report identical `RESISTANCE RPERSQ` despite different `THICKNESS`, which is itself suspicious). |
| `*.shipped` | boolean | `true` if **any** parsed tech LEF declared this field for this layer. `false` — with `values: []` and (for current density) `conservative: null` — is the explicit "no limit shipped for this layer" result (the `CON` case), not a silently omitted field. |
| `*.agrees` | boolean \| null | `true` when every source that declared this field agrees (within floating-point tolerance); `false` when they disagree; `null` when `shipped` is `false` (nothing to agree or disagree about). |
| `dc_current_density.conservative`, `ac_current_density.conservative` | float \| null | The **minimum** (more restrictive) value across every source, or the single value when they agree — the answer a consumer should use by default per this command's own "return the conservative value" contract. `null` when `shipped` is `false`. Only current-density fields carry this key — it does not apply to `thickness_um`/`resistance_rpersq` (a smaller thickness is not itself "safer"). |
| `*.values` | array of `{cell_library, corner, tech_lef, value}` | Every source that declared a value for this field, for full attribution/provenance. |
| `disagreements` | array of string | Every layer name where `dc_current_density` or `ac_current_density` is `shipped` but not `agrees` — the acceptance-critical field for "flag any layer where the shipped tech LEFs disagree." `thickness_um`/`resistance_rpersq` disagreement is visible per-layer but does not, by itself, add a layer here. |

### Which libraries are scanned

Deliberately **not** the same scan `klt pdk cells` uses (`libs_ref` entries
matching the `_fd_sc_` naming marker): issue #1215's own reported
disagreement is precisely *between* an `_fd_sc_`-named family
(`gf180mcu_fd_sc_mcu9t5v0`/`mcu7t5v0`) and an `_osu_sc_`-named one
(`gf180mcu_osu_sc_gp9t3v3`/`gp12t3v3`) — a name-marker filter tuned for `klt
pdk cells`'s different purpose (digital timing-view libraries only) would
silently drop half of exactly the disagreement this command exists to
surface. Instead, `em-limits` scans every `libs_ref` entry that ships a
`techlef/` subdirectory at all, independent of naming convention. A library
with no `techlef/` directory (primitive-device, I/O-pad, hard-macro IP
libraries — verified against real sky130/gf180mcu installs) is naturally
excluded: it has no tech LEF to parse. (`klt pdk stackup` alone also reads the
corner-invariant `lef/*_tech.lef` that IHP-Open-PDK stages instead of a
`techlef/` directory, issue #10062; this command deliberately does not, so an
IHP install still reports an empty `sources` here.)

### Design choice: live-parsed, not a curated table

Same rationale as `klt pdk cells`/`klt pdk corners` above: the install's own
tech LEF files are the only place this data is stated at all (no EM section
exists in the DRC decks or the ngspice model files), so this command parses
them at call time rather than owning a curated per-release table that would
silently drift on a PDK upgrade — and, per this issue's own finding, may
already disagree *within* a single install, which a curated table could not
even represent without picking a side. `klt pdk em-limits` deliberately does
not adjudicate which shipped value is correct or forward the disagreement
upstream — see `src/klayout_tools/lef_header.py`'s `_parse_layer` docstring
for the parser side, and issue #1215's own "Suggested handling" for why
resolving *which* tech LEF is stale is left to the operator, not this tool.

## `klt pdk pcell-check`

A PDK also ships **its own** KLayout PyCell (Python PCell) library — the
authoritative drawing of that PDK's devices — as importable Python packages
under `libs.tech/klayout/python/<package>/`. Whether that library actually
*imports* in the current environment depends on things `find`/`list` cannot
see from the filesystem alone: a genuine third-party compat layer klt does
not ship (the real sky130A `cells` → `gdsfactory`/`kfactory` case), or a
PDK-bundled compat shim (the real ihp-sg13g2 `sg13g2_pycell_lib` → `cni` /
`pycell4klayout-api` case) that either needs an extra, PDK-relative `sys.path`
entry klt already knows to add (issue #1630 — see
[`docs/cli/gen.md`](gen.md#phase-1-scope-packages-that-import-with-no-extra-compat-layer)),
or checked out empty because the install came from a release tarball (or an
uninitialized git submodule) that does not carry submodule contents. Before
issue #1610, the only way to see this was `klt gen --list-pdk-pcells` — a
generation command, not a PDK-inspection one. `pcell-check` is the same
probe, reachable from `klt pdk` directly, so checking PDK health never
requires invoking `klt gen`.

```
$ klt pdk pcell-check --pdk ihp-sg13g2
pdk: ihp-sg13g2 (-)
pcell_lib_dir: /…/ihp-sg13g2/libs.tech/klayout/python

importable:
  SG13_native_pcell_lib  (package: sg13g2_native_pcell_lib, 12 cell(s))
  SG13_pycell_lib  (package: sg13g2_pycell_lib, 6 cell(s))
```

A `pycell4klayout-api` that checked out empty (a release tarball, or an
uninitialized git submodule) instead reports:

```
unavailable:
  sg13g2_pycell_lib  [missing: cni]
    requires the PDK's own bundled compat shim 'cni' (normally vendored at 'pycell4klayout-api', next to 'sg13g2_pycell_lib'), but that directory is missing or appears empty in this install -- likely an uninitialized git submodule. This is a compat shim the PDK itself vendors, not a third-party PyPI dependency klt would need to add.
```

```json
{
  "schema_version": 1,
  "pdk": { "name": "ihp-sg13g2", "variant": "ihp-sg13g2", "version": null },
  "pcell_lib_dir": "/…/ihp-sg13g2/libs.tech/klayout/python",
  "libraries": [
    {
      "library": "SG13_native_pcell_lib",
      "package": "sg13g2_native_pcell_lib",
      "description": "SG13G2 Native PCells",
      "cells": ["..."]
    }
  ],
  "unavailable": [
    {
      "package": "sg13g2_pycell_lib",
      "missing_dependency": "cni",
      "reason": "requires the PDK's own bundled compat shim 'cni' (normally vendored at 'pycell4klayout-api', next to 'sg13g2_pycell_lib'), but that directory is missing or appears empty in this install -- likely an uninitialized git submodule. This is a compat shim the PDK itself vendors, not a third-party PyPI dependency klt would need to add."
    }
  ]
}
```

This is the exact JSON shape `klt gen --list-pdk-pcells` emits (see
[`docs/cli/gen.md`](gen.md#pdk-shipped-pcells---list-pdk-pcells----pdk-pcell))
— `pcell-check` is a thin `klt pdk` alias onto the same library function
(`list_pdk_pcells`), not a second implementation. `pcell_lib_dir` is `null`
with both `libraries`/`unavailable` empty, and exit `0`, for a PDK shipping
no `libs.tech/klayout/python/` at all (a real gf180mcuD install) — a
successful "this PDK ships no PyCell library", not an error.

### The `reason` string: missing dependency vs. empty vendored directory

`unavailable[].reason` distinguishes four causes, rather than reporting every
failure with the same generic import-error text:

- **A genuinely missing third-party dependency** (issue #1535,
  `missing_dependency` is non-`null`): `"requires Python module '<name>',
  which is not importable in this environment"` — the fix is installing that
  module per the PDK's own setup docs; klt does not vendor or reimplement it
  (see [`docs/cli/gen.md`](gen.md#phase-1-scope-packages-that-import-with-no-extra-compat-layer)).
- **An empty or near-empty vendored (git-submodule) directory** (issue
  #1610) *nested inside the failing package's own directory tree* — a
  subdirectory that exists but has no files, or whose only file is an
  empty/comment-only `__init__.py`-shaped stub, exactly what an uninitialized
  git submodule mount point looks like on disk: `"vendored submodule
  directory '<package>[/<subpath>]' appears empty -- PDK was likely installed
  from a release tarball that does not include git submodule contents"`.
- **A PDK-bundled compat shim that is missing or empty at its own, separate
  expected location** (issue #1630) — e.g. `sg13g2_pycell_lib`'s
  `pycell4klayout-api`, which sits *beside* the package rather than nested
  inside it, one level deeper than the `sys.path` entry klt normally adds:
  `"requires the PDK's own bundled compat shim '<module>' (normally vendored
  at '<path>', next to '<package>'), but that directory is missing or appears
  empty in this install -- likely an uninitialized git submodule. This is a
  compat shim the PDK itself vendors, not a third-party PyPI dependency klt
  would need to add. The PDK release tarball omits git submodules; populate
  '<path>' from <upstream source and pinned revision>."` (issue #4236 added the
  last sentence; `klt pdk find` reports the same state as `pcell_shim:
  "missing"`) klt already adds this shim's own directory to
  `sys.path` before importing the package that needs it (no manual step
  required once it is populated) — this reason only fires when that
  directory is still missing or empty afterward.
- **A package that reads `USER` when it is imported, with no `USER` set and
  no account entry for the process's uid** (issue #10500) — open_pdks
  gf180mcu's `klayout_api_cells`, whose eFuse module evaluates
  `os.environ["USER"]` at module scope: `"KeyError: 'USER' -- the package
  reads the USER environment variable when it is imported, USER is unset, and
  no account name could be looked up for this process to supply one; set USER
  to the local service account name and retry"`. The fix is the one it names.
  This is the fallback: when `USER` is unset, klt supplies the process's
  account name (Python's `getpass.getuser()`) while each vendor package loads
  and removes it again afterwards, so a service or CI environment loads the
  library as a login shell does. The reason appears only where that lookup
  fails, such as a container running under a uid with no passwd entry. A
  `USER` the caller sets is passed through unchanged.

The second and third cases have the same fix, distinct from the
missing-dependency case: re-fetch the PDK with its submodules initialized
(`git submodule update --init --recursive`, or use a checksum-verified clone
script like [`scripts/fetch-ihp-sg13g2.sh`](../../pdks/README.md) rather than
a plain release-tarball download), not `pip install` anything. When the
failure also names a missing Python module, that fact is reported alongside
the reason for both.

Anything else keeps its own exception text (never a traceback).

## `klt pdk stackup`

A GDSII/OASIS file is 2D: `(layer, datatype)` polygons and no z axis at all.
Handing a layout to an external E&M/field solver therefore always needs a
second input — the process **stack-up**: each conductor's elevation above the
substrate and thickness, each dielectric's z-range and relative permittivity
(ε_r), and each metal's sheet resistance/conductivity. `klt pdk stackup`
emits that, keyed by resolved PDK variant. It closes the open question
[`docs/design/em-field-sim-spike.md`](../design/em-field-sim-spike.md) left
for a follow-up ("where the sky130 stackup table itself lives as a
`klt`-owned asset … or a new `klt pdk stackup` subcommand"), and its
`conductors[]` entries are a natural source for the hand-authored stackup
spec [`klt mom`](mom.md#spec-file) already consumes (`z0_um`/`z1_um`/
`conductivity_S_per_m`, plus the `gds_layer` to read shapes from).

```
$ klt pdk stackup --pdk sky130A
pdk: sky130A (sky130)
corner: nom
thickness_source: curated
tech_lef_count: 2

layer  kind       gds     z0_um   z1_um   t_um  src      Rs_ohm_sq    S_per_m
-----  ---------  -----  ------  ------  -----  -------  ---------  ---------
met5   conductor  72/20  5.3711  6.6311   1.26  curated     0.0285  2.785e+07
via4   via        71/44  4.8661  5.3711  0.505  curated   0.38/cut          -
met4   conductor  71/20  4.0211  4.8661  0.845  curated      0.047  2.518e+07
via3   via        70/44  3.6311  4.0211   0.39  curated   3.41/cut          -
met3   conductor  70/20  2.7861  3.6311  0.845  curated      0.047  2.518e+07
via2   via        69/44  2.3661  2.7861   0.42  curated   3.41/cut          -
met2   conductor  69/20  2.0061  2.3661   0.36  curated      0.125  2.222e+07
via    via        68/44  1.7361  2.0061   0.27  curated    4.5/cut          -
met1   conductor  68/20  1.3761  1.7361   0.36  curated      0.125  2.222e+07
mcon   via        67/44  1.0361  1.3761   0.34  curated    9.3/cut          -
li1    conductor  67/20  0.9361  1.0361    0.1  curated       12.8  7.812e+05

dielectric   material                           z0_um   z1_um    t_um  epsilon_r
-----------  --------------------------------  ------  ------  ------  ---------
passivation  silicon nitride                   5.3711  7.2311  1.8600          -
ild6         silicon dioxide                   4.0211  5.3711  1.3500        3.9
…
pmd          borophosphosilicate glass (BPSG)  0.0000  0.9361  0.9361        3.9

substrate: substrate (silicon), top at z = 0 um, bottom at z = -725 um, epsilon_r = 11.9, resistivity = 10 ohm*cm
```

The stack is emitted top-down in text (the way a cross-section is drawn) and
**bottom-up (ascending z) in JSON**, which is the contract.

IHP's epi-on-bulk wafer is the one layered substrate, so its text output adds
one line per `substrate_layers` element after the homogeneous summary:

```
$ klt pdk stackup --pdk ihp-sg13g2 | grep substrate
substrate: substrate (silicon), top at z = 0 um, bottom at z = -753.75 um, epsilon_r = 11.9, resistivity = 50 ohm*cm
  substrate layer bulk (silicon): z = -753.75 .. -3.75 um, epsilon_r = 11.9, resistivity = 50 ohm*cm
  substrate layer epi (silicon): z = -3.75 .. 0 um, epsilon_r = 11.9, resistivity = 20 ohm*cm
```

### Curated vs. derived: why this is not a pure live parse

`klt pdk em-limits` (above) is a pure live parse and deliberately owns no
table — the install's own files are the only place its data is stated. That
is **not** true here. Verified against a real volare-fetched `sky130A`
(`open_pdks f6eeac7`): the tech LEFs carry `THICKNESS`, `RESISTANCE RPERSQ`
and (on cut layers) a per-cut `RESISTANCE`, but carry **no elevation and no
dielectric constant at all**. The `CAPACITANCE CPERSQDIST`/`EDGECAPACITANCE`
values they do carry already bake geometry and permittivity together into
per-unit-area/edge coefficients, which a field solver cannot consume as an
ε_r. So this command layers two sources and says, per field, which is which:

| Field | Source |
| --- | --- |
| `conductors[].lef_thickness_um` | **Derived live** from the install's tech LEFs (`THICKNESS`) at the selected `--corner`. |
| `conductors[].sheet_resistance_ohm_per_sq` | **Derived live** (`RESISTANCE RPERSQ`, routing layers). Corner-dependent — sky130's `met1` is 0.105/0.125/0.145 Ω/□ at min/nom/max. Where the tech LEF declares none, the family's **curated** published figure instead (`resistance_source: "curated"`, issue #10062). |
| `conductors[].via_resistance_ohm` | **Derived live** (`RESISTANCE`, cut layers — ohms per cut, the only resistance a via layer states), else **curated** on the same terms. |
| `conductors[].conductivity_S_per_m` | **Derived**, `1 / (R_s · thickness)` against the *emitted* thickness, from whichever sheet resistance was reported, so a solver meshing the emitted geometry recovers it exactly. |
| `conductors[].z0_um`, `curated_thickness_um`, `gds_layer` | **Curated** — no tech LEF states an elevation. |
| `dielectrics[]`, `substrate`, `substrate_layers` | **Curated** — no tech LEF states a dielectric or a substrate at all. |

Every curated value is transcribed from a file the open PDK itself ships (or,
for the predictive ASAP7, from its authors' published papers), and
`curated_source.references` names those sources in the output. For sky130 they
are open_pdks' own `libs.tech/magic/sky130A.tech` (its `height <types> <z0>
<thickness>` stanza — the elevation table magic uses for 3D extraction — and
its `defaultareacap` coefficients), `libs.tech/klayout/tech/xsect/sky130.xs`
(dielectric film names/order/thicknesses), and
`libs.tech/klayout/tech/sky130A.map` (GDS layer/datatype). Nothing is NDA'd
and nothing is guessed; the per-entry provenance, including the arithmetic
corroborating ε_r = 3.9 against the same install's own area-capacitance
coefficients, is documented on the `_SKY130_STACKUP` table in
`src/klayout_tools/pdk_stackup_sky130.py` and re-derived in
`tests/test_pdk_stackup.py` (each family's table lives in its own data-only
module next to that arithmetic: `pdk_stackup_sky130.py`, `pdk_stackup_gf180mcu.py`,
`pdk_stackup_ihp.py` and `pdk_stackup_asap7.py`).
Where no open source states a value — sky130's passivation nitride ε_r, every
dielectric's loss tangent, asap7's substrate doping — the field is `null`,
never a guess.

**An uncurated variant is an explicit error, not a partial stack** (exit
`1`): a stackup missing its z axis is not a usable field-solver input, so
`klt pdk stackup --pdk ihp130` (lambdapdk's `ihp130` — a different IHP
process) fails with a message naming which families *are* curated rather than
emitting the electrical half alone. Curated today (issue #10062 added the last
three): `gf180mcu` (issue #1616), `sky130`, `asap7`, `sg13g2` and `sg13cmos5l`,
each matched by variant prefix, so a future `sky130C`/`gf180mcuE` is covered
without a code change. The IHP tables list both their install-directory
spelling (`ihp-sg13g2`) and the bare family name the decks use (`sg13g2`),
since neither is a prefix of the other.

gf180mcu's curated table is a different stack shape, not a renumbered copy of
sky130's: it has **no local-interconnect layer** (no `li1`/`mcon` equivalent —
`met1` is the first conductor) and uniform 0.55 µm lower metal levels rather
than sky130's thin/thick split (the five-metal variants' `met5` is 1.0025 µm).
It also ships no KLayout XSection script analogous to sky130's
`xsect/sky130.xs`, so its dielectric slab boundaries are induced purely from
`libs.tech/magic/<variant>.tech`'s `height` stanza contiguity, and its film
*material* names (`silicon dioxide` throughout) are a generic
BEOL-interlayer-dielectric assumption rather than a name transcribed from a
gf180mcu-specific published source — the per-entry provenance note on
`_GF180MCU_STACKUP` says so explicitly. Its curated ε_r is **4.0**, not
sky130's 3.9 — corroborated the same way, against each variant's own
`libs.tech/magic/<variant>.tech` `defaultareacap` coefficients (the first,
unconditioned "Nominal capacitances" `variants ()` block) — because gf180mcu
is a different, older process node with a different BEOL, not because 3.9 was
assumed to transfer.

**IHP `sg13g2` / `sg13cmos5l`** (issue #10062) are transcribed from one
pinned upstream, IHP-Open-PDK `v.0.4.0` (`266cbed6`, Apache-2.0), and every
number is stated there more than once: the process specifications' "Layer
Thickness Values" tables give the elevations (`TILD0` 640 nm, `TMET1` 420 nm,
`TILD1`–`TILD4` 540 nm, `TMET2`–`TMET5` 490 nm, `TILDTM1` 850 nm, `TTM1`
2 µm, `TILTM2` 2.8 µm, `TTM2` 3 µm, `TPASS1` 1.5 µm oxide + `TPASS2` 0.4 µm
SiN), IHP's own KLayout XSection script `xsect/sg13g2_for_EM.xs` and its
openEMS/Palace solver stackups repeat the same z axis, and the ITF files
(`libs.tech/parasitics/itf/<process>_typ.itf`) carry the ε_r (4.1 on every
oxide, 6.6 on the nitride passivation), the sheet and per-via resistances, and
dielectric thicknesses that equal each embedded conductor plus the gap above
it — the arithmetic that shows they describe one stack. `sg13cmos5l` is the
CMOS-only variant: the same levels up to `Metal4`, then `TopVia1` straight to
`TopMetal1` (no `Metal5`, `Via4`, `TopVia2` or `TopMetal2`). Conductors keep
the tech LEF's own spelling (`Metal1` … `TopMetal2`), the first conductor is
`Metal1` (no contact level), and unlike sky130 the passivation's ε_r is
published (6.6, not `null`). IHP is also the first family whose wafer is
layered: see "`substrate_layers`" below.

**ASAP7** (issue #10062) is a *predictive* PDK whose BEOL is stated by its
authors' papers rather than an install file: the MEJ paper shipped in
`asap7_pdk_r1p7` gives the 2:1 metal aspect ratio and the Table 1 widths
(M1–M3 18 nm, M4–M5 24 nm, M6–M7 32 nm, M8–M9 40 nm, so 36 / 48 / 64 / 80 nm
thick), ISQED 2017 Table II the 1.1× isolator heights, the low-k ILD
ε_r = 2.9 and the sheet/via resistances (1.20 / 0.77 / 0.50 / 0.36 Ω/□;
17.2 / 11.8 / 8.2 / 6.3 Ω, the latter corroborated exactly by OpenROAD's
`setRC.tcl`), and the PDK layer map the GDS layers. Its 1× tech LEF is pure
geometry, so **every** reported asap7 number is curated and each conductor's
`resistance_source` is `curated`. Where no open source states a quantity it is
`null`, never a guess: the substrate doping (`resistivity_ohm_cm`), the wafer
thickness (`z0_um`) and the PMD/MOL height under M1 — which is why asap7's
`z = 0` is the *bottom of M1*, the lowest published interface, not the silicon
surface. `V9` and `Pad` are not emitted (no published width for either), and
the top slab stops at M9's top (no published passivation over it).

### `substrate_layers`: a layered wafer, additively (issue #10062)

`substrate` is unchanged and stays the single homogeneous block every existing
reader consumes. `substrate_layers` is the additive bottom-to-top view of the
same wafer, one element per physical layer, with the same field set as
`substrate`: for a uniform bulk (sky130, gf180mcu, asap7) it is exactly
`[substrate]`; for IHP it is two contiguous elements sharing a boundary at
z = −3.75 µm — `bulk` (−753.75 … −3.75 µm, 50 Ω·cm) and `epi` (−3.75 … 0 µm,
20 Ω·cm), each with ε_r = 11.9, exactly as IHP's process specification draws
the wafer and as its openEMS/Palace stackups model it (`Substrate`
Conductivity 2.0 S/m, `EPI` 5.0 S/m, `EPI` dielectric 3.75 µm). The legacy
IHP `substrate` carries the **bulk** figure (IHP's own "Substrate Resistivity
RSBLK", target 50 Ω·cm) over the whole interval, because a consumer that must
treat the wafer as one homogeneous half-space — `klt extract`'s
spreading-resistance estimate — is dominated by the bulk for every current
path longer than the epi is thick; the epi's 20 Ω·cm exists only in
`substrate_layers`. A layered solver consumes `substrate_layers` directly
(that is the `klt mom` work tracked in #10058); nothing that reads `substrate`
has to change.

### Variant resolution: a family is not one stack

The curated geometry is keyed by the **resolved variant**, not only by its
family, because same-family variants do not share a BEOL (issue #10063):

| Variant | Curated geometry | Source (open_pdks `f6eeac7`) |
| --- | --- | --- |
| `sky130A` | `via` (via1) 0.27 µm, `met2`–`met5` at 2.0061–5.3711 µm | `sky130A.tech` `height` stanza, lines 5051–5069 |
| `sky130B` | ReRAM `via` (via1) **0.565 µm**; `met2`–`met5` and `via2`–`via4` lifted **+0.295 µm** (`met5` at 5.6661, passivation top at 7.5261) | `sky130B.tech` `height` stanza, lines 5078–5096 |
| `gf180mcuA` | **3** metals (`met1`–`met3`); top slab `ild4` ends at 4.08 µm | `gf180mcuA.tech`, lines 3030–3034 |
| `gf180mcuB` | **4** metals (`met1`–`met4`); top slab `ild5` ends at 5.23 µm | `gf180mcuB.tech`, lines 3118–3124 |
| `gf180mcuC` | 5 metals, `met5` 1.0025 µm | `gf180mcuC.tech`, lines 3279–3287 |
| `gf180mcuD` | 5 metals, `met5` 1.0025 µm (same stanza as C) | `gf180mcuD.tech`, lines 3279–3287 |

IHP's `sg13g2` and `sg13cmos5l` tables also resolve their exact
`ihp-sg13g2` and `ihp-sg13cmos5l` install names, and ASAP7 resolves
`asap7` directly.

`sky130A` and `gf180mcuD` are each their **family's default table**. Any
other same-family name resolves to it, with a `warnings` entry saying so
(`no curated table for variant '…': reporting the … family default
geometry, transcribed from …; its metal inventory and elevations may not
match this variant`). That covers:

- **An install with the exact bare name** — a directory literally named
  `sky130` or `gf180mcu` (the legacy layout). It keeps the `sky130A` /
  `gf180mcuD` coordinates byte-for-byte and reads its own tech LEFs.
- **A future same-family suffix** — `sky130C`, `gf180mcuE` — which is
  reported with the family default and the warning above rather than an
  error. Treat such a report as default geometry until a variant table is
  curated for it.

A bare `sky130` / `gf180mcu` **selector is an install name, not an alias**.
`--pdk sky130` requires an install whose resolved name is exactly `sky130`;
against a root holding only suffixed variants (`sky130A`, `sky130B`, …) it
is the ordinary `PdkNotFoundError` (exit `1`), including when the root holds
only the default variant — it is never guessed into `sky130A`/`gf180mcuD`.

**Which variant is resolved** is `klt pdk find`'s rule, unchanged:

1. an explicit `--pdk <variant>` beats `$PDK`;
2. otherwise `$PDK`, when set;
3. otherwise the first variant in sorted order at the first matching root
   (`gf180mcuA` beside `gf180mcuB`–`D`; `sky130A` beside `sky130B`).

`--pdk-root` pins the root and is then the **only** root searched (`$PDK_ROOT`
and the store search are ignored), but it does not choose the variant. The
curated geometry and the live tech-LEF overlay always come from the **same**
resolved variant — a root holding all four gf180mcu variants with no selector
reports `gf180mcuA`'s three metals and `gf180mcuA`'s own LEFs, never the
family's five-metal table.

```
$ klt pdk stackup --pdk sky130B   # vs. sky130A, above
pdk: sky130B (sky130)
…
met5   conductor  72/20  5.6661  6.9261   1.26  curated     0.0285  2.785e+07
via4   via        71/44  5.1611  5.6661  0.505  curated   0.38/cut          -
…
met2   conductor  69/20  2.3011  2.6611   0.36  curated      0.125  2.222e+07
via    via        68/44  1.7361  2.3011  0.565  curated   4.5/cut          -
met1   conductor  68/20  1.3761  1.7361   0.36  curated      0.125  2.222e+07
```

sky130B's via1 *resistance* is not part of the shift: `via_resistance_ohm`
is live-derived, and a real sky130B install states `RESISTANCE 4.50` in its
`nom` tech LEFs (as sky130A does) and `9.00` in separate
`*__rram__nom.tlef` files — `--corner rram__nom` reports the doubled value.

### `--corner` and `--thickness`

`--corner` (default `nom`) selects which parasitic corner's tech LEFs the
live-derived fields are read from; `available_corners` reports every corner
the install actually ships. A corner no tech LEF provides is **not** an error
— the curated geometry is still emitted, the electrical fields use the
curated resistance where available (otherwise `null`), and a warning
names the available corners.

`--thickness` selects which of two published film thicknesses drives the
emitted geometry (`thickness_um`, and therefore `z1_um`). open_pdks states
sky130's `met1` as **0.36 µm** in its magic elevation table (the
3D-extraction geometry) and **0.35 µm** in its tech LEFs (the P&R
RC-estimation value):

- `curated` (default) — the elevation table's value. The stack is **gap-free**:
  each level's `z1_um` is exactly the next level's `z0_um`.
- `tech-lef` — the install's own declared `THICKNESS`. ~10 nm thinner per
  metal, which leaves each metal short of the via above it; a solver would
  mesh that as an open circuit, which is why it is not the default.

Both readings are always reported (`curated_thickness_um` /
`lef_thickness_um`) whichever is selected, and any disagreement between them
is always listed in `warnings`. A layer no tech LEF declares a `THICKNESS`
for (every cut layer) falls back to its curated value per-layer rather than
emitting a null-thickness slab.

The same two modes apply to every variant, and the spread is largest on a
gf180mcu **top metal**, where the magic elevation table and the tech LEF
disagree far more than sky130's ~10 nm:

| Variant | Top metal | `curated_thickness_um` (magic) | `lef_thickness_um` (GF tech LEF) |
| --- | --- | --- | --- |
| `gf180mcuA` | `met3` | 0.55 | 3.035 |
| `gf180mcuB` | `met4` | 0.55 | 1.19 |
| `gf180mcuC` | `met5` | 1.0025 | 0.99 |
| `gf180mcuD` | `met5` | 1.0025 | 1.19 |

The default `curated` mode keeps each variant's stack gap-free and reports
the LEF figure beside it with the usual `differs from the curated stack
thickness` warning. `tech-lef` mode drives the top metal's `z1_um` from the
LEF instead, so on `gf180mcuA` the top of the stack is no longer flush with
the curated top slab — the documented `not flush` consequence, which is why
`curated` remains the default. A real install ships several cell libraries'
tech LEFs, and they can disagree with each other too (the OSU libraries
state 0.54 for `gf180mcuA`'s `Metal3` where the GF libraries state 3.035);
the existing cross-library rule applies: the more resistive (thinner)
reading is reported, `agrees.thickness_um` is `false`, and a warning names
the field.

### JSON schema

```json
{
  "schema_version": 1,
  "pdk": "sky130A",
  "root": "/home/u/.volare",
  "family": "sky130",
  "corner": "nom",
  "thickness_source": "curated",
  "available_corners": ["max", "min", "nom"],
  "curated_source": {
    "description": "sky130 BEOL stack-up (local interconnect through met5)",
    "references": ["open_pdks …/libs.tech/magic/<variant>.tech -- `height` stanza …"]
  },
  "sources": [
    {
      "cell_library": "sky130_fd_sc_hd",
      "corner": "nom",
      "tech_lef": "/…/sky130_fd_sc_hd__nom.tlef"
    }
  ],
  "substrate": {
    "name": "substrate",
    "material": "silicon",
    "z0_um": -725.0,
    "z1_um": 0.0,
    "resistivity_ohm_cm": 10.0,
    "permittivity": 11.9,
    "loss_tangent": null,
    "source": "permittivity: relative permittivity of crystalline silicon at 300 K …"
  },
  "substrate_layers": [
    {
      "name": "substrate",
      "material": "silicon",
      "z0_um": -725.0,
      "z1_um": 0.0,
      "resistivity_ohm_cm": 10.0,
      "permittivity": 11.9,
      "loss_tangent": null,
      "source": "permittivity: relative permittivity of crystalline silicon at 300 K …"
    }
  ],
  "conductors": [
    {
      "name": "met1",
      "kind": "conductor",
      "material": "aluminium",
      "lef_layer": "met1",
      "gds_layer": "68/20",
      "z0_um": 1.3761,
      "z1_um": 1.7361,
      "thickness_um": 0.36,
      "thickness_source": "curated",
      "curated_thickness_um": 0.36,
      "lef_thickness_um": 0.35,
      "sheet_resistance_ohm_per_sq": 0.125,
      "via_resistance_ohm": null,
      "resistance_source": "tech-lef",
      "conductivity_S_per_m": 22222222.22,
      "agrees": {
        "thickness_um": true,
        "sheet_resistance_ohm_per_sq": true,
        "via_resistance_ohm": null
      }
    }
  ],
  "dielectrics": [
    {
      "name": "ild3",
      "material": "silicon dioxide",
      "z0_um": 1.3761,
      "z1_um": 2.0061,
      "thickness_um": 0.63,
      "permittivity": 3.9,
      "loss_tangent": null,
      "note": null
    }
  ],
  "warnings": ["met1: tech LEF THICKNESS 0.35 um differs from …"]
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | `1`. Versioned per command (see [`docs/json-contract.md`](../json-contract.md)). |
| `pdk`, `root` | string | The resolved variant and install root, exactly as `klt pdk find` reports them. The curated geometry and the live LEF overlay both come from this one resolved variant. |
| `family` | string | The curated family this variant matched (`"sky130"`). Family-level only: the geometry itself is per variant (see "Variant resolution" above). |
| `corner` | string | The parasitic corner requested via `--corner`. |
| `thickness_source` | string | The `--thickness` mode requested (`"curated"` \| `"tech-lef"`). Per-layer effective source is `conductors[].thickness_source`. |
| `available_corners` | array of string | Every corner suffix found across the install's tech LEFs, sorted. |
| `curated_source` | object | `{description, references}` — the published, open sources the curated fields were transcribed from, for the resolved variant (or for the family default when the variant has no table of its own — `warnings` says which). |
| `sources` | array of object | `{cell_library, corner, tech_lef}` per tech LEF actually parsed (same shape as `em-limits`). Empty when the install ships none. |
| `substrate` | object | `{name, material, z0_um, z1_um, resistivity_ohm_cm, permittivity, loss_tangent, source}`. Unchanged since issue #2560 and still the block every existing reader consumes. `z1_um` is the elevation origin (`0.0`). `z0_um` is the nominal *physical* wafer thickness (negative, below the origin; SEMI M1 200 mm, -725 um for sky130/gf180mcu; IHP's own published 750 um bulk + 3.75 um epi = -753.75; `null` for asap7, which publishes none). It is **not** an effective depth for spreading-resistance calculations: treat it as an upper bound and choose an effective depth yourself — an open modeling question the `source` string documents explicitly rather than resolving (issue #2560). For asap7 the origin is the *bottom of M1*, not the silicon surface: the PMD/MOL height between them is unpublished, and the `source` says so. |
| `substrate.resistivity_ohm_cm` | float \| null | Bulk resistivity in Ω·cm. No open sky130/gf180mcu source publishes a doping/resistivity figure, so for them this is a labeled textbook-typical value for a lightly-doped p-type CMOS substrate (for sky130, the lightly-doped p-epi layer, not the heavily-doped P+ handle wafer that makes up most of the `z0_um` depth), not a process-specific measurement — see `source` for the full caveat (issue #2560). For IHP it is the published bulk figure, 50 (`RSBLK` target); the 20 Ω·cm epi is reported only in `substrate_layers`. For asap7 it is `null`: no open source states a doping, and no typical value is substituted. |
| `substrate_layers` | array of object | **Additive** (issue #10062): the same wafer bottom-to-top, one element per physical layer, each with exactly the `substrate` field set (`{name, material, z0_um, z1_um, resistivity_ohm_cm, permittivity, loss_tangent, source}`). Always present: `[substrate]` for a uniform bulk (sky130, gf180mcu, asap7); two contiguous elements for IHP — `bulk` (-753.75 … -3.75 um, 50 Ω·cm) and `epi` (-3.75 … 0 um, 20 Ω·cm), ε_r 11.9 — sharing their boundary at the bulk–epi interface and together spanning exactly the `substrate` interval. It is PDK report data for the layered `klt mom` substrate solver tracked in #10058 ([`mom.md`](mom.md#deriving-a-stackup-from-an-installed-pdk)); the MVP solver does not read it yet. |
| `conductors` | array of object | Every conductor/via level, **ascending z**. |
| `conductors[].kind` | string | `"conductor"` (routing metal) or `"via"` (cut layer). |
| `conductors[].gds_layer` | string \| null | `"<layer>/<datatype>"` — the GDS layer this level's shapes live on, so the entry can be turned straight into a [`klt mom`](mom.md#spec-file) `stackup[]` entry. |
| `conductors[].z0_um`, `z1_um`, `thickness_um` | float | The emitted geometry. `z1_um == z0_um + thickness_um` always. |
| `conductors[].thickness_source` | string | Which reading `thickness_um` used for **this** layer (`"curated"` \| `"tech-lef"`). |
| `conductors[].curated_thickness_um`, `lef_thickness_um` | float \| null | The two published readings. `lef_thickness_um` is `null` when no tech LEF at the selected corner declares one (always the case for cut layers). |
| `conductors[].sheet_resistance_ohm_per_sq` | float \| null | Live-derived `RESISTANCE RPERSQ` when the tech LEF declares it; otherwise the curated published figure where the family's table states one (IHP's ITF, asap7's ISQED Table II — issue #10062). `null` on cut layers and where neither source states one (sky130/gf180mcu without a tech LEF). `resistance_source` says which. |
| `conductors[].via_resistance_ohm` | float \| null | Live-derived per-cut `RESISTANCE`, else the curated published per-via figure on the same terms. `null` on routing layers and where neither source states one. |
| `conductors[].resistance_source` | string \| null | **Additive** (issue #10062): `"tech-lef"` when the install's tech LEF declared the resistance (it always wins when it does); `"curated"` when it did not and the curated table reports the upstream PDK's own published figure instead — every asap7 conductor, since its 1× tech LEF is pure geometry — with a warning naming each reported value; `null` when neither states one. |
| `conductors[].conductivity_S_per_m` | float \| null | `1 / (R_s · thickness_um · 1e-6)`, from whichever `sheet_resistance_ohm_per_sq` was reported. `null` whenever `sheet_resistance_ohm_per_sq` is. Spelled the same way [`klt mom`](mom.md#spec-file)'s `conductivity_S_per_m` is, deliberately. |
| `conductors[].agrees` | object | `{thickness_um, sheet_resistance_ohm_per_sq, via_resistance_ohm}`, each `true`/`false`/`null` — whether every tech LEF at this corner that declared the field agreed. `null` means no source declared it. On a disagreement the **more resistive** reading is reported (min thickness, max resistance) and a warning is emitted, so a disagreement never silently flatters the electrical model. |
| `dielectrics` | array of object | A contiguous z partition from the table's elevation origin to the top of the stack, **ascending z**. Conductors are *embedded in* these slabs — the slab states what fills the space laterally between wires on that level, not only between levels. |
| `dielectrics[].permittivity` | float \| null | Relative permittivity (ε_r). `null` where no open PDK source states one. |
| `dielectrics[].loss_tangent` | float \| null | Always `null` today: no curated family's open sources publish a dielectric loss tangent (the `DielectricLossTangent="0"` of IHP's solver stackups is the solver's lossless-material default, not a characterization). |
| `dielectrics[].note` | string \| null | A caveat about this slab's model where one applies (e.g. sky130's passivation is deposited conformally over the top metal, so treating the whole level as one uniform slab is an approximation). |
| `warnings` | array of string | Non-fatal findings: family-default fallback (the resolved variant has no table of its own), curated/tech-LEF thickness disagreement, cross-library disagreement, curated resistance used, no tech LEF found, requested corner not shipped. Never affects the exit code. |

### Scope: BEOL only

The emitted stack covers the **BEOL** — local interconnect (`li1`) through
the top metal (`met5`) — plus the pre-metal dielectric and passivation, over
a substrate reference plane at `z = 0`, for a sky130 variant; a gf180mcu
variant's stack runs from `met1` to *its own* top metal (`met3` on
`gf180mcuA`, `met4` on `gf180mcuB`, `met5` on `gf180mcuC`/`D`) and ends at
that metal's top. FEOL conductors (poly and below) are
deliberately excluded: open_pdks' `height` stanza states its FEOL entries in
an origin that is not consistent with its own BEOL entries, so transcribing
them into one coordinate system would emit a stack that is *wrong* rather
than merely incomplete. sky130's redistribution layer (magic `mrdl`) is
likewise omitted — it appears in neither the tech LEFs nor `sky130A.map`, so
neither its electrical model nor its GDS layer could be stated.

IHP's tables start at `Metal1` the same way gf180mcu's do (the `Cont`,
`GatPoly` and `Activ` levels are FEOL and are not emitted; the MIM capacitor
inside the `TopVia1` level is below what one slab per level can resolve), and
their `z = 0` is the silicon surface, the origin of IHP's own EM cross-sections.
asap7's `z = 0` is the exception to "a substrate reference plane at `z = 0`":
it is the bottom of M1, because no open ASAP7 source states the PMD/MOL height
between the silicon surface and M1. Its elevations are therefore exact relative
to one another and unquantified relative to the true surface.

## Library API

The importable half lives in `src/klayout_tools/pdk.py` — block repos import
these instead of re-implementing the lookup in Python:

```python
from klayout_tools.pdk import (
    find_pdk,
    list_pdks,
    list_cell_libraries,
    list_hard_macro_libraries,
    list_corners,
    em_limits,
    PdkNotFoundError,
)

info = find_pdk(variant="sky130A")  # same dict `klt pdk find` emits
models = info["assets"]["ngspice"]

try:
    info = find_pdk()
except PdkNotFoundError as exc:
    ...  # exc carries the actionable, search-order-naming message

everything = list_pdks()  # same dict `klt pdk list` emits

cells = list_cell_libraries(variant="sky130A")  # same dict `klt pdk cells` emits
cells_checked = list_cell_libraries(
    variant="sky130A", supply=1.8
)  # + "compatible"/"any_compatible"

macros = list_hard_macro_libraries(
    variant="sky130A"
)  # same dict `klt pdk macros` emits

corners = list_corners(variant="gf180mcuD")  # same dict `klt pdk corners` emits

em = em_limits(variant="gf180mcuD")  # same dict `klt pdk em-limits` emits
```

`pcell-check`'s library function is the one exception to "everything lives in
`klayout_tools.pdk`": it is `list_pdk_pcells`, in `klayout_tools.pdk_pcell`
alongside the rest of that module's vendor-PCell machinery (`--pdk-pcell`'s
`generate_pdk_pcell`, issue #1535):

```python
from klayout_tools.pdk_pcell import PdkPCellError, list_pdk_pcells

# same dict `klt pdk pcell-check` emits
try:
    report = list_pdk_pcells(variant="ihp-sg13g2")
except PdkPCellError as exc:
    ...  # exc carries the actionable message; PdkPCellError subclasses GenError
```

`stackup`'s library function is likewise its own module — it is `stackup`, in
`klayout_tools.pdk_stackup`, alongside the curated per-variant cross-section
tables it reads (see "Curated vs. derived" and "Variant resolution" above):

```python
from klayout_tools.pdk_stackup import PdkStackupError, stackup, supported_families

# same dict `klt pdk stackup` emits
report = stackup(variant="sky130A", corner="nom")  # PdkNotFoundError if no install
report = stackup(variant="sky130A", thickness="tech-lef")  # install's own THICKNESS
report = stackup(variant="sky130B")  # that variant's own geometry + its own LEFs
report = stackup()  # $PDK, else the first sorted variant at the first matching root

try:
    stackup(variant="ihp130")
except PdkStackupError as exc:
    ...  # "no curated stackup for PDK variant 'ihp130' … Curated families: asap7, gf180mcu, sg13cmos5l, sg13g2, sky130"

supported_families()  # ["asap7", "gf180mcu", "sg13cmos5l", "sg13g2", "sky130"]
```

`stackup(variant, root)` resolves the install exactly as `find_pdk(variant,
root)` does — an explicit `variant` beats `$PDK`, `root` pins the only root
searched — so a bare `variant="sky130"` needs an install named exactly that
and raises `PdkNotFoundError` otherwise; it is never an alias for `sky130A`.

`PdkStackupError` is deliberately distinct from `PdkNotFoundError`: "there is
no PDK here" and "there is a PDK here, but this repo has not curated its
cross-section" are different problems with different fixes, even though both
surface as the same exit-code-`1` error envelope. An unknown `thickness`
argument raises `ValueError` (the CLI rejects it at argparse, exit `2`).

`find_pdk(variant=None, root=None)` and `list_pdks(root=None)` return the exact
payload dicts the CLI emits (the `layers_report()` pattern), and `find_pdk`
raises `PdkNotFoundError` — carrying the actionable message — when nothing
resolves. `find_pdk`'s payload always includes `broken_symlinks` (issue
#1406, see above); there is no separate library function for `klt pdk
check` — it is a thin CLI wrapper that inspects `find_pdk()`'s own
`broken_symlinks` field and turns a non-empty list into a non-zero exit.
The `env` verb covers the shell/Tcl/rc-file side by exporting into the
process environment. `list_cell_libraries(variant=None, root=None,
supply=None)` follows the same shape and also raises `PdkNotFoundError` when
no PDK install resolves; `supply` is optional and adds the compatibility
verdict fields documented above. `list_hard_macro_libraries(variant=None,
root=None)` follows the same shape (and the same `PdkNotFoundError`
behavior) for hard-macro IP libraries. `list_corners(variant=None,
root=None)` also follows the same shape and raises `PdkNotFoundError` when no
PDK install resolves at all — but an *unsupported* PDK family, or a
recognised one missing its `ngspice` asset or golden model deck, returns an
empty `corners`/`corner_names` result rather than raising, with `status`
naming which (see "`status`: telling the empty answers apart" above).
`em_limits(variant=None, root=None)` also
follows the same shape and raises `PdkNotFoundError` when no PDK install
resolves at all — a variant shipping no `libs_ref` asset, or one whose
libraries ship no `techlef/` directory at all, returns an empty
`sources`/`layers`/`disagreements` result rather than raising.

### Stream vs. tech-LEF dbu resolution (`resolve_output_dbu` vs. `resolve_pdk_dbu`, issue #5721)

Two further library functions answer the database-unit question, and they are
deliberately **two** functions, because a PDK can legitimately carry two
different dbu answers:

```python
from klayout_tools.pdk import resolve_pdk_dbu
from klayout_tools.pdk_output_dbu import required_stream_dbu, resolve_output_dbu

info = find_pdk(variant="gf180mcuA")

resolve_pdk_dbu(info)  # 0.0005 -- the tech LEF's DATABASE MICRONS 2000 truth
resolve_output_dbu(info)  # 0.001  -- the dbu a *stream for* this PDK must be at
required_stream_dbu(info)  # 0.001 for gf180mcu; None when the family declares none

asap7 = find_pdk(variant="asap7A")
resolve_pdk_dbu(asap7)  # 0.001 -- the pinned asap7_tech.lef's DATABASE MICRONS 1000
resolve_output_dbu(asap7)  # 0.00025 -- the FinFET extraction deck's own grid
required_stream_dbu(asap7)  # 0.00025 for asap7
```

- **`resolve_pdk_dbu(pdk_info)`** is the tech LEF's `DATABASE MICRONS` truth
  — the finest value declared across the family-wide `libs.ref/*/techlef/`
  set, or `None` (never an exception) when nothing readable declares one. It
  is what a DEF *reader* must be configured with: a DEF's coordinates for
  gf180mcu are in 1/2000 µm units, and re-interpreting them at another dbu
  moves geometry. `klt place-and-route`'s DEF→GDS merge uses it, unchanged
  by #5721.
- **`resolve_output_dbu(pdk_info)`** is "what dbu a GDS/OASIS stream *for*
  this PDK must be written at": the family's entry in
  `_REQUIRED_STREAM_DBU_UM` when it declares one — **gf180mcu: `0.001`**,
  because the family's native DRC runset enforces an exact-equality `DBU`
  rule (`rule_decks/geom.rb`: `extent.output('DBU', ...) if dbu != 0.001`)
  that rejects a 0.0005 stream whole-cell, and **asap7: `0.00025`**
  (issue #12081), because its packaged FinFET extraction deck measures at
  that dbu and refuses the tech LEF's own 0.001 (`finfet_dbu_mismatch`) —
  the first requirement that *refines* past the LEF rather than coarsening
  onto it — falling through to `resolve_pdk_dbu` for every family with no
  declared requirement, and returning `None` exactly where `resolve_pdk_dbu`
  would. `klt gen` writes at it (see
  [`gen.md`](gen.md)'s "Output database unit (dbu)"), where the fall-through
  reproduces the pre-#5721 stream byte-for-byte.
- **`required_stream_dbu(pdk_info)`** is that answer's narrower half: only a
  *declared* requirement, `None` with no fall-through. `klt gen-compose`
  resolves its composed-dbu target with it, because compose's own fallback
  when no requirement is declared is the *finest block's* dbu (issue #1514)
  — falling through to the tech LEF there would silently replace that
  refinement target for every family whose install ships a readable tech
  LEF (see [`gen-compose.md`](gen-compose.md)'s "Reconciling mismatched
  `dbu`s").

Why the two disagree on gf180mcu and both are still kept: the tech LEF's
`DATABASE MICRONS 2000` is LEF headroom nothing in the install uses (every
GDS the gf180mcu install itself ships is at 0.001, and so is the runset's own
rule), while its DEFs really are authored in 1/2000 µm units. Collapsing the
answers into one function — e.g. reusing the curated deck's
`get_nominal_dbu` — would make the next PDK's requirement unexpressible
(that helper means "the dbu klt's deck transcribed thresholds against", and
it raises for every family without a registered DRC deck — asap7's entry is
its *extraction* deck's grid, which that registry does not carry). Keep
writing streams at `resolve_output_dbu` and reading DEFs at
`resolve_pdk_dbu`.

## Exit codes and errors

| Exit code | Meaning |
| --------- | ------- |
| `0` | Success — payload (or `export` lines) on stdout. `list` with no installs is still `0`; `macros`/`cells`/`em-limits` with no matching library is still `0`; `corners` with an unsupported PDK family or no resolvable model deck is still `0` (its `status` field says which); `cells` with `--supply` matching at least one library is `0`; `check` on a resolved install with no dangling symlinks is `0`; `pcell-check` on a variant shipping no PyCell library, or whose PyCell packages all imported cleanly, is `0`; `stackup` on a curated family is `0` even when the install ships no tech LEF to derive the electrical fields from (curated geometry plus a warning). |
| `1` | `find`/`env`/`check`/`cells`/`macros`/`corners`/`em-limits`/`pcell-check`/`stackup` resolved no PDK install — **or** `stackup` resolved one whose family has no curated cross-section table (see "`klt pdk stackup`" above) — **or** `asap7-models` could not publish a root whose every model matches its pin (a model could not be fetched, or the fetched bytes are not the pinned model; see "`klt pdk asap7-models`" above). Actionable error on stderr; stdout empty. |
| `2` | Usage error (bad `--format`, `klt pdk` with no subcommand, or `asap7-models --from` with a URL base that is not `https://`, `http://` or `file://`) — from argparse, or the same code for the `--from` check. |
| `3` | `cells --supply <volts>` ran fine, but no library is compatible with the stated supply (see "Compatibility verdict" above). |
| `4` | `check` resolved an install, but one or more of its asset directories contain a dangling symlink (see "Dangling symlinks" above). |
| `5` | `pcell-check` resolved an install, but one or more of its KLayout PyCell packages could not be imported here (see "`klt pdk pcell-check`" above). |
| `6` | `find`/`check --expect-version` or `check --expect-bundle-sha256` ran fine, but the installed PDK identity (or the recorded bundle sha256) is a `mismatch` or `unknown` against the supplied value (see "Asserting a pin" / "Asserting a bundle"). `check`'s `4` takes precedence. |

On a `find`/`env` failure the error names the search order tried and points at
a concrete way to install a PDK, so a downstream tool never crashes deep in a
log with a mysterious path error:

```json
{
  "schema_version": 1,
  "error": {
    "command": "pdk find",
    "message": "no supported-layout PDK install (open_pdks, or a flat single-PDK install like IHP-Open-PDK's SG13G2) was found. Searched, in order: PDK_ROOT environment variable (/opt/pdk), search root: ~/.ciel (/home/u/.ciel), ... Point $PDK_ROOT (or --pdk-root) at an install, or install one, e.g. `ciel enable --pdk-family sky130 <version>` (or build open_pdks with `make install`)."
  }
}
```

See [`docs/json-contract.md`](../json-contract.md) for the envelope shared
across all `klt` commands. **Gate on the payload's own verdict, not the
exit code** — these codes are additive (a future release may add a new one
above `6`), and the exit code is only a shortcut derived from the payload's
own fields, which are authoritative; see that document's "Exit codes"
section.

## Worked example

```bash
# What variants do I have, and where?
$ klt pdk list
root: /usr/share/pdk  (PDK_ROOT environment variable)
  sky130A  open_pdks 0fe599b; sky130 41c0908
  sky130B  -

# Point a simulation harness at the device models:
$ klt pdk find --pdk sky130A --format json | jq -r '.assets.ngspice'
/usr/share/pdk/sky130A/libs.tech/ngspice

# Make an interactive session use the same install the scripts picked:
$ eval "$(klt pdk env --pdk sky130A)"
$ echo "$PDK_ROOT $PDK"
/usr/share/pdk sky130A

# Pin the ASAP7 RVT/TT Verilog cell models for a gate-level run: fetch,
# SHA-256-check and print the root that request.pdk.root takes
$ klt pdk asap7-models | head -n 1
root: /home/u/.cache/klt/pdk-models/asap7sc7p5t_rvt-tt-f970bd3c3292
$ klt pdk asap7-models --format json | jq -r .pdk
{
  "variant": "asap7",
  "root": "/home/u/.cache/klt/pdk-models/asap7sc7p5t_rvt-tt-f970bd3c3292",
  "cell_library": "asap7sc7p5t_rvt"
}

# Gate a block's decision record: does a 1.8V core-logic supply have a
# matching standard-cell library on this PDK? (non-zero exit if not)
$ klt pdk cells --pdk sky130A --supply 1.8 || echo "no compatible library"

# Before sweeping PVT corners on a design, check which ones the PDK ships,
# and flag any corner that would silently leave a device family at typical:
$ klt pdk corners --pdk gf180mcuD --format json \
    | jq -r '.corners[] | select(.complete == false) | .corner'
fs
sf

# CI gate: fail the build if the resolved install ships any dangling
# symlink (e.g. a standalone `ihp-sg13cmos5l` clone missing its sibling
# `ihp-sg13g2` checkout, issue #1406):
$ klt pdk check --pdk ihp-sg13cmos5l || echo "PDK install is broken"

# CI gate: fail the build if the resolved install's own KLayout PCell
# packages don't actually import here -- surfaces a missing third-party
# compat layer or an empty (uninitialized) vendored git submodule directory
# without having to invoke `klt gen`:
$ klt pdk pcell-check --pdk ihp-sg13g2 || echo "PDK PyCell library is unusable here"

# Hand a field solver the z axis a GDS file does not carry -- every metal's
# elevation, thickness and conductivity at the worst-case parasitic corner:
$ klt pdk stackup --pdk sky130A --corner max --format json \
    | jq -r '.conductors[] | select(.kind == "conductor")
             | "\(.name) \(.z0_um)..\(.z1_um) um  \(.conductivity_S_per_m) S/m"'
li1 0.9361..1.0361 um  588235.2941176471 S/m
met1 1.3761..1.7361 um  19157088.12260537 S/m
…

# `klt mom` can resolve a stackup from this data directly -- a spec's
# `"stackup_from_pdk": {"pdk": "sky130A", "layers": ["met4", "met5"]}` field
# expands into the same per-conductor entries this report carries, with no
# hand-authored transcription step; see docs/cli/mom.md's "Deriving a
# `stackup` from an installed PDK" section (issue #1617).
```
