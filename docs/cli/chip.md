# `klt chip`

Chip assembly in stages, driven by JSON documents with one job each: a **die**
file that is the only source of slot geometry, an **I/O library** description
that holds what LEF, Liberty and GDS do not, and a **request** that holds
intent and no geometry. Each stage is separately falsifiable and returns its
own result envelope. The contract is
[`docs/design/chip-assembly.md`](../design/chip-assembly.md); this page
documents what has shipped.

```
klt chip check <document> [--pdk <variant>] [--pdk-root <root>] [-o <dir>] [--format text|json]
klt chip ring <request> [--pdk <variant>] [--pdk-root <root>] [-o <dir>] [--format text|json]
```

| Stage | What it does | Status |
| ----- | ------------ | ------ |
| `check` | Validates an I/O library description against the LEF, Liberty and GDS of its source. Seconds; no DRC or LVS. | **shipped** (library part, issue #11567) |
| `check` (request part) | Validates the request, the die file and the library against each other and against every block's stream and socket. | later phase |
| [`ring`](#klt-chip-ring) | Builds the pad ring from a die file and a request: GDS, DEF, Verilog and SPICE, with every side's rails verified on the written metal. | **shipped** (issue #11568) |
| `interface`, `assemble`, `signoff`, `run` | See design note section 2. | later phases |

A stage that has not shipped is not registered: `klt chip --help` lists only
`check` and `ring`.

## `klt chip check`

```
klt chip check <document> [--pdk <variant>] [--pdk-root <root>] [-o <dir>] [--format text|json]
```

Loads a [`klt.io_library/1`](../schemas/io-library.schema.json) I/O library
description, resolves where its cells' views come from (`source`), reads every
cell's LEF, the Liberty corner and the GDS, and **verifies every claim the
description makes**. A claim the views contradict is a finding; any `error`
finding makes the stage `fail`. Geometry that LEF, Liberty and the GDS already
carry is read from them and never restated in a description: cell size, site,
symmetry, pin `DIRECTION`/`USE`, pin geometry, Liberty `drive_current`.

- `<document>` -- path to a `klt.io_library/1` JSON file, or the **name of a
  description shipped with this install** (`gf180mcu_fd_io`, from
  `data/io_libraries/`). Any other name that is not a file exits `1`.
- `--pdk`, `--pdk-root` -- optional. Override the description's `pdk` block
  when it names a `pdk_library` source (CLI flags beat the description, which
  beats `$PDK`). A description with `source.kind: "stream"` names its own view
  files, relative to the description's directory like every klt request
  document; its `pdk` is consulted only for the conductor model below.
- `-o/--output <dir>` -- optional. Also write the envelope to
  `<dir>/check.json`, byte-identical to `--format json` on stdout; the
  directory is created if absent. A target that is one of the files read (the
  description or a view) is refused, exit `1`, and left untouched.
- `--format` -- `text` (default, a human-readable summary) or `json`.

Headless; nothing requires the KLayout GUI. Read-only: no file is written
without `-o`.

### What the loader verifies

| Check row | Finding code | Holds when |
| --------- | ------------ | ---------- |
| `lef_macro` | `chip.cell_lef_missing` | every cell name is a LEF `MACRO` of the source |
| | `chip.cell_gds_missing` | every cell name is a cell of the source stream |
| | `chip.cell_size_missing` | every cell's LEF macro states a positive, finite `SIZE` |
| | `chip.pad_terminal_unknown` | `pad_terminal` is a LEF pin of the cell |
| `pad_access` | `chip.pad_access_ambiguous` | the **bond landing** rule (`pad_terminal` rectangles on `bond_landing.layer` with both sides at least `min_side_um`; a non-rectangular `POLYGON` is not a rectangle) matches exactly one rectangle; every core terminal has a rectangle on the core-facing edge (`y1` equals the LEF `SIZE` height); the fed rail of a supply pad has one on that edge |
| | `chip.core_terminal_not_signal` | every `core_terminals` entry is a LEF pin with `USE SIGNAL` |
| | `chip.bond_opening_missing`, `chip.bond_opening_undersized`, `chip.bond_pad_misplaced`, `chip.bond_seam_open` | a [split bond pad](#split-bond-pads)'s companion opening, placement and conductor hold |
| | `chip.label_not_in_stream` | where declared, the `pad_label` layer of the cell's GDS carries the `pad_terminal` text and the `core_label` layer every core terminal's |
| `modes` | `chip.mode_terminal_unknown` | every `data_terminal` and `ties` key of a mode is one of the cell's `core_terminals` |
| `rails` | `chip.rail_unknown` | every `rail_roles` key is a `POWER`/`GROUND` LEF pin of some described cell, every `POWER`/`GROUND` LEF pin of a described cell is a `rail_roles` key, and, where the Liberty corner read declares supply rails (`power_supply`/`power_rail`, `voltage_map`), every `rail_roles` key is one of them |
| | `chip.rail_role_mismatch` | each `rail_roles` value agrees with the LEF `USE` of every pin of that name (`power` ↔ `POWER`, `ground` ↔ `GROUND`) |
| | `chip.feed_rail_invalid` | a supply pad names a `feeds` rail of its own role, and that rail is a LEF pin of the cell |
| | `chip.feed_not_in_stream` | a metal-and-via path in the cell's GDS ties the metal under the bond landing to the metal under the `feeds` rail's core-edge access; a layer the PDK's stackup does not name as a conductor cannot show this and is reported |
| | `chip.joins_not_in_stream` | one metal-and-via net of the cell's GDS carries every rail `joins` names |
| | `chip.breaker_rail_mismatch` | a breaker's `keeps` are the rails whose LEF pin touches both side edges *and* whose two edges are one metal-and-via net of the GDS, its `breaks` the ones that are not, and the two partition `rail_roles` |
| `liberty_pad_current` | `chip.pad_current_liberty_mismatch` | a `source: "liberty"` current equals the positive `drive_current` on the pad terminal at that corner (converted through the Liberty `current_unit`) |
| `esd_structures` | `chip.esd_structure_not_in_stream` | every `esd.structures` name is instantiated under the cell in its GDS, at any depth |
| `library_policy` | `chip.unused_cell_invalid` | `unused_cell` is a signal or analog pad cell of the library |
| | `chip.filler_policy_invalid` | every `filler_policy.order` entry is a filler cell, widest first |
| | `chip.input_hash_mismatch` | a `stream` source's `content_hash` equals the stream's |

A `pdk_library` source reads every `lef/*.lef` of the library, except a
`<name>_notracks.lef` standing beside `<name>.lef`: IHP ships that variant and
it redefines every `MACRO`.

Stream verification (`feeds`, `joins`, `keeps`) is a metal-and-vias-only
`LayoutToNetlist` extraction of the cell: the PDK's curated stackup
(`klt pdk stackup`) names the conductors and which two each via joins.
`feeds` and `keeps` compare the drawn metal under the LEF accesses, so they
need no label; `joins` reads rail names off the label layers of the PDK's
KLayout layer map. No device is extracted and no deck is read. A description
with any of these claims therefore needs a resolvable PDK with a curated
stackup; without one the load stops (exit `1`).

**Pad current.** The Liberty file read is the one corner the description's
`source: "liberty"` currents name (all of them must name the same corner);
every pad-bearing cell is read at it. A positive `drive_current` on the pad
terminal is reported with `limit_kind: "liberty_drive_current"` -- a drive
strength, not the DRM's absolute maximum; zero, negative or absent is no
usable limit and reports `pad_current: null`. A `source: "curated"` current
with its citation is reported instead of Liberty's figure. `esd.rating` is
reported as the description states it, `null` for `gf180mcu_fd_io` (the open
PDK states none); nothing claims a kV figure.

### Split bond pads

Some libraries keep the bondable pad out of the I/O cell. IHP `sg13g2_io` and
`sg13cmos5l_io` end each 80 x 180 um cell in a 70 x 3 um terminal on its outer
edge, and a separate pad cell abuts it. A `bond_landing` with a `companion`
block describes that pair (a cell's own `bond_landing` overrides the library's,
so a library may mix both kinds):

```json
"bond_landing": {
  "layer": "TopMetal2",
  "min_side_um": 3,
  "companion": {
    "gds_path": "bondpad_sg13g2.gds",
    "cell": "bondpad_70x70",
    "outset_um": 35,
    "opening_layer": [9, 0],
    "min_opening_um": 60
  }
}
```

| Field | Meaning |
| ----- | ------- |
| `gds_path` | Stream holding the pad cell, relative to the description's directory. It may be the library's own stream. |
| `cell` | The pad cell. A separate stream's cell must not share its name with a different cell of the library stream. |
| `outset_um` | Distance from the I/O cell's outer edge (LEF `y = 0`) out to the centre of the opening. In x the opening is centred on the edge access. |
| `opening_layer` | `[layer, datatype]` of the passivation opening in the pad cell. |
| `min_opening_um` | Both sides of the opening's bounding box are at least this (for an octagon, the width across its flats). |

With `companion`, the LEF rule (`layer`, `min_side_um`) selects the cell's
**edge access**: it must also lie on the outer edge, so a supply pin that
repeats the layer on its rails stays unambiguous. None or several is
`chip.pad_access_ambiguous`. The pad cell is drawn in the I/O cell's frame
(it is placed with no rotation relative to the cell), and:

| Finding code | Holds when |
| ------------ | ---------- |
| `chip.cell_gds_missing` | `cell` is a cell of `gds_path` |
| `chip.bond_opening_missing` | exactly one polygon is on `opening_layer` |
| `chip.bond_opening_undersized` | the opening is large enough, and pad-shaped: the largest centred rectangle inside it spans at least 0.7 of each side of its bounding box (a square, octagon or circle does; an L does not) |
| `chip.bond_pad_misplaced` | the opening lies wholly outside the I/O cell (`y <= 0`), no conductor or via of the pad cell reaches further into the cell than the access does, and the opening can be centred on the database grid |
| `chip.bond_seam_open` | the pad cell's conductor on `layer` covers the opening and overlaps or abuts the edge access over at least `min_side_um` |

The last four are checked on the conductor model, so a split description needs
a resolvable PDK with a curated stackup, as `feeds` and `joins` do. A supply
pad's `feeds` is verified from the edge access to the rail, inside the I/O
cell.

A loaded split cell reports `edge_access_um` (the LEF rectangle) beside
`bond_landing_um`, `bond_center_um` and `bond_layer`, which describe the
**companion's** landing in the I/O cell's LEF frame, so `y` is negative.
`bond_landing_um` is the opening, or for a non-rectangular opening the largest
centred rectangle inside it. `bond_companion` is `{cell, position_um,
opening_um, extent_um, min_contact_um}`: where the pad cell's origin stands,
the opening's and its conductors' bounding boxes (all in the I/O cell's frame),
and the contact width the ring requires. The pad cell's file is an `inputs[]`
entry with role `companion_gds`.

In the ring, `pad_slots[].center_um` is the centre of the companion's opening,
so the die file places the I/O cells `outset_um` further in: leave room
between the outer edge of the cells and the die outline, and move the corner
slots in by the same amount. Every pad slot gets one companion, including
slots holding the `unused_cell`. See [`klt chip ring`](#klt-chip-ring) for
what is written and verified.

**Reproducing the check on IHP.**
[`examples/chip/split_pad/`](../../examples/chip/split_pad/README.md) holds
descriptions of one `sg13g2_io` and one `sg13cmos5l_io` signal macro with a
companion pad, and the script that draws it.

This covers the bond landing and its placement only. The stock IHP supply
macros' rails have no rectangle on the core-facing edge, which a `feeds` claim
still requires, so a complete stock IHP ring does not load yet.

### Result envelope

The envelope is the design note's stage result (section 4); `--format json`
writes it to stdout, indented, with a trailing newline.

```json
{
  "schema_version": 1,
  "stage": "check",
  "status": "pass",
  "chip": "gf180mcu_fd_io",
  "inputs": [
    {"role": "io_library", "path": "data/io_libraries/gf180mcu_fd_io.json", "scope": "repo",
     "name": "gf180mcu_fd_io.json", "content_hash": "sha256:<64 hex>"},
    {"role": "lef", "path": null, "scope": "external", "name": "gf180mcu_fd_io__bi_24t.lef",
     "content_hash": "sha256:<64 hex>"}
  ],
  "outputs": [],
  "findings": [],
  "stage_result": {
    "checks": [{"name": "lef_macro", "status": "pass", "finding_count": 0}],
    "io_library": {
      "schema_version": 1, "schema": "klt.io_library/1", "name": "gf180mcu_fd_io",
      "source": {"kind": "pdk_library", "library": "gf180mcu_fd_io"},
      "pdk": {"variant": "gf180mcuD"},
      "rail_roles": {"DVDD": "power", "DVSS": "ground", "VDD": "power", "VSS": "ground"},
      "bond_landing": {"layer": "Metal5", "min_side_um": 40.0},
      "cells": [
        {"name": "gf180mcu_fd_io__bi_24t", "role": "signal_bidir",
         "size_um": [75.0, 350.0], "site": "GF_IO_Site", "symmetry": ["X", "Y", "R90"],
         "pins": [{"name": "A", "direction": "INPUT", "use": "SIGNAL"}],
         "pad_terminal": "PAD",
         "bond_landing_um": [7.5, 2.0, 67.5, 62.0], "bond_center_um": [37.5, 32.0], "bond_layer": "Metal5",
         "core_terminals": [{"name": "A", "direction": "INPUT", "layer": "Metal2",
                             "access_um": [69.4, 264.31, 69.78, 350.0]}],
         "modes": {"signal_out": {"data_terminal": "A", "ties": {"OE": "1"}}},
         "pad_current": {"value_ma": 24.0, "source": "liberty",
                         "limit_kind": "liberty_drive_current", "corner": "tt_025C_3v30"},
         "esd": {"structures": ["comp018green_esd_cdm", "pmos_6p0_esd"], "rating": null}}
      ]
    }
  },
  "provenance": {"klt_version": "...", "klayout_version": "...", "pdk": {}, "deck": null}
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | `1`. |
| `stage` | string | `"check"`. |
| `status` | `"pass"` \| `"fail"` | `"fail"` iff `findings` holds an `error`. The verdict of record. |
| `chip` | string | The library's `name` (the request's name once the request part ships). |
| `inputs` | array\<object\> | Every file read: the description (`role: "io_library"`), each LEF file, the Liberty corner, the GDS, each companion stream (`role: "companion_gds"`). `path`/`scope` follow the shared `{path, scope}` discipline ([`docs/json-contract.md`](../json-contract.md#path-fields-envelope-vs-plain-string-issue-2073)): a PDK file is `scope: "external"` with `path: null`; `name` is its file name. `content_hash` is `sha256:<64 hex>`. |
| `outputs` | array | `[]` today: the library check writes no artifact (the `-o` copy is the envelope itself). |
| `findings` | array\<object\> | `code` (`chip.*`), `severity` (`error`), `message`, `location_um` (a box or `null`), `subjects[]` of `{kind: cell\|pin, name}` naming everything involved. |
| `stage_result.checks` | array\<object\> | One `{name, status: pass\|fail, finding_count}` row per check row above, in table order. |
| `stage_result.io_library` | object | The loaded library: `name`, `source` (a `stream` path that is absolute or climbs out of the description's directory is repo-relative, or its file name when outside the repo), `pdk.variant` (the resolved install's, after `--pdk`; `null` when none was resolved), `rail_roles`, `bond_landing`, `pad_label`/`core_label`/`unused_cell`/`filler_policy` as declared, and `cells[]`. |
| `stage_result.io_library.cells[]` | array\<object\> | Per cell, in description order: `name`, `role`; `pad_terminal` (pad-bearing cells); LEF-derived `size_um` `[width, height]`, `site`, `symmetry`, `pins[]` `{name, direction, use}` (`size_um: null` when the macro states no usable `SIZE`; also empty lists when no LEF macro was found); `bond_landing_um`/`bond_center_um`/`bond_layer` for the selected landing (`edge_access_um` and `bond_companion` too for a [split bond pad](#split-bond-pads)); `core_terminals[]` `{name, direction, layer, access_um}` with the first rectangle on the core-facing edge; `feed_access_um` (a supply pad) -- the fed rail's own rectangle on that edge, which `chip.feed_not_in_stream` requires on one metal-and-via net with the landing; `feeds`, `joins`, `breaks`, `keeps` and `modes` as declared; `pad_current` (`null`, or `{value_ma, source, limit_kind, corner\|citation}`); `esd` `{structures, rating}`. |
| `provenance` | object | The shared block ([`docs/json-contract.md`](../json-contract.md#shared-provenance-block)): `klt_version`, `klayout_version`, `pdk` (the resolved install, or `null`), `deck` (`null`: no deck is read), `input` (the description's hash). |

The request-driven checks (assignments, unassigned slots, block pins,
supplies) join `stage_result` when the die file and the request ship, without
changing any field above.

### Exit codes

| Code | Meaning |
| ---- | ------- |
| `0`  | The stage ran; `status: "pass"`. |
| `1`  | Failed to run -- unreadable or invalid JSON, a description that fails `klt.io_library/1` (unknown key, missing required field, a `liberty` current without a corner), no PDK resolves, the install carries no `libs.ref/<library>` or no LEF/GDS view, no Liberty corner of the named name, a `stream` file missing, a `feeds`/`joins` claim with no PDK conductor model, an unwritable `-o`. The shared error envelope is on stderr; stdout is empty. |
| `2`  | Usage error from argparse. |
| `3`  | The stage ran; `status: "fail"` with at least one `error` finding. The envelope is on stdout. |

Gate on `status`, not the exit code (see
[`docs/json-contract.md`](../json-contract.md#exit-codes)).

## Worked example

```
$ klt chip check gf180mcu_fd_io --format json | jq -r '.status, (.stage_result.io_library.cells | length)'
pass
14
```

On the shipped `gf180mcu_fd_io` description (open_pdks `f6eeac7d`,
`gf180mcuD`) all seven check rows pass: 14 cells with LEF-derived sizes
(every I/O cell 75 × 350 µm on `GF_IO_Site`, the corner 355 × 355 µm,
fillers 10/5/1/0.1 µm wide, breakers 5/2 µm), each of the six pad-bearing
cells with one bond landing at (7.5, 2)–(67.5, 62), centred (37.5, 32);
`pad_current` 24 mA on `bi_24t` and 16 mA on `bi_t` with
`limit_kind: "liberty_drive_current"`, and `null` on `asig_5p0`, `dvdd` and
`dvss` (their Liberty `drive_current` is 0); `dvdd` joining `DVDD` to `VDD`
and `dvss` `DVSS` to `VSS`, both shown by metal and vias alone.

## `klt chip ring`

```
klt chip ring <request> [--pdk <variant>] [--pdk-root <root>] [-o <dir>] [--format text|json]
```

Builds the pad ring of a chip from a
[`klt.chip.request/1`](../schemas/chip-request.schema.json) document, the
[`klt.chip.die/1`](../schemas/chip-die.schema.json) die file it names and the I/O
library it names. Every slot coordinate comes from the die file: the stage
places, it never decides where a pad goes.

- `<request>` -- path to the request JSON. `die.path` and `io_library.path`
  resolve against the request's directory; `io_library.path` may instead be the
  name of a shipped description (`gf180mcu_fd_io`). A `content_hash` on either
  is checked (`chip.input_hash_mismatch`).
- `--pdk`, `--pdk-root` -- optional. CLI flags beat the request's `pdk` block,
  which beats the library description's. A PDK is required: the rails are
  checked on its conductor model.
- `-o/--output <dir>` -- output directory, default `out`; created if absent. An
  output that would overwrite a file the run read is refused, exit `1`.
- `--format` -- `text` (default) or `json`.

Headless. The request holds intent only: a key that would state die or slot
geometry is `chip.request_geometry_not_allowed`, reported before any other file
is opened.

### What it does

1. Selects block slots. Two selected slots that overlap, touch, or are closer
   than `minimum_block_gap_um` (default 10) are `chip.block_overlap`, so
   alternatives of one quadrant cannot both be selected.
2. Gives every pad slot of the die a cell: a signal pad from `pads[]`, a supply
   pad from `power_domains[].pads[]`, otherwise the library's `unused_cell`.
3. Places the four corners and the pads at the die's slots, orienting each so
   that its bond landing faces the die edge (a slot's `mirror` reflects the
   cell in place). A [split pad](#split-bond-pads) gets its companion cell too,
   oriented with its I/O cell and with the opening centred on the slot.
   Companions that touch each other, overlap another ring cell or leave the die
   outline are refused.
4. Breaks the rails between neighbouring pads of different supply domains. A
   breaker goes immediately before the pad entering a domain, else immediately
   after the pad leaving one. A domain with a second supply pad of a role is
   split before it into groups, each needing its own power and ground pad.
5. Fills every gap with fillers, widest first. The widths must add up to the
   gap exactly; nothing is stretched or overlapped. A remainder is
   `chip.ring_gap_not_decomposable`, naming the side, the two slots and the
   width.
6. Names the rail nets, writes the artifacts, and verifies the written metal
   with `klt seam-check` (rail continuity along all four sides) and
   `klt ring-check` (each rail every breaker keeps is one closed annulus; the
   ground rails when the ring has no breaker).
7. Re-reads each split pad from the written stream: the metal under the bond
   opening must reach the I/O cell's own drawn metal under its edge access
   (`chip.bond_seam_open`).

### Outputs

Under the output directory, `<name>` being the request's `name`:

| File | Content |
| ---- | ------- |
| `ring.json` | The result envelope, also printed by `--format json`. |
| `<name>_padring.gds` | Top cell `<name>_padring`: one instance per corner, pad, filler and breaker, and one companion per split pad. |
| `<name>.def` | DEF 5.8, design `<name>`, 1000 units per micron: the die area, every instance `PLACED` under its slot name (`FILL_n`, `BRK_n` for the cells between slots), one pin per bond landing and per core terminal. |
| `<name>_padring.v` | Structural Verilog, module `<name>_padring`, named connections. |
| `<name>_padring.spice` | `.SUBCKT <name>_padring` with a pin-only stub per library cell. |

A companion pad is metal of the pad's net and nothing more, so it is in the GDS
and in `stage_result.pads[].bond_companion` but is not a DEF component or a
netlist instance: the Verilog and SPICE match an integrated ring's. The DEF pin
of a split pad is its companion landing. A consumer that rebuilds the layout
from the DEF alone therefore gets no companions; take the GDS.

Nothing but `ring.json` is written when the ring cannot be placed. A ring that
is written and then fails `seam-check` or `ring-check` keeps its artifacts,
listed in `outputs[]`, for inspection. `outputs[]` lists what *this* run wrote;
files an earlier run left in the directory are not removed.

### Net names

A supply net is `<domain>_<rail>`, the rail being the one the supply pad feeds;
rails a cell joins share it (with `gf180mcu_fd_io`, `VDD` in a domain `core` is
`core_DVDD`). A rail segment no pad feeds is `FLOAT_<rail>__<n>`. A rail the
breakers keep, common to several domains, takes the net those domains'
`supplies[]` give it; domains that disagree are `chip.supply_net_conflict`. A
second segment with the same name is suffixed `__2`. A signal pad's net is its
`net` (default: the slot name), a core terminal's is `<slot>_<terminal>`, and a
rail pin that a breaker cuts is `<instance>_<pin>_nc`.

The request's `name`, block `id`s, domain names, `net` values and the die's
slot names become DEF, Verilog and SPICE identifiers, so each must match
`^[A-Za-z_][A-Za-z0-9_]*$`. Two nets differing only in case are
`chip.net_name_collision`, because SPICE ignores case.

### Findings

| Finding code | Meaning |
| ------------ | ------- |
| `chip.request_geometry_not_allowed` | The request states die or slot geometry. |
| `chip.input_hash_mismatch` | A declared `content_hash` differs from the file's. |
| `chip.die_inconsistent` | A slot name used twice, a slot outside the outline, or a block slot naming an unknown or repeated pad slot. |
| `chip.die_corners_missing` | The die does not give all four corner slots. |
| `chip.die_pad_misaligned` | The pads of one side do not share an outer edge. |
| `chip.die_pad_pitch` | Two neighbouring cells of a side overlap, or a companion pad touches another companion or overlaps another ring cell. |
| `chip.die_pad_outside` | A companion pad reaches outside the die outline. |
| `chip.bond_seam_open` | In the written stream the metal under a slot's bond opening does not reach its I/O cell's drawn metal. |
| `chip.slot_unknown`, `chip.block_unknown`, `chip.domain_unknown`, `chip.cell_unknown` | The request names something the die, the request or the library does not declare. |
| `chip.block_overlap` | Two selected block slots are too close. |
| `chip.pad_double_assigned` | A pad slot is assigned twice, or used by something other than the block whose slot owns it. |
| `chip.io_type_unknown`, `chip.io_type_ambiguous` | No cell, or several and no `cell`, serve a signal pad's `io_type`. |
| `chip.feed_role_mismatch` | A supply pad's cell does not feed the rail the request gives it. |
| `chip.unused_cell_invalid` | Pad slots are unassigned and the library names no usable `unused_cell`. |
| `chip.domain_missing_supply`, `chip.domain_missing_ground` | A domain, or one of its groups, lacks a power or ground pad. |
| `chip.domain_not_contiguous` | A domain's pads interleave with another's around the ring. |
| `chip.supply_net_conflict` | Domains name a common rail differently. |
| `chip.breaker_missing` | A break is needed and the library has no breaker cell. |
| `chip.ring_gap_not_decomposable` | A gap is not a sum of filler (and breaker) widths. |
| `chip.net_name_collision` | Two nets or instances would share a name. |
| `chip.ring_seam_discontinuity` | A rail is not continuous along a side of the written stream. |
| `chip.ring_not_closed` | A kept rail is not one closed annulus in the written stream. |

The loader's own [`klt chip check`](#what-the-loader-verifies) findings also
apply: the library is verified before anything is placed.

### Result envelope

The stage envelope of `check` with `stage: "ring"`, `chip` the request's `name`,
`inputs[]` roles `request`, `die`, `io_library` and the library's views, and
`outputs[]` of `{kind: gds|def|verilog|spice, path, content_hash}`. Output paths
are file names relative to the output directory. `stage_result` is `{}` when the
ring could not be placed, else:

| Field | Type | Description |
| ----- | ---- | ----------- |
| `pads[]` | array\<object\> | In ring order (counter-clockwise from the south-west corner): `slot`, `cell`, `orientation`, `origin_um`, `pad_center_um`, `core_terminals[]` `{name, layer, x, y}` in die coordinates, `net`, `io_type` (`null` for a supply or unused pad), `domain` (`null` outside every domain). A split pad adds `bond_companion` `{cell, orientation, position_um}`, the die position of the pad cell's origin. |
| `corners[]` | array\<object\> | `slot`, `cell`, `orientation`, `origin_um`. |
| `fillers[]` | array\<object\> | `{cell, count}`. |
| `breaks[]` | array\<object\> | `{after_slot, cell}`: the pad or corner slot preceding each breaker in ring order. |
| `rail_segments[]` | array\<object\> | `{rail, from_slot, to_slot, domain, net}`: each unbroken run of a rail, in ring order. |
| `def_path`, `gds_path`, `netlist_path` | string | File names; `netlist_path` is the SPICE netlist. |

### Exit codes

As [`check`](#exit-codes): `0` pass; `3` a `status: "fail"` envelope on stdout;
`2` usage; `1` the stage could not reach a verdict (unreadable or invalid
request or die file, a die coordinate off its `grid_um`, a missing file, no
PDK, a library without a corner cell, `filler_policy` or LEF rail geometry, an
unwritable output).

### Worked example

[`examples/chip/`](../../examples/chip/README.md) holds the Chipathon 2026
2935 µm die and a five-pin request for its EH slot.

```
$ klt chip ring examples/chip/eh_ring.json -o out
chip: eh_demo
stage: ring
status: pass
ring: 88 pads, 4 corners, 274 fillers, 2 breaks
wrote gds: eh_demo_padring.gds
wrote def: eh_demo.def
wrote verilog: eh_demo_padring.v
wrote spice: eh_demo_padring.spice
```

## Implementation

`chip_cmd.py`'s `run_check` is a shell over `chip_check.py`'s
`check_io_library`, which wraps `io_library.py`'s `load_io_library`: that
loader resolves the source (`pdk.find_pdk`, `list_hard_macro_libraries`' view
convention), reads each cell's LEF with `lef_header.py`'s `parse_lef_header`
and `parse_lef_macro_pin_ports`, the Liberty corner with `liberty_parse.py`,
and the GDS through `klayout.db`.

`run_ring` is a shell over `chip_ring.py`: `chip_die` and `chip_request`
validate the documents, `chip_assign` assigns cells, `chip_place` places them,
`chip_rails` derives domains and nets, `chip_netlist` and `chip_def` write the
netlists and DEF, `chip_ring_gds` writes the stream and verifies it, and
`chip_companion` places a split pad's companions and checks their seams (the
library half is `io_library_companion.py`).

Both stages are exposed over MCP automatically (`klt_chip_check`,
`klt_chip_ring`), as every `klt` verb is.
