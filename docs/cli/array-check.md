# `klt array-check`

Check layer symmetry, single-cell abutment, or the placement of an ordered
row of different unit cells in a GDSII or OASIS layout.

```
klt array-check <file> [--cell <name>] [--layers <json> (--mirror-axis x|y --at <um> | --translate dx,dy)] [--pitch <um> --count <n>]
klt array-check <file> --cells <names> --pitch <um> [--orientation r0|same]
```

Both forms accept `--direction x|y`, `--tolerance <um>`, `--top <cell>`,
and `--format text|json`. Request at least one check. Symmetry can run
alongside either placement check.

## Symmetry

- `--layers` -- **required**. Layer set as a path to a JSON file or an inline
  JSON array of `[layer, datatype]` pairs. Empty or malformed values exit `1`.
- `--mirror-axis x --at A` mirrors about the **vertical** line `x = A`
  (x -> 2A - x); `--mirror-axis y --at A` about the horizontal line `y = A`.
- `--translate dx,dy` checks translation symmetry. The XOR is taken **only
  inside the overlap** of the root's bounding box and its translated copy.
- `--mirror-axis` and `--translate` are mutually exclusive.
- `--cell` selects the root to flatten; default is every top cell (`--top`
  restricts to one).

Each root is flattened per layer, merged, transformed and XORed with itself;
every residual polygon is a violation. `--tolerance T` (um) ignores residual
features narrower than `2T`. A layer absent from the stream contributes nothing.

## Abutment

`--cell` (the **unit cell**), `--pitch` (um, `> 0`) and `--count` (integer
`>= 1`) are required together; `--direction` is `x` (default) or `y`.

Placements are first grouped into **lanes** by their extent on the axis
perpendicular to `--direction` (`(bottom, top)` for `x`, `(left, right)` for
`y`), so a 2-D grid is read as parallel 1-D arrays and placements from
different lanes are never compared. Lane keys are compared exactly (no
tolerance): placements offset across the axis by even one database unit fall
in different lanes, and each short lane then reports a `count` violation.
Each lane is then sorted along the direction and checked independently; the
record reports how many lanes were found (`lanes`), and `--count` is the
expected population **of each lane**:

- **count** -- the lane must hold exactly `--count` placements.
- **seam gap** -- every consecutive pair's measured gap must match the
  expected gap **derived from the declared pitch**: `pitch - width`, where
  `width` is the placement's extent along `--direction`. The expected gap is
  negative for mirror-abutted tiles sharing a seam (`pitch < width`) and
  positive for a spaced array (`pitch > width`); `--tolerance` bounds the
  deviation from that expectation, not the absolute gap.
- **length** -- the lane's extent must be `(count - 1) x pitch + width`.

The pitch is rounded to the layout's database grid. Top cells with no
placement of the unit cell are skipped; none at all exits `1`.

| `kind` | Meaning |
| ------ | ------- |
| `gap` | a consecutive pair's measured gap exceeds the expected gap (`pitch - width`) by more than `--tolerance` |
| `overlap` | a consecutive pair's measured gap falls below the expected gap (`pitch - width`) by more than `--tolerance`. The `kind` names the **deviation direction**, not a physical intersection: with `pitch > width`, a seam that comes up short reports `overlap` even though the placements never touch |
| `pitch` | two placements whose extents along the axis differ (e.g. a rotated placement) advance by something other than the pitch |
| `count` | a lane holds a different number of placements than `--count` |
| `length` | a lane's extent differs from `(count - 1) x pitch + width` |

## Mixed-cell rows

For a resistor string with three different lengths, check the placement origins
at `(0, 0)`, `(0, -3.6)` and `(0, -7.2)` µm with

```sh
klt array-check stack.gds --top stack --cells R5.0,R7.685,R27 --pitch 3.6 --direction y --format json
```

`--cells` lists the slots in order. Separate names with commas, repeat the
flag, or use both. Repeat a name for each expected instance, as in
`--cells DUM,R1,R2,DUM`. Each row must follow that sequence in either
increasing or decreasing coordinates along `--direction` (default `x`).
`--pitch` is the positive distance in µm between consecutive origins.

The check composes instance transforms through the hierarchy, including
each member of an instance array. Cells may have different sizes or be empty.
The default `--orientation r0` requires zero rotation, no mirror and unit
magnification. With `--orientation same`, all three must match the first
placement. `--tolerance` applies only to distances and defaults to zero.

Each selected top containing any of the named placements is checked as one
row. A known cell missing from one such top produces a count violation if it
appears in another selected top. An unknown name, a name with no placement
across all selected tops, or an empty list entry exits `1`. Use `--top` to
select a particular row. `--cell` and `--count` are incompatible with
`--cells`. Only a row request accepts `--orientation`.

Row violations carry `rule: "array.row"`, `check: "row"`, the checked top
in `cell`, and a bounding box in µm. An empty instance is marked at its origin.

| `kind` | Meaning | Values reported |
| ------ | ------- | --------------- |
| `count` | Wrong number of placements for a named cell | `measured` and `expected` counts |
| `order` | A slot contains a different cell after comparing both directions. Reported when counts match. | `measured` and `expected` cell names |
| `orientation` | The placement differs in rotation, mirror or magnification | `measured` and `expected` transforms, with displacement omitted |
| `axis` | Perpendicular drift from the first origin exceeds tolerance | Signed `measured_um` offset and `expected_um: 0.0` |
| `pitch` | Consecutive origins coincide along the axis or their spacing differs from pitch by more than the tolerance | Absolute advance in `measured_um` and declared pitch in `expected_um` |

## JSON schema (the contract)

Emitted through the shared envelope (`docs/json-contract.md`).

```json
{
  "schema_version": 2,
  "file": {"path": "column.gds", "scope": "repo"},
  "layers": [[68, 20]],
  "cell": "BIT",
  "cells": null,
  "orientation": null,
  "mirror_axis": "x",
  "at_um": 10.0,
  "translate_um": null,
  "tolerance_um": 0.0,
  "pitch_um": 10.0,
  "count": 4,
  "direction": "x",
  "lanes": 3,
  "dbu_um": 0.001,
  "status": "clean | violated",
  "violation_count": 1,
  "violations": [
    {
      "rule": "array.symmetry_residual | array.abutment | array.row",
      "description": "layer 68/20 differs under mirror about x = 10.0 um",
      "check": "symmetry | abutment | row",
      "kind": "mirror | translation | gap | overlap | pitch | count | length | order | axis | orientation",
      "layer": "68/20",
      "cell": "TOP",
      "bbox": {"left": 12.0, "bottom": 3.0, "right": 14.0, "top": 5.0,
               "width": 2.0, "height": 2.0}
    }
  ],
  "provenance": {
    "klt_version": "0.9.2",
    "klayout_version": "0.30.13",
    "pdk": null,
    "deck": null,
    "input": {"content_hash": "sha256:f2ff80...", "role": "layout"}
  }
}
```

### Top-level fields

| Field             | Type                    | Description |
| ----------------- | ----------------------- | ----------- |
| `schema_version`  | integer                 | `2`. Version 2 (issue #5788): `file` was re-shaped from the raw input string to the `{path, scope}` envelope; the `provenance` block was added additively and carries no bump of its own. |
| `file`            | object                  | The checked layout, as the committable `{"path", "scope"}` envelope: `scope: "repo"` with a repo-relative POSIX `path` when the layout lives inside the repo the invocation resolved, `{"path": null, "scope": "external"}` when it does not. The producing host's absolute path is never echoed; pin an external input by `provenance.input.content_hash` instead. |
| `layers`          | array \| null           | The checked layer set as `[layer, datatype]` pairs; `null` when no layer set was supplied. |
| `cell`            | string \| null          | `--cell` as given (the flattened root for symmetry, the unit cell for abutment). |
| `cells`           | array \| null            | Ordered row slots, including repeated names. Added in schema v2. |
| `orientation`     | string \| null           | Row orientation policy (`r0` or `same`). Both `cells` and `orientation` are `null` outside row mode. |
| `mirror_axis` / `at_um` / `translate_um` | string \| number \| array \| null | The symmetry request echoed back; unused fields are `null`. |
| `tolerance_um`    | number (float)          | As given (default `0.0`). |
| `pitch_um` / `count` / `direction` | number \| integer \| string \| null | The placement request echoed back (`count` is `null` for rows); `direction` is `null` when `--pitch` was not given. |
| `lanes`           | integer \| null         | Number of lanes the placements were grouped into (ordered by the lane's perpendicular low coordinate); `null` unless abutment ran. A 4x3 grid checked along `x` reads as 3 lanes of 4. With several top cells it is the **sum** over the tops checked, while each violation's `lane` restarts at 0 in every top (tell them apart by the violation's `cell`). |
| `dbu_um`          | number (float)          | Database unit in micrometres. |
| `status`          | string                  | `clean` \| `violated` — the verdict. Gate on this, not the exit code. |
| `violation_count` | integer                 | Number of violations. |
| `violations`      | array\<object\>         | Sorted deterministically; see the bullets below. |
| `provenance`      | object                  | The shared provenance block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input`) — see [`docs/json-contract.md`](../json-contract.md). `pdk`/`deck` are always `null` (this command resolves neither); `input.content_hash` is the input file's own SHA-256. |

- `layer` is `null` for abutment violations, which also carry `lane` — the
  0-based index of the lane the violating pair/lane belongs to — and
  `measured_um` / `expected_um`. Schema v2 keeps the positive overlap
  magnitude for a design with zero expected gap.

  | `kind` | `measured_um` | `expected_um` |
  | ------ | ------------- | ------------- |
  | `gap`, `overlap` | the magnitude of the gap or overlap when `pitch == width`, otherwise the signed seam gap `next.low - prev.high` | the signed expected gap `pitch - width` |
  | `pitch` | the placements' advance `next.low - prev.low` | the declared pitch |
  | `length` | the lane's extent | `(count - 1) x pitch + width` |
  | `count` | the lane's placement count | `--count` |

  For a nonzero design gap, subtract `expected_um` from `measured_um` to get
  the signed deviation. For a zero design gap, `kind` gives its direction.
- `bbox` is in **micrometres**. Violations are sorted deterministically.

Gate on `status`, not the exit code.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0`  | Ran successfully -- all requested checks passed. |
| `1`  | Failed to run -- bad layout file, no check requested, empty `--layers`, invalid row request, unknown `--cell`/`--top`, bad `--pitch`/`--count`/`--tolerance`/`--translate`. |
| `2`  | Usage error (bad `--format`, `--mirror-axis`, `--direction` or `--orientation` choice) -- from argparse. |
| `3`  | Ran successfully, at least one violation. |

## Not covered

- Keep-out of device layers under pads (use `klt keepout-check --region`).
- Net-level (electrical) symmetry or matching; rotational symmetry.
- Spacing between parallel rows in a 2-D array. For gap and overlap checks
  across tile boundaries, see `klt seam-check --tiling`.
