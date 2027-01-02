# `klt liberty`

Check (`klt liberty check`) or combine ([`klt liberty merge`](#klt-liberty-merge))
Liberty (`.lib`) files on their own -- no netlist, no PDK, no design and no
OpenROAD. Everything else in `klt` that reads a Liberty file needs more than
the file: `klt sta` wants a placed design and a resolved PDK, `klt
characterize` writes rather than reads, and `klt synthesize` / `klt techmap`
read a library only to map with it. A repo that generates a Liberty view
therefore had nothing to check it with, and ended up hand-writing a parser or
starting OpenROAD only to `read_liberty` (issue #9384).

```
klt liberty check FILE... [--lef MACRO.lef] [--check-area [--area-tolerance REL]] [--format text|json]
```

- `FILE...` -- one or more paths to Liberty files, checked in argument order.
  A file that cannot be read or parsed gets its own finding; the other files
  are still checked.
- `--lef` -- optional. A path to a LEF file. Each `MACRO` in it selects the
  Liberty cell of the same name in every file, and the two pin sets are
  compared (see [LEF pin comparison](#lef-pin-comparison---lef)). A LEF that
  cannot be read is an error (exit `1`, no report).
- `--check-area` -- optional, needs `--lef`. Also compares each cell's `area`
  with its `MACRO`'s `SIZE` (see [LEF area comparison](#lef-area-comparison---lef---check-area)).
  Without `--lef` it is an error (exit `1`, no report).
- `--area-tolerance` -- optional, needs `--check-area`. The relative
  tolerance the area comparison allows, as a fraction of the LEF area
  (default `0.01`, i.e. 1%). The tolerance must be finite and non-negative.
- `--format` -- `text` (default, one line per finding) or `json` (the
  contract below).

The command is read-only and offline: it opens nothing but the files it is
given and launches no process. A report that is going to be committed should
be produced from repo-relative paths, since each file's `path` is echoed
exactly as given.

## What is checked

### Strict parsing

Each file is parsed by the shared reader (`liberty_parse.py`'s
`parse_liberty_text`) with its strict mode on. The default mode stays
forgiving for the callers that read a library they already trust (`klt
characterize --compare-to`, `klt synthesize`'s pin scan); strict mode refuses:

- an unclosed group;
- an unmatched double quote. The finding gives the original 1-based line
  number of the quote. Use a trailing backslash to continue a string onto
  the next line. Escaped quotes (`\"`) inside strings and quotes inside
  `/* ... */` comments do not end or start strings.
- a missing `;` after either attribute form -- `name : value` and
  `name (args)` -- including one whose value would otherwise swallow the next
  attribute;
- a repeated singleton attribute within one group. Repeated groups are not
  attributes: two `timing()` groups on one pin pair stay two arcs. Liberty
  also lets some attributes repeat within a group, and those are not
  duplicates -- strict mode keeps every value of each:

  | Held by | Repeats | One per |
  |---|---|---|
  | `library` | `voltage_map`, `define`, `define_group`, `define_cell_area` | supply, declared extension, cell-area resource |
  | `power_supply`, `operating_conditions` | `power_rail` | rail |
  | `wire_load` | `fanout_length` | fanout |
  | `wire_load_selection` | `wire_load_from_area` | area band |
  | `cell` | `pin_opposite`, `pin_equal`, `rail_connection` | pin pair, equivalent-pin set, rail connection |
  | `timing` | `related_pin` | input pin sharing one arc |
  | `bundle` | `pins` | member group |

  A repeated simple attribute (`pins : "A, B"; pins : "C";`) is stored
  comma-joined (`A, B, C`); a repeated complex one
  (`voltage_map (VPWR, 1.8); voltage_map (VGND, 0.0);`) is stored as one flat
  argument list in order (`VPWR, 1.8, VGND, 0.0`) -- the report does not
  record which occurrence an argument came from. The set is a closed list in
  `liberty_parse.REPEATABLE_ATTRIBUTES`, checked against the open gf180mcu
  libraries; it is not a claim that no other attribute ever repeats. A valid
  library that repeats a name missing from it gets a `syntax` finding naming
  that attribute (`duplicate attribute '<name>' in <group>`) -- report it so the
  name can be added.

A syntax error ends the check of its file: there is no tree to walk, so the
file's record carries no library, cells or timing.

### Library header

The report records the declared `library` name, every library-level
attribute ending in `_unit` as declared, every `nom_*` attribute as declared,
and the `operating_conditions` groups with the one `default_operating_conditions`
selects. **The library name must equal the file's stem** (`inv` for
`inv.lib`); otherwise the file gets a `library_name_mismatch` finding. This
is the convention `klt characterize` writes (`<library name>.lib`), and what
makes a Liberty view self-identifying when a flow selects it by file name. A
library shipped under a corner-suffixed name
(`sky130_fd_sc_hd__tt_025C_1v80.lib` declaring `library (sky130_fd_sc_hd)`)
does fail here, by design: rename the file or the library so they agree.

### Pins, bus bits and timing

Each `cell` records its `pin`, `bus`, `pg_pin` and `bundle` groups. A bus
carries the bits its `bus_type` expands to (`D[7]` ... `D[0]` from a `type`
group's `bit_range`, or from `bit_width` and `downto`); a bus whose type
cannot be expanded gets an `undefined_bus_type` finding and no bits.

Each `timing()` group -- in a `pin`, a `bus` or a `bundle`, or in a `pin`
nested under a `bus` or `bundle` (`bus(D)/pin(D[0])/timing()`, the per-bit
form) -- is one entry, in document order, with its owning pin,
`timing_type`, `timing_sense`, `related_pin`, `when` and the tables it holds.
A nested arc's owning pin is the member (`D[0]`), the same name its table
findings carry; the member is not added to the cell's `pins`. Two conditional
arcs on the same pin pair are two entries, told apart by `when`; nothing is
keyed by pin pair, so no arc shadows another.

### Timing tables

Every group with a `values` attribute is checked the same way -- a delay,
transition or power table in a `timing()` or `internal_power()` group, a
pin's `max_capacitance` table -- along with every `index_1` / `index_2` /
`index_3` a group declares:

- every entry must be a finite number (`non_numeric_value`,
  `non_finite_value`);
- the rows must fill the shape the indices declare (`table_shape`). The axis
  lengths come from the table's own `index_N` where it declares them, and
  otherwise from the template it names (`lu_table_template`,
  `power_lut_template`, `constraint_template` or `template`; `scalar` is
  predefined and takes exactly one value). One row per `index_1` value and
  one value its own row are both accepted; a 1-D table may also carry its
  whole axis in one row.
- an axis that resolves nowhere is a finding only when it is needed
  (`unresolved_template`, `unresolved_dimension`): a table naming a template
  the library does not define is checked anyway when it carries both
  `index_1` and `index_2` itself.

### LEF pin comparison (`--lef`)

OpenROAD reports a Liberty/LEF pin mismatch only once a design links the two
(ORD-2001 / ORD-2002). `--lef` makes the same comparison from the two files
alone. For every `MACRO` in the LEF, the Liberty cell with that name in each
file is compared pin by pin against the MACRO's `PIN` declarations. The
Liberty side is the cell's physical pin set: `pin` names, declared `pg_pin`
names and a bus's expanded bits (a LEF `MACRO` declares each bus bit as its
own `PIN D[0]`). A bundle adds none, since its members are already pins.

- `lef_no_macro` -- the LEF declares no `MACRO` at all.
- `lef_cell_missing` -- a `MACRO` has no cell of that name in the library.
- `liberty_only_pins`, `lef_only_pins` -- the names present on one side and
  not the other, reported separately per cell. The comparison is recorded on
  the cell either way (`lef` in the cell record below).

A Liberty cell with no `MACRO` in the LEF is not a finding: the LEF may
deliberately cover a subset of the library.

`klt place-and-route` runs this comparison on itself: every timing model it
emits with `request.macro_views` is checked against the abstract LEF it wrote
beside it, and the verdict is reported as `macro_views.lib.liberty_check` and
`macro_views.timing_models[].liberty_check` (issue #11290; see
[place-and-route.md](place-and-route.md#per-corner-timing-models-timing_models-issue-11290)).

### LEF area comparison (`--lef --check-area`)

Synthesis maps area-blind against a library whose cells carry no `area`, or a
wrong one, and nothing else in `klt` reads the number back. `--check-area`
compares each cell's `area` with its `MACRO`'s `SIZE`: width × height, as
`lef_header.read_lef_header` reads them. Liberty states no area unit, so the
comparison holds when `area` is in **µm²** -- which is what a LEF `SIZE` is
in, and what `klt characterize`'s `cell.area` should be given in.

- `lef_area_mismatch` -- the two differ by more than the tolerance, as a
  fraction of the LEF area. The message names the cell, the Liberty `area`,
  the `SIZE` and its product, the difference and the tolerance; the finding
  carries `liberty_area`, `lef_area` and `lef` (the LEF path). The comparison
  is recorded on the cell either way (`lef.area` in the cell record below).

The check compares the source decimal area and dimensions. The tolerance
includes both endpoints. With `SIZE 1 BY 1`, the default accepts areas
from `0.99` through `1.01` inclusive. The JSON area fields are floating-point
numbers, so the text message can show distinct values that round to the
same number in those fields.

The report records `null` for a missing or non-finite Liberty `area` and
for a missing LEF `SIZE` or a product that is zero or non-finite in the
report's floating-point representation. A `null` skips the comparison.
The check is opt-in because a stock PDK library can disagree with its own
LEF. On its own, `--lef` compares pins only.

```console
$ klt liberty check inv.lib --lef cells.lef --check-area
1 file(s) checked: fail
  lef_area_mismatch  inv.lib: library(inv)/cell(inv): area 1 differs from LEF MACRO 'inv' SIZE 1.38 x 2.72 = 3.7536 um^2 by -73.36% (tolerance 1.00%)
```

Tighten `--area-tolerance` to catch a hand-rounded `area` (`--area-tolerance
0.001` is a tenth of a percent); the default 1% absorbs rounding and still
catches a neighbouring drive strength's area.

## `--format json`

One report on stdout, on pass and on fail alike. It is deterministic for the
same inputs -- no timestamp, no resolved paths, no host information -- so it
can be committed as evidence and diffed against a later run.

```json
{
  "schema_version": 1,
  "status": "fail",
  "lef": "inv.lef",
  "area_tolerance": null,
  "file_count": 2,
  "finding_count": 1,
  "files": [
    {
      "path": "inv.lib",
      "status": "pass",
      "finding_count": 0,
      "library": "inv",
      "file_stem": "inv",
      "units": {"time_unit": "1ns", "voltage_unit": "1V", "capacitive_load_unit": "1, pf"},
      "nominal": {"nom_process": "1", "nom_temperature": "25", "nom_voltage": "1.8"},
      "operating_conditions": {
        "default": "tt",
        "conditions": [{"name": "tt", "process": "1", "temperature": "25", "voltage": "1.8"}]
      },
      "cells": [
        {
          "name": "inv",
          "pins": [
            {"name": "A", "kind": "pin", "direction": "input"},
            {"name": "D", "kind": "bus", "direction": "input", "bus_type": "bus8",
             "bits": ["D[7]", "D[6]", "D[5]", "D[4]", "D[3]", "D[2]", "D[1]", "D[0]"]},
            {"name": "VPWR", "kind": "pg_pin", "pg_type": "primary_power"}
          ],
          "lef": {"macro": "inv", "liberty_only": [], "lef_only": []},
          "timing": [
            {
              "pin": "Y",
              "timing_type": "combinational",
              "timing_sense": "negative_unate",
              "related_pin": "A",
              "when": null,
              "tables": [
                {"name": "cell_rise(tpl)", "template": "tpl",
                 "value_count": 4, "dimension": 2, "shape": [2, 2]}
              ]
            }
          ]
        }
      ]
    },
    {"path": "broken.lib", "status": "fail", "finding_count": 1}
  ],
  "findings": [
    {
      "code": "syntax",
      "message": "attribute 'area' in library(x)/cell(A) is missing its terminating ';'",
      "path": "broken.lib",
      "cell": null,
      "pin": null,
      "group": "library(x)/cell(A)",
      "attribute": "area"
    }
  ]
}
```

### Top-level fields

- `schema_version` -- `1`.
- `status` -- `pass` when `findings` is empty, otherwise `fail`. The verdict
  of record; the exit code is derived from it.
- `lef` -- the `--lef` path as given, or `null`.
- `area_tolerance` -- the relative tolerance the LEF area comparison used, as
  a fraction of the LEF area (`0.01` for the default); `null` when `--lef`
  was given without `--check-area`, or not at all.
- `file_count`, `finding_count` -- number of files checked and of findings.
- `files` -- one record per input, in argument order.
- `findings` -- every finding, in file order, each carrying its own `path`.

### `files[]` entries

- `path` -- the input exactly as given on the command line.
- `status` -- `pass` or `fail` for this file alone.
- `finding_count` -- how many of the findings belong to this file.
- `library`, `file_stem` -- the declared library name and the file name
  without its last suffix.
- `units` -- every library-level `*_unit` attribute as declared: a simple
  attribute's string (`"1ns"`), or a complex one's arguments joined
  (`"1, pf"`).
- `nominal` -- every library-level `nom_*` attribute as declared.
- `operating_conditions` -- `default` (the `default_operating_conditions`
  name, or `null`) and one `conditions` entry per group.
- `cells` -- one record per `cell` group, in document order.

A file that could not be read or parsed has only `path`, `status` and
`finding_count`: there is nothing to report about its contents.

### `cells[]` entries

- `name` -- the cell name.
- `pins` -- the cell's pin-carrying groups in document order. Every entry has
  `name` and `kind`; the rest depends on `kind`: a `pin` has `direction`; a
  `pg_pin` has `pg_type`; a `bus` has `direction`, `bus_type` and `bits`
  (empty when the type cannot be expanded); a `bundle` has `direction` and
  `members`.
- `lef` -- present only with `--lef`, on a cell the LEF names: the `macro`
  compared and the `liberty_only` / `lef_only` name lists (both empty on a
  match). With `--check-area` it also carries `area`: the cell's `area`
  (`liberty`) and the `MACRO`'s `SIZE` width × height (`lef`), each `null`
  when that side has no usable area. See [LEF area comparison](#lef-area-comparison---lef---check-area)
  for the cases that skip the comparison.
- `timing` -- one entry per `timing()` group under a `pin`, `bus` or
  `bundle`, or under a `pin` nested in a `bus` or `bundle`: the owning `pin`
  (the member's name for a nested arc), `timing_type`, `timing_sense`, `related_pin`,
  `when` (each `null` when the group does not declare it) and `tables`. A
  table summary carries the group's `name`, the `template` it names (or
  `null`), how many `value_count` entries it holds, and the `dimension` and
  `[rows, columns]` `shape` its indices declare (`null` when an axis could
  not be resolved).

### `findings[]` entries

- `code` -- one of the codes below.
- `message` -- one sentence locating the problem. An unmatched quote is
  reported by line before the reader builds the group tree. Findings within
  a parsed group include the group's `/`-joined path
  (`library(inv)/cell(inv)/pin(Y)/timing()/cell_rise(tpl)`).
- `path` -- the input the finding belongs to.
- `cell`, `pin`, `group` -- the cell name, the pin name and the group path it
  belongs to, each `null` where none applies.
- Further fields name what the finding is about: `attribute` (syntax),
  `values` (the offending entries), `template` (the table's template),
  `pins` (the mismatched names), `lef` (the LEF path), `liberty_area` and
  `lef_area` (the two areas compared), `library` and `file_stem`.

| `code` | Meaning |
| --- | --- |
| `syntax` | The file has an unclosed group, an unmatched double quote, a missing `;`, a repeated singleton attribute, a malformed attribute or no `library()` group. |
| `unreadable` | The file could not be read. |
| `library_name_mismatch` | The `library` name differs from the file stem. |
| `undefined_bus_type` | A `bus` names a `bus_type` the library does not define (or declares none, or one with no usable range). |
| `non_numeric_value` | An `index_N` or `values` entry is not a number. |
| `non_finite_value` | An entry is `inf`, `nan` or overflows to one of them. |
| `table_shape` | The `values` rows do not fill the shape the indices declare. |
| `unresolved_template` | A table's shape depends on a template the library does not define, or names none. |
| `unresolved_dimension` | A table declares an `index_N` with no `index_1` to start from, or its template declares no index. |
| `lef_no_macro` | The `--lef` file declares no `MACRO`. |
| `lef_cell_missing` | A LEF `MACRO` has no Liberty cell of that name. |
| `liberty_only_pins` | Pins the Liberty cell has and the LEF `MACRO` does not (`pins`). |
| `lef_only_pins` | Pins the LEF `MACRO` declares and the Liberty cell does not (`pins`). |
| `lef_area_mismatch` | With `--check-area`: the cell's `area` and the `MACRO`'s `SIZE` (width × height) differ by more than `area_tolerance` of the LEF area (`liberty_area`, `lef_area`, `lef`). |

## `--format text`

A summary line, then one line per finding with its code, the input path and
the group or pin it belongs to:

```
2 file(s) checked: fail
  table_shape  inv.lib: library(inv)/cell(inv)/pin(Y)/timing()/cell_rise(tpl): values is 1 row(s) of width 2, expected 2 row(s) of width 2 (index_1 x index_2)
  lef_only_pins  inv.lib: library(inv)/cell(inv): pins only in the LEF MACRO: EXTRA
```

The exact layout of the text rendering is not part of the contract.

## Exit codes

| Exit code | Meaning |
| --- | --- |
| `0` | The report was emitted and contains no finding. |
| `1` | The report contains at least one finding. An unreadable LEF, missing required options or a negative or non-finite tolerance also exits `1` with the usual [error envelope](../json-contract.md#error-shape) on stderr and empty stdout. |
| `2` | Usage error: no `FILE`, or `klt liberty` without a subcommand. |

Unlike most verbs, where exit `1` means no report was written, a `1` here
normally does come with the full report on stdout: the report *is* the
finding. A consumer that needs to tell the two apart reads `status` from the
parsed JSON, or checks whether stdout is empty.

## `klt liberty merge`

Write a new, standalone `.lib` holding the cells of existing NLDM libraries,
without re-simulating any cell (issue #11916). Use it to add separately
characterized cells to a library that is already published and must not
change.

```
klt liberty merge FILE FILE... -o OUT.lib [--format text|json]
```

```bash
klt characterize examples/characterize/request-batch.json --cell inv_demo --lib inv_demo.lib
klt characterize examples/characterize/request-batch.json --cell nand2_demo --lib nand2_demo.lib
klt liberty merge inv_demo.lib nand2_demo.lib -o combined.lib
```

- `FILE FILE...` -- two or more libraries of one corner and one grid. They
  are only read. Each must be UTF-8 and self-contained: a byte that does not
  decode, or an `include_file (...)` statement, is refused.
- `-o` / `--output` -- where to write. The library is named after the file
  stem (the convention `klt liberty check` enforces). Missing parent
  directories are created and an existing file is replaced, keeping its
  permission bits, but the output may not be one of the inputs.

It reads nothing but the files it is given and launches no process.

### What must agree

The compatibility rules are those of the
[PDK descriptor's list form](pdk.md#4-descriptor-declared-tree-klt-pdkjson-issue-3782), with
two differences.

- **Header fields** -- units, `nom_*`, operating-condition values, thresholds,
  `default_*` and every other library-level attribute and group -- must be the
  same in every input. A field one input has and another lacks is a conflict.
  The library name, comments and the `date`, `revision` and `comment`
  attributes are not compared. The descriptor rules' two documented
  allowances apply unchanged: a single default operating condition may differ
  in *name* only, and an `input_voltage` / `output_voltage` group some inputs
  lack is carried from the ones that declare it.
- **Quoted names and values** are compared as written, spacing included, here
  and in the descriptor form. Only a quoted, comma-separated list of numbers
  may differ in spacing.
- **Table templates** are unioned by name. Unlike the descriptor form, a name
  two inputs share must have an **identical definition, index values
  included**, even when every table carries its own axes. Outside quoted
  strings, comments, line continuations and the spacing between tokens are
  ignored; the tokens are otherwise compared as text. A template whose
  spelling hides that two inputs share its name (a trailing comma in its
  argument list, say) is refused rather than written twice, and so is any
  input template the output would not define.
- **Cell names** must be unique across the inputs.
- Each input must hold **exactly one `library` group**: anything but comments
  and `;` after it would be dropped from the output, so it is refused.
- Each input must parse in the [strict reader](#strict-parsing), and, unlike
  the descriptor form, must have **no library-level statement after its first
  cell**: it would be copied into the output without having been compared.

### What is written

The first input's header (its `date` and `revision` included), then the
templates and voltage groups only later inputs declare, then every input's
cell groups in argument order, their text unchanged.

The inputs' `comment` attributes and the banners `klt characterize` or an
earlier merge wrote list only their own cells, so they are replaced by one
banner and one `comment` attribute that describe the output, naming the input
files (base names only) and every cell. Other comments above an input's
`library` group, such as licence notices, are kept, each once.

A refusal exits `1` with the [error envelope](../json-contract.md#error-shape)
on stderr, naming the conflicting field, template or cell and the files. It
writes nothing: the output is neither created nor replaced.

### `merge --format json`

```json
{
  "schema_version": 1,
  "status": "merged",
  "output": "combined.lib",
  "output_sha256": "8b958243...",
  "library": "combined",
  "cell_count": 2,
  "cells": ["inv_demo", "nand2_demo"],
  "inputs": [
    {"path": "inv_demo.lib", "sha256": "dc963e3b...", "cell_count": 1},
    {"path": "nand2_demo.lib", "sha256": "3158b48f...", "cell_count": 1}
  ]
}
```

`output` and each `path` are echoed as given; `sha256` values are of the file
bytes. `cells` is in output order.

## Out of scope

The following apply to `klt liberty check`, except where `merge` is named.

- Full Liberty specification conformance. A construct the shared reader does
  not know is not reported, and is never a finding by itself.
- Evaluation of advanced timing models such as CCS or ECSM.
- PDK resolution, STA or OpenROAD integration, rewriting a Liberty file in
  place (`merge` writes a new one), and any change to how `klt synthesize` or
  `klt characterize` read one: they keep the reader's default mode, and their
  behaviour is unchanged.
