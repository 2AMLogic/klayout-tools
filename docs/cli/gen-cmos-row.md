# `klt gen cmos_row`

Generate one complementary CMOS row from a MOS SPICE subcircuit: a routed,
port-labelled GDS and a `klt.cmos_row.report/1` JSON document of its ports and
economy. It supports sky130 (1.8 V) and gf180mcu (3.3 V).

```
klt gen cmos_row --params <path-or-inline> --pdk <pdk> [--cell-name <name>]
                 [-o/--output <path>] [--format text|json]
```

The row is drawn from klt's curated rules, so no PDK install is needed or
read. It is not signoff: run `klt drc` and `klt lvs` on the result, as the
[examples](#replayable-examples) do. The stages and their rules are specified
in [the row contract](../design/cmos-row-contract.md).

## Options

| Option | Meaning |
| --- | --- |
| `--params` | A JSON file or inline JSON object with the [params](#params) below. |
| `--pdk` | `sky130` or `sky130A`; `gf180mcu` or `gf180mcuA` to `gf180mcuD`. Falls back to `$PDK`. |
| `--cell-name` | Top cell name of the stream. Default: the subcircuit's name as its header spells it. The chosen stream format must preserve the name exactly. |
| `-o` / `--output` | Layout path ending in `.gds` or `.oas` (case-insensitive). Defaults to `<cell>.gds`. |
| `--format` | `text` (default) or `json`. |

`--pdk-root` does not apply and is a usage error (exit `2`).

## Params

| Key | Required | Meaning |
| --- | --- | --- |
| `netlist` | yes | UTF-8 SPICE file holding the subcircuit. A relative path resolves in the directory from which the params file was opened. Inline JSON uses the working directory. |
| `top` | yes | Name of the `.subckt` to lay out. The file may hold several. |
| `rails` | yes | `{"vdd": net, "vss": net}`. |
| `bodies` | yes | `{"n": net, "p": net}`. Every device's B terminal must be its polarity's body. |
| `pinned_order` | no | `{"n": [...], "p": [...]}`: every instance of a polarity, left to right. Omit a polarity to let the planner order it. Default `{}`. |
| `port_constraints` | no | `{port: {"edge": "top"\|"bottom"\|"left"\|"right", "x_dbu": int}}`, either key or both. Default `{}`. |
| `report` | no | Report path, relative to the working directory like `-o`. Omitted or `null`: the output path with its suffix replaced by `.row.json`. |
| `max_nodes` | no | Search budget of the planner and of the router (default 100000 each). |

The accepted SPICE (device cards, units, suffixes) is the contract's
[SPICE and dimension units](../design/cmos-row-contract.md#spice-and-dimension-units):
sky130 primitive `X` cards with W/L in micrometres, or `M` cards with W/L in
metres.

The database unit is **1 nm** (`dbu_um: 0.001`). `x_dbu` is in that unit, from
the bottom-left corner of the cell. It is met exactly, between routing tracks
too, but metal must stay on the 5 nm manufacturing grid.

## Outputs

A successful run writes two files and prints the report:

* the layout, with one top cell and a text label for each port at its
  reported point, on the label purpose of the reported metal;
* the report, the same JSON text as the `--format json` stdout. The file is
  UTF-8 with LF line endings, so the bytes match when stdout is written that way.

The two are published together. A run that fails writes neither and leaves
existing files at both paths as they were. That includes a result that cannot be
written to stdout, such as on a full disk; a reader that closes the pipe is not
a failure. If either destination directory moves after selection, the run fails.
Rollback restores each affected file in its original directory. It puts back the
previous file itself, keeping its hard links and modification time. On a volume
without hard links it restores a copy with the same bytes and times, and a file
that already has another link is not replaced. Identical inputs give identical
bytes. The stream carries no timestamp and the report contains no path or time.
Once the result is delivered, a failure to remove a temporary backup leaves
the publication successful. A warning on stderr names the file for cleanup.
`--format text` prints a summary naming both paths.

Concurrent runs on one host take turns publishing to a shared destination
directory. Each output must name a distinct file, including through links and
case aliases, and both must be distinct from the inputs, including an input that
was moved during the run. Replacing an existing file requires write access
to that file. On Linux filesystems with POSIX ACLs,
replacements and rollback copies keep each file's owner, group, mode and access
ACL. On macOS the staged file must have the same extended ACL as the original.
On Windows its owner, group and discretionary ACL must match. These checks
also apply to rollback copies. If access cannot be preserved or verified,
the command returns `write_failed` before replacing either file. A
byte-identical file is left in place.

### Report

| Field | Meaning |
| --- | --- |
| `schema_version` | `"klt.cmos_row.report/1"`. |
| `cell`, `pdk`, `dbu_um` | Top cell name, PDK family and database unit. |
| `width_dbu` | X span of the completed cell box, rails and well included. |
| `break_counts` | Diffusion breaks `{"n": int, "p": int}`. |
| `orientations` | `{"n": [...], "p": [...]}`: each `{id, left, right}` in left-to-right order, `left`/`right` being `"S"` or `"D"`. |
| `gate_pairs` | `{n, p, net}` for each aligned pair: one device of each strip on one gate column. |
| `aligned_pair_count` | Length of `gate_pairs`. |
| `ports` | `{name, layer, edge, x_dbu, y_dbu}` for every port, in `.subckt` declaration order and spelling. |
| `provenance` | The shared [provenance block](../json-contract.md); `input` hashes the exact netlist bytes used to generate the row. |

Instance IDs are the upper-cased instance tokens (`XNA`, `MPB`).

## Errors

A failure exits `1` with the [shared error envelope](../json-contract.md) on
stderr, and `error.code` names it:

| `error.code` | Cause |
| --- | --- |
| `invalid_params` | Missing, unknown or mistyped params; no PDK; a bad output suffix; colliding paths; a cell name the output format cannot preserve. |
| `unreadable_netlist` | The netlist cannot be read as UTF-8 text. |
| `write_failed` | The layout or report path is invalid, its directory is missing, the file or stdout cannot be written, or what the path names changed during the run. |
| `infeasible_port` | A port request has no legal access. The message names the port. |
| `search_limit` | `max_nodes` ran out in the planner or router. |
| `unroutable` | The router found no legal routing. |

Every other code is a row stage's own, listed in the contract's
[error table](../design/cmos-row-contract.md#errors-and-reusable-fixtures):
for example `invalid_subcircuit`, `unsupported_device`, `unsupported_model`,
`pinned_adjacency_conflict` or `gate_conflict`.

### When a cell does not route

The router is a deterministic heuristic on two metals. A narrow cell can
report `unroutable`, `search_limit` or `infeasible_port` although a routing
exists. A longer channel or a wider device adds routing tracks; the corpus
uses a longer channel for its mux and latch. Gates of different nets that land
on one column are a `gate_conflict`, which `pinned_order` can sometimes avoid.

## Replayable examples

[`tests/data/cmos_row/corpus/`](https://github.com/2AMLogic/klayout-tools/tree/main/tests/data/cmos_row/corpus)
holds the source SPICE of both families and one params file for each of an
inverter, a NAND2, a NOR2, a 2:1 transmission-gate mux and a D-latch. From the
repository root:

```sh
mkdir -p build
corpus=tests/data/cmos_row/corpus
for case in sky130:sky130A gf180mcu:gf180mcuD; do
  family=${case%:*} pdk=${case#*:}
  for cell in inv nand2 nor2 mux2 dlatch; do
    gds=build/$family-$cell.gds
    klt gen cmos_row --params $corpus/$family-$cell.json --pdk $pdk -o $gds
    klt drc $gds --deck $family
    klt lvs "{\"layout\": {\"file\": \"$gds\", \"deck\": \"$family\", \"top\": \"$cell\"},
      \"reference\": {\"netlist\": \"$corpus/$family.spice\", \"top\": \"$cell\",
                    \"form\": \"subckt-call\", \"deck\": \"$family\"},
      \"options\": {\"anchor_top_level_pins\": true}}"
  done
done
```

Each layout is DRC clean on the curated deck and LVS `match`. The
`subckt-call` reference form converts the sky130 `X` cards and the gf180mcu
model names to extraction classes; see [`klt lvs`](lvs.md)'s "Netlist form".
The gf180mcu curated deck does not model the wide-metal space (`M1.2b`); no
row shape is wide enough (over 10 um both ways) for it to apply.

A port request, with an X between routing tracks:

```sh
klt gen cmos_row --pdk sky130A -o build/nand2.gds --params '{
  "netlist": "tests/data/cmos_row/corpus/sky130.spice", "top": "nand2",
  "rails": {"vdd": "VPWR", "vss": "VGND"},
  "bodies": {"n": "VGND", "p": "VPWR"},
  "port_constraints": {"Y": {"edge": "top", "x_dbu": 1005},
                       "A": {"edge": "left"}, "B": {"edge": "right"}}}'
```
