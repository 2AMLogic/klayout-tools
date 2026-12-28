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
```

| Stage | What it does | Status |
| ----- | ------------ | ------ |
| `check` | Validates an I/O library description against the LEF, Liberty and GDS of its source. Seconds; no DRC or LVS. | **shipped** (library part, issue #11567) |
| `check` (request part) | Validates the request, the die file and the library against each other and against every block's stream and socket. | later phase |
| `ring`, `interface`, `assemble`, `signoff`, `run` | See design note section 2. | later phases |

A stage that has not shipped is not registered: `klt chip --help` lists only
`check`.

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
| `inputs` | array\<object\> | Every file read: the description (`role: "io_library"`), each LEF file, the Liberty corner, the GDS. `path`/`scope` follow the shared `{path, scope}` discipline ([`docs/json-contract.md`](../json-contract.md#path-fields-envelope-vs-plain-string-issue-2073)): a PDK file is `scope: "external"` with `path: null`; `name` is its file name. `content_hash` is `sha256:<64 hex>`. |
| `outputs` | array | `[]` today: the library check writes no artifact (the `-o` copy is the envelope itself). |
| `findings` | array\<object\> | `code` (`chip.*`), `severity` (`error`), `message`, `location_um` (a box or `null`), `subjects[]` of `{kind: cell\|pin, name}` naming everything involved. |
| `stage_result.checks` | array\<object\> | One `{name, status: pass\|fail, finding_count}` row per check row above, in table order. |
| `stage_result.io_library` | object | The loaded library: `name`, `source` (a `stream` path that is absolute or climbs out of the description's directory is repo-relative, or its file name when outside the repo), `pdk.variant` (the resolved install's, after `--pdk`; `null` when none was resolved), `rail_roles`, `bond_landing`, `pad_label`/`core_label`/`unused_cell`/`filler_policy` as declared, and `cells[]`. |
| `stage_result.io_library.cells[]` | array\<object\> | Per cell, in description order: `name`, `role`; `pad_terminal` (pad-bearing cells); LEF-derived `size_um` `[width, height]`, `site`, `symmetry`, `pins[]` `{name, direction, use}` (`size_um: null` when the macro states no usable `SIZE`; also empty lists when no LEF macro was found); `bond_landing_um`/`bond_center_um`/`bond_layer` for the selected landing; `core_terminals[]` `{name, direction, layer, access_um}` with the first rectangle on the core-facing edge; `feed_access_um` (a supply pad) -- the fed rail's own rectangle on that edge, which `chip.feed_not_in_stream` requires on one metal-and-via net with the landing; `feeds`, `joins`, `breaks`, `keeps` and `modes` as declared; `pad_current` (`null`, or `{value_ma, source, limit_kind, corner\|citation}`); `esd` `{structures, rating}`. |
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

## Implementation

`chip_cmd.py`'s `run_check` is a shell over `chip_check.py`'s
`check_io_library`, which wraps `io_library.py`'s `load_io_library`: that
loader resolves the source (`pdk.find_pdk`, `list_hard_macro_libraries`' view
convention), reads each cell's LEF with `lef_header.py`'s `parse_lef_header`
and `parse_lef_macro_pin_ports`, the Liberty corner with `liberty_parse.py`,
and the GDS through `klayout.db`. It is also exposed over MCP automatically
as `klt_chip_check`, as every `klt` verb is.
