# Chip assembly: `klt chip` request schema, I/O library description and reuse plan

**Status:** design note, Phase 1 of [Epic #11333](https://github.com/2AMLogic/klayout-tools/issues/11333)
(issue #11382). It settles the verb name, the request and result JSON
schemas per stage, the I/O library description (filled in for
`gf180mcu_fd_io`), which missing pieces are new code and which wrap an
existing verb, the one file that holds slot geometry, chip-level LVS with no
netlist repair, the two gallery blocks the end-to-end case uses, and the
phase list. No code ships with this document; each later phase files its own
issues against the decisions below.

**Decision, in one line:** one verb group, `klt chip <stage>`, driven by
three JSON documents with one job each (a **die** file that is the only
source of slot geometry, an **I/O library** description that holds what LEF,
Liberty and GDS do not, and a **request** that holds intent and no
geometry), with the pad ring generated natively on the KLayout API, the
assembly placed through one integrated DEF, and signoff run through the
existing `klt drc`, `klt lvs`, `klt erc` and `klt signoff` verbs.

## 1. Prior art and what was measured for this note

The prior art is [d-m-bailey/chipathon2026-integration](https://github.com/d-m-bailey/chipathon2026-integration)
(Mitch Bailey): the Chipathon 2026 shared GF180MCU die. Its
`integration_spec.md` is the best written account of the problem; this note
adopts its good ideas (fixed physical slot names, an interface DEF per
block, rail breaks with named unpowered segments, per-project cell renaming,
one integrated DEF as the placement authority, hashed inputs) and diverges
where the epic says ours should be better. We read it; we have not run their
flow. Their `padring` is ISC licensed and the rest of that repository carries
only that licence file: we write our own code and credit the project here.

Read at `d44ae651` on 2026-12-27 and re-read at the branch head `4c713c4f`
(2026-12-26): `blocks.data` and `examples/base_chip.yaml` are byte-identical
at both, and four slot sizes still differ between them (EH2, EV2, CH2, CV2;
section 9). Contacting the author is a maintainer action; no phase posts to
that repository.

Measured on this host for this note, not read from a document:

- The installed `gf180mcu_fd_io` library (open_pdks `f6eeac7d`, `gf180mcuD`):
  14 LEF macros, 14 top cells in the GDS, a positive Liberty `drive_current`
  on two pad terminals, ESD sub-cells by cell (section 5).
- `klt extract --deck gf180mcu` per cell: `cor` 358 devices on 33 nets,
  `fill10` 32 devices, `fill5` 70; `fill1`, `fillnc`, `brk5`, `brk2` none.
  Small test rings through `klt lvs` with cells abstracted (section 7).
- Rails in abutted test rings, metal and vias only: `dvdd` joins `VDD` to
  `DVDD`, `dvss` joins `VSS` to `DVSS`, fillers alone join nothing (section 5).
- `klt drc --deck gf180mcu` on the stock `gf180mcu_fd_io.gds` alone
  (klayout 0.30.14, 2026-12-27): 81 violations, all inside
  `gf180mcu_fd_io__fillnc` (`metal3.width.1` 26, `metal4.width.1` 26,
  `metal5.width.1` 26, `metal2.width.1` 2, `comp.width.1` 1). Every other
  cell in the library is clean alone.
- The two gallery blocks of section 10: cloned at the commits named there,
  GDS re-hashed, DRC and LVS envelopes read, top-level labels listed.
- `klayout.db` 0.30.14 exposes no DEF writer (`LEFDEFReader`/`LEFDEFWriter`
  are absent); the DEF reader this repo already uses is `Layout.read` with
  `lefdef_config`.

## 2. The verb

`klt --help` has no `chip` verb, so the name is free. Alternatives: `klt
padring` (names the tool we replace, and the ring is one stage of five);
`klt assemble` (collides in spirit with `klt gen-compose`, which composes
generated cells, not finished layouts); `klt chip-assemble` (the hyphenated
`socket-check` family are single checks; this is a multi-stage flow).

```
klt chip <check|ring|interface|assemble|signoff|run> <request.json>
         [-o/--output <dir>] [--pdk <variant>] [--pdk-root <root>]
         [--block <id>]... [--format text|json]
```

| Stage | What it does | Reuses |
| --- | --- | --- |
| `check` | Validates the request, the die file and the I/O library description against each other and against every block's stream and socket; runs the early checks. Seconds; no DRC or LVS. | `klt socket-check`, `klt precheck`, `klt pdk find` |
| `ring` | Places the I/O library cells on the die's pad slots: GDS, DEF and a structural netlist. | new placement on `pya`; `klt seam-check`, `klt ring-check` verify |
| `interface` | Writes the socket descriptor and the interface DEF for each occupied block slot, so `klt socket-check` can pass or fail a block alone. | `docs/schemas/socket.schema.json`; new DEF writer |
| `assemble` | Writes one integrated DEF (placement authority), merges it to GDS with per-block cell renaming, wires pad terminals to block pins, runs the early checks on the assembled result, then `klt fill`. | `place_and_route_gds_merge.read_routed_def` (the engine behind `klt place-and-route --from-def`), `klt lef-abstract`, `klt fill`, `klt interface-check` |
| `signoff` | DRC, LVS and the electrical checks (section 8), through the existing verbs, and one verdict. | `klt drc`, `klt lvs`, `klt erc`, `klt power`, `klt signoff`, `klt cell-hash` |
| `run` | The five stages in order, stopping at the first `fail`; one envelope whose `stages[]` holds each stage's envelope. | all of the above |

Each stage emits one JSON envelope on stdout and writes `<out>/<stage>.json`
plus its artifacts. A later stage re-hashes the previous stage's outputs
before it uses them (`chip.input_hash_mismatch` names the file otherwise), so
`ring` then `interface` then `assemble` is the same as `run`. `--block`
narrows `interface` to the named blocks. The CLI mirrors kicad-tools'
`kct panel` in taking one input document and `--format json`; it diverges
in having subcommands, because each stage is separately falsifiable and
returns its own result (the `klt layout-plan execute|check` precedent). MCP
needs no new code: `klt mcp serve` derives one tool per subcommand
(`klt_chip_check` … `klt_chip_run`), as it does for `klt_layout_plan_execute`;
`run` is a CLI convenience an agent may chain by itself instead.

## 3. Three documents, one job each

| Document | Holds | Must not hold |
| --- | --- | --- |
| Die (`klt.chip.die/1`) | die outline, grid, pad slots (name, side, centre), corner placements, block slots (outline, ordered pad slots, blockages) | cell names, sizes of cells, which block goes where |
| I/O library (`klt.io_library/1`) | per cell: role, pad terminal, core terminals, rail roles, breaker semantics, ESD structures, curated current limit with citation | die geometry, pad positions, slot sizes |
| Request (`klt.chip.request/1`) | which die, which library, which blocks with which slot, pin-to-pad connections, power domains, per-pad current | any geometry: outline, pad centre, slot size or origin |

Geometry that LEF, Liberty and the GDS already carry is read from them at
load time (through `lef_header.py` and `liberty_parse.py`, both already in
the repo) and never restated in a description: cell size, site, symmetry,
pin directions, `USE`, the Liberty `drive_current`. A description may state
a derived fact only as a claim the loader verifies (`source: "liberty"` on a
current means "the Liberty file must agree, or the load fails").

The schemas below are the proposed contract. They are published under
`docs/schemas/` by the phase that ships each artifact, not now: every file
there is served as an MCP resource and must link a `docs/cli/` page
(`tests/test_mcp_resources.py`), and a schema with no verb behind it would
advertise a capability that does not exist.

### 3.1 Die description, `klt.chip.die/1`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://klayout-tools.org/docs/schemas/chip-die.schema.json",
  "title": "klt chip die description",
  "type": "object", "additionalProperties": false,
  "required": ["schema", "name", "outline_um", "grid_um", "pad_slots", "corner_slots", "block_slots"],
  "properties": {
    "schema": {"const": "klt.chip.die/1"},
    "name": {"type": "string", "minLength": 1},
    "provenance": {"$ref": "#/$defs/provenance"},
    "outline_um": {"$ref": "#/$defs/box", "description": "Die lower-left and upper-right, x0 y0 x1 y1."},
    "grid_um": {"type": "number", "exclusiveMinimum": 0, "description": "Every coordinate in this file is an exact multiple; a value that is not is rejected, never rounded."},
    "pad_slots": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/pad_slot"}},
    "corner_slots": {"type": "array", "maxItems": 4, "items": {"$ref": "#/$defs/corner_slot"}},
    "block_slots": {"type": "array", "items": {"$ref": "#/$defs/block_slot"}, "description": "Every placement the die offers. Alternatives may overlap or share pad slots (EH and CH do); a request selects a compatible set by name."},
    "notes": {"type": "array", "items": {"type": "string"}}
  },
  "$defs": {
    "box": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number"}},
    "point": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}},
    "provenance": {"type": "object", "additionalProperties": false, "properties": {
      "source": {"type": "string"}, "revision": {"type": "string"}, "fetched": {"type": "string"}}},
    "pad_slot": {"type": "object", "additionalProperties": false,
      "required": ["name", "side", "center_um"],
      "properties": {
        "name": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_]*$", "description": "Fixed physical slot name (N01..W22 on the Chipathon die). The I/O cell instance in the ring, DEF and netlist is named after it, whatever cell occupies it."},
        "side": {"enum": ["N", "E", "S", "W"]},
        "center_um": {"$ref": "#/$defs/point", "description": "Bond-pad centre of this slot, x y. Not a cell origin: the ring stage derives the cell origin from the I/O cell's bond landing so that its centre lands here; for a split bond pad that is the centre of the companion pad's opening."},
        "mirror": {"type": "boolean", "default": false, "description": "Reflect the cell about its placed bounding box (the prior art's per-quadrant FLIP), for multi-project dies that want a slot's core terminals to face a particular block. Changes orientation only; the occupied slot is unchanged."}
      }},
    "corner_slot": {"type": "object", "additionalProperties": false, "required": ["name", "origin_um", "orientation"],
      "properties": {
        "name": {"type": "string", "minLength": 1},
        "origin_um": {"$ref": "#/$defs/point"},
        "orientation": {"enum": ["N", "S", "W", "E", "FN", "FS", "FW", "FE"], "description": "DEF orientation token for the corner cell."}
      }},
    "block_slot": {"type": "object", "additionalProperties": false, "required": ["name", "outline_um", "pad_slots"],
      "properties": {
        "name": {"type": "string", "minLength": 1, "description": "Slot name a request's blocks[].slot refers to (A, EH2, ...)."},
        "outline_um": {"$ref": "#/$defs/box", "description": "The block's outline in this slot, x0 y0 x1 y1. Also the DIEAREA of the interface DEF and the socket descriptor's outline."},
        "pad_slots": {"type": "array", "minItems": 1, "items": {"type": "string"}, "description": "Pad slots this block owns, in allocation order. The slot's pin count is the length of this list; it is never stored."},
        "blockages_um": {"type": "array", "items": {"$ref": "#/$defs/box"}}
      }}
  }
}
```

Derived, never stored: a slot's pin count (`len(pad_slots)`), pad
orientation (section 6.2), filler decomposition of each gap (section 5),
and which pad slots are unassigned (every `pad_slots` name the request's
`pads[]` and `power_domains[].pads` do not name).

### 3.2 I/O library description, `klt.io_library/1`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://klayout-tools.org/docs/schemas/io-library.schema.json",
  "title": "klt I/O library description",
  "type": "object", "additionalProperties": false,
  "required": ["schema", "name", "source", "rail_roles", "bond_landing", "cells"],
  "properties": {
    "schema": {"const": "klt.io_library/1"},
    "name": {"type": "string", "minLength": 1},
    "pdk": {"type": "object", "additionalProperties": false, "properties": {
      "variant": {"type": "string"}, "root": {"type": ["string", "null"]}}},
    "source": {"description": "Where the cells' views come from: pdk_library for a foundry library; stream for cells a project drew itself (the gf180-io-ring canary), whose per-cell views name the files the PDK convention would have supplied.", "oneOf": [
      {"type": "object", "additionalProperties": false, "required": ["kind", "library"],
       "properties": {"kind": {"const": "pdk_library"}, "library": {"type": "string", "description": "Resolved through klt pdk find as libs.ref/<library>/{lef,gds,lib,spice,verilog}."}}},
      {"type": "object", "additionalProperties": false, "required": ["kind", "gds_path"],
       "properties": {"kind": {"const": "stream"}, "gds_path": {"type": "string"},
         "lef_paths": {"type": "array", "items": {"type": "string"}},
         "liberty_paths": {"type": "array", "items": {"type": "string"}},
         "spice_paths": {"type": "array", "items": {"type": "string"}},
         "content_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}}}]},
    "rail_roles": {"type": "object", "additionalProperties": {"enum": ["power", "ground"]}, "description": "Every rail the cells carry, by LEF pin name."},
    "bond_landing": {"$ref": "#/$defs/landing", "description": "Which of a pad terminal's LEF rectangles is the bond pad. A cell may override it."},
    "pad_label": {"$ref": "#/$defs/layer", "description": "Text layer carrying the pad-terminal label in each cell's GDS."},
    "core_label": {"$ref": "#/$defs/layer", "description": "Text layer carrying the core-terminal labels."},
    "unused_cell": {"type": "string", "description": "Cell placed in every pad slot the request does not assign. Reports as unassigned; carries no chip port."},
    "filler_policy": {"type": "object", "additionalProperties": false, "required": ["order"],
      "properties": {"order": {"type": "array", "minItems": 1, "items": {"type": "string"}, "description": "Filler cell names, widest first. A gap is decomposed greedily in this order; a non-zero remainder is a finding, never a rounded overlap."}}},
    "cells": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/cell"}}
  },
  "$defs": {
    "landing": {"type": "object", "additionalProperties": false, "required": ["layer", "min_side_um"],
      "properties": {"layer": {"type": "string", "description": "LEF layer name."}, "min_side_um": {"type": "number", "exclusiveMinimum": 0, "description": "Both sides of the rectangle are at least this."},
        "companion": {"$ref": "#/$defs/companion", "description": "Present for a split bond pad. The LEF rectangle is then the cell's edge access (it must also lie on the outer edge, y = 0) and the bond landing is the opening of this separate pad cell."}}},
    "companion": {"type": "object", "additionalProperties": false, "required": ["gds_path", "cell", "outset_um", "opening_layer", "min_opening_um"],
      "properties": {"gds_path": {"type": "string", "minLength": 1, "description": "Stream holding the pad cell, relative to the description's directory."},
        "cell": {"type": "string", "minLength": 1, "description": "The pad cell's name in that stream."},
        "outset_um": {"type": "number", "exclusiveMinimum": 0, "description": "Distance from the I/O cell's outer edge (y = 0) out to the centre of the opening, which is centred on the edge access in x."},
        "opening_layer": {"$ref": "#/$defs/layer", "description": "Layer of the passivation opening in the pad cell."},
        "min_opening_um": {"type": "number", "exclusiveMinimum": 0, "description": "Both sides of the opening's bounding box are at least this."}}},
    "mode": {"type": "object", "additionalProperties": false, "required": ["data_terminal"],
      "properties": {"data_terminal": {"type": "string", "description": "Core terminal the request's connects is wired to."},
        "ties": {"type": "object", "additionalProperties": {"enum": ["0", "1"]}, "description": "Constant on each control terminal in this mode; the request's cell_overrides win."}}},
    "layer": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer", "minimum": 0}},
    "current": {"type": "object", "additionalProperties": false, "required": ["value", "source"],
      "properties": {"value": {"type": "number", "exclusiveMinimum": 0, "description": "Limit in mA; the loader converts the Liberty current_unit."},
        "source": {"enum": ["liberty", "curated"], "description": "liberty: read from drive_current on the pad terminal and verified at load. curated: a document the PDK install does not carry; citation is required."},
        "citation": {"type": "string", "minLength": 1}, "corner": {"type": "string"}},
      "if": {"properties": {"source": {"const": "curated"}}}, "then": {"required": ["citation"]}},
    "cell": {"type": "object", "additionalProperties": false, "required": ["name", "role"],
      "properties": {
        "name": {"type": "string", "minLength": 1},
        "role": {"enum": ["signal_in", "signal_out", "signal_bidir", "analog", "power", "ground", "filler", "breaker", "corner"]},
        "pad_terminal": {"type": "string", "description": "LEF pin that is the bond pad. The ring stage centres its bond_landing rectangle on the slot's center_um. Required for every role except filler, breaker, corner."},
        "bond_landing": {"$ref": "#/$defs/landing"},
        "modes": {"type": "object", "additionalProperties": false, "description": "The request io_types this cell serves, and how. A cell serves no io_type that is not a key here.", "properties": {"signal_in": {"$ref": "#/$defs/mode"}, "signal_out": {"$ref": "#/$defs/mode"}, "signal_bidir": {"$ref": "#/$defs/mode"}, "analog": {"$ref": "#/$defs/mode"}}},
        "core_terminals": {"type": "array", "items": {"type": "string"}, "description": "LEF SIGNAL pins the chip wires to a block (A, Y, OE, PU, ASIG5V...). Every entry must be a SIGNAL pin of the LEF macro or the load fails naming it."},
        "feeds": {"type": "string", "description": "Rail a power/ground pad's pad_terminal feeds inside the cell (dvdd feeds DVDD)."},
        "joins": {"type": "array", "minItems": 2, "items": {"type": "string"}, "description": "Rails this cell's own metal ties together. Verified at load against the stream."},
        "pad_current": {"$ref": "#/$defs/current"},
        "esd": {"type": "object", "additionalProperties": false, "required": ["structures"],
          "properties": {"structures": {"type": "array", "items": {"type": "string"}, "description": "Names of ESD sub-cells instantiated under this cell in its GDS, verified at load against the stream. Empty for a cell with no ESD structure."},
            "rating": {"type": ["object", "null"], "additionalProperties": false, "required": ["model", "kv", "citation"], "properties": {"model": {"type": "string"}, "kv": {"type": "number", "exclusiveMinimum": 0}, "citation": {"type": "string", "minLength": 1}}, "description": "Only with a citation. null when the open PDK states none (it does not for gf180mcu_fd_io); the report says null, never a number."}}},
        "breaks": {"type": "array", "items": {"type": "string"}, "description": "breaker only: rails whose conductor does not cross the cell."},
        "keeps": {"type": "array", "items": {"type": "string"}, "description": "breaker only: rails that do cross, so they stay common across the break."}
      },
      "if": {"properties": {"role": {"enum": ["signal_in", "signal_out", "signal_bidir", "analog", "power", "ground"]}}, "required": ["role"]},
      "then": {"required": ["pad_terminal"]}}
  }
}
```

What the loader does with a description (all of it new code, Phase 2a):
resolve `source` through `find_pdk` and `list_hard_macro_libraries`'s view
convention (`pdk.py` already knows the `_fd_io`/`_io` suffixes); read each
cell's LEF with `parse_lef_header` (size, site, symmetry, pin
`DIRECTION`/`USE`) and `parse_lef_macro_pin_ports` (one box per `RECT`);
select the bond landing (below); read the Liberty corner for `drive_current` and the
`power_supply` rails; walk the GDS for the ESD sub-cell names; and verify
every claim the description makes. A cell name with no LEF macro, a
`core_terminals` entry that is not a `SIGNAL` pin, an ESD structure not
under the cell, or a `source: "liberty"` current the Liberty does not carry
as a positive number each fail the load naming the cell. So does a mode whose
`data_terminal` or tie is not one of the cell's `core_terminals`.

**Physical access.** A LEF pin is many rectangles, so the pin's bounding box
anchors nothing. Three selections, all from LEF geometry:

| Access | Rule |
| --- | --- |
| Bond landing | the `pad_terminal` rectangles on `bond_landing.layer` with both sides ≥ `min_side_um`. Exactly one must match; none or several is `chip.pad_access_ambiguous` |
| Edge access (split pad) | the same selection, restricted to rectangles on the outer edge (`y0` equals 0), when `bond_landing.companion` is present |
| Core access | a core terminal's rectangles that touch the core-facing edge (`y1` equals the LEF `SIZE` height) |
| Rail access (a `fed_by` strap) | the pad cell's rail-pin rectangles that touch the same edge |

A core or rail selection with no rectangle fails the load the same way.

**Split bond pads** (issue #12385). Some libraries (IHP `sg13g2_io`,
`sg13cmos5l_io`) end the I/O cell in a narrow terminal on its outer edge and
keep the bondable pad in a separate cell. `bond_landing.companion` names that
cell. The LEF rule selects the edge access, and the bond landing is the
companion's opening, placed `outset_um` out from the cell's outer edge and
centred on the access in x. The loader verifies the opening against
`min_opening_um`, that the companion's conductor on `bond_landing.layer` covers
the opening and overlaps or abuts the access, and that none of its metal
reaches further into the cell than the access. The rules and finding codes are
in [`docs/cli/chip.md`](../cli/chip.md#split-bond-pads).

### 3.3 Chip request, `klt.chip.request/1`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://klayout-tools.org/docs/schemas/chip-request.schema.json",
  "title": "klt chip request",
  "type": "object", "additionalProperties": false,
  "required": ["schema", "name", "die", "io_library", "power_domains", "blocks", "pads"],
  "properties": {
    "schema": {"const": "klt.chip.request/1"},
    "name": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$", "description": "Top cell, DEF design and netlist circuit name."},
    "pdk": {"type": "object", "additionalProperties": false, "properties": {"variant": {"type": "string"}, "root": {"type": ["string", "null"]}}},
    "die": {"$ref": "#/$defs/pinned"},
    "io_library": {"$ref": "#/$defs/pinned"},
    "minimum_block_gap_um": {"type": "number", "minimum": 0, "default": 10},
    "power_domains": {"type": "array", "minItems": 1, "items": {
      "type": "object", "additionalProperties": false, "required": ["name", "supplies", "pads"],
      "properties": {
        "name": {"type": "string", "minLength": 1},
        "supplies": {"type": "array", "minItems": 1, "items": {"type": "object", "additionalProperties": false, "required": ["rail", "net"],
          "properties": {"rail": {"type": "string", "description": "Rail name from the library's rail_roles."},
            "net": {"type": "string", "description": "Chip-level net name for this rail in this domain."},
            "fed_by": {"type": "string", "description": "Rail whose pad feeds this supply when the library has no pad cell for this rail (gf180mcu_fd_io has none for VDD or VSS). It must have the same rail_roles value as rail, and the domain must have a physical pad that feeds it (section 6.1). The two rails are then one net, named net. A supply left unfed is chip.supply_unfed."}}}},
        "pads": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["slot", "cell", "rail"],
          "properties": {"slot": {"type": "string"}, "cell": {"type": "string", "description": "The library's power or ground cell for this pad."}, "rail": {"type": "string", "description": "The rail it feeds: the cell's feeds value."}}}}
      }}},
    "blocks": {"type": "array", "minItems": 1, "items": {
      "type": "object", "additionalProperties": false, "required": ["id", "slot", "domain", "supplies"],
      "dependentRequired": {"layout": ["socket"]},
      "properties": {
        "id": {"type": "string", "pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
        "slot": {"type": "string", "description": "A block_slots[].name in the die file. The block's position is the slot's outline; the request carries no origin or size."},
        "domain": {"type": "string"},
        "layout": {"$ref": "#/$defs/pinned_hashed", "description": "The block's committed stream. Absent before the block is laid out. A hash that no longer matches is the review gate: the request is updated, or the build stops."},
        "top": {"type": "string", "description": "Top cell; required when the stream has more than one."},
        "socket": {"$ref": "#/$defs/pinned_hashed", "description": "The finished block's klt.socket/1 descriptor. Its outline is the footprint; its pins (with direction) are the names supplies and pads refer to."},
        "reference": {"type": "object", "additionalProperties": false, "required": ["path", "content_hash"],
          "properties": {"path": {"type": "string"}, "content_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}, "top": {"type": "string"}, "form": {"enum": ["plain-element", "subckt-call"], "default": "plain-element"}},
          "description": "The block's own netlist, included verbatim in the chip reference. Optional: a block without one is compared as a pin-only black box."},
        "supplies": {"type": "object", "minProperties": 1, "additionalProperties": {"type": "string"}, "description": "Block supply pin name -> domain net. Pin names are the block's own (vdd or VDD); nothing is inferred from case."},
        "no_connect": {"type": "array", "items": {"type": "string"}, "description": "Block pins deliberately left unconnected. A pin neither connected nor listed here is chip.pin_unconnected."}
      }}},
    "pads": {"type": "array", "items": {
      "type": "object", "additionalProperties": false, "required": ["slot", "io_type"],
      "properties": {
        "slot": {"type": "string", "description": "A pad_slots[].name. Every entry is one physical pad."},
        "io_type": {"enum": ["signal_in", "signal_out", "signal_bidir", "analog", "unused"], "description": "The role of the cell at this slot. Power and ground pads are declared in power_domains[].pads, not here."},
        "cell": {"type": "string", "description": "Required when the library has more than one cell for io_type (in_c or in_s; bi_t or bi_24t): otherwise chip.io_type_ambiguous names the candidates."},
        "net": {"type": "string", "description": "Chip-level port net. Defaults to the slot name."},
        "connects": {"type": "object", "additionalProperties": false, "required": ["block", "pin"],
          "properties": {"block": {"type": "string"}, "pin": {"type": "string"}},
          "description": "The block pin wired to the data_terminal of the cell's mode for io_type. Exactly one per signal pad; a signal pad without one is chip.pad_unconnected unless io_type is unused."},
        "cell_overrides": {"type": "object", "additionalProperties": {"type": "string"}, "description": "Core-terminal overrides: terminal -> constant 0 or 1, a net, or <block>.<pin> (a bidirectional pad's Y and OE), e.g. PU: \"1\". Wins over the mode's ties; nothing is synthesised for the block."},
        "current": {"type": "object", "additionalProperties": false, "required": ["value_ma", "citation"],
          "properties": {"value_ma": {"type": "number", "minimum": 0}, "citation": {"type": "string"}},
          "description": "Peak current this pad carries, with where the number comes from. Checked against the cell's pad_current (section 8)."}
      }}}
  },
  "$defs": {
    "pinned": {"type": "object", "additionalProperties": false, "required": ["path"], "properties": {
      "path": {"type": "string", "minLength": 1, "description": "Relative to the request file's directory, like every klt request document."},
      "content_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}}},
    "pinned_hashed": {"type": "object", "additionalProperties": false, "required": ["path", "content_hash"], "properties": {
      "path": {"type": "string", "minLength": 1},
      "content_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"}}}
  }
}
```

One request serves before and after layout; each stage states what it needs
beyond the schema:

| Stage | Needs per block | Without it |
| --- | --- | --- |
| `ring`, `interface` | `id`, `slot`, `domain`, `supplies`, and the `pads[]` that connect to it | schema failure |
| `check` | the same; `layout` and `socket` when present | block-stream checks report `skipped` |
| `assemble`, `signoff`, `run` | `layout` and `socket`, both hash-pinned; `reference` optional, hash-pinned | `chip.block_layout_missing` |

So the interface DEF can be handed out before layout starts, and a finished
block cannot enter assembly without an expected digest.

### 3.4 How a second copy of slot geometry is rejected

The prior art asks for one source and has two for block slots, sizes in
both `blocks.data` and `base_chip.yaml` (four disagree), with pad positions in
a third place, the `padring` `.cfg` template. Ours has one file, and the
rejection of a second copy is mechanical at four points:

1. **The request has nowhere to put geometry.** `additionalProperties:
   false` and no property for a die outline, pad centre, slot outline or
   origin. A request that carries one anyway (`die_size_um`, `pads[].x`,
   `blocks[].origin_um`, `blocks[].size_um`...) fails validation with
   `chip.request_geometry_not_allowed` naming the key, before any file is
   opened.
2. **The die file stores no derived value.** `pin_count` is not a property;
   the loader computes it from `pad_slots`. A consistency pass rejects a slot
   that lies outside the die outline, names a pad slot the die lacks, or names
   one twice. Slots are **alternatives**, so overlap between two of them is
   legal in the die file; it is checked only between the slots a request
   selects: outlines that violate the gap rule are `chip.block_overlap`, a
   shared pad slot is `chip.pad_double_assigned`. EH alone or CH alone passes,
   both fail, and no second list of compatible sets is stored.
3. **The I/O library description stores no die-level fact**, and the loader
   cross-checks the two files where they meet: adjacent pad centres on a
   side must be at least the I/O cell's LEF width apart, or the die is
   refused for this library (`chip.die_pad_pitch`).
4. **Pins and hashes.** The request names exactly one die and one library,
   each pinned by `content_hash` when given; a mismatch is
   `chip.input_hash_mismatch`. The manifest records both hashes.

A die file is still edited by hand when a shuttle publishes new constraints.
That edit is the one place geometry changes, and it is reviewed as one file.

## 4. Result envelope and findings

Every stage returns this envelope (`schema_version: 1`, versioned per stage
like every `klt` verb):

```json
{
  "schema_version": 1,
  "stage": "assemble",
  "status": "fail",
  "chip": "two_block_demo",
  "inputs": [{"role": "die", "path": "dies/chipathon2026_2935.json", "content_hash": "sha256:<64 hex>"}],
  "outputs": [{"kind": "def", "path": "out/two_block_demo.def", "content_hash": "sha256:<64 hex>"}],
  "findings": [{"code": "chip.block_overlap", "severity": "error",
                "message": "block 'por' overlaps block 'bandgap' by 12.5 um",
                "location_um": [350.0, 1475.0, 362.5, 1600.0],
                "subjects": [{"kind": "block", "name": "bandgap"}, {"kind": "block", "name": "por"}]}],
  "stage_result": {},
  "provenance": {"klt_version": "...", "klayout_version": "...", "pdk": {}, "deck": {}}
}
```

`status` is one of `pass`, `fail`; `severity` one of `error`, `warning`;
`location_um` is the one box a human goes to first (`null` when a finding
has none); `subjects[]` names everything involved, `kind` being one of
`block`, `pad`, `slot`, `cell`, `pin`, `net`, `domain`. Every finding code
starts `chip.` and is documented in `docs/cli/chip.md` when it ships. The
codes that carry the epic's planted faults:

| Planted fault | Stage that fails | Code | Location and subjects |
| --- | --- | --- | --- |
| Two overlapping blocks | `check` for selected slots; `assemble` for geometry | `chip.block_overlap` | intersection box; both block ids |
| A swapped pin pair (planted in the assembled DEF) | `assemble`, `signoff` | `chip.pin_reaches_wrong_pad`, then an LVS `net` mismatch | both pad slots; both block pins |
| A missing ground pad | `check` | `chip.domain_missing_ground` | the domain; its supply nets |
| Two blocks share a cell name | `assemble` (warning) | `chip.cell_rename` | each renamed cell, from and to; both blocks |
| A pad wired to nothing | `check`; `signoff` | `chip.pad_unconnected`; then an LVS `net` mismatch | the pad slot; the block pin it should reach |

Exit codes follow `docs/json-contract.md`: `0` pass, `1` application error
(no report), `2` usage, `3` the stage ran and `status` is `fail` (the
envelope is on stdout). `status` is the verdict of record.

### 4.1 Result schema and `stage_result`

The envelope above is an instance of this schema. A passing stage carries
every `stage_result` field; a failing one may stop early, so its fields are
optional but keep their types, and at least one finding is an `error`. `check`
run on an I/O library description alone (Phase 2a) passes with the library
variant, exactly `{checks, io_library}`. An `inputs[]` entry may add a `scope`
and a file `name`; its `path` is `null` for a file outside the repository. `run`
holds the stage envelopes in order, ends at the first `fail`, names it in
`stopped_after`, and repeats its findings. An application error (exit 1) uses
the shared error envelope instead.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://klayout-tools.org/docs/schemas/chip-result.schema.json",
  "title": "klt chip result",
  "type": "object", "additionalProperties": false,
  "required": ["schema_version", "stage", "status", "chip", "inputs", "outputs", "findings", "stage_result", "provenance"],
  "properties": {
    "schema_version": {"const": 1},
    "stage": {"enum": ["check", "ring", "interface", "assemble", "signoff", "run"]},
    "status": {"enum": ["pass", "fail"]},
    "chip": {"type": "string"},
    "inputs": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["role", "path", "content_hash"], "properties": {"role": {"type": "string"}, "path": {"type": ["string", "null"]}, "scope": {"enum": ["repo", "external"]}, "name": {"type": "string"}, "content_hash": {"$ref": "#/$defs/hash"}}}},
    "outputs": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["kind", "path", "content_hash"], "properties": {"kind": {"type": "string"}, "path": {"type": "string"}, "content_hash": {"$ref": "#/$defs/hash"}}}},
    "findings": {"type": "array", "items": {"$ref": "#/$defs/finding"}},
    "stage_result": {"type": "object"},
    "provenance": {"type": "object", "required": ["klt_version", "klayout_version", "pdk", "deck"]}
  },
  "allOf": [
    {"if": {"properties": {"status": {"const": "fail"}}}, "then": {"properties": {"findings": {"contains": {"$ref": "#/$defs/error"}}}}, "else": {"properties": {"findings": {"not": {"contains": {"$ref": "#/$defs/error"}}}}}},
    {"if": {"properties": {"stage": {"const": "check"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/check"}},
      "if": {"properties": {"status": {"const": "pass"}}}, "then": {"properties": {"stage_result": {"anyOf": [{"required": ["checks", "io_library"], "maxProperties": 2}, {"required": ["checks", "assignments", "unassigned_slots", "block_pins"]}]}}}}},
    {"if": {"properties": {"stage": {"const": "ring"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/ring"}},
      "if": {"properties": {"status": {"const": "pass"}}}, "then": {"properties": {"stage_result": {"required": ["pads", "corners", "fillers", "breaks", "rail_segments", "def_path", "gds_path", "netlist_path"]}}}}},
    {"if": {"properties": {"stage": {"const": "interface"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/interface"}},
      "if": {"properties": {"status": {"const": "pass"}}}, "then": {"properties": {"stage_result": {"required": ["slots"]}}}}},
    {"if": {"properties": {"stage": {"const": "assemble"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/assemble"}},
      "if": {"properties": {"status": {"const": "pass"}}}, "then": {"properties": {"stage_result": {"required": ["placement", "renames", "nets", "rail_ties", "early_checks", "fill", "def_path", "gds_path", "netlist_path"]}}}}},
    {"if": {"properties": {"stage": {"const": "signoff"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/signoff"}},
      "if": {"properties": {"status": {"const": "pass"}}}, "then": {"properties": {"stage_result": {"required": ["layout_sha256", "drc", "lvs", "electrical", "verdict", "workarounds"], "properties": {"verdict": {"const": "pass"}, "lvs": {"properties": {"ports_missing": {"maxItems": 0}}}}}}}}},
    {"if": {"properties": {"stage": {"const": "run"}}}, "then": {"properties": {"stage_result": {"$ref": "#/$defs/run"}},
      "if": {"properties": {"status": {"const": "pass"}}},
      "then": {"properties": {"stage_result": {"properties": {"stopped_after": {"type": "null"}, "stages": {"minItems": 5, "items": {"properties": {"status": {"const": "pass"}}}}}}}},
      "else": {"properties": {"stage_result": {"properties": {"stopped_after": {"type": "string"}, "stages": {"contains": {"required": ["status"], "properties": {"status": {"const": "fail"}}}}}}}}}}
  ],
  "$defs": {
    "hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "str": {"type": "string"},
    "strs": {"type": "array", "items": {"type": "string"}},
    "num": {"type": "number"},
    "count": {"type": "integer", "minimum": 0},
    "point": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}},
    "box": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number"}},
    "error": {"required": ["severity"], "properties": {"severity": {"const": "error"}}},
    "finding": {"type": "object", "additionalProperties": false, "required": ["code", "severity", "message", "location_um", "subjects"], "properties": {
      "code": {"type": "string", "pattern": "^chip\\."}, "severity": {"enum": ["error", "warning"]}, "message": {"type": "string"},
      "location_um": {"anyOf": [{"$ref": "#/$defs/box"}, {"type": "null"}]},
      "subjects": {"type": "array", "items": {"type": "object", "additionalProperties": false, "required": ["kind", "name"], "properties": {"kind": {"enum": ["block", "pad", "slot", "cell", "pin", "net", "domain"]}, "name": {"type": "string"}}}}}},
    "checks": {"type": "array", "items": {"type": "object", "required": ["name", "status", "finding_count"], "properties": {"name": {"$ref": "#/$defs/str"}, "status": {"enum": ["pass", "fail", "skipped"]}, "finding_count": {"$ref": "#/$defs/count"}}}},
    "check": {"type": "object", "additionalProperties": false, "properties": {
      "checks": {"$ref": "#/$defs/checks"},
      "io_library": {"type": "object", "required": ["schema_version", "schema", "name", "source", "pdk", "rail_roles", "bond_landing", "cells"]},
      "assignments": {"type": "array", "items": {"type": "object", "required": ["slot", "cell", "io_type", "net", "connects"], "properties": {"slot": {"$ref": "#/$defs/str"}, "cell": {"$ref": "#/$defs/str"}, "io_type": {"$ref": "#/$defs/str"}, "net": {"$ref": "#/$defs/str"}, "connects": {"type": ["object", "null"]}}}},
      "unassigned_slots": {"$ref": "#/$defs/strs"},
      "block_pins": {"type": "array", "items": {"type": "object", "required": ["block", "pin", "binding"], "properties": {"block": {"$ref": "#/$defs/str"}, "pin": {"$ref": "#/$defs/str"}, "binding": {"enum": ["pad", "supply", "no_connect", "unconnected"]}}}}}},
    "ring": {"type": "object", "additionalProperties": false, "properties": {
      "pads": {"type": "array", "items": {"type": "object", "required": ["slot", "cell", "orientation", "origin_um", "pad_center_um", "core_terminals"], "properties": {"slot": {"$ref": "#/$defs/str"}, "cell": {"$ref": "#/$defs/str"}, "orientation": {"$ref": "#/$defs/str"}, "origin_um": {"$ref": "#/$defs/point"}, "pad_center_um": {"$ref": "#/$defs/point"},
        "core_terminals": {"type": "array", "items": {"type": "object", "required": ["name", "layer", "x", "y"], "properties": {"name": {"$ref": "#/$defs/str"}, "layer": {"$ref": "#/$defs/str"}, "x": {"$ref": "#/$defs/num"}, "y": {"$ref": "#/$defs/num"}}}}}}},
      "corners": {"type": "array", "items": {"type": "object", "required": ["slot", "cell", "orientation", "origin_um"]}},
      "fillers": {"type": "array", "items": {"type": "object", "required": ["cell", "count"], "properties": {"cell": {"$ref": "#/$defs/str"}, "count": {"$ref": "#/$defs/count"}}}},
      "breaks": {"type": "array", "items": {"type": "object", "required": ["after_slot", "cell"]}},
      "rail_segments": {"type": "array", "items": {"type": "object", "required": ["rail", "from_slot", "to_slot", "domain"], "properties": {"domain": {"type": ["string", "null"]}}}},
      "def_path": {"$ref": "#/$defs/str"}, "gds_path": {"$ref": "#/$defs/str"}, "netlist_path": {"$ref": "#/$defs/str"}}},
    "interface": {"type": "object", "additionalProperties": false, "properties": {
      "slots": {"type": "array", "items": {"type": "object", "required": ["slot", "outline_um", "socket_path", "def_path", "pins", "blockages"], "properties": {"slot": {"$ref": "#/$defs/str"}, "outline_um": {"$ref": "#/$defs/box"}, "socket_path": {"$ref": "#/$defs/str"}, "def_path": {"$ref": "#/$defs/str"},
        "pins": {"type": "array", "items": {"type": "object", "required": ["name", "direction", "use", "layer", "x", "y"], "properties": {"direction": {"enum": ["INPUT", "OUTPUT", "INOUT"]}, "x": {"$ref": "#/$defs/num"}, "y": {"$ref": "#/$defs/num"}}}},
        "blockages": {"type": "array", "items": {"$ref": "#/$defs/box"}}}}}}},
    "assemble": {"type": "object", "additionalProperties": false, "properties": {
      "placement": {"type": "array", "items": {"type": "object", "required": ["block", "slot", "origin_um", "orientation", "cell"], "properties": {"origin_um": {"$ref": "#/$defs/point"}}}},
      "renames": {"type": "array", "items": {"type": "object", "required": ["block", "from", "to", "reason"], "properties": {"reason": {"enum": ["collision", "shared_pdk"]}}}},
      "nets": {"type": "array", "items": {"type": "object", "required": ["name", "from", "to", "routed"], "properties": {"routed": {"type": "boolean"}}}},
      "rail_ties": {"type": "array", "items": {"type": "object", "required": ["domain", "rail", "fed_by", "slot"]}},
      "early_checks": {"$ref": "#/$defs/checks"},
      "fill": {"type": "object", "required": ["verb", "layers", "report"], "properties": {"verb": {"const": "klt fill"}, "layers": {"type": "array"}, "report": {"$ref": "#/$defs/str"}}},
      "def_path": {"$ref": "#/$defs/str"}, "gds_path": {"$ref": "#/$defs/str"}, "netlist_path": {"$ref": "#/$defs/str"}}},
    "signoff": {"type": "object", "additionalProperties": false, "properties": {
      "layout_sha256": {"$ref": "#/$defs/hash"},
      "drc": {"type": "object", "required": ["report", "status", "violation_count", "foundry_cell_exceptions"], "properties": {"violation_count": {"$ref": "#/$defs/count"}, "foundry_cell_exceptions": {"type": "array"}}},
      "lvs": {"type": "object", "required": ["report", "status", "engine", "ports_expected", "ports_found", "ports_missing", "abstracted_cells", "pad_interiors_verified"], "properties": {"engine": {"const": "klayout"}, "ports_expected": {"$ref": "#/$defs/strs"}, "ports_found": {"$ref": "#/$defs/strs"},
        "ports_missing": {"type": "array", "items": {"type": "object", "required": ["port", "merged_into"], "properties": {"port": {"$ref": "#/$defs/str"}, "merged_into": {"type": ["string", "null"]}}}},
        "abstracted_cells": {"type": "array"}, "pad_interiors_verified": {"const": false}}},
      "electrical": {"type": "object", "required": ["domains", "pad_current", "esd"], "properties": {"domains": {"type": "array"}, "pad_current": {"type": "array"}, "esd": {"type": "array"}}},
      "verdict": {"enum": ["pass", "fail"]},
      "workarounds": {"$ref": "#/$defs/strs"}}},
    "run": {"type": "object", "additionalProperties": false, "required": ["stages", "stopped_after"], "properties": {
      "stopped_after": {"type": ["string", "null"]},
      "stages": {"type": "array", "items": false, "prefixItems": [
          {"allOf": [{"$ref": "#"}, {"properties": {"stage": {"const": "check"}}}]},
          {"allOf": [{"$ref": "#"}, {"properties": {"stage": {"const": "ring"}}}]},
          {"allOf": [{"$ref": "#"}, {"properties": {"stage": {"const": "interface"}}}]},
          {"allOf": [{"$ref": "#"}, {"properties": {"stage": {"const": "assemble"}}}]},
          {"allOf": [{"$ref": "#"}, {"properties": {"stage": {"const": "signoff"}}}]}],
        "allOf": [
          {"if": {"prefixItems": [{"required": ["status"], "properties": {"status": {"const": "fail"}}}]}, "then": {"maxItems": 1}},
          {"if": {"prefixItems": [true, {"required": ["status"], "properties": {"status": {"const": "fail"}}}]}, "then": {"maxItems": 2}},
          {"if": {"prefixItems": [true, true, {"required": ["status"], "properties": {"status": {"const": "fail"}}}]}, "then": {"maxItems": 3}},
          {"if": {"prefixItems": [true, true, true, {"required": ["status"], "properties": {"status": {"const": "fail"}}}]}, "then": {"maxItems": 4}}]}}}
  }
}
```

## 5. The I/O library description, filled in for `gf180mcu_fd_io`

Shipped at `data/io_libraries/gf180mcu_fd_io.json` and force-included into
the wheel the way `data/remote-sim-ami-manifest.json` is
(`[tool.hatch.build.targets.wheel.force-include]`), so a packaged install
reads it without a checkout; a request may point at its own file instead.
Source: `pdk_library`, `gf180mcu_fd_io`, open_pdks `f6eeac7d`, `gf180mcuD`.
`rail_roles`: `DVDD` power, `DVSS` ground, `VDD` power, `VSS` ground (the
Liberty `power_supply` block names the same four). `pad_label` `[81, 10]`
(Metal5 label), `core_label` `[36, 10]` (Metal2 label). `unused_cell`:
`gf180mcu_fd_io__asig_5p0`, as the prior art does. `filler_policy.order`:
`fill10`, `fill5`, `fill1`, with `fillnc` last.

| Cell | Role | Pad terminal | Core terminals | Pads it feeds / breaks | ESD sub-cells in its GDS |
| --- | --- | --- | --- | --- | --- |
| `gf180mcu_fd_io__in_c` | signal_in | `PAD` | `PU`, `PD`, `Y` | | `comp018green_esd_cdm`, `pmos_6p0_esd_40` |
| `gf180mcu_fd_io__in_s` | signal_in | `PAD` | `PU`, `PD`, `Y` | | same |
| `gf180mcu_fd_io__bi_t` | signal_bidir | `PAD` | `A`, `Y`, `CS`, `SL`, `IE`, `OE`, `PU`, `PD`, `PDRV0`, `PDRV1` | | same |
| `gf180mcu_fd_io__bi_24t` | signal_bidir | `PAD` | `A`, `Y`, `CS`, `SL`, `IE`, `OE`, `PU`, `PD` | | `comp018green_esd_cdm`, `pmos_6p0_esd` |
| `gf180mcu_fd_io__asig_5p0` | analog | `ASIG5V` | `ASIG5V` | | `comp018green_esd_hbm` |
| `gf180mcu_fd_io__dvdd` | power | `DVDD` | none | feeds `DVDD`; `joins` `DVDD`, `VDD` | `comp018green_esd_clamp_v5p0_DVDD`, `comp018green_esd_rc_v5p0` |
| `gf180mcu_fd_io__dvss` | ground | `DVSS` | none | feeds `DVSS`; `joins` `DVSS`, `VSS` | `comp018green_esd_clamp_v5p0_DVSS`, `comp018green_esd_rc_v5p0` |
| `gf180mcu_fd_io__cor` | corner | | | | `ESD_CLAMP_COR`, `comp018green_esd_clamp_v5p0_1`, `_2`, `comp018green_esd_rc_v5p0`, `_1` |
| `gf180mcu_fd_io__fill10` / `fill5` / `fill1` | filler | | | carry all four rails | none |
| `gf180mcu_fd_io__fillnc` | filler | | | carries all four rails; see DRC below | none |
| `gf180mcu_fd_io__brk5` / `brk2` | breaker | | | `breaks`: `DVDD`, `DVSS`, `VDD`; `keeps`: `VSS` | none |

Sizes, sites and pins come from the LEF at load time: every I/O cell 75 ×
350 µm on `GF_IO_Site`, `SYMMETRY X Y R90`; the corner 355 × 355 µm;
`fill10`/`fill5`/`fill1`/`fillnc` 10/5/1/0.1 µm wide; `brk5`/`brk2` 5/2 µm.
Four rails cross every cell on Metal3/4/5 as horizontal stripes (in the
LEF frame: DVSS y 70–117, DVDD 118–229, VSS 246–253 and 318–325, VDD
254–261 and 310–317), labelled on `[42, 10]`. The breaker's stripes were
measured: only the two VSS stripes cross it, which is what `breaks`/`keeps`
record. A multi-project die therefore gets a chip-wide VSS and one
segment of the other rails per break-delimited group, and each group needs its
own `dvdd` and `dvss` pad (the prior art's rule, now data).

**Bond landing.** `bond_landing` is `{"layer": "Metal5", "min_side_um": 40}`.
It selects exactly one rectangle, (7.5, 2)–(67.5, 62), centre (37.5, 32), on
all six pad-bearing cells checked (`in_c`, `bi_t`, `bi_24t`, `asig_5p0`,
`dvdd`, `dvss`). `dvdd`'s `DVDD` pin has 91 rectangles whose common box
centres at (37.5, 176), 144 µm from the pad.

**Modes** (control polarity from the library Verilog: `bufif1(PAD, A, OE)`,
`and(Y, PAD, IE)`, pulls active only with `OE` low):

| Cells | `io_type` | `data_terminal` | `ties` |
| --- | --- | --- | --- |
| `in_c`, `in_s` | `signal_in` | `Y` | `PU` 0, `PD` 0 |
| `bi_t`, `bi_24t` | `signal_out` | `A` | `OE` 1, `IE` 0, `CS` 0, `SL` 0, `PU` 0, `PD` 0; `bi_t` also `PDRV0` 0, `PDRV1` 0 |
| `bi_t`, `bi_24t` | `signal_bidir` | `A` | `IE` 1, `CS` 0, `SL` 0, `PU` 0, `PD` 0 (and `PDRV*` on `bi_t`); `OE` and `Y` come from `cell_overrides` |
| `asig_5p0` | `analog` | `ASIG5V` | none |

The tie values are defaults, not electrical recommendations.

**No pad for the core rails, and they are not separate.** `dvdd`'s LEF ports
are `DVDD`, `DVSS`, `VSS` and `dvss`'s are `DVDD`, `DVSS`, `VDD`, and no other
cell has a power or ground pad. The missing port is not an unconnected rail:
with a `dvdd` abutted to fillers, metal and vias alone join the `VDD` stripes
to `DVDD`; with a `dvss`, `VSS` to `DVSS`. Each cell records this as `joins`.
So on this library a `VDD` supply is `fed_by` `DVDD` and `VSS` by `DVSS`
(power from power and ground from ground only) and no strap is needed. The
request still has to say so, because the tie decides net names: a request that
keeps a joined pair apart is `chip.rails_not_separable`. Since breakers keep
`VSS` common and every `dvss` joins it to its `DVSS`, all domains share one
ground net. A library whose core rails are separate (the canary's `core_pad`)
declares no such `joins`. `klt erc` sees one island per tied net.

**Pad current.** LEF carries none. The Liberty files carry a positive
`drive_current` on the pad terminal of exactly two cells, read at load and
reported with `limit_kind: "liberty_drive_current"`: `bi_24t` 24 000 µA,
`bi_t` 16 000 µA (`gf180mcu_fd_io__tt_025C_3v30.lib`, `current_unit: "1uA"`).
`ASIG5V`, `DVDD` and `DVSS` carry an explicit `drive_current : 0` (lines 119,
2821, 2849). The loader treats a value that is zero or negative as absent: it
is no usable limit, so those cells, `in_c` and `in_s` all report
`pad_current: null`. The positive figure is a drive strength, not the DRM's
absolute maximum; the description's `curated` form with a citation is how a
project that holds the DRM states a different limit. A declared pad current on
a cell whose limit is null is `chip.pad_current_unknown`, a failure, never a
pass.

**ESD.** No file in the library's `lef/`, `lib/`, `spice/`, `cdl/` or
`verilog/` directories mentions ESD, HBM or a kV figure. What the GDS does
carry is the structure: the sub-cells in the table above, which the loader
verifies are instantiated under each cell. So the description can say a cell
*has* an ESD structure, and the assembled chip can be checked for instantiating
such a cell with an unchanged `klt cell-hash`; it cannot state a rating, and
`esd.rating` is `null` for every cell in this library. The report says so.

**DRC alone.** `fillnc` is the one cell that fails the curated deck by
itself (81 violations, section 1), so it is the last filler in the policy. A
gap must decompose exactly into filler widths (10, 5, 1, then 0.1 µm); a
remainder is `chip.ring_gap_not_decomposable`, never a rounded overlap. When
`fillnc` is used the ring stage says so in `fillers[]`, and the signoff stage
writes a `foundry_cell_exceptions` record for it (`klt cell-hash` of the bare
cell, `rules` from a bare-cell `klt drc` report, `instances: n`), the form
`klt signoff` already grades. The Chipathon die should not need it: each side
has 2225 − 22 × 75 = 575 µm of gap over 23 gaps, 25 µm each when spread
evenly, which is two `fill10` and one `fill5`; Phase 2 confirms that against
the `padring` DEF.

**Does it cover `gf180-io-ring`?** Yes, through `source.kind: "stream"`.
That canary draws its own cells (`gpio`, `dvdd_pad`, `dvss_pad`, `core_pad`,
`corner`, `filler`, `filler_5`, `filler_1`) from its own schematics on the
gf180mcu primitives, at the foundry footprints (75 × 350, 355 × 355), with a
similar port set (`gpio`: `A OE IE PU PD Y PAD DVDD VDD DVSS VSS`) and one
cell the foundry library lacks (`core_pad`, a core-supply pad). Its
description names `layout/gf180_io_ring.gds`, its per-cell `.spice` files
and a LEF from `klt lef-abstract`, and its `esd.rating` is `null` because
the canary states it is not ESD-rated. Nothing in the ring generator may
assume a foundry cell name, a port list, or that a rail has a pad. Loading
the canary's cells through the same loader is Phase 6's second check.

## 6. What each stage builds, and what it wraps

### 6.1 `check` (new: `chip_check.py`)

Resolves the three documents and every block; verifies hashes; assigns
cells to pad slots from `io_type`: the candidates are the cells with that key
in `modes`, `cell` names one where there are several (`chip.io_type_ambiguous`
otherwise), and none is `chip.io_type_unknown`. Among the **selected** block
slots it applies the overlap and pad-ownership checks of section 3.4. For a
block with a `layout` it checks the slot's outline through `klt socket-check`
(the slot's `outline_um` and pad-core positions become a socket descriptor, so
a block 1 µm too large fails `outline` with its own numbers) and runs `klt
precheck --deck gf180mcu` on the stream.

Pins: every `connects` and supply pin is checked against the block's socket
when it has one. A pad's data terminal must oppose the block pin: a socket
`OUTPUT` goes to a cell `INPUT` (`A`), a socket `INPUT` from a cell `OUTPUT`
(`Y`), else `chip.direction_conflict`; a signal pin with no direction is
`chip.pin_direction_unknown`. Every `INPUT` core terminal is driven by
`connects`, a tie or `cell_overrides`, else `chip.core_terminal_floating`.

Power, before any strap or ERC alias exists:

- each `pads[]` entry of a domain has `rail` equal to its cell's `feeds`, and
  the cell's role equal to `rail_roles[rail]`;
- each domain has a pad on a power rail and one on a ground rail
  (`chip.domain_missing_supply`, `chip.domain_missing_ground`);
- each `supplies[]` entry is fed by a pad of this domain for its own rail, or
  names a `fed_by` rail of the **same role** that such a pad feeds. A role
  mismatch (`VDD` fed by `DVSS`) is `chip.feed_role_mismatch`; no such pad is
  `chip.supply_unfed`;
- no `net` name serves rails of both roles (`chip.feed_role_mismatch`), and a
  fed rail and its feeder do not carry two names
  (`chip.supply_net_conflict`);
- every `joins` pair of a domain's pad cells is declared as that `fed_by` tie
  (`chip.rails_not_separable`); domains whose ground rails are common across
  breakers name one ground net (`chip.supply_net_conflict`).

Output: the envelope, and the socket descriptor per block slot that
`interface` also writes.

### 6.2 `ring` (new: `chip_ring.py`, `chip_def.py`, `chip_netlist.py`)

Places each assigned cell so that its bond-landing centre (section 3.2) lands
on the slot's `center_um`, with the pad facing the die edge and the core terminals
facing the core; orientation is derived from the LEF port rectangle, not
stored (the four tokens per side are confirmed against YosysHQ `padring` in
Phase 2, which is the oracle for this stage). Fills each gap between
neighbours with the filler policy. Breakers: the request's `power_domains`
decide them. A break is placed at the first and last pad of every domain and
before any second power or second ground pad inside one domain, replacing
fillers in that gap, so every break-delimited group holds exactly one power
and one ground pad. Every break-delimited rail segment gets an explicit net
name, `<domain>_<rail>` inside a domain and `FLOAT_<rail>__<n>` for a segment
no pad feeds; none is ever merged with a neighbour's.

A split pad (section 3.2) is placed the same way, its bond-landing centre being
the companion's opening outside the cell, with one companion instance per pad
slot. Companions that touch each other, overlap another ring cell or leave the
die are refused before anything is written, and the written stream must show
the metal under each opening reaching its I/O cell's drawn metal. Companions
are physical metal only: they appear in the GDS and in `stage_result`, not as
DEF components or netlist instances.

Outputs: `<name>_padring.gds` (the ring cell, built with `pya` from the
library GDS), `<name>.def` (corners, pads, fillers, breakers as components;
one `PINS` entry per pad slot and per core terminal, geometry from the LEF
port rectangles), `<name>_padring.v` and `<name>_padring.spice` (the
structural padring, instance names = slot names). Then `klt seam-check` on
each side (the four rails continuous across every abutment) and `klt
ring-check` on each VSS stripe (one closed annulus each), both inside the
stage.

The DEF writer is new because KLayout's Python API has no DEF export. It
writes the DEF 5.8 subset the reader in `place_and_route_gds_merge.py`
already consumes (`DESIGN`, `UNITS DISTANCE MICRONS 1000`, `DIEAREA`,
`COMPONENTS`, `PINS ... + PLACED ... + LAYER ... RECT`, `BLOCKAGES`), and
its output is round-tripped through `read_routed_def` in the stage's tests.

### 6.3 `interface` (new: the socket and DEF writers; wraps `klt lef-abstract`)

For each occupied block slot writes the socket descriptor (`klt.socket/1`:
`outline` = the slot's `outline_um`, `pins[]` = the block's pins at their
positions in the slot frame, each with `direction`/`use` from the pad or
supply it lands on) and `<slot>.def`. The pin names come from the request's
`connects` and `supplies` and the direction from the pad cell's data terminal,
so this stage reads no block layout or socket. `<slot>.def` holds `DIEAREA` (the outline), the block's
pins as `PINS` with the geometry the ring stage gave the matching core
terminal and the slot's `blockages_um` as `BLOCKAGES`. `klt lef-abstract`
then produces the block LEF the assembly reads beside the I/O LEFs. The
block's own stream is not touched; a block is drawn to fit the DEF, and
`klt socket-check` is what says whether it does.

### 6.4 `assemble` (new: `chip_assemble.py`; wraps the DEF merge, `klt fill`)

Requires every block's hash-pinned `layout` and `socket`, and a passing
`check` (no strap is drawn for an unvalidated feed). Writes one integrated
`<name>.def`: the padring as a component, one
component per block, unrotated, at its slot's outline lower left (the block's
socket outline lower left lands there, so a stream whose own bbox starts
off-origin, as both gallery blocks' do, is placed by its contract and not by
its bounding box); the nets that join each pad's core terminals to the block
pins and tie-offs; the supply nets; and, per `fed_by`, the tie, reported in
`rail_ties[]`: a strap at the domain's pad, labelled with the supply net, only
where no pad cell already `joins` the pair. The GDS is produced only by reading that DEF back
with `read_routed_def` and the LEFs (`klt lef-abstract` for the padring and
each block, the foundry LEFs for the I/O cells) and copying each hierarchy in
with `copy_tree`, exactly the `klt place-and-route --from-def` path. Each
block is read into its own `pya.Layout` first (its own dbu), and the
physical bounding box in µm is asserted unchanged after the copy.

**Cell renaming.** A cell name used inside more than one block is shared
when the two subtrees have the same `klt cell-hash`, and renamed to
`<block>__<name>` in every block otherwise, reported in `renames[]`. A cell
that hashes equal to the PDK library cell of its name (a standard cell, an
SRAM macro) keeps its name in a collision, so `klt lvs`'s `abstract_cells`
globs and `reference.library` still resolve. No block stream is modified.

**Wiring.** The pad-to-block nets are drawn as top-level metal between the
core-terminal port rectangle from the LEF and the block pin's conductor at
its socket position, on the layers the LEF port names. `klt gen-compose` is
not used for this: it composes generated cells and routes two-pin nets
(bundles as spanning trees) between ports its request declares, and knows
nothing of a DEF, a slot or a renaming map. Where its pre-existing-cell form
(`{gds_path, cell_name, ports, bbox_um}`) is useful is the shape it gives a
port, which the socket descriptor already carries.

**Early checks on the assembled result**, before fill: every block inside
its slot and the die (`klt socket-check` on the slot socket, `chip.block_overlap`
on pairwise outlines with the gap rule: exactly the minimum is legal,
touching is not); every block pin on its pad's net, traced through the
top-level metal by the same extraction LVS uses (`chip.pin_reaches_wrong_pad`
names both ends); the padring seams and ring again; `klt interface-check`
between each block and the padring at the placement. Then `klt fill` on the
core area writes `<name>.gds`, the delivered stream. `klt fill` draws on the
`<Layer>_Dummy` datatype (4), which the extraction deck does not read as a
conductor, so signoff compares that file and needs no unfilled stand-in.

### 6.5 `signoff` (wraps `klt drc`, `klt lvs`, `klt erc`, `klt power`, `klt signoff`)

Section 7 has the LVS; section 8 the electrical checks. DRC: `klt drc
--deck gf180mcu` on the delivered `<name>.gds`, the same file LVS and ERC
read: the stage records its `layout_sha256`, and a report whose input hash
differs is `chip.input_hash_mismatch`. Violations whose `source_path`
lies inside an I/O library cell are graded by the `foundry_cell_exceptions`
records the stage writes for any cell that failed alone, never waived
silently; every other violation is a finding with its box. The stage writes
a `klt signoff` manifest for the chip and the verdict is that manifest's.

## 7. Chip-level LVS with no netlist repair

**Reference.** `assemble` writes `<name>.spice` from the request and the ring
result: `.SUBCKT <name> <ports>`; one `X` card per pad slot instantiating its
I/O cell's stub, one per placed `cor`, `fill10` and `fill5`, and one per block
instantiating the block's own reference top with its pins on the nets the
request names. A `fed_by` rail and its feeder are one net. The stubs are
pin-only sub-circuits generated from the description's terminal lists
(`PU PD PAD Y DVDD DVSS VDD VSS` for `in_c`, in the library Verilog's order;
`DVDD DVSS VDD VSS` for the corner and fillers) and written to
`<name>_io_stubs.spice`; the foundry device-level `gf180mcu_fd_io.spice` is
deliberately not in the compare (below). A block without a `reference` is a
pin-only stub too. Net names are the request's, so a mismatch report names the
pad slot and the block pin, not `$17`.

**Layout.** `klt lvs` with `layout.file` = the delivered `<name>.gds`,
`layout.abstract_cells` = the explicit list of cells given a stub
(`gf180mcu_fd_io__in_c`, `…__cor`, `…__fill10`, `…__fill5`, …, never
`gf180mcu_fd_io__*`), `layout.abstract_cell_lef` = their LEF paths,
`layout.top_cell_pins: true`, `options.keep_extracted: true` and
`options.strict_top_level_pin_count: true`. Each listed cell is a black box on
both sides, compared on its pins by name; a block with a `reference` is
compared at device level; one without is a black box too.

**Engine.** Signoff uses the curated `klayout` engine only, which both gallery
blocks were verified with. `klayout-runset` retains no extracted netlist and
its `net_correspondence` rows name no circuit, so it cannot show port identity;
it may be run as a non-gating cross-check. The request has no engine field.

**Why the foundry I/O netlist stays out.** The foundry `.spice` describes
the pad's transistors. Comparing device-level pads against pin-only layout
boxes cannot match, and the alternative, extracting the pads to devices,
compares pad interiors the chip did not draw. The report discloses the
boundary: `abstracted_cells[]` lists every abstracted cell type with its
instance count and expected ports, and the verdict carries
`pad_interiors_verified: false`. The same limit is documented for
`layout.abstract_cells` today ("Pad interiors are unverified").

**Which cells, measured.** The corner, `fill10` and `fill5` extract devices
(358, 32, 70), so leaving them flattened against a reference without them
cannot match. A test ring of `cor`, two `fill10` and one `fill5`, all
abstracted, is `match`; so is one of `cor`, `fill10` and `in_c` with a top-cell
label on the pad landing, which exports that port. `fill1`, `fillnc` and the
breakers extract no device and stay flattened. `klt lvs` documents that a
wildcard over this library catches `fill1`, whose 36 `DVDD` labels span 12
disconnected conductors, and stops the compare; hence the explicit list.

**Supply pads tie the core rails.** A test ring with `dvdd` and `dvss`
extracts `VDD` with `DVDD`, and `VSS` with `DVSS`, as one net each, abstracted
or flat. That is the metal of section 5, not an extraction error: the
reference names each tied pair as one net, which the `check` rules guarantee
the request has declared.

**Port identity.** `assemble` labels each port (every pad net and supply net)
once, in the top cell: pad nets on the bond landing, supplies on their rail.
The stage reads the pins of the `.SUBCKT <name>` line in the netlist `klt lvs`
retained (`environment.extracted_netlist`): the top circuit, and nothing else.
`net_correspondence` is not used for this, because its `pin: true` rows include
child circuits' pins (a `LEAF.PAD` row would hide a missing top `PAD`). A port
is found only when a top pin is named exactly it. Two labels on one conductor
extract as a single pin with a joined name (`.SUBCKT TOP PAD|RET`), so both
ports are missing, each with `merged_into`. This check is independent of the
compare's `status`, which can be `match` with a top port short.

| Case | Where it shows | What the stage reports |
| --- | --- | --- |
| A chip-level port has no top pin of its own name: label absent, or merged into another net | the extracted top circuit's pin list | `chip.lvs.missing_port` `{port, slot, cell, instance, expected_net, merged_into: null\|net}` |
| An abstracted cell lacks a port the stub names, or has one the stub does not | a compare mismatch on that cell's circuit | passed through with the slot added; `status: fail` |
| A block's pin is not a top-level pin of the block's extracted circuit | the block's own `klt lvs` mismatch (its reference and layout disagree) | `chip.block_lvs` naming the block and pin; the block is not signoff-clean and the chip cannot be either |

`ports_expected` is the request's pad nets plus supply nets; `ports_found` is
the top circuit's pin names; `ports_missing` is the difference, and any entry
fails the stage. The prior art's runner restores ports Magic dropped with
zero-ohm resistors before Netgen compares; documented and practical, but it
compares a netlist that is not what was extracted. Here the extracted netlist
is the only layout-side input, and `stage_result.workarounds` is `[]`.

## 8. Electrical checks at chip level

| Check | How | Failure |
| --- | --- | --- |
| Every domain has a supply and a ground pad | request-level in `check`: each domain's `pads[]` has one pad on a power rail and one on a ground rail | `chip.domain_missing_ground` / `chip.domain_missing_supply` |
| A rail is fed only from a pad of its own polarity | the power rules of section 6.1, in `check` | `chip.feed_role_mismatch` |
| Every supply rail is one island per domain, and reaches its pad | `klt erc` on the delivered `<name>.gds` with a generated supply spec: one `nets[]` entry per domain net (`kind: supply`, `same_net_as` for a block pin name that differs from the domain net and for each `fed_by` tie that passed `check`), stackup from the PDK; `erc.unconnected_net` and `erc.supply_short` become findings with the rail and the slot | `chip.supply_unfed`, `chip.supply_island_unconnected` |
| Every pad reaches its block pin | from the extracted netlist (section 7): the net of each `connects` pin also holds that pad's core terminal | `chip.pin_reaches_wrong_pad` / `chip.pad_unconnected` |
| ESD paths exist | each signal and analog pad instantiates a cell whose description lists ESD structures, and that cell's `klt cell-hash` in the assembly equals the library's bare-cell hash | `chip.esd_structure_missing` / `chip.esd_cell_modified` |
| Pad current within the cell's limit | each `pads[].current` against the cell's `pad_current`; then, optionally, `klt power` with `current_a` per pad net on the pad-to-core wiring for the metal's own `current_limit_a_per_um` | `chip.pad_current_exceeded` `{slot, cell, declared_ma, limit_ma, limit_kind}` / `chip.pad_current_unknown` |

The ESD check is a presence check and says so: `rating` is reported as the
description states it, `null` for `gf180mcu_fd_io`. Nothing claims a kV
figure.

## 9. The Chipathon 2026 die as an example file

`examples/chip/dies/chipathon2026_2935.json` (committed in Phase 3):
outline `[0, 0, 2935, 2935]`, grid 0.005 µm, four `cor` corners at 355 µm,
88 pad slots (`N01`–`N22` and `S01`–`S22` left to right, `E01`–`E22` and
`W01`–`W22` bottom to top, as the template numbers them), 18 block slots from `blocks.data` with its `Pin order`
column expanded into `pad_slots` and its `Placement`/`width`/`height` as
`outline_um`. Pad centres come from one YosysHQ `padring` run of the prior
art's template at `d44ae651`, recorded in the file's `provenance`; Phase 2
compares our ring against that run.

`blocks.data` against `base_chip.yaml`, width × height in µm, still so at
`4c713c4f`: EH2 605 × 1005 vs 495 × 1225; EV2 1005 × 605 vs 1225 × 495; CH2
1110 × 1005 vs 1110 × 1225; CV2 1005 × 1110 vs 1225 × 1110. We did not check
which value their flow uses. The example file records the `blocks.data`
values and lists the four in `notes`; Phase 3's acceptance is that the
table passes our consistency pass or the differences are listed, which it
does by construction.

The 18 slots are alternatives, not one simultaneous floorplan: EH and CH both
start at (350, 1475) and own W12–W16, and a request picks one (section 3.4).

A single-project chip is the simplest request: one block slot with every
pad slot it needs, one domain, no breakers beyond the first and last pad.

## 10. The two gallery blocks for the end-to-end case

Checked on 2026-12-27 by cloning each repository, re-hashing the GDS,
reading the committed DRC and LVS envelopes and listing the top cell's
labels. Neither block has a PR-boundary shape, so its footprint comes from
its socket descriptor, not from a layer.

| | `gf180-bandgap` | `gf180-temp-por` |
| --- | --- | --- |
| Commit | `08c1f83` | `bf14d28f` |
| Stream / top cell | `layout/bandgap_top/bandgap_top.gds` / `bandgap_top` | `layout/cells/temp_por_top.gds` / `temp_por_top` |
| Shape | flat, 1 cell | 6 cells, 4 instantiated under the top |
| Bounding box (µm) | 222.1 × 292.3, from (−3.4, −3.8) | 954.5 × 602.5, from (−44.25, −394.25) |
| GDS sha256 | `e2004ef6…` | `fec5706f…` |
| DRC | `status: clean`, 0 violations, `layout/drc/reports/bandgap_top/20261117-162238-92475fa.drc.json` (klt 0.9.3.dev663, klayout 0.30.13) | `status: clean`, 0 violations, `layout/reports/temp_por_top/drc.json` (klt 0.8.0, klayout 0.30.14) |
| LVS | `status: match`, 164/164 devices, 82/82 nets, 3/3 pins, 9 warning-only mismatches, `…/20261117-162205-92475fa.lvs.json` | `status: match`, 239/239 devices, 136/136 nets, 5/5 pins, 3 warning-only mismatches, `layout/reports/temp_por_top/lvs.json` |
| Fresh? | the GDS hash equals the `content_hash` items 3 and 4 cite | the GDS hash equals `provenance.input.content_hash` of both reports and the hash items 2, 3, 4, 7 and 11 cite |
| Pins (layout labels) | `vdd`, `vref`, `vss` on 34/10 | `CTAT`, `PTAT`, `RESETn`, `VDD`, `VSS` on 36/10 (LVS pairs layout `EN\|RESETn` with reference `RESETN`) |
| Reference | `layout/lvs/bandgap_top.ref.spice`, top `BANDGAP_TOP` | the repo's committed reference, top `TEMP_POR_TOP` |
| T1 | items 3 and 4 met | items 3 and 4 met; 8 of 11 met, `tier: null` |

Why these two: both are clean on both checks with fresh evidence; their
supply pins differ in case (`vdd`/`vss` against `VDD`/`VSS`), which forces
the request's `supplies` mapping and forbids inferring a rail from a name;
one is flat and one hierarchical; neither outline starts at the origin; and
at roughly 400 devices together they fit a CI-time LVS. Rejected after
reading each repository's own status: `gf180-comparator` (28 violations
under the 0.10.10 deck), `gf180-sar-adc` and `gf180-rcosc` (not DRC clean),
`gf180-pll` (`pll_top` carries an inherited violation), and
`gf180-riscv-soc`, whose `soc_top` is 2940 × 1960 µm in a 49 MB stream with
341,065 instances: it nearly fills the Chipathon die and is named here as the
scale case, not the committed example. The end-to-end request puts both
blocks in one domain, with `vref`, `CTAT` and `PTAT` on analog pads. `RESETn`
is the block's push-pull output, so it goes on a `signal_out` pad with `cell:
gf180mcu_fd_io__bi_t`: the block pin drives `A`, `OE` is 1 and `IE` 0 (the
mode's ties), and the pad drives the package pin.

## 11. Reuse plan

| Missing piece (epic) | Decision | Wraps or extends | Limits carried |
| --- | --- | --- | --- |
| I/O library description and loader | **new** `io_library.py` | `pdk.find_pdk`, `list_hard_macro_libraries` (view dirs), `lef_header.parse_lef_header` / `parse_lef_macro_pin_ports`, `liberty_parse` | LEF has no current or ESD; Liberty `drive_current` is a drive strength on two cells; no rating in the open PDK; pad geometry from LEF is one box per `RECT`, selected by the access rules of section 3.2 |
| Pad-ring generator | **new** `chip_ring.py`, `chip_def.py`, `chip_netlist.py` | `klt seam-check` (rails continuous across abutments), `klt ring-check` (closed) | pad positions must equal `padring`'s on the same die (Phase 2 oracle); DEF writer round-tripped through `read_routed_def` |
| Chip description format | **new** schemas in section 3 | `docs/json-contract.md` envelope, exit codes, `--check`/`--rerun` provenance | published to `docs/schemas/` only when the verb ships |
| Assignment of pins to pads | **new**, in `check` | | explicit `connects`; nothing inferred from order; `cell_overrides` for tie-offs, nothing synthesised |
| Interface DEF per block | **new** DEF writer + socket writer | `docs/schemas/socket.schema.json`, `klt socket-check` (JSON descriptor only, no DEF input today), `klt lef-abstract` | `socket-check` never emits LEF and reads no DEF; both are added beside it, not to it |
| Assembly of several finished layouts with renaming | **new** `chip_assemble.py`; one integrated DEF | `place_and_route_gds_merge.read_routed_def` (the `klt place-and-route --from-def` engine) for DEF to GDS; `copy_tree` across layouts for dbu conversion | `klt gen-compose` not used for chip wiring: it composes generated cells and routes two-pin nets (bundles as trees) between request-declared ports; its pre-existing-cell form `{gds_path, cell_name, ports, bbox_um}` is the port shape reused |
| Chip-level netlist | **new** writer in `assemble` | `klt lvs`' request conventions (`reference.pin_order_files` order, `layout.abstract_cells`, `layout.abstract_cell_lef`, `layout.top_cell_pins`) | pad interiors unverified; explicit cell list, never a wildcard (`fill1`'s split DVDD conductor) |
| Early checks | **new** `chip_check.py` | `klt socket-check`, `klt precheck`, `klt interface-check`, `klt seam-check`, `klt ring-check` | seconds, before assembly, each finding with a box |
| Fill | **reuse** `klt fill --pdk gf180mcu --extent <core>` | `fill.py` | chip-level fill is what the canary ring still lacks under the PDK deck; LVS reads the filled stream |
| DRC | **reuse** `klt drc --deck gf180mcu` | `klt cell-hash`, `klt signoff` `foundry_cell_exceptions` | stock `fillnc` fails alone (81); graded by hash-pinned exception or not used |
| LVS | **reuse** `klt lvs` (section 7) | `lvs_abstract_cells.py` (curated engine) | curated engine only for signoff; supply pads tie the core rails; no repair exists |
| Electrical | **reuse** `klt erc`, `klt power` | generated supply spec; per-pad `current_a` | `klt erc` is supply-island continuity, not current; `klt power` EM needs a routed grid spec and is optional in Phase 5 |
| Determinism | **reuse** `klt diff` between two rebuilds | | |

## 12. Phases, dependencies, acceptance

Each phase is falsifiable on its own. Sizes are the epic's and may move.

| Phase | Depends on | Acceptance |
| --- | --- | --- |
| 1 design note (this) | none | this document answers the seven items of #11382; `ROADMAP.md` lists chip assembly under **Later** and **Not planned** is unchanged |
| 2a I/O library description and loader | 1 | `klt chip check` on the shipped `gf180mcu_fd_io` description reports 14 cells with LEF-derived sizes and pins; `pad_current` 24 mA and 16 mA read from Liberty with `limit_kind: "liberty_drive_current"` and `null` for `asig_5p0`, `dvdd`, `dvss` (their `drive_current` is 0); each pad-bearing cell yields one bond landing centred at (37.5, 32), and a landing rule matching none or two fails naming the cell; `dvdd` and `dvss` report their `joins`, and a `joins` the stream does not show fails; ESD sub-cells per cell as in section 5; a description naming a cell with no LEF macro fails naming it; a `core_terminals` entry that is not a `SIGNAL` pin fails naming cell and pin |
| 2b ring generator | 2a | from the Chipathon die file and a five-pin request, `klt chip ring` writes GDS, DEF and netlist; selecting slot EH succeeds, selecting CH succeeds, selecting both fails; every pad centre equals the `padring` DEF's for that slot within 0.005 µm; `klt seam-check` passes on all four sides; `klt ring-check` finds one closed annulus; breakers appear only at domain boundaries; each gap equals its fillers' widths exactly; a gap with a remainder fails naming side and width; the DEF re-read through `read_routed_def` reproduces every component origin |
| 3 block interface | 1 (2a for the LEF) | `klt chip interface` writes socket and DEF for each occupied slot from a request with no `layout` or `socket`; `klt socket-check` passes `bandgap_top` and `temp_por_top` against their sockets and fails a block enlarged by 1 µm with `outline`; DEF pin positions equal the ring result's core terminals; the Chipathon die file passes the consistency pass or lists the four slot differences |
| 4a placement, renaming, wiring | 2b, 3 | two blocks sharing a cell name assemble: a shared subtree is kept, a differing one is renamed in both and reported, and each block's µm bounding box is unchanged; two blocks in one slot fail `chip.block_overlap` with the intersection box and both ids; a `layout` with no hash, or a replaced GDS, is refused; `klt diff` of two rebuilds is equal |
| 4b early checks with planted faults | 4a | `VDD.fed_by = DVSS` fails `chip.feed_role_mismatch` with no strap written, `VDD` kept apart from `DVDD` on stock pads fails `chip.rails_not_separable`, and a block output on a `signal_in` pad fails `chip.direction_conflict`; each fault of section 4 fails with a location: overlapping blocks, swapped pin pair, missing ground pad, duplicate cell name (reported rename), pad wired to nothing; all of `check` and the assembly's early checks run in under 10 s on the demo chip with no DRC or LVS |
| 5a chip-level LVS and electrical checks | 4a | `klt lvs` on the assembled demo chip matches with no file written between extraction and compare (the stage's own outputs prove it); a ring containing the corner and both device-bearing fillers is compared; deleting one pad label yields `chip.lvs.missing_port` naming slot and port; a reference top exporting `PAD RET` against a layout whose top exports only `RET` while a child has a pin `PAD` yields `ports_missing: [PAD]`, and two labels on one net yield it with `merged_into`; a conductor removed from the delivered GDS fails, and `layout_sha256` equals the DRC input's; a current above `drive_current` yields `chip.pad_current_exceeded`; a signal pad on a cell with no ESD structure yields `chip.esd_structure_missing`; a severed VSS stripe yields `chip.supply_island_unconnected` naming the rail |
| 5b end-to-end example | 2b, 3, 4a, 5a | `examples/chip/` builds the bandgap + temp-por chip from one committed request on a clean checkout; `klt drc` and `klt lvs` are clean on it; two rebuilds are `klt diff`-equal |
| 6 second PDK | 2a for the ring; 5b for a chip | a sky130 ring builds from a new `sky130_fd_io` description and die file with no change under `src/`; the `gf180-io-ring` canary's cells load through `source.kind: "stream"` |

## 13. Out of scope here

Full-chip digital place-and-route and timing closure (roadmap **Not
planned**); output-enable or pull-up logic synthesised for a block; automatic
relocation to repair an overlap; rotations beyond the four orientations;
quadrant transforms of a block (the die file names a slot per placement
instead); a pad-current limit for cells whose Liberty carries none, until a
cited source supplies one; an ESD rating for any cell. `klt gen bond_pad`
and `klt gen esd_device` draw a bare pad and a clamp for a design that does
not use an I/O library; they are not part of the foundry ring, and registering
such a generated cell in an I/O library description is a later extension.
