# `klt ring-check`

Assert that a caller-specified **layer set forms a single closed annulus** --
a guard ring, tap ring, or seam moat -- and report the break location when it
does not. Purely geometric: the shapes on the given layers are merged and the
result must be exactly one polygon with exactly one hole. Two options change
that assertion: [`--holes`](#rings-with-tie-bars------holes) changes the hole
count, and [`--enclose`](#asserting-that-devices-are-enclosed------enclose)
asserts instead that given boxes each lie inside a hole.

```
klt ring-check <file> (--layers <json> | --pdk <pdk>) [--region <json>] [--top <cell>] [--ignore-enclosed] [--cells <name>]... [--holes <n> | --enclose <json>] [--format text|json]
```

- `<file>` -- path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--layers` -- **required unless `--pdk` is given** (the two are mutually exclusive; giving neither exits `1`). The ring's layer set, as a path to a JSON file
  or an inline JSON array of `[layer, datatype]` pairs (e.g.
  `'[[22, 0], [34, 0]]'`) -- the same "path-or-inline-JSON array of
  `[layer, datatype]` pairs" convention `klt precheck --allowed-layers` uses.
  The shapes on **all** these layers are merged together, and their union must
  form the annulus (a ring drawn as diffusion + contact + metal is given as
  all three pairs). Not validated by argparse -- an empty or malformed value
  exits `1` with a clean error rather than argparse's usage-error exit `2`.
- `--region` -- optional. A clip window as an inline JSON array of four
  micrometre coordinates `[left, bottom, right, top]` (e.g. `'[0, 0, 100,
  100]'`), used to isolate one ring in a stream that contains other geometry
  on the same layers. Omit to check every shape on the layer set (the common
  case). `right > left` and `top > bottom` are enforced.
- `--top` -- optional. The top cell to check when the stream has more than
  one; omit to check every top cell. A named cell that is absent exits `1`.
- `--ignore-enclosed` -- optional, off by default. See ["A guard/tap ring
  usually encloses geometry -- `--ignore-enclosed`"](#a-guardtap-ring-usually-encloses-geometry------ignore-enclosed)
  below; without it, a ring that encloses same-layer geometry (the normal
  case for a ring drawn around a real device) reports `"broken"` even though
  the ring itself is unbroken.
- `--cells` -- optional, repeatable. An **exact** cell name; restricts the
  ring geometry to the selected cells' subtrees. See ["Scoping the ring to
  named cells"](#scoping-the-ring-to-named-cells------cells). Omit for no scope
  (existing behaviour, unchanged). An empty/whitespace name or a name absent
  from the stream exits `1`.
- `--holes` -- optional integer `>= 1`, default `1`. The number of holes the
  one merged polygon must have. See ["Rings with tie
  bars"](#rings-with-tie-bars------holes). A value below `1` exits `1`.
- `--enclose` -- optional. A path to a JSON file, or an inline JSON array, of
  `[left, bottom, right, top]` boxes in micrometres. See ["Asserting that
  devices are enclosed"](#asserting-that-devices-are-enclosed------enclose).
- `--format` -- `text` (default, a human-readable summary) or `json`.

## PDK seal-ring mode -- `--pdk <sg13g2|sky130|gf180mcu>`

`--pdk` checks a drawn **seal ring** against the PDK's own seal-ring rules
instead of a caller-given layer set (issue #4000). `--top` still applies;
`--region`, `--cells`, `--ignore-enclosed`, `--holes` and `--enclose` are
`--layers`-mode only and exit `1` with `--pdk`. Each rule in `rules[]` carries `status` (`pass` | `fail` |
`not_checked`) and a `source` (`file` kit-relative, `tag`, `kind`). Failures
are in `violations[]` with `rule` = the rule id and `bbox` in database units.
The tool never draws or fixes a seal ring.

| PDK | Checked | Not checked |
| --- | --- | --- |
| `sg13g2` (IHP) | `Seal.n` (EdgeSeal enclosed by unbroken Passiv ring), `Seal.b` (Activ space to EdgeSeal-metal1..5/topmetal1..2/activ/psd, 4.9 um), `Seal.k` (45-degree EdgeSeal edge >= 21 um), `Seal.m` (at most one merged EdgeSeal polygon per top cell), plus `Seal.continuity` (EdgeSeal 39/0 is one closed annulus -- a klayout-tools assertion, `source.kind: klayout_tools_derived`, not a kit rule). Source: `libs.tech/klayout/tech/drc/rule_decks/beol/6_10_sealring.drc`. | `Seal.l` (no structures outside EdgeSeal.boundary): listed as `not_checked`. The kit counts disjoint EdgeSeal polygons within the chip extent, including solid fragments. |
| `sky130` | nothing | The kit ships only a Magic reference generator (`libs.tech/magic/seal_ring_generator`), no rule table or stream cell: `status: "not_checked"`. |
| `gf180mcu` | nothing | The kit ships a seal-ring pycell generator (`libs.tech/klayout/tech/pymacros/sealring_cells`) but no published rule table: `status: "not_checked"`. |

Top-level `status` in this mode: `broken` (exit `3`) if any rule fails;
`not_checked` (exit `4`) when no rule could be evaluated -- never reported as a
pass; otherwise `continuous` (exit `0`), with any unevaluated rules named in
`not_checked_rules`. Additive fields: `mode: "pdk"`, `pdk`, `reason`, `rules`,
`not_checked_rules`; the `--layers` output is unchanged. The kit's own
`drc/testing/testcases/unit/sealring.gds` is a 12-case file with deliberately
bad rings, so it is expected to report `broken`.

## A guard/tap ring usually encloses geometry -- `--ignore-enclosed`

**By default, `klt ring-check` reports a same-layer-enclosed ring as
`"broken"`, even when the ring itself is a perfect, unbroken annulus.** A
guard/tap ring drawn the normal way -- around a device that uses the *same*
drawn layer as the ring -- merges to **two** disjoint polygons: the annulus,
plus whatever sits inside its hole (the protected circuit's own
diffusion/metal). The plain "exactly one polygon with exactly one hole"
assertion cannot tell that apart from a genuinely fragmented ring, so it fails
with `kind: "fragmented"` violations on the enclosed content -- on the *only*
kind of ring anyone actually draws (issue #550).

Pass `--ignore-enclosed` to fix this: after merging, any polygon that lies
strictly inside another polygon's hole is classified as enclosed content, not
a ring fragment, and excluded from the pass/fail gate. A guard/tap ring
checked this way reports `"continuous"` regardless of what circuit it
protects, **provided the ring's own union is what forms the annulus** (see
[the shared-layer caveat](#shared-layers-a-continuous-verdict-is-not-evidence-of-the-intended-ring)
below). A genuine break in the ring's own perimeter -- a fragment that is
*not* inside a hole -- still fails with `--ignore-enclosed` set; the flag only
changes how enclosed content is classified, never what counts as a break.

`--ignore-enclosed` is opt-in rather than the default so that existing callers
relying on the strict assertion see no change in behaviour. The one
documented workaround before this flag existed -- picking a layer the ring
holds *exclusively* (e.g. the ring-only implant layer of a substrate tap ring)
-- still works, but depends on the enclosed circuit happening not to share
that layer, which is a property of the design, not of the ring;
`--ignore-enclosed` works for any layer set.

## Shared layers: a `continuous` verdict is not evidence of the intended ring

Without `--cells`, every shape on the layer set inside the checked root (and
clip window) is merged, whatever cell drew it. On a layer the ring **shares
with other geometry** -- e.g. a Metal1 tap ring around a block whose core
routing is also Metal1 -- the core geometry can complete an annulus of its own,
so the merged region is one polygon with one hole even when the ring's own
perimeter is open. That is a **false pass**: `continuous` then says nothing
about the intended ring. `--ignore-enclosed` does not change this; it only
drops polygons lying inside another polygon's hole, not geometry that merges
into the ring's own union. (It also does not make a shared-layer result
trustworthy by itself.)

Two mitigations: scope the check with `--cells` (below), and give every
ring-check claim a **negative control** -- the same stream with one ring
segment deleted must come back `broken`. A `continuous` verdict is only
evidence on a layer where that control discriminates.

## Scoping the ring to named cells -- `--cells`

`--cells NAME` (repeatable; library: `cells=["NAME", ...]`) restricts the
geometry to the **subtrees of the named cells** before the clip window and the
annulus assertion are applied. Semantics, deliberately coarse:

- Names are **exact** (no globbing, no case folding). Duplicates are collapsed.
- **Every occurrence** of each selected cell reachable from each checked root
  participates, with its placement transform (nesting, rotation, reflection,
  arrays) applied, in the **root's coordinates** -- so `bbox`/`polygon` stay in
  the checked root's database units.
- **All descendants** of a selected cell participate. Selecting both an
  ancestor and one of its descendants never duplicates geometry.
- Shapes owned by unselected ancestors (including the root) and unselected
  sibling subtrees are excluded. A selected root contributes everything.
- The selected geometry is combined first; `--region` clipping,
  `--ignore-enclosed` and the annulus assertion then run as usual.
- Unknown or empty names exit `1`. A known cell with no reachable geometry in
  a particular root (or none on the layer set / in the clip) gives an `empty`
  violation for that root -- never a vacuous pass.
- Selection is **not** electrical: it does not establish connectivity or
  identify the intended ring automatically; it only filters which cells'
  shapes are merged.
- A caller needing a single occurrence of a repeated cell must isolate it with
  a suitable root (`--top`), a clip window, or a separate layout. Instance-path
  selectors, exclusion selectors and frame-shaped windows are not supported.

Example: a ring of four tap-bar instances, drawn next to core routing on the
same layer:

```
klt ring-check block.gds --layers '[[8, 0]]' --ignore-enclosed --cells ptap1 --cells ptap_v
```

**Existing workaround:** `--top` accepts any cell, not only stream tops, so a
complete ring stored in a child cell can be checked by `--top RING_CELL`, in
that cell's local coordinates. `--cells` adds the missing case: combining
several sibling cells in their placement coordinates under one root.

## Rings with tie bars -- `--holes`

A closed tap ring with a bar of the same layer joining two opposite sides
(common in wide device arrays, to meet a tap-distance rule) merges to one
polygon with **two** holes, so the default assertion reports `extra_holes`.
Pass the intended count:

```
klt ring-check array.gds --layers '[[8, 0]]' --holes 2
```

The check passes when the layer set merges to one polygon with exactly `N`
holes. More than `N` is `extra_holes`; at least one but fewer than `N` is
`missing_holes`; none at all is `gap` or `no_hole`, as without the flag. It
composes with `--ignore-enclosed`, `--region`, `--cells` and `--top`.

**`--holes` is a hole count, not a check of which edges are closed.** It does
not know which shape is the perimeter and which is a tie bar. A tie-bar ring
with a cut outer wall has one hole and fails `--holes 2`, but a layout with a
cut wall *and* some other unrelated loop that brings the count back to `N`
passes. Scope the check (`--cells`, `--region`) and keep a negative control
(see [the shared-layer caveat](#shared-layers-a-continuous-verdict-is-not-evidence-of-the-intended-ring)).

## Asserting that devices are enclosed -- `--enclose`

`--enclose` asks a device-centric question: is each of these boxes inside a hole
of a closed annulus on the layer set?

```
klt ring-check block.gds --layers '[[8, 0]]' --enclose '[[2, 2, 8, 8], [12, 2, 18, 8]]'
```

It **replaces** the one-polygon assertion. For each box, every hole of every
merged polygon is considered, and the box is enclosed when one hole contains
the **whole** box (touching the hole's edge counts). Other shapes on the layer
set -- frames, straps, device shapes -- do not fail the check, and no
per-ring `--region` window is needed.

- When holes are nested, the **smallest** containing hole is reported.
- A box must lie within **one** hole. A box crossing a tie bar, or overlapping
  same-layer geometry merged into the ring (such as a strap from the ring to
  the device), is `not_enclosed`.
- **A broken inner ring still passes if an outer frame encloses the box.** The
  reported `hole_bbox` / `ring_bbox` are how a caller sees which ring was
  matched; compare them with the ring you intended. Likewise, a closed shape on
  the layer set drawn by the device itself counts as a hole.
- Each box that is not enclosed adds a `not_enclosed` violation and makes
  `status` `"broken"` (exit `3`).
- It composes with `--region`, `--cells` and `--top`, and needs a **single**
  top cell: pass `--top` for a multi-top stream.
- It cannot be combined with `--holes`, `--ignore-enclosed` or `--pdk`.
- Exit `1` for an empty list, a malformed or non-finite box, a box without
  `right > left` and `top > bottom` (also after rounding to the database unit),
  or a box outside the database coordinate range.

The boxes are given by the caller. Point and instance-name inputs are not
supported, and this is not an electrical or tie-to-net check.

The result is reported in `enclosures`, one entry per box in input order:

| Field       | Type            | Description |
| ----------- | --------------- | ----------- |
| `box_um`    | array\<number\> | The input box `[left, bottom, right, top]` in micrometres. |
| `enclosed`  | boolean         | Whether a hole contains the whole box. |
| `ring_bbox` | object \| null  | `{left, bottom, right, top}` in database units of the merged polygon that owns the hole; `null` if not enclosed. |
| `hole_bbox` | object \| null  | The same, for the containing hole itself. |

## Why this is a check `klt drc` and `klt lvs` cannot make

A guard/tap ring is a closed annulus of diffusion + contacts + metal tied to a
supply net, drawn to collect substrate current between a noisy and a quiet
domain. Its correctness is entirely geometric+connective: it must be
**continuous** all the way around. Neither `klt drc` nor `klt lvs` can verify
that (issue #303):

- **`klt drc` cannot see it.** The curated decks have no rule relating a ring's
  shape to anything. Cut a gap into one segment and every width, spacing,
  enclosure, and density rule still passes -- the remaining geometry is
  perfectly legal, it just is not a ring any more.
- **`klt lvs` cannot see it either.** A ring's taps are body/substrate
  contacts, and the curated decks synthesize body nets, so the ring's tie is
  never compared against a reference. Tied correctly, tied wrong, or tied to
  nothing -- LVS reports `match` regardless.

The load-bearing subtlety: **a plain connectivity/merge check does not catch a
single break.** A ring is redundant by construction, so one break still leaves
one connected group. The assertion has to be specifically "merges to exactly
one polygon with exactly one hole" (a proper annulus), not merely "the shapes
are connected". `klt ring-check` makes that annulus assertion mechanical and
records it on the same JSON stream the rest of the flow is checked against.

This check covers only ring **continuity** (item 1 of issue #303). The
complementary **tie** assertion (is the ring on the intended net?) needs
extracted connectivity and is a separate, larger piece deferred to follow-on
work -- see issue #303's "Suggested shapes" (2) and (3).

## Why a separate verb, not a new `klt drc` rule

`klt drc` is **deck-driven**: every rule is a fixed `(layer, other_layer,
check, threshold_dbu)` tuple sourced from a curated PDK deck and dispatched by
KLayout's pairwise `Region.*_check` primitives. A ring-continuity assertion is
neither deck-authored nor a pairwise threshold check -- it takes a
*caller-specified* layer set (and optional region) and asserts a *shape* (one
polygon, one hole). That is the same "geometric check driven by a
caller-supplied descriptor, not a PDK deck" shape `klt socket-check` and `klt
precheck` already have, so it lands as a sibling verb rather than a rule wedged
into the deck vocabulary. It emits the same `violations[]` envelope, so `klt
report` aggregates it with no ring-check-specific code.

## Engine

`klt ring-check` runs fully headless via the pip `klayout` package's native
batch database API (`klayout.db`) -- `Region` boolean/merge/size primitives
only, no GUI, no Qt, and no dependency on the standalone `klayout` application
binary. No PDK is resolved and no rule deck is read: the check is purely
geometric.

## How the annulus assertion works

For each checked top cell, the shapes on every `--layers` pair are unioned into
one `Region`, optionally clipped to `--region`, and merged. The merged region
**passes** (`status: "continuous"`) only when it is exactly **one polygon with
exactly one hole** -- a proper closed annulus. Every other outcome is a
`status: "broken"` violation:

| `kind`        | Geometry                                             | What it means |
| ------------- | ---------------------------------------------------- | ------------- |
| `empty`       | no geometry on the layer set (in the clip window)    | there is no ring to verify |
| `fragmented`  | more than one disjoint polygon                       | the ring is in pieces (e.g. two arcs) -- one violation per fragment |
| `gap`         | one polygon, no enclosed hole, closing re-forms one  | a break in one segment opened the annulus; the reported `bbox` is the gap |
| `no_hole`     | one polygon, no enclosed hole, no closing re-forms one | a solid, hole-less region (a filled plate drawn where a ring was meant to be), not a broken ring |
| `extra_holes` | one polygon with more than `--holes` holes (default 1) | not the expected annulus (by default, e.g. two separate holes) |
| `missing_holes` | one polygon with at least one hole but fewer than `--holes` | part of the expected structure is open or absent |

With [`--enclose`](#asserting-that-devices-are-enclosed------enclose) the table
does not apply: the only `kind` is `not_enclosed`, one per box that no hole
contains.

With `--ignore-enclosed` set, this classification runs on a reduced polygon
list: any polygon lying strictly inside another polygon's hole is dropped
first (see [`--ignore-enclosed`](#a-guardtap-ring-usually-encloses-geometry------ignore-enclosed)
above), so `polygon_count`/`hole_count` in a resulting violation reflect that
reduced set, not the raw merge.

### Locating a gap

A gap cut into one segment merges the inner opening into the outside, so the
shapes still form **one connected polygon with no enclosed hole** -- exactly
the case a connectivity check misses. The gap is located by a morphological
*closing* (dilate by `r`, erode by `r`): the smallest `r` for which the
closing re-forms an enclosed hole has bridged the gap, and `closed - region` is
exactly the filled gap, whose bounding box is reported. Because a closing of
radius `r` fills only channels narrower than `2r` while preserving the outer
extent and any hole wider than `2r`, the narrowest missing channel (the gap) is
bridged first, before the ring's own -- necessarily wider -- central opening. A
genuinely solid region never re-forms a hole under any radius, so it is
reported as `no_hole` against the whole shape rather than a spurious gap
location.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON schema
below is the stable contract. Per the project's rules, **breaking (renaming,
removing, or retyping) a field is a breaking change**. New fields may be added
without breaking the contract, so consumers should ignore unknown fields. See
[`docs/json-contract.md`](../json-contract.md) for the envelope shared across
all `klt` commands (`schema_version`, error shape, exit codes).

Like `klt drc` (and unlike `klt socket-check`), `klt ring-check` reports
`bbox`/`polygon` coordinates in **database units** -- the `violations[]` entry
shape is deliberately identical to `klt drc`'s, so the same tooling renders
both.

```json
{
  "schema_version": 2,
  "file": { "path": "guard_ring.gds", "scope": "repo" },
  "layers": [[22, 0], [34, 0]],
  "region_um": null,
  "cells": null,
  "holes": 1,
  "enclosures": null,
  "dbu_um": 0.005,
  "status": "broken",
  "violation_count": 1,
  "violations": [
    {
      "rule": "ring.continuity",
      "description": "ring is broken: a gap in one segment opened the annulus, merging the inner opening into the outside (one polygon, no enclosed hole)",
      "check": "ring_continuity",
      "kind": "gap",
      "layer": "22/0+34/0",
      "cell": "GUARD_RING",
      "polygon_count": 1,
      "hole_count": 0,
      "bbox": { "left": 16000, "bottom": 8000, "right": 20000, "top": 12000 },
      "polygon": [[16000, 8000], [16000, 12000], [20000, 12000], [20000, 8000]]
    }
  ],
  "provenance": {
    "klt_version": "0.8.0",
    "klayout_version": "0.30.13",
    "pdk": null,
    "deck": null,
    "input": { "content_hash": "sha256:…", "role": "layout" }
  }
}
```

### Top-level fields

| Field             | Type                          | Description                                                                 |
| ----------------- | ----------------------------- | --------------------------------------------------------------------------- |
| `schema_version`  | integer                       | Version of this command's JSON shape (`2` since issue #5650, when `file` became an anchored object; `1` emitted a raw string). |
| `file`            | object                        | The input layout as `{path, scope}`: `{"path": "<repo-relative POSIX path>", "scope": "repo"}` in-repo, `{"path": null, "scope": "external"}` outside (no absolute path is emitted). Same shape as `klt drc`'s `file`. |
| `provenance`      | object                        | Additive. The shared `provenance` block (`klt_version`, `klayout_version`, `pdk`, `deck`, `input.content_hash`/`input.role`). In `--pdk` mode `provenance.pdk` is `{"name": "<name>", "source": "built-in", "version": null}`; in `--layers` mode it is `null`. |
| `layers`          | array\<[int, int]\>           | The `--layers` set, as `[layer, datatype]` pairs, in the order given.       |
| `region_um`       | array\<number\> \| null       | The `--region` clip window `[left, bottom, right, top]` in micrometres, or `null` when omitted. |
| `cells`           | array\<string\> \| null    | Additive. The effective `--cells` scope (de-duplicated, in the order given), or `null` when no scope was requested. |
| `holes`           | integer \| null              | Additive. The expected hole count (`--holes`, default `1`); `null` with `--enclose`. |
| `enclosures`      | array\<object\> \| null      | Additive. The [`--enclose` results](#asserting-that-devices-are-enclosed------enclose), or `null` without that flag. |
| `dbu_um`          | number (float)                | The input layout's database unit in micrometres, same semantics as `klt layers`. |
| `status`          | `"continuous"` \| `"broken"`  | `"continuous"` iff every checked top cell's merged region is exactly one polygon with `holes` holes (with `--enclose`: iff every box is enclosed). |
| `violation_count` | integer                       | `len(violations)`.                                                          |
| `violations`      | array\<object\>               | One entry per break; `[]` when `status` is `"continuous"`. Sorted by `(cell, kind, bbox.left, bbox.bottom, bbox.right, bbox.top)` for deterministic output. |

### `violations[]` entries

| Field           | Type                    | Description                                                                 |
| --------------- | ----------------------- | --------------------------------------------------------------------------- |
| `rule`          | string                  | Always `"ring.continuity"` -- a stable id, never renumbered once shipped.   |
| `description`   | string                  | Human-readable explanation of this break.                                   |
| `check`         | string                  | Always `"ring_continuity"` -- mirrors `klt drc`'s `check` field.            |
| `kind`          | string                  | `"empty"`, `"fragmented"`, `"gap"`, `"no_hole"`, `"extra_holes"`, `"missing_holes"`, or `"not_enclosed"` -- see [the table above](#how-the-annulus-assertion-works). |
| `layer`         | string                  | The merged layer set, `"<l>/<d>+<l>/<d>..."`.                               |
| `cell`          | string                  | The top cell this break was found in.                                       |
| `polygon_count` | integer                 | Polygons in the merged region (`1` for a proper annulus).                   |
| `hole_count`    | integer                 | Holes across those polygons (`1` for a proper annulus).                     |
| `bbox`          | object                  | `{left, bottom, right, top}` in database units -- the break location (the gap for `kind: "gap"`, the fragment for `"fragmented"`, the input box for `"not_enclosed"`, the whole shape otherwise). |
| `polygon`       | array\<[int, int]\> \| null | The break shape's hull points in database units, or `null` (the `empty` case). |

## Exit codes

| Code | Meaning                                                              |
| ---- | -------------------------------------------------------------------- |
| `0`  | Ran successfully -- the ring is continuous.                          |
| `1`  | Failed to run -- bad layout file, empty/invalid `--layers`, unknown `--top` cell, empty/malformed/unknown `--cells` name, malformed `--region`, or a `--holes` / `--enclose` value or combination refused above. |
| `2`  | Usage error (missing argument, bad `--format` value) -- from argparse. |
| `3`  | Ran successfully, the ring is broken.                               |
| `4`  | `--pdk` only: nothing could be checked (`status: "not_checked"`).   |

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `3` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit `1`), a concise message is written to **stderr** and nothing is
written to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt ring-check:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "ring-check", "message": "file not found: guard_ring.gds" } }
  ```
