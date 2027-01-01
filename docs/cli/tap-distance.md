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
                 [--tap-connect-to <role>]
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
  wired to a named net. Nets are matched by label. You can reuse a `klt erc`
  JSON spec unchanged. The filter reads its `stackup` and optional `vias`.
  Each `stackup` entry needs a `name` and `layer` and may set `label_layer`.
  Each via needs a `layer` and a `between` array naming two distinct roles.
  An omitted via `name` defaults to `via0`, `via1`, etc. by array index.
  All via and stackup names must be unique.
- `--tap-connect-to` -- the `stackup` name of the conductor that contacts the
  taps. It requires both `--tap-net` and `--net-spec` and overrides the
  spec's optional `tap_connect_to` key. The default is `stackup[0]`. See
  [Which conductor the taps connect to](#which-conductor-the-taps-connect-to).
- `--region` -- optional micrometre clip window `[left, bottom, right, top]`
  applied to the subject.
- `--top` -- top cell when the stream has several.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | `status: "pass"` -- every subject point in scope meets the distance limit. |
| `1` | Failed to run. Causes include a bad file, malformed expression or spec, or unknown `--top`. With `--tap-connect-to`, omitting either `--tap-net` or `--net-spec` or naming an unknown `stackup` role also fails. Net filtering requires a supported `klayout` version (#10842). Geometry-only runs are unaffected by this version check. Error envelope on stderr. See [Engine version compatibility](../design/klayout-engine-version-pin.md#engine-version-compatibility). |
| `3` | `status: "fail"` -- some subject area is too far from every tap (or an island has no tap). |
| `4` | `status: "unsupported"` -- the rule could not be evaluated; **never a pass**. |

`2` is argparse's usage error. A report is on stdout for `0`, `3` and `4`.

## JSON output

```
{
  "schema_version": 1,
  "file", "input_hash": "sha256:...", "cell",
  "subject", "taps", "island", "tap_nets", "net_spec",
  "tap_connect_to": null | str,   // stackup role the net filter connects taps to
  "tap_connect_to_source": null | "option" | "net_spec" | "default",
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
  "islands": [{ "index", "bbox", "subject_area_um2",
                "tap_count",                 // taps that count, after any net filter
                "unfiltered_tap_count",      // taps --taps selects here, before it
                "role_touching_tap_count",   // of those, touching tap_connect_to;
                                             // null without a net filter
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

## Which conductor the taps connect to

The net filter connects the `--taps` geometry to **one** `stackup` role and
keeps the taps whose net carries a requested label. A tap that does not touch
or overlap that role is on no labelled net, so it never qualifies. The role is
the first of:

1. `--tap-connect-to <role>` (`tap_connect_to_source: "option"`)
2. `tap_connect_to` in the `--net-spec` file (`"net_spec"`)
3. `stackup[0]` (`"default"`)

Nothing else selects it. A `klt erc` spec's `nets`, `ties` (including
`ties[].connect_to`) and `stackup[].role` are not read, so a tie that
`klt erc` checks clean says nothing about which role this verb uses. The
report names the role in `tap_connect_to` and its source in
`tap_connect_to_source`. Both are `null` when the filter does not run.
Supplying `--net-spec` alone validates the spec and leaves all taps eligible.

[`klt erc`](erc.md) requires `stackup[0]` to be the gate role. In this
example, no tap touches the gate, so the default loses every tap. The tap
connects through `li1` to `met1` labelled `VSS`. With the following
`spec.json`, `klt erc` checks the `VSS` tie and reports no finding.

```json
{
  "stackup": [{"name": "poly", "layer": "66/20", "role": "gate"},
              {"name": "li1", "layer": "67/20"},
              {"name": "met1", "layer": "68/20", "label_layer": "68/5"}],
  "vias": [{"name": "mcon", "layer": "67/44", "between": ["li1", "met1"]}],
  "nets": [{"name": "VSS", "kind": "supply"}],
  "ties": [{"name": "bias", "well_layer": "64/20", "tap_layer": "65/44",
            "tap_is_dedicated": true, "connect_to": "li1", "net": "VSS"}]
}
```

```
klt tap-distance layout.gds --subject 65/20 --taps '65/44 & 66/44' \
    --tap-net VSS --net-spec spec.json --max-distance-um 15
```

| | Command as above | With `--tap-connect-to li1` added |
| --- | --- | --- |
| Exit code, `status` | `3`, `"fail"` | `0`, `"pass"` |
| `tap_connect_to` | `"poly"` | `"li1"` |
| `tap_connect_to_source` | `"default"` | `"option"` |
| `islands[0].tap_count` | `0` | `1` |
| `islands[0].unfiltered_tap_count` | `1` | `1` |
| `islands[0].role_touching_tap_count` | `0` | `1` |
| `violations[]` | one `no_tap` | none |

The failing run's `no_tap` description says what happened:

```
island 0 has no qualifying tap: the net filter connects taps through stackup role 'poly' (the default, stackup[0]), which none of the 1 tap shape(s) drawn here touches, so none reaches net VSS; name the conductor that contacts the tap with --tap-connect-to or the spec's tap_connect_to
```

`--tap-connect-to` lets one file serve both commands. Adding
`"tap_connect_to": "li1"` to the file works for this verb too, but `klt erc`
rejects that key (`unknown field`), so that route needs a second copy.

The three `islands[]` counts tell a spec problem from a layout problem when
an island fails with `no_tap` under a net filter:

| `unfiltered_tap_count` | `role_touching_tap_count` | Meaning |
| --- | --- | --- |
| `0` | `0` | No tap is drawn in the island. The description has no suffix. Fix the layout. |
| `> 0` | `0` | Taps are drawn but none touches the role. Usually the role is wrong: name the conductor that contacts the tap. |
| `> 0` | `> 0` | Taps touch the role but none is on a requested net (`... but none is wired to net VSS`). Check the wiring and the labels. |

The status stays `fail` (exit `3`) in all three cases, and a requested label
that no net carries is still `unsupported` (`net_not_found`, exit `4`).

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
