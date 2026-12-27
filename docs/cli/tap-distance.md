# `klt tap-distance`

Assert that **every point of a subject region lies within a Euclidean
distance of a qualifying tap** -- the latch-up / well-tie-spacing rule shape
("something must be at least this close") -- and report where it is not.

[`klt drc`](drc.md)'s `tap_distance` rules (gf180mcu's `comp.tap_distance.*`,
DRM `DF.13`/`DF.14`) are the pinned-upstream, **per-polygon** transcription:
they report a whole active polygon only when it does not interact with the
tap reach at all, so a long active with one end near a tap is legal and a
violation count of 0 is **not** evidence of the DRM's universal form (see
`klt drc`'s [`"tap_distance"` check
kind](drc.md#tap_distance-check-kind-issue-3607) and
`coverage.approximated_rules`, which discloses this on every checked run).
This verb is the per-point universal assertion: assert on
`measurement.measured_max_distance_um`. `klt erc` `ties[]` answers only
"does this well island have a tap wired to net X", with no distance bound.
Purely geometric apart from the optional net filter, which reuses `klt erc`'s
connectivity-extraction helpers.

```
klt tap-distance <file> --subject <expr> --taps <expr> --max-distance-um <um>
                 [--island <expr>] [--tap-net <net>]... [--net-spec <json>]
                 [--region <json>] [--top <cell>] [--format text|json]
```

- `--subject` / `--taps` / `--island` -- layer expressions: `<layer>/<datatype>`
  terms joined by `+` (union), `&` (intersection), `-` (difference), applied
  left to right (`65/20 & 125/44`). Hierarchy is flattened.
- `--max-distance-um` -- the allowed Euclidean subject-to-tap distance.
  **One limit covers the subject remaining after any `--region` and `--island`
  filters.** No marker layer overrides it automatically. A layer expression can
  use a marker such as sky130's `areaid.ld` (81/14) to select geometry.
  A `--net-spec` that uses the marker as a via can also change which taps
  connect to a requested `--tap-net`. See
  [One bound, whatever the stream marks](#one-bound-whatever-the-stream-marks).
- `--island` -- optional partition region (e.g. a well layer). Each merged
  polygon is an island: the subject is restricted to it and only taps that
  touch or overlap it count (taps are not clipped, so a tap straddling an
  island edge counts for each island it touches). An island with subject
  geometry and **no** qualifying tap **fails** (`no_tap`); an island with no
  subject is reported `no_subject` and ignored. Subject outside every island
  is not checked.
- `--tap-net` (repeatable) / `--net-spec` -- count only taps electrically
  wired to a named net. `--net-spec` is a JSON file with the same shape as
  `klt erc`'s connectivity spec minus ties:
  `{"stackup": [{"name", "layer", "label_layer"}], "vias": [{"name", "layer",
  "between": [a, b]}], "tap_connect_to": "<stackup name>"}`; the tap layer is
  connected to that stackup role (default: `stackup[0]`) and nets are matched
  by label like `klt erc` does.
- `--region` -- optional micrometre clip window `[left, bottom, right, top]`
  applied to the subject.
- `--top` -- top cell when the stream has several.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | `status: "pass"` -- every subject point in scope meets the distance limit. |
| `1` | Failed to run (bad file, malformed expression/spec, unknown `--top`, or an imported `klayout` module below the supported floor when `--tap-net` and `--net-spec` select taps by net, issue #10842 -- a geometry-only run is unaffected). Error envelope on stderr. See [Engine version compatibility](../design/klayout-engine-version-pin.md#engine-version-compatibility). |
| `3` | `status: "fail"` -- some subject area is too far from every tap (or an island has no tap). |
| `4` | `status: "unsupported"` -- the rule could not be evaluated; **never a pass**. |

`2` is argparse's usage error. A report is on stdout for `0`, `3` and `4`.

## JSON output

```
{
  "schema_version": 1,
  "file", "input_hash": "sha256:...", "cell",
  "subject", "taps", "island", "tap_nets", "net_spec",
  "max_distance_um", "region_um", "dbu_um",
  "max_distance_scope": "all_subject_geometry",   // the configured scope; see below
  "status": "pass" | "fail" | "unsupported",
  "reason": null | "subject_empty" | "taps_empty" | "island_empty"
          | "subject_outside_islands" | "net_not_found" | "no_extraction",
  "reason_detail": null | str,
  "measurement": null | {
    "method": "minkowski_inscribed_polygon", "polygon_sides": 64,
    "resolution_um",
    "measured_max_distance_um",   // proven upper bound on the true worst distance
    "lower_bound_um",             // proven lower bound
    "error_bound_um"              // upper - lower
  },
  "violation_count": int,
  "violations": [{ "rule": "tap_distance.too_far" | "tap_distance.no_tap",
                   "check": "tap_distance", "kind": "too_far" | "no_tap",
                   "description", "cell", "island", "bbox": {...},
                   "definite": bool }],
  "islands": [{ "index", "bbox", "subject_area_um2", "tap_count",
                "status": "pass" | "fail" | "no_subject",
                "measured_max_distance_um", "lower_bound_um",
                "worst_locations": [bbox, ...] }]
}
```

The `violations[]` entries follow the `rule`/`check`/`description`/`cell`/
`bbox` shape of `klt ring-check` and `klt drc`, so `klt report` can aggregate
them. `unsupported` reuses the "no verdict reached" meaning of exit `4` from
`docs/json-contract.md`; it is never graded as a pass.

`max_distance_scope` is always `"all_subject_geometry"`. One `max_distance_um`
covers the result of `--subject` after clipping to `region_um` (if supplied)
and intersecting with each island from `island` (if supplied). A pass covers
only those subject points. A marker named in an expression can change the
geometry. No marker changes the distance limit automatically. On an
`unsupported` run the field still describes the configured scope, and
`reason` explains why no measurement was possible.

The text report shows the active subject filters before the limit. For
example, a run with `--island 81/14` includes the following lines.

```
island: 81/14
max_distance_um: 6.0 (one limit for the subject remaining after any region and island filters, with no automatic marker override)
```

## One bound, whatever the stream marks

A PDK may select a tap-distance limit with a marker layer. sky130's published
layer table documents a 6 um tap-to-diffusion rule that "will not be checked"
inside `areaid.ld` (81/14); the PDK's Magic tech file checks 15 um instead.
This verb uses the caller's limit for every point in scope, including points
inside `areaid.ld`. For example, with no region, island or net filter and no
expression naming the marker, a diffusion 8 to 9 um from the supplied tap
fails at `--max-distance-um 6` and passes at `15`. Drawing 81/14 over it
changes neither result nor any measured distance.

To apply a different bound inside and outside a marker, say so in `--subject`
and run once per bound:

```
klt tap-distance chip.gds --subject '65/20 - 81/14' --taps 65/44 --max-distance-um 6
klt tap-distance chip.gds --subject '65/20 & 81/14' --taps 65/44 --max-distance-um 15
```

In those two runs the marker **is** read: it selects the geometry each run
measures, so it can change the result. Each report still carries
`max_distance_scope: "all_subject_geometry"`, because each limit covers all of
the subject its own run measures, after any `--region` and `--island` filters.

A subject expression that selects no geometry reports `unsupported`
(`subject_empty`, exit `4`), not a pass. Those two runs measure what they are
asked to, the Euclidean distance from the `--taps` geometry; they are not the
sky130 rule. No open source gives the 6 um rule's reference geometry, distance
metric or boundary inequality, which is why
[`klt drc --deck sky130`](drc.md#coverageunmodeled_notes) checks no
tap-distance rule and says so in `coverage.unmodeled_notes`.

## Measurement and error bound

The worst distance is found by bisecting a radius `R` (database units): `R`
covers the subject iff `subject - minkowski(taps, P(R))` is empty, with
`P(R)` a 64-gon **inscribed** in the radius-`R` circle. An inscribed polygon
lies inside the disc, so it can only under-cover: the check errs on the safe,
over-reporting side (a circumscribed polygon would be unsafe and is never
used).

`P(R)` contains the disc of radius `R*cos(pi/64) - 1 dbu` and lies inside the
disc of radius `R + 1 dbu`, so the reported `measured_max_distance_um` and
`lower_bound_um` provably bracket the true worst Euclidean distance. The
verdict is taken at `floor(max_distance_um / dbu) - 1`, so `pass` proves
`true <= max_distance_um`. A `fail` whose `lower_bound_um` is still
`<= max_distance_um` carries `definite: false`: it fails only inside the
stated error bound (about 0.12% of the distance plus two grid steps).

The distance is Euclidean, not Manhattan: a subject corner offset by
`(dx, dy)` from a tap corner is `sqrt(dx^2 + dy^2)` away.

## Out of scope

Resistive/electrical latch-up analysis; per-PDK rule values (a follow-up once
the primitive exists); well-conduction net merging (see
`docs/design/erc-well-tap-connectivity-spike.md`).
