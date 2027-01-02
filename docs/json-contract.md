# JSON output contract

Every `klt <verb>` command supports `--format text|json` (default: `text`).
**JSON is the API; text is a courtesy rendering of the same data** (CLAUDE.md).
This document defines the shared envelope every command emits through, so
verbs conform from day one rather than being harmonized after the fact.

All commands emit through `src/klayout_tools/cli/output.py`'s
`emit_success()` / `emit_error()` helpers — no `*_cmd.py` module hand-rolls
`json.dump`/`json.dumps`.

## Design: additive envelope, not a wrapping envelope

Each command's JSON payload stays **flat** at the top level (e.g. `klt
layers`'s `file`, `dbu_um`, `layer_count`, `layers` fields), rather than being
nested under a new key like `{"result": {...}}`. The only envelope-level
addition is a `schema_version` field alongside the command's existing fields.
This keeps the contract additive: an already-shipped command's documented
fields are never renamed, removed, or nested as part of adopting this
contract.

### GF180 runset LVS pad boundaries

For runset LVS with nonempty `layout.abstract_cells`, `abstract_cells` echoes the
globs and `abstracted_cells` lists matched cell types (empty when none matched).
Each entry reports the cell, instance count, expected ports including `SUB`,
pin count, resolution source, missing layout labels, and `runset_ports` as
observed on the layout and reference sides of the saved comparison.
`abstract_cell_verification` discloses `interiors_verified: false` and
`equivalent_parent_net_swaps_detected: false` when an instance was abstracted.
The errors `abstract_cell.missing_port` and `abstract_cell.unexpected_port`
identify their cell and port in `details` and prevent a match.

`options.abstract_cell_name_binding: true` (issue #8560, opt-in) runs the
foundry runset behind klt's name-binding wrapper; the stock report is
unchanged. `provenance.runset.comparison_mode` then reads
`"foundry_runset_plus_overlay"` instead of `"foundry_runset"`, and
`provenance.runset.abstract_cell_name_binding` lists the labelled parent nets
bound (`bound_parent_nets`) and not bound (`unbound_parent_nets`, each with a
`reason`) as `{circuit, net}` rows; `content_hash` keeps hashing the foundry
deck itself. `abstract_cell_verification` adds `labelled_parent_net_swaps_detected`
and `unlabelled_equivalent_net_swaps_detected` (always `false`). The error
`abstract_cell.parent_net_unbound` names a labelled parent net the reference
does not name, or a label shared by disconnected layout nets
(`reason: "ambiguous_layout_net"`, `side: "layout"`). Both prevent a match. [LVS runset contract](cli/lvs.md)

## Success shape

```json
{
  "schema_version": 1,
  "...": "the command's own top-level fields, unchanged"
}
```

- `schema_version` (integer) — starts at `1`. **Versioned per command**, not
  globally: `klt layers` and `klt cells` evolve independently, so a
  breaking change to one command's JSON shape does not force a version bump
  on another. A command bumps its own `schema_version` only when it makes a
  non-additive (breaking) change to its own payload; adding new fields does
  not require a bump. One document differs: `klt gen cmos_row` prints a row
  contract document whose `schema_version` is the string
  `"klt.cmos_row.report/1"` (see [its page](cli/gen-cmos-row.md)). Its error
  envelope is the shared one below.
- All other top-level fields are defined by the individual command's own
  documentation (e.g. `docs/cli/layers.md`).
- Written to **stdout only**, as indented JSON with a trailing newline.
  (`klt sim --report-out PATH` additionally writes the same bytes to a file,
  gzip-compressed for a `.gz` path; stdout is unchanged. `klt drc -o/--output
  PATH` does the same.) One report is written on a single line instead: that
  of `klt artifact test-store`, which goes on running after it, so its reader
  takes one line and cannot wait for the end of the file (see
  [the test store marker](#klt-artifact-test-store-marker-issue-12467)).

### Pre-1.0 caveat: value sets within an unchanged shape can grow

The `schema_version`/`klt --version` policy above covers the *shape* of a
payload (which top-level fields exist), not the full *set of values* a field
can take on. Before `klt` reaches `1.0`, an additive change can introduce a
new enum-like value — most notably a new `mismatches[].category` (and
therefore a new `category_counts` key) for `klt lvs`, or a new `violations[]`
rule id or `violations[].check` kind (e.g. `"net_space"`, issue #3572) for `klt drc` — without a `schema_version` bump and without changing
the reported `klt --version` string. Such a change is a deliberate, additive
behavior improvement (e.g. a new class of finding the tool did not previously
surface), not schema drift, but it does mean two runs of the identical `klt`
binary and identical `0.1.0` version string are **not** guaranteed to report
the same category set for the same input across time, or across two builds
snapshotted on different days. `CHANGELOG.md` is the source of truth for
*which* categories/rule ids exist as of a given date — check it first before
assuming a category change is a bug. Record new JSON-visible changes in
[`changelog.d/`](../changelog.d/README.md) for inclusion in `CHANGELOG.md`
at release time. Check those fragments for changes pending on `main`.

If a downstream project needs to pin exact reproducibility (e.g. golden
acceptance data keyed on `category_counts`), key that pin off the shared
`provenance` block's `deck` (`sha256:` content hash) and `klayout_version`
fields below — not `klt --version` — until `klt` reaches `1.0` and this
caveat is retired.

Growing value sets are not the only pre-1.0 drift this caveat covers: the
**count under an already-shipped key can change what it counts**. A
category's own rules can consolidate or split the entries one event emits —
e.g. issue #4729 (`v0.9.0`) folded the geometry-derived `as`/`ad`/`ps`/`pd`
parameter differences into the same `device.property` entry as the primary
`w_um` difference they duplicated, so a width-only difference that
reported `category_counts["device.property"] == 5` before that release
reports `1` after, with `status` unchanged. Under this repo's policy such a
change is additive: it earns no `schema_version` bump, and it is recorded in
`CHANGELOG.md`. A caller comparing `category_counts` (or `error_count`)
values across versions therefore needs the same `provenance.deck` /
`provenance.klayout_version` pin described above.

The same rule applies on the **request** side for the commands that take a
JSON request document (`klt lvs`, `klt place-and-route`, `klt synthesize`,
…): a new accepted value for an already-shipped request enum — e.g. `klt
lvs`'s `request.reference.form` gaining `"gate-level-verilog"` alongside
`"plain-element"`/`"subckt-call"` (issue #1336), together with the optional
`reference.library`/`reference.pdk`/`reference.pdk_root` fields that value
requires — is additive and earns no `schema_version` bump: every request
document that was valid before is still valid, and means exactly what it
meant before. A request document written against the newer value set is
simply rejected (exit 1, with the usual error envelope) by an older `klt`,
never silently mis-executed. Each such addition is recorded in
`CHANGELOG.md` and documented in that command's own
`docs/cli/<verb>.md` — for the example above, `docs/cli/lvs.md`'s "Digital
gate-level LVS" section and its `request` field table.

The same holds for a **new optional request field** that widens what an
already-shipped field can express, as long as a request valid before is still
valid and still means what it meant. `klt sim`'s `measurements[].expr` (issue
#2533) is the reference case: a `measurements[]` entry used to require
`spice` (a verbatim `.meas` card) and now takes exactly one of `spice` or
`expr` (an ngspice expression evaluated after the analysis). Every pre-#2533
request is unchanged — byte-identical deck, byte-identical response — and the
*response* shape is untouched, so there is no `schema_version` bump: an
`expr` measurement is reported as an ordinary
`corners[].measurements[]` entry. See [`docs/cli/sim.md`](cli/sim.md)'s
"Measurements that are not `.meas` cards (`measurements[].expr`)".

`klt sta`'s timing exceptions are a second case (issue #10036), additive on
both the request and the response side with no `schema_version` bump. Each
`constraints.multicycle_paths[]` entry used to require `from` and `to` and
now takes, per side, exactly one of `from` / `from_port` (resp. `to` /
`to_port`) plus an optional `from_edge` / `to_edge` (`"rise"` | `"fall"`);
`constraints.false_path_edges` is a new optional list of `{port, edge}` cuts;
and the top-level `_comment` annotation `klt synthesize` and `klt
place-and-route` accept is accepted too. Every previously valid request
generates byte-identical Tcl. Responses may differ in `sdc_drift` when
`sdc_check` is supplied. The reader now compares explicit
`[get_ports S]` multicycle selectors and reports unsupported bracket forms
as unchecked. An older `klt`
rejects a new `multicycle_paths[]` key and a top-level `_comment` with the
usual unknown-field error, but `constraints` has no unknown-key check, so it
silently ignores `false_path_edges`; the response's `false_path_edges` echo
is how a caller confirms the cut was applied. On the response side that
corner-invariant echo appears only when the field was given, and a
`multicycle_paths[]` record carries `from_port` / `to_port` / `from_edge` /
`to_edge` in place of the #6921 keys only for an entry that used them. `klt synthesize` and `klt place-and-route` accept the
same entry keys through the shared validator. See
[`docs/cli/sta.md`](cli/sta.md)'s "Multicycle paths" and "Timing exceptions".

`klt sta`'s virtual clocks are a third case (issue #10192): the additive
request key `constraints.virtual_clocks` (`[{name, period_ns}]`, port-less
clocks that `input_delays[].clock`, `output_delays[].clock` and
`clock_groups` may name), again with no `schema_version` bump. Every request
without the key generates byte-identical Tcl and an unchanged response; on
the response side `clock_targets` gains `virtual_clocks` only when the key
was given. An older `klt` silently ignores the key the same way, since
`constraints` has no unknown-key check, so that echo is how a caller confirms
the clocks were declared. See `docs/cli/sta.md`'s "Timing exceptions".

`klt place-and-route`'s per-port I/O delays are a fourth case (issue
#10678): the additive request fields `constraints.input_delays` and
`constraints.output_delays`, which are `klt sta`'s per-port maps (`{port:
{min_ns, max_ns, clock}}`, issues #2740 and #7399) validated by `klt sta`'s
own validator, again with no `schema_version` bump. Every request without
the keys generates byte-identical Tcl and an unchanged response; on the
response side `input_delays` and `output_delays` appear only when the
request gave them, echoing the applied map in the request's shape, which is
how a caller confirms the maps reached the run and compares the request with
the `klt sta` request it is signed off under. Unlike `klt sta`, `klt
place-and-route` rejects unknown `constraints` keys, so an older build
refuses the request with its usual unknown-field error (exit 1) rather than
ignoring the maps. See `docs/cli/place-and-route.md`'s "Per-port delays".

`klt sta`'s selected paths are a fifth case (issue #10679): the additive
request key `constraints.report_paths` (a list of path selections spelled with
the `multicycle_paths[]` selector keys, without `setup`/`hold`) and the additive
response key `selected_paths`, one record per entry with `setup` and `hold` in
the `worst_*_path` record shape, on the single-corner response and on every
`corners[]` entry. There is no `schema_version` bump. Every request without the
key generates byte-identical Tcl and an unchanged response, and
`multicycle_paths` is unchanged in `klt sta`, `klt synthesize` and `klt
place-and-route`. An older `klt` silently ignores the key the same way, so a
missing `selected_paths` means the query did not run, not that no path was
found (that is `status: "no_paths"`). See
[`docs/cli/sta.md`](cli/sta.md#selected-path-queries-constraintsreport_paths-issue-10679)'s
"Selected path queries".

A `report_paths` entry with `max_paths` (issue #11198) is additive in the
same way: the entry's record then carries `max_paths` and a `worst_paths`
object (`{status, reason, setup, hold}`, like `worst_paths_by_group`), each
side a list of up to N `worst_*_path`-shaped rows, worst first and one per
endpoint, every row with its own `stages` block; `from_registers` /
`to_registers` are alternatives to the `from` / `to` pattern keys. Every
`stages[]` row -- these and `report_path_stages`' -- gains `fanout`,
`cap_pf` and `slew_ns`, `null` where the engine's column is blank. No
`schema_version` bump: a request without the new keys generates byte-identical
Tcl (`report_path_stages` excepted: its stage query now sorts by slack). A
`klt` that has `report_paths` but predates #11198 validates the entry keys, so
it rejects `max_paths`, `from_registers` and `to_registers` with the entry's
unknown-key error: a client targeting such a version must omit them or handle
that rejection. See
[`docs/cli/sta.md`](cli/sta.md#worst-n-paths-of-a-selection-constraintsreport_pathsmax_paths-issue-11198)'s
"Worst-N paths of a selection".

`klt sta`'s I/O delay `reference_pin` is a sixth case (issue #11037): the
optional key `reference_pin` on a `constraints.input_delays[]` /
`output_delays[]` entry, naming the top-level port or `instance/PIN` whose
propagated clock arrival is added to the delay, and the additive response
key `io_delay_reference_pins`, one `{side, port, clock, reference_pin,
object}` (`object` is `port` or `pin`, what the name resolved to)
record per entry that used one, hoisted to the top level of both response
shapes and present only when an entry named a pin. There is no
`schema_version` bump: every request without the key generates byte-identical
Tcl and an unchanged response. An older `klt` rejects the key with the
entry's unknown-key error, since the entry parser validates its keys, so a
caller cannot be silently ignored; `sdc_drift` (when `sdc_check` is
supplied) gains the `sdc_reference_pin`/`request_reference_pin` keys on a
reference-pin mismatch (including a referenced bound no readable SDC line
sets) and a `not_compared` list, present only when an SDC
line's `-reference_pin` could not be read, in which case `status` is
`drift`. `klt place-and-route` takes the same maps but refuses
`reference_pin` by name. See
[`docs/cli/sta.md`](cli/sta.md#boundary-paths-reference_pin-issue-11037)'s
"Boundary paths: `reference_pin`".

The `after_port` form of `klt sta` input delays is additive (issue #10952).
An `input_delays` entry may take `{"after_port": "<out>", "delay_ns": n,
"clock": c}` in place of `min_ns`/`max_ns`, with no `schema_version` bump.
Every request without one generates byte-identical Tcl and an unchanged
response. A request with one reports `derived_input_delays` per corner,
since the applied value follows that corner's arrival at the output port.
If the request also uses `sdc_check`, `sdc_drift` lists the derived entry
under `not_compared`. Older versions with per-port delay validation reject
`after_port` and `delay_ns` as unknown entry keys.
[Derived input delays](cli/sta.md#derived-input-delays-after_port-issue-10952).

`klt sta`'s register-to-register report is another such case (issue
#10955): the additive request key `constraints.report_reg_to_reg` (a
boolean, `false` when omitted; an explicit `null` is a request error) and
the additive response key `reg_to_reg`, of the same `{status, reason, setup, hold}`
shape and the same row fields as `worst_paths_by_group`, on the single-corner
response and on every `corners[]` entry. There is no `schema_version` bump.
Omitting the key and setting it to `false` give identical Tcl and timing
results. The request digest in `provenance.request_sha256` includes the
explicit `false` (issue #11143). An older `klt` silently ignores the key.
When the query runs and finds no paths, `reg_to_reg` has `status: "ok"` and
empty lists. A missing `reg_to_reg` means the query did not run.
Empty lists do not prove that no register launches a timed path. The report
excludes paths into a macro with only setup/hold arcs or into a clock gate.
See
[`docs/cli/sta.md`](cli/sta.md#register-to-register-paths-constraintsreport_reg_to_reg-issue-10955)'s
"Register-to-register paths".

`klt sta`'s per-path-group stage tables are another such case (issue
#11855): the additive request key `constraints.report_path_group_stages` (a
boolean, `false` when omitted; an explicit `null` is a request error) and the
additive response key `path_group_stages`, `{status, reason, setup, hold}` like
`worst_paths_by_group`, with `path_group` and a `stages` block on every row, on
the single-corner response and on every `corners[]` entry. There is no
`schema_version` bump, and a request without the key generates byte-identical
Tcl and an unchanged response. An older `klt` silently ignores the key, so a
missing `path_group_stages` means the query did not run. See
[`docs/cli/sta.md`](cli/sta.md#stage-tables-for-every-path-group-constraintsreport_path_group_stages-issue-11855)'s
"Stage tables for every path group".

`klt sta`'s selected net measurements are another such case (issue #11998):
the additive request key `constraints.report_nets` (a list of `{"pin": name}`
/ `{"net": name}` selections, `verilog` mode only) and the additive response key
`net_electrical`, one result per selection in request order, on the
single-corner response and on every `corners[]` entry. A measured `0` stays a
number; anything not measured is `null` next to a `status`, and a limit check
that compared nothing has `violators: null`, not `[]`. There is no
`schema_version` bump, and a request without the key generates byte-identical
Tcl and an unchanged response. An older `klt` silently ignores the key, so a
missing `net_electrical` means nothing was measured. See
[`docs/cli/sta.md`](cli/sta.md#selected-net-measurements-constraintsreport_nets-issue-11998)'s
"Selected net measurements".

`klt sta`'s per-path-class report is another (issue #11747): the additive
request key `constraints.report_path_classes` (a boolean, `false` when
omitted; an explicit `null` is a request error) and the additive response
key `path_classes`, on the single-corner response and on every `corners[]`
entry, with no `schema_version` bump. `path_classes` is
`{status, reason, reg_to_reg, input_to_reg, input_to_async, reg_to_output,
outside_classes}`, each bucket `{setup, hold}`, each side carrying
`timed_endpoints`, `violating_endpoints` and `worst_path` (the
`worst_paths_by_group` row, or `null`), the four classes also
`reachable_endpoints`. `status` is `"ok"`, `"inconsistent"` (the engine's
own figures disagree; counts reported) or `"unavailable"` (the query
failed or its rows are missing or malformed), and an unavailable block has
`null` in every count, never a zero. Omitting the key and setting it to
`false` give identical Tcl and timing results; the request digest includes
the explicit `false` (issue #11143); an older `klt` silently ignores the
key. The classes can overlap (an endpoint launched from both a port and a
register), so their counts do not sum to `setup_violation_count` /
`hold_violation_count`; `outside_classes` is the complement, measured per
launch kind, so it can share an endpoint with a class.
See
[`docs/cli/sta.md`](cli/sta.md#path-classes-constraintsreport_path_classes-issue-11747)'s
"Path classes".

`klt sta`'s endpoint-selected timing exceptions are another such case (issue
#11551): the additive request keys `constraints.path_delays`
(`{from, to, max, min?, ignore_clock_latency?}`, an absolute
`set_max_delay`/`set_min_delay` bound) and `constraints.false_paths`
(`{from, to}`, a `set_false_path` restricted to the paths between the two
ends), both spelled with the `multicycle_paths[]` selector keys, and the
additive response keys `path_delays` (per corner: the selectors and bounds
as requested, `matched_endpoints` and the selected paths' worst
`setup_slack_ns`/`hold_slack_ns` under the bound) and `false_paths` (the
applied cuts, hoisted to the top level of both response shapes). There is no
`schema_version` bump: every request without the keys generates byte-identical
Tcl and an unchanged response, and the existing false-path fields,
`multicycle_paths` and comparison-only `sdc_check` are unchanged. An older
`klt` silently ignores both keys, since `constraints` has no unknown-key
check, so a missing `path_delays`/`false_paths` means the exception did not
run; the echo is how a caller confirms it did. A rejected selector, a
selection no timed path runs through and a malformed or non-finite bound are
request errors (exit 1) naming the field and entry index, never a silently
widened selection. `klt place-and-route` rejects both keys by name. See
[`docs/cli/sta.md`](cli/sta.md#a-cut-restricted-to-endpoints-false_paths-issue-11551)'s
"A cut restricted to endpoints" and "A bound between two named ends".

`klt place-and-route`'s `dont_touch` (issue #11745) is additive too: the
request key `dont_touch` is an optional object with optional `instances` and
`nets` arrays. An explicit `null` is a request error. The response key
`applied.dont_touch` is present only when the request gave the field, with no
`schema_version` bump. A name absent from the linked design or a protected
net targeted by a global supply connection is a request error (exit 1).
Older versions of `klt` reject the top-level key. See
`docs/cli/place-and-route.md`'s "Protecting instances and nets".

`klt lvs` rejects unknown request fields at the top level and directly
inside `layout`, `reference`, `options`, and `hints` (issue #9675). A request
using a field introduced in a newer release receives an application error
(exit 1) from a build with this validation that predates the field. One key
is exempt from the shared unknown-field check -- at the top level of every
request document `klt lvs`, `klt drc`, `klt extract`, `klt route` and
`klt sta` take, and inside the `klt lvs` sections named above: the
`_comment` annotation (issue #10096), the same inert key `klt synthesize`,
`klt place-and-route` and `klt erc`/`power`/`mom` accept. Any JSON value
goes; it is never read, validated or echoed. This is the one annotation
key, not a prefix rule: `_typo` and `_other` are unknown fields like any
other. Through 0.10.9 the four other verbs rejected it -- `klt drc`, `klt
extract` and `klt route` since their own unknown-field checks landed
(before 0.10.0), `klt lvs` since #9675 (0.10.1) -- while `klt sta` accepted
it from #10036 on; it is accepted everywhere in the next release after
`v0.10.9`.

When a `klt sim` measurement declares a supply-relative `limits.min` or
`limits.max`, its per-corner result gains `limits_resolved` containing
the numeric bounds for that corner. The aggregate measurement retains the
declared `limits`, including its `{"frac_of": "<rail>", "fraction": k}`
object. A measurement with only literal bounds keeps its existing shape.

`measurements[].optional` (issue #2925) is an opt-in boolean (default
`false`) that extends the per-measurement `status` vocabulary with an
additive value, `"absent"` (`value: null`, `margin: null`, info diagnostic
`measurement_absent`), for a `spice`/`expr` measurement that legitimately has
no value; it never makes its corner `error`. A request that omits the field is
byte-identical, so no `schema_version` bump -- but a consumer that switches
exhaustively on measurement `status` must treat `"absent"` as "no value, not a
failure". `klt pex` `delta[].schematic_status` / `extracted_status` echo it
(issue #3620): `"absent"` on exactly one side makes the row `status: "error"`;
on both sides, `"pass"`. For a schematic-only observation, `delta[].status`
is `"skipped"` unless the schematic measurement errored. See
[`docs/cli/sim.md`](cli/sim.md)'s "Optional measurements".

`measurements[].crossings` (issue #2868) is the third form and the first
whose result is a **series**, not a scalar. It does *not* retype `value`:
`value` stays a number (the count of crossings found), so every consumer that
reads `corners[].measurements[].value` as a number — the rollup, Monte Carlo
statistics, coverage, `limits` grading — is unaffected. The ordered crossing
times ride a new optional `crossings` object on that entry only, present only
when the series was extracted (absent on every other entry and on an errored
one) — the "new optional member, absent when not applicable" rule above.
No `schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s
"Threshold-crossing time series (`measurements[].crossings`)".

`measurements[].windowed` (issue #12534) accepts a first-crossing event
in `from`, `to` or both for a single ngspice transient. A successful
reduction with an event adds `corners[].measurements[].windowed` with
numeric `from` and `to` in seconds. The scalar `value` still feeds limits,
plausibility checks, spec rows and Monte Carlo statistics. Two literal
bounds retain the original card and report shape. A missing event yields
`value: null`, `margin: null` and no resolved window. Its status defaults to
`error`. With `on_unreached: "null"`, a completed solve uses the existing
`not_reached` status, diagnostic, count and skipped-limit coverage.
See [Event bounds](cli/sim.md#event-bounds).

`measurements[].noise.top_n` (issue #5558) follows the same shape for a noise
measurement's largest contributors. `value` stays the scalar the entry would
return without `top_n` (graded, `monte_carlo`-aggregated and `limits`-checked
unchanged); the ranked list rides an additive `contributors` member of the
entry's `noise` object -- `[{name, value, mechanism}, ...]`, largest first --
present only when `top_n` was requested and the list was computed. A
`measurements[].noise.mechanism` entry already carries a `noise` object
(issue #5553); `contributors` joins it, and an entry without `mechanism` gains a
`noise` object holding only `contributors`. No `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md)'s "Largest contributors (`noise.top_n`)".

`measurements[].search` (issue #4121) is a scalar form like `snm`: `value` stays
a number (the midpoint of the converged bisection bracket) and is graded by
`limits`, `monte_carlo` statistics and `klt yield` unchanged. The response
entry gains one optional `search` object (`source` or `param`, `direction`, `iterations`,
`lo`, `hi`, `converged`), present on a converged entry and, with
`converged: false`, on an errored one that ran probes; absent otherwise. A
failure is `status: "error"` with `value: null` and a `code: "measurement"`
diagnostic led by a `[search_*]` token. Additive; no `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md)'s "Bisection / threshold search
(`measurements[].search`)".

`analysis.args` is optional for `analysis.kind: "op"` (and an `analysis_steps[]`
`op` step; issue #5078) and defaults to `""`; every other kind still requires it.
Additive; no `schema_version` bump.

`analysis.kind: "twoport"` (issue #3338) is a new accepted value of the
already-shipped `klt sim` `analysis.kind`, with its own `ports`/`freq` fields.
Every request valid before is unchanged; the *response* gains only an optional
per-corner `twoport` object and an optional `artifacts.twoport_s2p` path,
present only for a two-port request. Issue #3339 adds, inside that `twoport`
object, `stability` (`k`, `delta_abs`, `mu` arrays) and, only when the request
carries `analysis.noise`, a `noise` object (`source_port`, `t0_k`,
`noise_representation`, `nf_db`). Additive; no `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md)'s "Two-port S-parameters".

`measurements[].transfer` (issues #2923, #3088) gains three `metric` tokens —
`phase_margin_min_deg`, `gain_margin_min_db`, `encirclement_count` — that reduce
the AC ratio at **every** crossing. Additive only: the six earlier tokens and
their entries are byte-identical, a margin entry's `transfer` sibling gains
optional `margins` (the full per-crossing report: `phase_margins[]`,
`gain_margins[]`, `band`, `reasons`, `ambiguity[]`) and `verdict`
(`pass`/`fail`/`ambiguous`) members, and an ambiguous AC band grades the entry
(and its corner) with the **existing** `status: "inconclusive"` (exit `4`)
plus a new `severity: "warning"` marker diagnostic `code: "margin_ambiguous"` —
the same one-status-many-reasons shape as `implausible_solution`, so the
`passed + failed + errored + inconclusive == corner_count` invariant holds. No
`schema_version` bump, and `docs/schemas/sim-set-report.schema.json` (the
`--batch-set` aggregate, which only references per-request reports by path) is
unchanged. See [`docs/cli/sim.md`](cli/sim.md)'s "AC return-ratio metrics".

`measurements[].tian` (issue #11163) gains four `metric` tokens:
`unity_crossing_count` (an ordinary scalar; `0` when a valid sweep has no 0 dB
crossing) and the same three all-crossing tokens as `transfer`,
`phase_margin_min_deg`, `gain_margin_min_db` and `encirclement_count`. Additive
only: the earlier tokens and their entries are unchanged. An all-crossing
entry's `tian` member gains optional `margins` and `verdict` members, with the
shapes, grading, `status: "inconclusive"` and `margin_ambiguous` diagnostic
described for `transfer` above. No `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md)'s "Dual-injection stability metrics".

`klt sim --check <report>` (issue #5821) is the reader half of the two netlist fields below: it emits the shared `--check` payload plus additive `diagnosis`/`note` members. Issue #9462 adds, additively, a `checks[]` row `status: "not_recorded"`, a `skipped[]` row `accepted_by`, and a top-level `pdk_stamp` (see "A PDK-root include is accepted on the report's PDK stamp" below).

`klt sim` also gains an additive `environment.netlist_identity` (normalised,
comment/whitespace/path-insensitive netlist-closure hash; `null` plus
`netlist_identity_error` when not computable) and an optional request field
`expect_netlist_identity`: a value differing from the computed identity is
refused before simulating (exit 1, usual error envelope) with both stamps in
the message. No `schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s
"`environment.netlist_identity`".

Corner reports also gain an additive `environment.request_identity` (issue
#11395): `"sha256:<hex>"` of the request as loaded, leaving out `corners`,
`exclude`, `backend`, `remote`, `batch`, `options.require_pdk_match` and each
`measurements[].on_unreached`. [`klt sim-reassess`](cli/sim-reassess.md)
refuses a request with another identity. A corner of a `corners.process`
bundle also gains an additive `corners[].process_sections`, the model sections
its `process` name selected, and `corners[].process_section_lib_sha256`, the
SHA-256 of the library each of those sections was read from, in the same order.
No `schema_version` bump.

`klt sim` corner reports include the caller's job label as
`environment.run_context` (issue #12426) when `$KLT_SIM_RUN_CONTEXT` is set
and nonblank. It must be a flat JSON object with unique keys and at most
4096 characters after trimming whitespace. Values may be strings, finite
numbers, booleans or `null`. Strings such as `"002"` stay intact. Invalid
input returns the usual error envelope (exit 1) before dispatch.
The label is unauthenticated and never affects `request_identity`. Its
`job_id` stays inside `run_context` and cannot populate `corners[].job_id`
or `environment.remote`. Deck-list and command-list reports omit the field.
No `schema_version` bump. See "Which job ran it" in
[`docs/cli/sim.md`](cli/sim.md).

`klt sim` corner reports also gain an additive `environment.max_workers`
(issue #8348): the `local-parallel` pool width after every clamp (`1` on
`local`; off-host, the worker's own report carries it). When the request sets
`options.mem_per_worker_mb`, the report adds `environment.mem_per_worker_mb`
(echoed) and `environment.memory_cap` (`{"workers": int, "available_bytes":
int}`, omitted when the host's memory could not be read). A request without
that option carries neither. Deck-list reports carry the same three fields
under the same rule (issue #8373): the deck path resolves its pool through
the same cap, and a `remote`/`batch` deck job's staged worker request
forwards `options.mem_per_worker_mb` beside `options.max_workers`; an invalid
value is the usual error envelope (exit 1) before any upload. No
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Memory cap".

`klt sim` corner reports also gain an additive `corners[].memory_kill`
(issue #8357): present only on a corner killed by `SIGKILL`
(`engine_killed_by_signal`) whose `engine_killed` diagnostic names a memory
kill on stated evidence. `{"basis": "kernel_oom_counter", "workers": int,
"host_memory_bytes": int | null, "oom_kill_delta": int}` when the host
cgroup's `oom_kill` counter rose during the run, both samples read from the
same counter file (reported); `{"basis":
"declared_footprint_exceeds_host", "workers": int, "host_memory_bytes": int,
"mem_per_worker_mb": number}` when `workers x options.mem_per_worker_mb`
exceeds the host's available memory (inferred, "probable"). On either basis,
the record includes `mem_per_worker_mb` when the request declares
`options.mem_per_worker_mb`. Only the kernel-counter record includes
`oom_kill_delta`. `workers` is the pool width (`environment.max_workers`).
`host_memory_bytes` is the `MemAvailable` (fallback `MemTotal`) the pool was
bound with. `code:
engine_killed` is unchanged; neither basis names a victim unit or an RSS. A
kill that matches no basis carries no `memory_kill`. No `schema_version`
bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Memory-kill classification".

`klt sim` deck-list reports gain the same evidence, additively (issue
#12541). A unit whose engine was ended by a signal klt did not send keeps
`status: "error"`, its negative `exit_code` and its `engine_exit`
diagnostic, and gains an `engine_killed` diagnostic after `engine_exit`
whose message names the signal, the pool width and the host memory. On
`SIGKILL` with a basis, the row gains `units[].memory_kill`, the object
above with the same keys and `basis` values; it is absent on any other
signal, an exit code, a unit timeout and a launch failure.
`units[].peak_rss_bytes` (integer, optional) is the peak resident memory of
the unit's own engine process, reported per unit also when units ran at the
same time and for a killed or timed-out engine. It is present on Linux only,
and only for an engine whose peak is above the peak memory of the `klt`
process that ran it (not of whatever launched `klt`): below that the kernel's
figure for the child is the runner's memory, and the key is absent. The fields are recorded in
`unit.json` and survive `--resume`; a record without them is still accepted.
A `remote` or `batch` report carries them only when the worker's `klt`
includes this change (a runner released at `0.10.18` or earlier reports
none). A deck-list job that ended with exit 4 reports
`environment.remote.exit_reason` when collected, as a corner job does, and a
split run reports one per shard under
`environment.remote.shards[].remote.exit_reason`. Its `units` is
built from the report's `units[]`, each `first_not_passed` entry named by
`id` where a corner entry has `corner_id`. No `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md#deck-kill-evidence).

On `backend: batch`, a request that sets `options.mem_per_worker_mb` also
gains an additive `environment.remote.job_ceiling.instance_memory` object
(issue #8457; the `--dry-run` report carries it under its top-level
`job_ceiling`): the pre-submit assessment of the declared demand --
`options.max_workers` × `mem_per_worker_mb`, pool `1` when `max_workers` is
unset -- against the installed memory of every instance type the fleet's
read-only `admission` preview says a launch would be admitted to request
(2am#9011), looked up with one `aws ec2 describe-instance-types` call. Keys:
`assessed`, `basis` (always `"installed_memory"`), `check` (the request's
`batch.job_ceiling_check`; `split` behaves as `warn`), `mem_per_worker_mb`,
`pool`, `pool_basis` (`"options.max_workers"` or `"default_one"`),
`required_mib`, and -- only when `assessed` is `true` -- `candidates`
(`[{type, memory_mib, fits}]`), `fits` (`"all"` / `"some"` / `"none"`),
`observed_at` and `warning` (absent when every candidate fits); when
`assessed` is `false`, `reason` names the read that could not be made and
the submit proceeded. A demand exceeding *every* candidate is refused
before any S3 write under `"enforce"` with
`error.code: "batch_instance_memory_exceeded"`, and warned under `"warn"`
and `"split"`; a demand fitting only some candidates is warned in every
mode, never refused. Without the option the key is absent and no fleet
read is made. The admitted set is the one at query time. No
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Batch:
pre-submit instance-memory assessment".

`klt sim` also gains an additive `environment.device_multiplier` (issue
#5779): the device-multiplier lint's findings for instances whose vendor
`mult` parameter and SPICE `m=` drive multiplier disagree on a subcircuit
that declares `mult` but never forwards it to drive — a new finding class,
warning-only. Issue #6684 extends the scan from the netlist's own cards to
DUT cards in the scanned `.include` closure. An included fragment inherits the
scope of its include site. The scan covers calls inside parameterized DUTs
and omits included calls between sky130 primitive-library members
(`sky130_fd_pr__` caller and callee). A closure-file finding carries the
additive `file` field (the repo-relative scanned-closure label), while a
finding for the netlist's own card keeps the exact #5779 shape. `findings`
carry the instance, target subcircuit, both raw
values and a note; a `note` (never an error) discloses the netlist's own
instances whose subcircuit text is absent from the scanned include
closure, `unevaluated` lists the netlist's own non-numeric
`m=`/`mult=` values that cannot be compared, and
`not_scanned` discloses closure parts that could not be read — the
`note`/`unevaluated` disclosures are scoped to the netlist's cards so an
included library's parametric internals cannot add noise. The field is
absent when there is nothing to disclose, the exit code and every existing
field are unchanged, and the note recommends retaining both forms because
some models use `mult` to scale Monte Carlo mismatch. No
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Device
multiplier warnings".

`klt sim --job-status` (issue #4291) passes an optional `progress` object
(e.g. `sim_time_s`, `stop_time_s`) through from the fleet's `status.json` when
the runner publishes one. Additive and absent otherwise; the existing fields
and `schema_version` are unchanged. See [`docs/cli/sim.md`](cli/sim.md)'s
"Asynchronous submit, status and cancel".

`klt sim --job-status` and `klt place-and-route --job-status` include
`runner_klt_version` when a terminal job recorded a nonblank, printable
version string in `outputs/runner_identity.json` (issue #12412). The field is
absent for non-terminal jobs, missing or malformed files, and missing, `null`,
blank, unprintable or non-string versions. A failed read also omits the field
and prints a warning to stderr with the bucket name withheld. The status still
exits `0`. Neither the client nor the published image supplies a fallback.
The existing fields and `schema_version` are unchanged.

`klt sim --job-status` returns an optional `submit_token` string (issue
#10745): the `--submit-token` the job was staged with. Additive, and absent for
a job staged without one or whose token could not be read (a stderr warning);
the existing fields and `schema_version` are unchanged. The `--submit-only`
payload and `batch-receipt.json` keep their fields whether or not a token is
given. A single-job `--submit-only` writes `batch-submit-<job-id>.json`
(`schema_version` `1`) before upload with the job id, the request digest and
the start time. The record stays until launch succeeds and the receipt names
that job. A deck list writes its receipt before launch. See
[`docs/cli/sim.md`](cli/sim.md#submit-record).

`klt sim --list-jobs` and `--job-status` carry each job's request identity
(issue #11675): `request_sha256` (the digest of the request file as loaded,
before any flag or preparation step rewrites it; not the digest a
`batch-shards.json` or `--submit-only` payload records, which hashes the request
as dispatched), `unit_count`, `shard_index` and `shard_count`, stored as object metadata on
`job.json` by every `klt sim` staging upload. The `job.json` body, which is
2am's contract, is unchanged. On `--list-jobs` the four fields are additive on
each `jobs[]` group (the untagged group included) and null for a job staged
without them; `identity_error`
(present only when that job's read failed) tells a failed read from a job that
has none, and one job's failure never fails the listing. Given a request,
`--list-jobs` also adds a top-level `request_sha256` and a per-job `own_request`
(`true` / `false` / `null`). On `--job-status` they are additive and absent for
a job without them or when the read failed (a stderr warning), like
`submit_token`. A listed job is one with an instance: a job missing from the
result may be waiting, finished or never launched. `schema_version` is unchanged
on both payloads. See [`docs/cli/sim.md`](cli/sim.md)'s "List jobs on the fleet".

`klt sim <request> --find-completed` (issue #12097) is a read-only lookup with
its own payload (`schema_version` `1`, `lookup` `"find_completed"`): the batch
jobs that already ran the request, matched by a content identity. No match is
exit `0` with `matches: []`; `searched: false` means no identity could be
established and `content_identity.unavailable_reason` says why. Fields are
listed in [`docs/cli/sim.md`](cli/sim.md#finding-completed-jobs-by-their-inputs---find-completed-12097).

A deck-list `klt sim --dry-run --backend batch` report carries an additive
top-level `request_sha256` (issue #12423): the digest a job submitted from that
request file is staged with, the value `--job-status` and `--list-jobs` report
for it. It is a 64-character lowercase hex string and covers the request
document only, not the files it names. A deck-list dry run on another backend
and a corner dry run do not gain the key, no existing member changes type or
meaning, and `schema_version` is unchanged. See
[`docs/cli/sim.md`](cli/sim.md#checking-a-deck-list-request-against-a-known-job---dry-run-12423).

`klt sim --job-status`'s optional `stale` / `stale_seconds` (issue #4616)
account for the job's own budget (issue #9712). A `running` / `executing`
record is stale only once its `updated_at` is older than the later of 900 s
and the job's submitted `timeout_seconds` (`job.json`) plus the fleet
harness's 30 s kill grace; `job.json` is read once, bounded and best-effort,
and only when the 900 s rule would already flag the record. A `job.json`
that is missing, unreadable or malformed, or whose `timeout_seconds` is not a
positive integer, keeps the 900 s rule. `stale_seconds` stays the age of
`updated_at`; no field is added, removed or retyped and `schema_version` is
unchanged. An absent `stale` is not proof that the worker is alive. See
[`docs/cli/sim.md`](cli/sim.md)'s "Asynchronous submit, status and cancel".

`klt sim --job-status` and `klt place-and-route --job-status` add an optional
`running_seconds` number (issue #12458): while `state` is `running`, the wall
time in seconds from the record's `started_at` to the read, rounded to 0.1 s
and measured on the reading host's clock. The runner's own `started_at`,
`updated_at` and `elapsed_seconds` are passed through as written. `updated_at`
is the time of the runner's last write and `elapsed_seconds` the time from
`started_at` to that write; the fleet harness writes at state transitions only,
so during a long job command both stay at the values from just before the
command started while `running_seconds` grows on every read. The field is
absent for every other state (`pending`, `interrupted` and the terminal ones,
whose `elapsed_seconds` is the job's duration and does not change between
reads) and when `started_at` is missing, later than the read or not a full
timestamp (date, time to the second and, if it names a zone, `Z` or a valid UTC
offset; a bare date is not read as midnight): no negative or substitute
duration is reported and the read still exits `0`. Three readings stay
distinct. `running_seconds` is wall time. `updated_at`, `elapsed_seconds` and
`stale` / `stale_seconds` describe the runner's last update. Only `progress`,
when the runner publishes one, is evidence that the job is advancing;
`unit_count` is the staged total and no finished-unit count is published.
`running_seconds` is therefore not a liveness signal: it advances the same for
a job whose instance was lost. It costs no extra read; no existing field is
removed or retyped and `schema_version` is unchanged. See
[`docs/cli/sim.md`](cli/sim.md)'s "Asynchronous submit, status and cancel".

`klt sim` on a **sharded** `batch` run (issue #5522) adds two top-level
roll-ups to `environment.remote` beside the existing `fleet[]` array:
`job_ids` (every non-`null` shard's `job_id`, in shard order) and a worst-of
`runner_compatibility` (`mismatch` > `unknown` > `match`, so a lost or
unknown shard never reads as clean). Since issue #12524 an `instance_time`
sum sits beside them (below, "Batch instance time and estimated cost"). Each `fleet[]` member is typed
`object | null`: `null` is the slot of a shard that returned no remote block
(lost mid-run, or submitted but never launched), at its own index -- the
array is positional (index *i* is shard *i*, in the shard map's order), so a
client iterating it must skip the `null` slots and take identity and skew
from the roll-ups above. Additive, and narrower than the
opt-in-flag rule above: they appear only where `fleet[]` already does, so an
unsplit single-job report is byte-identical, the `fleet[]` entries are
unchanged, and the SSH `remote` backend gets neither. No `schema_version`
bump. The motivation is a reader, not a writer: splitting moved job identity
and the runner-skew check inside `fleet[]`, where a consumer written against
the single-job shape read `None` rather than failing -- and `None` is
indistinguishable from `"match"` in the obvious skew check. See
[`docs/cli/sim.md`](cli/sim.md)'s "Fleet sharding".

**The job records of either shape (issue #11403).** An unsplit `batch`
report's `environment.remote` *is* the job record; a split report's is a
run-level object whose records are its `fleet[]` entries. A consumer that
verifies a report enumerates them by one rule: `fleet` where it is a list
(`null` slots kept, positionally; a non-object member reads as `null`), else the block itself where it carries a
non-empty string `job_id`, else no records. Zero records, a `null` slot, or a
record without `netlist_closure_verified_by` each mean *not verified*, never
*passed*. The key vouches for the staged inputs only, not for an include the
executing host read for itself. Documentation only: no key is added, removed or retyped, and no
`schema_version` moves. See
[`docs/cli/sim.md`](cli/sim.md#batch-job-records), "Reading the job records".

A deck-list `batch` report, and a deck-list `--submit-only` payload, gain an
optional top-level `diagnostics[]` (issue #9032) carrying the same entry a
corner report does under that key: present only when the client lifted one,
so a deck report with nothing to lift is unchanged. Today the entry is
`batch_runner_request_feature_predated` — the fleet runner predating a
registry feature the list uses — with `source: "manifest"` (known before
launch, under `batch.runner_version_check: "warn"`) or `source: "runner"`
(read from the job's identity file). Deck-list batch jobs also carry the
runner-side feature gate in their job command, so under the default
`runner_version_check` a runner that predates a feature is refused with
`batch_runner_feature_unsupported` before `klt sim` runs, instead of running
the list and reporting the gap afterwards. Per-unit `units[].diagnostics[]`
are unchanged, no existing member changes type or meaning, and there is no
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Request-feature
capability check".

The same optional top-level `diagnostics[]` (issue #9040) appears on the other
documents a submit path returns before it polls: a corner `--submit-only`
payload (the single-job payload and the sharded `hosts > 1` payload alike) and
a deck-list `--dry-run --backend batch` report. Each carries the pre-launch
`batch_runner_request_feature_predated` entry with `source: "manifest"` — the
entry a corner `--dry-run` report already carries — and only when there is
one: with nothing to report neither document gains the key, so a submit or a
dry run without a finding is byte-for-byte what it was. Under
`batch.runner_version_check: "enforce"` both refuse the request instead, as
before. No existing member changes type or meaning, and neither `klt sim`'s
`schema_version` nor the submit-only payload's (`1`) moves.

A minimum `engine_version` pin (`">=MAJOR"` / `">=MAJOR.MINOR"`, issue #11215)
adds a second pre-launch warning to the same optional `diagnostics[]`, on every
one of those documents and on a collected corner or deck-list report alike
(issue #11264): `batch_runner_lacks_engine_version_minimum` when a published
candidate image runs a released `klt` known to predate the form (below
`0.10.14`, the first supporting release),
`batch_runner_engine_version_minimum_unverified` when support cannot be
verified (no published identity, an unreadable version or a development
build). Both are `severity: "warning"`, are emitted under either
`runner_version_check`, carry `engine_version` (the pin), `first_supporting_release`
(`"0.10.14"`), `images[]` (each old or unknown
candidate with its `support`), `runner_klt_version`, `client_klt_version` and
`source: "manifest"`, and never refuse: the entry is lifted out of
`environment.remote.engine_minimum_diagnostic`, as the feature entry is out of
`request_feature_diagnostic`. Exact pins and unpinned requests add nothing.
The matching stderr line precedes the first S3 write, except under
`--format json`, where it is deferred like any warning until the report is
written; use `--dry-run` to read the finding before launching a job.

`measurements[].on_unreached` (issue #3108) is the same shape: an optional
request field (`"error"` default, `"null"` opt-in) whose default reproduces
today's response byte-for-byte. Opting in adds a new measurement `status`
member, `"not_reached"` (with `value: null`), an `info` diagnostic
`measurement_not_reached`, and a top-level `not_reached` count present only
for a request that declared the field. The same opt-in on a step-scoped
`analysis_steps[].measurements[].spice` card (issue #7072) reports the
identical members under the qualified `<step>.<name>` result, which also
carries its `step` provenance field. Consumers that switch on measurement
`status` already must tolerate unknown members per the rule above. No
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "Unreached
`.meas` targets (`measurements[].on_unreached`)".

`measurements[].on_absent` (issue #11903) is the same shape once more: an
optional request field on a measurement that declares `optional: true`
(`"absent"` default, `"inconclusive"` opt-in) whose default reproduces the
response byte-for-byte. The per-corner measurement still has
`status: "absent"`, `value: null`, and an `info` `measurement_absent`
diagnostic. The corner uses the existing `"inconclusive"` grade with a new
`warning` marker diagnostic, `measurement_unevaluated`. The measurement's
rollup echoes `on_absent: "inconclusive"` for shard merges and grades
`"inconclusive"` if the measurement was absent at a corner, subject to error
precedence. Sibling values stay eligible for rollups and reductions when the
opt-in is the sole cause of the corner grade. This is additive under the
existing `schema_version`. See [`docs/cli/sim.md`](cli/sim.md)'s "Absence
that must not read as a pass".

`stimulus` (issue #2977) is a new optional **request** block (declarative
timed edges, expanded by `klt sim` into PWL sources) with two new optional
**response** members under `environment`: `environment.stimulus` (the schedule
as applied, present only when the request declared `stimulus`) and
`environment.backend` (`{resolved, source, requested}`, present on every
corner-sweep report). Every pre-existing request is unchanged and no existing
response member changes type or meaning, so there is no `schema_version` bump.
An older `klt` or fleet runner that predates the key ignores it rather than
rejecting it; see [`docs/cli/sim.md`](cli/sim.md)'s "Declarative timed
stimulus (`stimulus`)" for the compatibility caveat.

This caveat is narrow: it covers a field's *value set* growing (a new enum
member appearing), not what an existing, unchanged-type field's value
*means*. Redefining the semantics of an already-shipped field — e.g. `klt
precheck`'s `layer_whitelist[].shapes` moving from "summed once per cell
definition" to "weighted by placement multiplicity across the full cell
hierarchy" (issue #452) — is a breaking change and does earn a
`schema_version` bump on that command, even though the field's name and
JSON type (`integer`) never changed. See `docs/cli/precheck.md` for that
concrete precedent.

On `sg13cmos5l`, the `sg13_moscap_n` and `sg13_moscap_p` device classes
have `params` keys `w_um` and `l_um` (gate bounding-box height and width).
Their `nets` keys are `g` and `sub` or `g` and `nw`, respectively. The PDK
subcircuit supplies capacitance. `klt deck devices` lists both under
`kind: "mos_capacitor"` and reports the required `marker_text`.

**A new `devices[].class` bringing its own, disjoint `params`/`nets` key set
is likewise additive, not a breaking change** — `klt extract`'s
`devices[].params`/`.nets` shape is already documented as varying *by device
class* (MOS: `w_um`/`l_um`/...; MiM capacitor: `c_f`/`area_um2`/
`perimeter_um`; drawn resistor: `w_um`/`l_um`/`r_ohm`; see
`docs/cli/extract.md`'s `devices[]` schema table), so a new class simply
adding its own key combination to that per-class map earns no
`schema_version` bump. The concrete precedent: issue #1466's MoM capacitor
devices (`cap_cmomi`/`cap_cmomf`) report only `w_um`/`l_um` (for
`cap_cmomi`, recognition-marker extents rather than the PCell's `w`/`l`,
issue #11789 — see `docs/cli/extract.md`) — deliberately
**no** `c_f`/`area_um2`/`perimeter_um` at all, since the real device's
capacitance comes from its SPICE/Verilog-A model, not from LVS geometry —
the same "some device classes simply have fewer of the common
param/net keys than others" precedent bipolar devices (empty `params`) and
MOS devices (no `r_ohm`/`c_f`) already established, extended to a
capacitor-shaped device with no computed value at all. See
`docs/cli/extract.md`'s "MoM capacitor devices" section for the full
derivation.

**And a new `params` key on an *existing* `devices[].class` is additive by
the same reasoning**, provided it is a *new measurement* rather than a
redefinition of an existing key: `devices[].params` is already a per-class
key map that a consumer must read by name, so an unaware one that reads
`w_um` keeps reading exactly the `w_um` it always did. The concrete
precedent: issue #2435 adding `mmin`/`mmax` — the inclusive 1-based
metal-index range a MoM capacitor's fingers are drawn on — to the
`cap_cmomi`/`cap_cmomf` classes that had carried only `w_um`/`l_um` since
#1466. No existing key changed name, type, or meaning; the new pair is
measured from drawn geometry that was simply not read before, so **no
`schema_version` bump**. The same limit as above applies: had #2435 instead
*redefined* what an already-shipped key measures, that would have been
breaking regardless of the key's name and type staying put. Recorded in
`CHANGELOG.md` and documented in `docs/cli/extract.md`'s "MoM capacitor
devices" section, as every additive change is.

**A runset report's `devices[].params` carries every parameter its class
defines** (issue #11061). Under `--engine klayout-runset` a device class is
the PDK runset's own, and it may define a parameter no curated deck names — a
FinFET deck's finger count `NF`, beside the `NFIN` the built-in tables know.
`devices[].params` reports every such parameter under its lowercased KLayout
name, the value unscaled and unrounded, and never lets an added name overwrite
an existing key; a junction parameter on a class that defines `NFIN` is kept
when measured and omitted at zero. Additive by the reasoning above: a new key
on an existing class, measured rather than redefined, and present only under
that engine, so a curated-deck report is byte-identical to before. **No
`schema_version` bump.** `netlist_normalized_sha256` covers `devices[].params`,
so a runset report that gains keys has a new digest and a pin on the old one
must be re-made. Recorded in
`changelog.d/11061-extract-runset-class-params.md` and documented in
`docs/cli/extract.md`'s "Engine" section.

**A new optional *top-level* device member is additive too.** Issue #2445
added `devices[].feed` (`"none"`/`"same"`/`"double"`) to `cap_cmomi` devices
whose PCell feed variant was measured. It is a string, and `params` is an
object of numbers, so it sits beside `params` rather than inside it; it is
absent (not `null`) when unmeasured and always absent on `cap_cmomf`. No
existing member changed, so **no `schema_version` bump**. See
`docs/cli/extract.md`'s "MoM capacitor devices" section.

**A whole new *engine*, whose report adds fields and removes none, is
additive.** Issue #5481 added `klt extract --engine klayout-runset`, which
runs a PDK's own KLayout LVS runset instead of a curated `--deck`. Its report
carries a top-level `engine`, `deck_file` and `deck_vars`, plus
`provenance.runset` (the same block `klt lvs` already emits); `deck`,
`parasitics` and `pdk` are `null` because no curated deck, parasitics pass or
PDK resolution ran. Every field the default engine documents keeps its
meaning, and a **default-engine report is byte-identical** to one produced
before the flag existed — it does not even carry `engine`. So **no
`schema_version` bump**. A consumer that wants to tell the two apart reads
`engine`, whose absence means the curated engine.
See `docs/cli/extract.md`'s "Engine" section.

**An opt-in echo field, absent when its flag is, is additive.** Issue #5513
added `klt extract --engine klayout-runset --device-param`, which carries a
device class's measured parameters onto its `X` call. When the flag is given
the report carries a top-level `device_params`
(`{class: {PARAM: {"name", "suffix"}}}`, sorted), next to `device_models`; when
it is not, the key is **absent** rather than `null`, so a report without the
flag is byte-identical to one produced before it existed. `warnings[]`'s
per-class dropped-parameter entries then name only what is *still* not
carried. Every existing field keeps its meaning, so **no `schema_version` bump**.
See `docs/cli/extract.md`'s "Carrying measured parameters".

**A diagnostic field present only when it has a finding is additive the
same way.** Issue #9407 added `klt extract --parasitics`'s
`parasitics.leg_resistance_spread`, which records every lumped-star net
whose same-model/W/L, same-role leg terminals differ by more than 1.5x. It
is gated on the layout rather than on a flag, but the contract is the same
"absent rather than `null`" one: a run with nothing to flag carries neither
the key nor its `warnings[]` entry, and is byte-identical to a report
produced before the check existed. No leg value, weight, total or other
documented field changes, so **no `schema_version` bump**. A consumer must
treat the key as optional. See `docs/cli/extract.md`'s "Leg-resistance
spread across matched devices".

**A new per-net integrity finding and its summary counter are additive; the
leg-value change they accompany is disclosed by the revision field.** Issue
#9918 added `poly_dominance` to every `klt extract --parasitics`
`parasitics.nets[].integrity` block (a status object in the `open` /
`capacitance` manner: `status` (`flagged`, `expected`, `pass` or
`not_applicable`), `cause`, `poly_resistance_ohm`, `metal_resistance_ohm`,
`poly_dead_end_ohm`, `gate_terminal_count`, `non_gate_terminal_count`,
`non_gate_terminals` -- a census of the legs the net emits, so a terminal
left on the hub by `drop-r` / `drop-r-body` is in neither count --
`details_truncated`, `reason`) and `poly_dominant_nets` to the
`parasitics.integrity` summary — and, through `klt pex`'s verbatim
propagation, to `extraction.parasitic_integrity` and its summed multi-top
form. No field was removed, renamed or retyped, so **no `schema_version`
bump**; a consumer must treat the counter as optional on reports written
before the change (`klt pex`'s multi-top sum emits it only when a leg's
report carries it). For a mixed net, a `null` `poly_dead_end_ohm` means no
measurement was available. Zero means the analysis found no removable
dead-end poly. The same change moves the dead-end part of a lumped
star's poly term onto its MOS gate legs, which alters the leg values in
`parasitics.nets[].terminals[]` (`resistance_ohm`) — not a net's
`resistance_ohm`, `by_layer[]` or any capacitance — on a net that mixes gate
and non-gate terminals, and that is what `parasitics.model_revision` `4`
discloses, per "a change to extracted *values* is disclosed by a revision
field" below. See `docs/cli/extract.md`'s "The model: a star topology" and
"Parasitic network integrity" sections.

**An identity key added to an already-shipped per-entry list is additive;
the value change it exists to disambiguate is disclosed by the revision
field.** Issue #9516 added `net_id` to every `klt extract --parasitics`
`parasitics.nets[].coupled[]` entry: the counterpart's own
`parasitics.nets[].net_id`, which tells two same-labelled islands apart
where `net` alone names both. No field was removed, renamed or retyped, so
**no `schema_version` bump**. The key is absent only from reports written
before the change. The same change moved the
overlap between two same-labelled nets from ground capacitance to a real
coupling capacitor, which alters extracted values on such layouts, and that
is what `parasitics.model_revision` (now `4`) discloses, per "a change to
extracted *values* is disclosed by a revision field" below; a layout without
a repeated label reports the same values as before. See
`docs/cli/extract.md`'s "Vertical-overlap coupling capacitance" section.

**A new terminal key on one device class's `nets` map is additive by the
same per-class reasoning.** Issue #2862 added an `"s"` (substrate) key to
`devices[].nets` for a bipolar device class of a deck entry that declares
the optional four-terminal `substrate` layer — absent (not `null`) on every
three-terminal entry, i.e. every deck shipped today, whose `nets` maps are
byte-identical to before. No existing key changed, so **no
`schema_version` bump**. See `docs/cli/extract.md`'s "Bipolar (BJT) device
recognition" section.

**A conditional hierarchy census is additive.** In a curated FinFET
extraction, a selected circuit with subcircuit instances gains three top-level
fields. `device_count_scope` is `"selected_circuit"`, `instantiated_device_counts`
counts each device class across the instantiated hierarchy, and
`instantiated_device_count` gives their sum. For example, a top cell with two
wrapper instances, each containing two one-NMOS leaves, reports
`{"nmos_rvt": 4}` and a total of 4. Flat selected circuits omit all three
fields. The existing `device_count`, `device_counts`, `devices[]` and
`metrics.extract__device__count` still describe devices directly in the
selected circuit. The extract report retains `schema_version` 4.
[Extraction report](cli/extract.md).

**A new opt-in flag adding `null`-by-default fields to an already-shipped
per-entry shape is likewise additive** — the field exists on every entry
regardless of whether the flag was given, but only carries a real value when
the caller asked for the extra computation, so an unaware consumer never
sees a member appear or disappear. The concrete precedent: issue #1704's
`klt extract --parasitics-top-cell-only`, which adds
`resistance_ohm_top_cell`/`capacitance_ff_top_cell` to every
`parasitics.nets[]` entry — `null` unless the flag is given, a computed
number when it is. See `docs/cli/extract.md`'s "Top-cell-only hierarchy
split" section for the full derivation.

**So is a `null`-by-default key on the `parasitics` block.** Issue #11794 adds
`parasitics.mom_capacitor_metal` (`treatment`, `device_counts`, `nets`), `null`
unless a recognised MoM capacitor touches a measured net or the exclusion was
requested; `klt extract
--parasitics-exclude-mom-cap-metal` changes R/C values only when asked for, so
`parasitics.model_revision` is unchanged. See `docs/cli/extract.md`'s "MoM
capacitor metal under `--parasitics`" section.

**Report-only derived fields are additive too.** Issue #9674's `klt extract
--parasitics-delay DEVICE.TERMINAL` adds `delay_ps`, `delay_model` and
`delay_driver` to each `parasitics.nets[]` entry, `delay_ps` to each of its
`terminals[]`, and a `parasitics.delay` object plus a `parasitics.model.delay`
entry — all absent without the flag. Independently, `parasitics.set_statistics`
appears whenever `--parasitics-net-pattern` selects more than one net. No
existing field changes and `schema_version` is not bumped; the delay is a
first-order Elmore **estimate** (`parasitics.delay.estimate: true`), not a field
solve. See `docs/cli/extract.md`'s "Driver-to-sink delay and matched-set
statistics" section.

**An opt-in flag may also add a whole new object key to an already-shipped
per-entry shape, absent unless asked for.** Issue #2982's `klt extract
--resistance-graph` adds `resistance_graph` (`status`, `terminals`,
`pair_resistance_ohm`, `legacy_resistance_ohm`, `nodes`, `edges`,
`diagnostics`, and the additive scalar-selection provenance
`selected_resistance_ohm`, `resistance_source`, `resistance_source_reason`;
issue #2983; the additive `terminal_details[]`, `pair_sheet_resistance_ohm`,
`pair_cut_resistance_ohm` and `selected_resistance_split_ohm` of issue
#11573, and `parasitics.model.resistor_terminal` when a drawn-resistor
terminal sits at a contacted end, identifying whether the extracted device
correction was applied or deferred) to each `parasitics.nets[]` entry. Without the flag the key does
not exist and the output is byte-identical to before; with it, every existing
field (`resistance_ohm`, `terminals[]`, `by_layer`, the ladder) keeps its
meaning and value. A consumer must treat the key as optional. No field is
removed, renamed or retyped, so **no `schema_version` bump**. See
`docs/cli/extract.md`'s "Terminal-aware resistance graph" section.
Issue #5747 likewise adds `fallback_reason` (`string | null`) to each
`extraction.resistance_graph.nets[]` entry of `klt pex --resistance-graph`:
`null` when `resistance_source` is `graph`, otherwise the reason the legacy
scalar was kept (the first diagnostic `code` of an `unsupported` graph, else
`resistance_source_reason`). `terminal_mismatch` covers a two-port scalar
candidate whose ports have the same owner or conflicting ownership. It also
covers a grouped graph that cannot represent an external pin. The
field is opt-in and the `schema_version` stays the same.
Issue #12535 adds the `resistance_source_reason` (and so `fallback_reason`)
value `shared_diffusion_region` for a solved two-port graph where several
MOS card terminals share a diffusion region at one or both ports. No
scalar is selected. With `--resistance-network` the net can still be reduced
(`network.written` `reduced`). Card terminals on one shared region are no
longer conflicting owners. For a port with several owners, `terminal_mismatch`
and `conflicting_owners` (below) now mean that its card terminals do not share
one region: they reach it through different diffusion polygons, or they do
not claim the same contacts. Additive; no `schema_version` bump.
Issue #6964 likewise adds `caps` (`{max_terminals, max_cells, max_nodes,
max_edges}`, integers) to `extraction.resistance_graph` of `klt pex
--resistance-graph`: present only when a `--resistance-graph-max-*` flag was
given, holding all four effective caps (the builder's default for any flag
omitted), and absent otherwise -- so an existing graph-enabled envelope is
unchanged. `klt extract` adds no field for the caps: its per-net
`graph_too_large` diagnostic names the cap that was exceeded and the value
applied. No `schema_version` bump.
Issue #10135 likewise adds `diagnostics` to each
`extraction.resistance_graph.nets[]` entry of `klt pex --resistance-graph`:
`klt extract`'s per-net `resistance_graph.diagnostics` verbatim
(`[{code, message, detail}]`, `[]` for a graph that produced none), so a
consumer reads which cap a `graph_too_large` net hit and, for the terminal
cap, how many ports the net has before and after card-terminal ownership
grouping (`detail.raw_terminals`, `detail.adjusted_terminals` -- the latter
`null` when ownership or connectivity cannot be verified). Both counts appear
on the terminal-cap diagnostic when an extracted card terminal claims at least
one contact or face. The contacts on a diffusion region that abutting fingers
share count once in `adjusted_terminals` (issue #12535). `fallback_reason`
and `network`
keep their fields and meaning. Present only with the graph flag; no
`schema_version` bump.
Issue #11991 adds to that terminal-cap diagnostic's `detail`, in `klt extract`
and in the `klt pex` copy, `adjusted_terminals_reason` (string:
`conflicting_owners`, `build_limit` or `unsupported_geometry`; present exactly
when `adjusted_terminals` is `null`) and `adjusted_terminals_limits` (array of
`max_cells`, `max_nodes`, `max_edges`; present only with `build_limit`). A
grouped count over the cap is now reported however far over it is, where it was
often `null` before. Additive; no `schema_version` bump.
Issue #10682 adds the diagnostic code `spreading_mesh_reduced` to
`resistance_graph.diagnostics` and to its `klt pex` copy. It appears on a net
whose `status` is `ok` when the mesh around small contacts was coarsened or not
graded to stay within a limit, so its resistances may read high. Its `detail` is
`{coarsened_polygons, ungraded_polygons, scale, limits, max_added_cells}`. It is
never a `fallback_reason`. No `schema_version` bump. Issue #10694 grades the
mesh in the same way, under the same diagnostic and limits, where a narrow wire
opens into wide metal with no contact at the junction. In `--resistance-network`
mode, grading can bring a point-attached label's pair resistance within 30 %
of both probe bounds. If the split passes, the emitted `.SUBCKT` has separate
ports, any declared tie between them is replaced by the extracted resistance,
and `network.pin_labels` reports `separate_pins: true`, a `null` reason and the
individual `pins`.
Issue #11175 adds the diagnostic code `graph_time_budget_exceeded`, which is
also a `klt pex` `fallback_reason`, for a net that ran past
`--resistance-graph-max-net-seconds`. Its `detail` is `{max_net_seconds}`
(number); the net's `status` is `unsupported`, `terminals` and
`pair_resistance_ohm` are empty and `nodes` / `edges` are `0`. The budget is
also echoed as `extraction.resistance_graph.caps.max_net_seconds` (beside the
four caps), only when given. Which nets run out can vary between hosts. Output
without the flag is unchanged. No `schema_version` bump.

**A flag-gated result block is additive.** Issue #12011 added `on_resistance`
to the `klt extract` report, present only when `--on-resistance-*` (or the
`on_resistance_*` request fields) is given; without them the key is absent, not
`null`, and the report is unchanged. Inside the block every key is present in
both states: `status` (`ok` or `unsupported`), `current_a`, `resistance_ohm`,
`voltage_v`, `contributions_ohm` (`{channels, conductors, cuts}`), `ports`,
`model`, `channels`, `open_channels`, `conductors`, `cuts`,
`unresolved_loads`, `balance`, `network` and `diagnostics`. When `status` is
`unsupported` the numeric and object results are `null`, the result lists are
empty and `diagnostics` (`{code, message, detail}`) says why; the command still
exits 0. Units are Ω, A, V, µm and, for current density, A/µm of conductor
width. No `schema_version` bump. See `docs/cli/extract.md`'s "Switch
on-resistance between two ports".

**A *derived* per-entry identity field, present on every entry and
`null` when not derivable, is additive the same way — flag-gated or not.**
`klt extract` now annotates every `nets[]` entry with `structural_id`
(issue #5735): the net's numbering-independent `$anon<...>` structural
handle, the same identity `netlist_normalized_sha256` (issue #3407) and
`--check --rerun` already derive to canonicalize anonymous `\$N` spellings,
now emitted per net so a testbench probing an unlabeled internal node can
address it across re-extractions. It is `null` exactly when no identity is
derivable — a named net (its `name` is the label a consumer already joins
on; where names collide across internally-repeated sub-cells no unique
per-net identity would be sound, so none is minted) or an anonymous net
with zero device terminals — so no consumer ever sees the member appear or
disappear; its stability bound is exactly #3407's (equal across builds that
only renumber anonymous nets, not a promise that device instance names are
stable). Two constraints made this land without invalidating any committed
evidence: `--check --rerun`'s canonicalization strips the field alongside
`net_id` — not because it is unstable (it is *content* class, a
deterministic function of the same numbering-normalized connectivity) but
because a report committed before the field existed lacks the key and must
not diff against a fresh one on it — which also keeps
`netlist_normalized_sha256` byte-identical across the field's introduction.
No `schema_version` bump; recorded in `CHANGELOG.md` and documented in
`docs/cli/extract.md`'s `nets[]` schema table and "Anonymous net numbering"
section.

**A new *qualifier* field next to an existing numeric field is additive — and
is strictly preferable to retyping that field to `number | null`.** When an
engine reports a sentinel instead of a measurement, the honest fix looks like
two options: replace the sentinel with `null` (breaking — a retype, earning a
`schema_version` bump), or add a sibling field that says what the number is.
The second is additive: the numeric field keeps its documented type and value
for every existing consumer, and a consumer that wants the distinction keys on
the new field instead of on a magic value. The concrete precedent: issue
#1865's `timing_status` (`"constrained"` | `"unconstrained"` | `null`) on `klt
place-and-route` and `klt sta` — OpenSTA reports the worst slack of a design
with no constrained startpoint/endpoint as `1e+39`, a *positive* number that a
naive `worst_slack_ns >= 0` gate reads as "timing closed" on a design that was
never timed. `worst_slack_ns` still reports `1e+39` verbatim; `timing_status`
reports `"unconstrained"` alongside it, and neither command's
`schema_version` moved. See `docs/cli/place-and-route.md`'s "I/O timing
constraints ... and `timing_status`" section for the full derivation.
`klt place-and-route` also reports the pins behind `antenna_violation_count`
(issue #11119; additive, no `schema_version` bump): `antenna_violations` (at
most 100 of `{net, instance, pin, layer, check, ratio, limit}`, worst first),
`antenna_violation_entry_count` (the untruncated total) and
`antenna_report_path`. `antenna_violations` is `[]` only for a route known to
be clean; an unparsed report is `null`. See `docs/cli/place-and-route.md`'s
"Which pins violate" section.

`klt place-and-route --eco` reports the same four fields under
`eco.antenna_checks.before` (the unedited input) and `.after` (the repaired
design), plus `eco.antenna_checks.new_violating_nets`,
`fixed_violating_nets` and `persisting_violating_nets` (issue #11829;
additive, no `schema_version` bump). The three lists are `null` unless both
sides' violations are known. Antenna violations do not change `status`.

`clock_mode` (`"ideal"` | `"propagated"`) follows the same pattern on both
commands: `klt sta` has carried it since issue #2739, and `klt
place-and-route` reports it at top level, on every `stages[]` entry and in
`spef_sta` since issue #10681. The slack fields kept their type there, but
their values moved for any run that builds a clock tree, because the sessions
after `cts` now time propagated clocks, and (issue #10707) for any run that
declares a generated clock, whose source flop's CLK->Q delay an ideal clock
leaves out whether or not a tree was built.

`klt gen res_array` additionally reports `drc_hints.length_snap` (issue #4666;
additive, absent unless a poly-body `length_um` was changed): `{requested_um,
realised_um, grid_um, resistance_delta_pct, reasons}`, where `reasons` is a
subset of `snapped_to_grid` / `lengthened_to_floor` (the latter only with
`params.short_length="lengthen"`). `realised_um` is the length actually drawn,
for comparing against the schematic/netlist `L`; `resistance_delta_pct` is
`(realised / requested - 1) * 100`. `params.snap=false` omits it and keeps the
#4203 warnings. No `schema_version` bump. Its dbu-level sibling
`drc_hints.length_drawn` (issue #9066; additive, absent unless the
`length_um` handed to the drawer is not a whole multiple of the layout dbu)
states the body length each unit then draws -- `{requested_um, drawn_um,
grid_um}`, plus `requested_total_um`/`drawn_total_um` with `series: true`, and
`drawn_units_um` in place of `drawn_um` when units in different columns draw
different lengths; see `docs/cli/gen.md`. No `schema_version` bump.

**Disambiguating an overloaded numeric field follows the same rule — add the
sibling, never retype or redefine the original.** `klt gen`'s
`drc_hints.min_spacing_um` carries two different quantities depending on the
generator: a genuine keep-out clearance (`guard_ring`'s enclosure,
`mos_array`'s same-layer margin) for most, but for a generator taking an
inter-unit `spacing_um` (`cap_array`, `res_array`) the *intra-array pitch
actually drawn* — a number the caller chooses and may widen far past any rule.
A consumer reading it as a keep-out radius (`klt gen-compose`'s
`"explicit"`-placement clearance advisory did) is wrong on the second kind.
Issue #2638 resolved that by adding `drc_hints.foreign_clearance_um` on those
two generators only: `min_spacing_um` keeps its documented meaning, type, and
value everywhere, and a consumer that needs a clearance reads the new field
when present and falls back to `min_spacing_um` when absent — which is exactly
what every pre-#2638 report, every hand-written one, and every generator that
never grew the field continues to get. Paired with it, `klt gen-compose` gained
an optional request field (`blocks[].abuts`, a list of block ids a placement is
intentionally flush with or inside) and echoes it back as `blocks[].abuts`:
additive on both sides under the request-field rule above — a request valid
before is still valid and still means what it meant. Neither command's
`schema_version` moved. See `docs/cli/gen-compose.md`'s "Which hint the
advisory reads, and the two legitimate violations (#2638)".

**A change to extracted *values* is disclosed by a revision field, not a
`schema_version` bump.** `klt extract --parasitics` reports an integer
`parasitics.model_revision` (issue #2957), bumped whenever the R or C model
changes the values extracted from identical input. It is additive;
`schema_version` is unchanged. See `docs/cli/extract.md`'s `parasitics` field
table.

**An opt-in flag that changes reported *values* adds its disclosure fields,
never retypes the old ones.** `klt extract --rename-declared-pins` (issue
#2854) renames surviving promoted pin nets to their declared names, which
changes what `nets[].name`/`devices[].nets[...]`/the written `.SUBCKT`
report for those nets — but only when the flag is given, and without
touching any field's name, type, or meaning. The disclosure is additive on
three surfaces at once: a `warnings[]` entry per aggregate (renames) and
per finding (the `declared_pin_short`/`declared_pin_rename_collision`
cases), the `null`-unless-given `pin_renames` block, and the
always-present boolean `rename_declared_pins` echo (so `--check --rerun`
can replay the rename from it plus the `pin_renames.declared_pins`/
`pin_renames.def_pins` echoes of the two original declared sets). `klt pex`
echoes the passthrough as `extraction.rename_declared_pins` (`false` when
the flag was not given), and `klt lvs` gained the optional request field
`layout.rename_declared_pins` plus one new `mismatches[].category` value
(`pin.declared_short`) — each additive under the rules above, no
`schema_version` bump on any of the three commands. See
`docs/cli/extract.md`'s "Renaming promoted pins to their declared name"
section.

**A new field *next to* a string-list field is how a list's element type
changes without breaking it.** Issue #3092: `klt deck rules`' per-rule
`layers` stays `list[str]` (deck name, or the raw `"L/D"` string when unnamed);
the stream layer/datatype behind each entry arrives as a new parallel
`layer_refs` list, plus top-level `layer_table`, `ambiguous_names` and
`unresolved`. `klt layers` gained an opt-in `--deck` that fills `name` and adds
a `deck: {name, content_hash}` block; without it the output is byte-identical.
No `schema_version` bump on either command. See `docs/cli/deck.md` and
`docs/cli/layers.md`.

Issue #3815 likewise adds, with no `schema_version` bump, `klt drc`'s
`coverage.marker_blind_layers_in_stream` and `klt deck rules`' top-level
`marker_blind_layers`. These list area-marker pairs with incomplete rule
coverage. Sky130's core marker `areaid.ce` (`81/2`) limits `mcon.width.1`
to ordinary non-ring contacts outside the core. Other core rules are unmodeled.
See `docs/cli/drc.md` and `docs/cli/deck.md`.

Issue #10385 adds five sky130 latch-up and ESD area markers (`81/6`, `81/7`,
`81/8`, `81/14`, `81/19`) to `layer_table` and `marker_blind_layers`. No
curated rule reads these five layers.
`unmodeled_rules` and the `esd_nwell_tap_enclosure` note list the published
`hvntm.7`. Two further `coverage.unmodeled_notes` entries have empty `rules`
arrays and the optional string fields `disposition` and `reason`, plus string
arrays `missing` and `markers`. `klt tap-distance` adds the top-level string
`max_distance_scope`. Its value `"all_subject_geometry"` means one limit for
the subject remaining after the optional `region_um` clip and `island`
restriction. This configured scope also appears on `unsupported` runs.
These additions keep the current `schema_version`. See `docs/cli/drc.md` and
`docs/cli/tap-distance.md`.

Issue #12510 likewise adds, with no `schema_version` bump, four fields to
`klt tap-distance`. Top-level `tap_connect_to` is the `stackup` role the net
filter connects the taps to and `tap_connect_to_source` is `"option"`,
`"net_spec"` or `"default"`. Both are `null` when the filter does not run,
including when `--net-spec` is supplied without `--tap-net`. Each `islands[]`
entry gains the integer `unfiltered_tap_count` (taps before the net filter)
and `role_touching_tap_count` (how many touch that role, or `null` without
a net filter). When the filter removes every tap drawn in an island, the
`no_tap` description keeps `island <n> has no qualifying tap` and appends
the reason. `status`, `reason`, rule ids and exit codes are unchanged.
See `docs/cli/tap-distance.md`.

Issue #8218 likewise adds, with no `schema_version` bump, an optional `top`
key to `klt drc`'s `negative_control` block (both engines): present only
when a `--negative-control` fixture without the recorded `--top` cell but
with exactly one top cell of its own was checked on that cell, and naming
it. A report whose fixture had the `--top` cell, or that ran without
`--top`, carries no `top` in the block, exactly as before. Errors of the
fixture run other than `negative_control_failed` keep their `error.code` and
gain a `negative control '<path>': ` message prefix. `status` and the exit
code are unchanged. See `docs/cli/drc.md`'s "Negative control".

Issue #11765 likewise adds, with no `schema_version` bump, an optional
`deck_vars` object (string values) to `klt drc`'s `negative_control` block
(`--engine klayout` and `both` only). It is present only when
`--negative-control-top-var NAME` (request field `negative_control_top_var`)
made the fixture run with a value of the deck var `NAME` that differs from the
real run's, and it holds that one entry, `{NAME: <fixture cell>}`. Every other
deck var reached the fixture unchanged; the real run's values stay in
`provenance.deck.options`. `status` and the exit code are unchanged. See
`docs/cli/drc.md`'s "Negative control".

Issue #9548 adds no field to `klt drc` and bumps no `schema_version`, but it
changes the *value* of the existing `violations[].source_cell`/`source_path`
pair on the curated engine, so identical inputs can report differently after
an upgrade. A marker is now attributed only to a placed instance that drew a
shape the rule measures at it, and one whose source shapes all lie under a
single placed instance is attributed there even when its polygon left that
instance's bounding box. A marker formerly filed under an instance that drew
none of it moves to the owning instance or to `null`, and
`source_cell_rollup` follows. Because a `--waivers` entry matches
`source_cell`, a waiver keyed on such an instance no longer waives those
markers: `waived`, `waived_count` and `waived_rule_counts` can shrink and
`status` can go from `clean` to `violations` for a report whose inputs did
not change — the waiver was hiding markers under a cell that did not draw
them. `bbox`, `polygon`, `violation_count` and `rule_counts` are unchanged,
and `--engine klayout` keeps the former containment-only attribution. See
`docs/cli/drc.md`, "Per-instance attribution".

Curated DRC adds `edge_orientation` as a `violations[].check` value (#10389).
Its `polygon` is the two endpoints of the failing boundary edge in database
units. The corresponding `klt deck rules` entry reports the allowed step in
`limits.orientation_step_deg` (45 or 90). Sky130 uses the existing
`coverage.approximated_rules` array to disclose where it checked only the
corner angle, including on clean runs.

Issue #2952's `klt lvs` category `reference.unresolved_subckt_call` is
likewise additive (no `schema_version` bump), but unlike the diagnostic-only
`pin.declared_short` it **forces** `status: "mismatch"`, so a request whose
inputs are unchanged can flip from `"match"` to `"mismatch"` on upgrade —
callers gating on `status` should expect that (see `docs/cli/lvs.md`,
"`reference.unresolved_subckt_call`").

Issue #11759's `klt lvs` category `pin.short` (with `details.ports` and
`details.labels`) is additive in the same way, with no `schema_version` bump,
and likewise **forces** `status: "mismatch"`: a layout whose top-cell labels
connect two separate reference ports can flip from `"match"` (exit 0) to
`"mismatch"` (exit 3) on upgrade (see `docs/cli/lvs.md`, "`pin.short`").

`klt lvs`'s `body_verification` block gains an `inspected_count` integer
(issue #5749): how many MOS devices the body check actually examined, across
every eligible class (generic and `compare_mos_flavour`-flavoured), present
in every branch (`0` for `"unchecked"`) so a `"verified"` states its own
coverage instead of being inferred from the absence of findings. The same
issue also stops the block from rendering the *vacuous* `"verified"`: a run
that reached the check (a `layout.deck` was given) but found zero eligible
MOS devices — a passives-only layout — now reads `"unchecked"` with a
`reason`, and the check now sees flavoured classes, so a flavoured-only
layout is inspected (and honestly `"unverified"` when a body tie is missing)
rather than silently skipped. Both halves are additive-plus-honesty: no
field is removed or retyped, no `status` value is added or removed, and
`status`/`error_count`/`category_error_counts` are untouched (the block
does not feed grading) — but the previously-skipped flavoured warning now
fires, so on a `compare_mos_flavour: true` run over a layout with untied
flavoured bodies `mismatch_count` increases by one per newly-seen class
and `category_counts` gains a `device.body_unverified` key. A consumer
that read `body_verification.status: "verified"` as "this run inspected
bodies" must now also read `inspected_count`, because a pre-#5749
`"verified"` may have inspected nothing. No `schema_version` bump;
`docs/schemas/lvs-response.schema.json`'s `body_verification` definition
describes the new field. See `docs/cli/lvs.md`'s `body_verification` field
table.

`klt lvs` gains an additive, always-present top-level
`top_level_pin_anchoring` block (issue #8197),
`{"enabled": <boolean>, "anchored_pin_count": <integer>}`: the *effective*
top-level pin anchoring state of the compare, reported beside `status` like
`power_connectivity`/`body_verification` and never folded into it.
`options.anchor_top_level_pins` stays what it was — the request echo,
`null` when the option was omitted, so a committed report round-trips into
`--check --rerun` — which left "did anchoring run?" answerable only by
pinning the informational `topology.top_level_pins_anchored` entry in
`mismatches[]`, coupling a safety property to an entry's shape and to the
engine's current default. `enabled` is the option as resolved (the
form-dependent default when omitted; always `false` on the netgen engine,
which cannot anchor), and `anchored_pin_count` is the number the entry's
`details.pin_count` already carried, in a named place. The entry is
unchanged, the block does not feed grading, and `--rerun` excludes the block
from drift for a report committed before it existed. Since issue #11984 the
`klayout-runset` engine carries the block too (`enabled` is its
`options.anchor_top_level_pins` as given, `false` when omitted; a report
committed before it carries none and reruns without drift). No `schema_version` bump;
`docs/schemas/lvs-response.schema.json` lists the block as required and
describes its two fields. See `docs/cli/lvs.md`'s "Top-level pin anchoring"
and its `top_level_pin_anchoring` field row.

`klt lvs`'s `power_connectivity` block gains two additive members (issue
#8996), each present only on a request that declared
`options.power_connectivity.domains`: `unmatched_domains` (the declared
power-domain entries whose glob matched no checked instance) and, on a
finding about one declared entry, `domain_index`. The same option adds the
request key `domains` (echoed verbatim, as `expected_nets` is) and the
`findings[].rule` value `power.merged_domains`, which — like every power
finding — sets `power_connectivity.status: "mismatch"` and so fails `klt
signoff`'s `lvs` check, but never the report's own `status`, `mismatch_count`
or exit code. A request without `domains` carries neither member and the
keys it always did; one wording change reaches it, though: the
`power.inconsistent_pin_net` `description` now also names `domains` among its
remedies. No `schema_version` bump; `docs/schemas/lvs-response.schema.json`
describes both members. See `docs/cli/lvs.md`'s "Several power domains:
`domains` (issue #8996)".

`klt lvs` gains the optional request field `options.device_class_pairs` and
one new `mismatches[].category` value (`device.class_paired`), both additive
with no `schema_version` bump (issue #9361). The field declares a layout
device class and a reference device class to be the same device, which
`NetlistComparer` — it pairs classes by name only — could not pair by itself,
so an ideal schematic `R`/`C` card could never match a deck-typed layout
passive. The response echoes the mapping under `options.device_class_pairs`
*only when the option was given* (the convention `compare_timeout_s` follows,
not the always-present-but-nullable one), so every other report is
byte-identical to before; every declared pair adds one always-`"warning"`
`device.class_paired` entry, which never feeds grading.
`options.compare_parameters` likewise accepts an empty list per class
(topology only), and its `device.parameter_excluded`
`details.compared_parameters` is then `[]`. One upgrade-visible behaviour
change rides along for an *existing* request shape: a `layout.form:
"subckt-call"` request whose converted layout carries a resistor/capacitor
card now excludes the layout's placeholder `0` from the compare, with a
`device.placeholder_value` entry whose `details` add `placeholder_side:
"layout"` and `reference_values` — the behaviour the reference side has had
since #1907 — so such a request can flip from `"mismatch"` to `"match"` on
upgrade and carries the new `side: "layout"` warning.
`docs/schemas/lvs-response.schema.json` describes the new key. See
`docs/cli/lvs.md`'s "`device.class_paired`".

`klt lvs` on `"engine": "klayout"` gains one new `mismatches[].category` value
(`device.parameter_tile_matched`, always `"warning"`), additive with no
`schema_version` bump (issue #11832). One upgrade-visible behaviour change
rides along: a `cap_cmomi` device's size is now compared by the number of unit
tiles the PCell draws, so a reference stating the cell's own `w`/`l` against
the extracted marker extents can flip from `"mismatch"` to `"match"`, with the
new warning. Extracted `w_um`/`l_um` values are unchanged. See
`docs/cli/lvs.md`'s "`cap_cmomi` size is compared by PCell tile count".

`klt lvs` on `"engine": "klayout-runset"` gains two additive response fields
and one accepted request shape (issue #9731), with no `schema_version` bump.
`hints.short_nets.nets` — `{"short_nets": {"nets": [[canonical, net, ...]]}}`
— joins nets of the *reference text* before the runset reads it, where
`reference.source_cards: "open"` already acts; every other `hints` entry stays
refused on that engine. The response echoes the request's groups verbatim as
a top-level `hints` object, present only when the request declared them, and
records the renames applied under `reference_conversion.net_ties` as
`{scope, from, to}` rows — evidence a `--check --rerun` recomputes from the
`hints` echo, which is what it replays. `reference` and
`environment.reference_sha256` keep naming the schematic flow's own file, so
a net tie no longer needs a hand-derived copy whose report bound the copy.
Every other request's report is byte-identical to before;
`docs/schemas/lvs-response.schema.json` describes both fields. See
`docs/cli/lvs.md`'s "Reference net ties: `hints.short_nets.nets`".

`klt lvs` with `reference.form: "subckt-call"` gains one response field, one
`mismatches[].category` value and one optional request field (issue #10538),
all additive with no `schema_version` bump. `reference_parameter_coverage`
lists, per converted device class, the instance parameters of the reference
cards that the conversion read, ignored by a stated rule, or dropped. It is
present for that reference form only, so every other report keeps the keys
it had. Each class with a dropped parameter adds one
`reference.parameter_dropped` entry: `severity: "warning"` by default, and
`"error"` with a forced `status: "mismatch"` under
`options.strict_reference_parameters: true`, which is echoed only when on.
One upgrade-visible behaviour change rides along for an *existing* request
shape. A `subckt-call` reference whose cards state a parameter the
conversion neither uses nor ignores (`par=2` on a gf180mcu MIM capacitor,
`pblow=0` on an `efuse`, `m=0.5` on a resistor) now carries that warning, so
its `mismatch_count` and `category_counts` grow by one entry per such device class; `status`,
`error_count` and the exit code are unchanged. `klt lvs --check --rerun` of a
report committed before the change therefore reports `drifted` on
`mismatch_count`, `mismatches` and
`category_counts.reference.parameter_dropped` for such a reference, and
replays unchanged for a reference that drops nothing: the new block itself
is not compared against a report that lacks it.
`docs/schemas/lvs-response.schema.json` describes the field. See
`docs/cli/lvs.md`'s "`reference.parameter_dropped`".

`klt lvs`'s `abstracted_cells[].resolution_source` value set grows by two
(issue #9929), an additive widening with no `schema_version` bump. A cell
whose pins `layout.abstract_cell_pins` declared (issue #9145) used to
report `in_cell_labels`, the value of a cell that draws those labels in the
file: inline extraction draws the declared texts into the loaded layout
before they are read, which lost their provenance. It now reports `request`
when the request drew every label the cell resolves and
`in_cell_labels+request` when the file draws some too. `in_cell_labels` and
`lef_abstract` keep their meaning, a declared point that only repeats a
label the cell draws changes nothing, and the LEF merge stays disclosed by
`lef_path`. `klt extract` declares no pins and never emits the new values.
`--check --rerun` of a report committed before this change for a declared
cell is `drifted` on `abstracted_cells[].resolution_source` alone: the
corrected value, with the verdict unchanged.
`docs/schemas/lvs-response.schema.json` does not enumerate the field. See
`docs/cli/lvs.md`, "Mixed-level LVS".

**A new key in a documented open map, and a new member on one class of that
map's entries, are additive.** `klt functional-verification`'s
`environment.sdf.dropped` is documented as an open map keyed by class name,
each value `{count, reason}`. Issue #2885 added the
`iopath_ifnone_edge_modpath` class (`IOPATH` entries onto cell arcs whose
only modpaths Icarus discards at elaboration) and, on that class's entry
only, an `arcs` list (`{celltype, from, to}` per distinct dropped arc) so a
caller can see which arcs ran with no module-path delay. Every other class's
entry is byte-identical to before (no `arcs` key). Issue #5296 added the
`iopath_cond_expression` class (`COND`-wrapped `IOPATH` entries whose
condition is an operator expression Icarus rejects), which carries `arcs` the
same way. Issue #9513: when a removed `COND` entry's arc has no bare `IOPATH`
with delay operands on the same `from`/`to` in the same `CELL` (one with no
delay operands does not count — it is removed as `iopath_empty_delay`, issue
#9644), the run is refused before the build (exit 1) and
`error.sdf.dropped.iopath_cond_expression` carries `count` and `arcs` for
those twinless arcs only, so a success report's class always has delay-bearing
`IOPATH` coverage for each arc it lists. Issue #9917 corrects the premise that
Icarus binds a simple `COND D` / `COND D==1'b1` or `CONDELSE` entry to the
`specify` `if` (it applies none of them), adds the `iopath_cond_unsupported`
class for those entries with `count`, `reason` and `arcs` the same way, and
extends the refusal to them: a conditional arc with no twin is refused under
each class it carries, and `error.sdf.dropped` holds a per-class `count` and
`arcs`. A run with no such
arc never carries the class, so **no `schema_version` bump**. A consumer
must keep treating `dropped` as an open map and read `arcs` as optional. See
`docs/cli/functional-verification.md`'s "SDF back-annotation" section.

Issue #12090 adds two classes to this map. `iopath_overwritten` records
a plain path whose unconditional SDF entries overwrite a differing delay
at the run's corner. `iopath_bounded` records paths the explicit
`options.sdf.bound_iopaths: true` approximation timed with a per-transition
bound. In both, `count` counts affected pin pairs once per `CELL` and
`arcs` lists distinct `{celltype, from, to}` records across instances.
Either class sets `partial: true`. Only a request enabling the option
adds `environment.sdf.bound_iopaths`, an object with `bound` (`"min"` at
the min corner, `"max"` at typ and max), `merged_arcs` and `rewritten_arcs`.
Both lists use the same sorted arc records and may be empty. They name SDF
arcs with multiple entries combined and cell-model paths rewritten in build
copies. The file envelope continues to hash the caller's SDF.

**A new optional list beside an open map is additive too.** Issue #11246 adds
`environment.sdf.cond_path_wrappers` to `klt functional-verification`'s
success report, present only when an instance's `COND`-wrapped `IOPATH`
entries — which Icarus applies none of — were carried by a generated
conditional-path wrapper: `[{instance, celltype, wrapper, arcs, netlist,
file}]` per wrapped instance, `arcs` a list of `{from, to, paths}`, and
`netlist`/`file` the `{path, scope, sha256}` envelopes of the build-dir
netlist copy and of the wrapper module file. `instance` is the SDF's own
`INSTANCE` spelling, `\` escapes included (issue #11653: an instance the
netlist declares by an escaped identifier is carried under that name, so it
is never added to `renamed`); the field's shape and meaning do not change, so
this widens no contract. A carried entry is in no
`dropped` class and does not set `partial`; a run with no such instance has
no key, so **no `schema_version` bump**, and a consumer must treat the key as
optional. When the wrapper cannot carry an instance exactly, the #9513
refusal stands unchanged, with two additions: its message ends with the
instances it did not apply to and why, and `error.sdf` carries
`cond_wrapper_uncovered`, a `[{instance, celltype, reason}]` list beside
`dropped`. `time_unit` keeps its meaning (the HDL unit the retained delays
land in) and, when every delay entry was carried, is the unit the wrappers
declare — the SDF's own `TIMESCALE`. See
`docs/cli/functional-verification.md`'s "SDF back-annotation" section.

**Not every field a verb reports is a cross-build contract at all** — some
are extractor/engine-internal bookkeeping with no meaning outside the one
run that produced them (e.g. `klt extract`'s `net_id`/anonymous `$N`
net-name spellings/`parasitics.nets[]` ordering, all assigned inside an
opaque native KLayout call this repo does not control). `docs/cli/extract.md`'s
"Field classes: content, bookkeeping, tool metadata" section (issue #1559)
names this explicitly for `extract`'s own schema — a **content**/
**bookkeeping**/**tool metadata** partition every `drc`/`lvs`/`extract`
consumer of the `--check`/`--rerun` machinery below should apply, not just
`extract`'s.

**A run-measurement object is additive and not evidence.** `klt extract`'s
top-level `timing` object (issue #3181: per-stage wall seconds, `total_seconds`,
`unattributed_seconds`) is new and optional-to-read; no existing field changed,
so no `schema_version` bump. It varies run to run by nature, so `--check
--rerun` excludes it (`VOLATILE_PROVENANCE_PATHS`). `klt lvs` reports carry
the same object (issue #11432: the run's stages, with the inline extraction
credited as `extract_layout` and its own sub-stages under
`timing.extract_layout`), under the same rule. Progress lines for the same
run go to stderr only; stdout stays the envelope. `klt power` follows the
same rule for its IR solve (issue #11561): the iteration/residual lines of a
solve running longer than 5 s go to stderr and are not in the report; the
report's shape is unchanged (`--max-ir-iterations` / `max_ir_iterations`,
issue #11561, only decide whether an island solves), so no bump.

**`klt pex --engine klayout-runset` adds fields, never changes one** (issue
#6559). The `extraction` block gains `engine`, `parasitics_carried`,
`params_not_carried`, `device_counts` and `extra_circuits` — present **only**
under that engine, so a default-engine envelope is byte-identical to before —
and
`body_bias.status` gains the value `"not_assessed"` (only ever emitted by that
engine: since issue #11088, when the leg's own netlist cannot decide every
device body, with the additive `body_bias.reason` beside its `null` counts
naming the limit — the same leg reports `"biased"`/`"unbiased"` with counts
when its netlist decides). `klt extract --engine klayout-runset` reports gain
a top-level `params_not_carried` (`{class: [param, …]}`; `{}` when nothing is
dropped), `instantiated_device_counts` (`{class: count}` across the
instantiated hierarchy), `extra_circuits` (`[circuit, …]`; `[]` when flat)
and `device_class_kinds` (issue #11088: `{class: kind}`, sorted by class —
the KLayout device-class type each runset class derives from, which `klt
pex`'s DC-path rule for body bias reads).
For `klt extract`, read the top-level `engine` field to identify the engine.
A runset report has `engine: "klayout-runset"`. A curated report omits `engine`.
`instantiated_device_counts` is always present under `klayout-runset`. On the
curated engine it appears for a FinFET selected circuit that instantiates at
least one subcircuit, alongside `device_count_scope` and
`instantiated_device_count` (issue #7615). Under the runset
engine `klt pex`'s `extraction.device_counts`/`device_count` follow the
instantiated hierarchy, which for a flat runset is the selected circuit's own
count. On a merged leg (`--deck` as well, issue #6606) the `provenance` block
also carries `curated_deck` (issue #9391): the curated deck's own
`{name, content_hash, released}` block — the one a default-engine report puts
at `provenance.deck` — while `deck` stays the runset's. Present only on that
route: a plain runset leg and a default-engine report are byte-identical to
before the key existed.
Consumers that switch on `body_bias.status` already must tolerate an unknown
value per the rule above. No `schema_version` bump on either verb. See
[`docs/cli/pex.md`](cli/pex.md)'s "Runset engine".

## Same-name response field on two verbs: `cell_exclusions`

`klt synthesize` and `klt place-and-route` both report a `cell_exclusions`
block for cell exclusions, and deliberately differ in **presence** (issue
#7388): synthesize's is always present (issue #2382), while place-and-route's
appears only when the request supplied `library.dont_use` — the safer
additive choice for a verb whose whole block describes a request-supplied
list. Within the block, the shared keys mean the same thing on both verbs,
including `validated`: `true` when each requested pattern was matched
against the resolved Liberty's cell names, `null` when that cell list could
not be established and the zero-match check was skipped — the check-performed
disclosure of the "Requested-but-unperformed analysis" rule below, so a
caller mirroring one `dont_use` list between the two verbs gets the same
signal from each. (`validated` cannot take the third value it can on
synthesize, "nothing to check": place-and-route validates the request list
non-empty before emitting the block.) Synthesize additionally reports `mode`
and `engine_supports_dont_use`, which have no place-and-route analogue, and,
only when a sequential cell in the netlist still matches a pattern, moves that
pattern from `effective` to `not_applied` (issue #11930; see
`engine_supports_dfflibmap_dont_use` in the synthesize page).
Place-and-route alone adds `lifted_for_hold_repair` (issue #11927), for a
library with a default that only hold repair may use (the ASAP7 names): the
patterns in `effective` that hold repair lifts and that match at least one
Liberty cell the request's own patterns do not. It is an overlap of klt's
pattern lists, not a promise that the resizer can use the cell: the Liberty's
own `dont_use` attribute is not read. The value is `[]` if there is no such
cell. If the Liberty cell list cannot be established, the value is `[]` only
when a single requested pattern, made of literal text and `*`, covers the whole
default (`HB*`, `HB*xp*`), and `null` otherwise, including for a `?` or `[...]`
pattern that does cover it.
It reads the same on a run that repairs no timing.
An additive field with no `schema_version` bump.
Per-verb details: [`docs/cli/synthesize.md`](cli/synthesize.md) and
[`docs/cli/place-and-route.md`](cli/place-and-route.md).

## Library-derived fields without a library (`klt synthesize`)

`klt synthesize` with `pdk.cell_library: "generic"` (issue #12001) maps to
Yosys's own gates and reads no standard-cell library. Every field that a
library would supply — areas, leakage, `timing`, `sta`, `cells_without_area`,
`provenance.pdk` and `provenance.deck` — is `null`, not `0`. The response adds
a `target` object (`cell_library`, `gate_set`, `cells_outside_gate_set`) that
is absent for every other request. No `schema_version` bump: library requests
are unchanged. The field list is in
[`cli/synthesize.md`](cli/synthesize.md#generic-target-synthesis-without-a-standard-cell-library).

## Requested-but-unperformed analysis

When a request asks for an analysis or capability, its response must make
clear whether that work was performed. An absent or `null` result must not
silently accompany an unqualified `"status": "ok"`. The command must
either refuse with its documented error response or emit a warning that
names the skipped capability and the reason it was skipped. A warning may
qualify a successful partial result, but it does not establish that the
requested analysis passed. A consumer requiring that analysis must treat
it as unverified.

This rule applies when a request implies a result, including a capability
normally required by the requested flow; it does not turn every optional
`null` field into a warning. Each verb documents which request fields
require which results, when it refuses, and when it can return useful
partial output with a warning. For example, a requested clock target with
no timing result needs an explanation; merely echoing the target does not
show that it was checked.

### Shared warning entry

Use this entry shape for warnings about skipped requested capabilities:

| Field | Type | Meaning |
|-------|------|---------|
| `category` | string | Stable, machine-readable category documented by the verb, such as `unsupported_cell_library`. Consumers branch on this value, not message wording. |
| `count` | positive integer | Number of occurrences represented by this entry; `1` for a single capability warning. This is not the number of analyses completed or skipped. |
| `text` | string | Explanation naming the affected capability or capabilities, why they were skipped, and the affected result fields. Include the relevant request value when it identifies the limitation. |

The shared contract is the **entry**. Adoption preserves both a verb's
existing warning container and its element types. A `warnings` array whose
documented entries already have this object shape can use it directly.
An existing `warnings: array<string>` must retain string elements: adding
objects, including a mixture of strings and objects, breaks that contract.
Such a verb exposes structured capability entries in a separate, additive,
documented field, or introduces an explicitly versioned breaking migration
with a `schema_version` bump.

`klt synthesize` retains its existing object
`warnings: {total, by_category, representatives}` and places them in
`warnings.representatives[]`. Its `by_category` map exposes the category
and count for consumers; its `representatives` entries explain them.
Existing fields, counts, and engine diagnostic categories keep their
documented meaning. Additive adoption must not rename, remove, or
restructure an already-shipped field, change its element types, or change
`warnings` from an object into an array.

Each verb documents its capability categories and the results they
qualify. A consumer can mechanically detect a known missing capability by
category, without parsing `text`; an unfamiliar category must not be taken
as proof that requested work completed. New categories remain additive
under the value-set rule above. When warnings are aggregated or capped,
the disclosure of skipped requested capabilities must remain visible.
The shared output helpers do not infer missing analyses: the verb knows
which work actually ran and is responsible for emitting the warning.

### Worked example: synthesis without a verified library mapping

The synthesis pilot implements this contract for missing library
capabilities (issues #2088/#2099). Consider a resolved library named
`acme_sc_hd` whose Liberty file is available but which has no verified
constraint or tie-cell mapping. The relevant request fields are:

```json
{
  "pdk": {"cell_library": "acme_sc_hd", "corner": "tt_025C_5v00"},
  "constraints": {"clock_period_ns": 81.38}
}
```

Synthesis can still produce a mapped netlist. With no engine warnings,
the corresponding response excerpt is:

```json
{
  "status": "ok",
  "timing": null,
  "warnings": {
    "total": 1,
    "by_category": {"unsupported_cell_library": 1},
    "representatives": [
      {
        "category": "unsupported_cell_library",
        "count": 1,
        "text": "cell_library 'acme_sc_hd' has no verified mapping for: ABC -constr (driving cell/output load), load-driven sizing/buffering and ABC timing (timing is null); setundef -zero/hilomap (bare 0/1/x constants may remain unroutable in place-and-route). These capabilities were skipped."
      }
    ]
  }
}
```

The warning identifies both the skipped work and its cause. The netlist
exists, but this response does not verify the requested 81.38 ns target or
the constant mapping required for routing. A partially supported library
names only its missing capabilities. See the
[synthesis warning contract](cli/synthesize.md#warnings-engine-diagnostics-and-missing-library-capabilities)
for aggregation and the existing engine categories.

This first contract increment confirms that synthesis pilot; it does not
claim every existing verb has been audited or add warnings to every
response. Further verb adoption preserves each verb's existing envelope.

## Wrapping an external tool

A verb that wraps an external EDA tool inherits the
[requested-but-unperformed rule](#requested-but-unperformed-analysis): a
zero exit status from the tool is not evidence that it did what was asked.
Any new wrapper meets these four requirements, each a checkable statement
(operator ruling on [#2093](https://github.com/2AMLogic/klayout-tools/issues/2093)):

1. **Requested vs achieved.** The response carries both the requested value
   and the value the tool actually delivered, and flags a mismatch beyond a
   documented tolerance (a warning entry, or the verb's documented error)
   rather than returning an unqualified `"status": "ok"`. Upstream case: a
   PLL generator answering a different frequency than requested at exit 0
   ([YosysHQ/prjtrellis#270](https://github.com/YosysHQ/prjtrellis/issues/270)).
2. **Stage identity.** Every reported figure names the flow stage it comes
   from (for example a post-placement estimate vs final timing). A figure
   parsed from an unlabelled tool print is not reported as a final result.
   Upstream case: an unlabelled first Fmax line
   ([YosysHQ/nextpnr#1808](https://github.com/YosysHQ/nextpnr/issues/1808)).
3. **Actual tool identity.** The tool name and version captured from the
   invocation itself go into [`provenance`](#shared-provenance-block). An
   empty or unparseable version is reported as unknown (`null`), never
   fabricated or filled from a pin or a default.
4. **Retained failure evidence.** The stdout/stderr of a failed invocation is
   kept and referenced from the error or warning. Existing artefacts combined
   with a missing metrics object are not read as stage success. Tracked for
   the OpenROAD IR-drop case in [#2124](https://github.com/2AMLogic/klayout-tools/issues/2124).

### Wrapper audit checklist

When reviewing a new or existing wrapper, each answer must be yes:

- [ ] Does every requested value that the tool can silently adjust appear
      next to its achieved value, with a mismatch flagged beyond tolerance?
- [ ] Does every reported metric name the stage it was measured at?
- [ ] Is the tool name and version taken from the actual invocation, with
      `null` when it cannot be parsed?
- [ ] On a non-zero exit, or a missing metrics object, is the captured
      stdout/stderr retained and referenced from the error or warning?

In-tree implementations to compare against: [#2091](https://github.com/2AMLogic/klayout-tools/issues/2091)
and [#2124](https://github.com/2AMLogic/klayout-tools/issues/2124).

## Shared `provenance` block

Verbs whose verdict depends on the exact tool build, PDK release, and rule
deck — currently `drc`, `lvs`, `extract`, `sim`, `size`, `precheck`, `erc`,
`power`, `economy`, `ring-check`, `gen`, `gen-compose`, `array-check`, and
`abut-check` — emit a
shared top-level `provenance` block so a "clean"/"pass"/"match" result is
auditable and reproducible later. Two runs made against different deck
revisions or PDK releases are otherwise indistinguishable in the output, so a
signoff claim can't be checked or reproduced. This block is **additive** (see
above): adopting it required no `schema_version` bump on any verb.
`klt stats` uses the block to identify the build and layout file behind its
measurements. Its `input.content_hash` covers every byte of the stream,
including embedded timestamps. Its optional top-level `geometry_digest`
covers decoded geometry. See [`klt stats`](cli/stats.md#geometry-digest).

The HDL-flow verbs `synthesize`, `equiv`, and `functional-verification` (issue
#5550), and `klt sta`, emit the same block with `pdk`/`deck` as their run
resolved them — for those, `input.content_hash` (role `source`) pins the
design *sources* the run checked, binding a committed report to the RTL it
was built from rather than to its own bytes. `klt equiv` (issue #9665) adds
`input.aux_content_hash` beside it when a side of its request declares an
input file besides `sources` (a `liberty`, `liberty_fallback`,
`blackbox_verilog` or `blackbox_liberty`) — the file kinds that hash is
defined not to cover; see `aux_content_hash` under `input` below.

**Build drift in `klt signoff` (issue #4223).** `klt signoff` compares each
cited check's `provenance.klt_version` with the running build and reports an
additive, report-only `checks[].build_drift` object
(`state` = `current` | `stale` | `unverifiable`, plus `cited_klt_version` and
`running_klt_version`). See
[`cli/signoff.md`](cli/signoff.md#build-drift-a-verdict-from-a-different-klt-build-issue-4223).

**Client vs. worker scope (issue #2834).** `provenance` (and
`environment.client_klt_version`) describes the *submitting client*. For
`klt sim --backend batch`, what the executing worker actually resolved --
simulator binary and full version banner, PDK `SOURCES` stamp, CPU model,
`OMP_NUM_THREADS`, a worker-local image manifest -- is reported separately and
additively as `environment.remote.worker_environment` (and in each
`environment.remote.fleet[]` member), never merged into `provenance`. Missing
observations are `null` (never the client's values) and `capture` is `ok`,
`absent` or `malformed`. See [`docs/cli/sim.md`](cli/sim.md) "Worker-observed
environment" for the field names and limits. The worker's own PDK install
evidence is reported there too (issue #8007): `worker_environment.pdk.install`
and `.store_layout` are that worker's marker record and layout, read by the
worker — never the submitter's `provenance.pdk` values — so two hosts at one
revision show their respective recorded bundles. An older worker's capture
carries neither, and both read as `null`.

For sharded batch simulation, `environment.remote.run` records whole-run
completion, the original host count, observed rounds, distinct jobs with launch
evidence and the observed launch-to-terminal span. `environment.remote.fleet`
covers jobs harvested or dispatched during the reporting invocation. On a
`--resume` report, `environment.remote.run.jobs[]` also lists the run's earlier
jobs, each with its retained record or `record_status: "unknown"`
([whole-run job list](cli/sim.md#whole-run-job-list)). The
`history_coverage` field identifies partial history from older artifacts.
See the [simulation report contract](cli/sim.md#whole-run-batch-summary) for
the fields and their null semantics.

Under `options.stage_model_inputs` the worker's `pdk.stamp_*` still describes
the image tree; `pdk.stamp_scope` (`image` / `executed`) says so, and
`pdk_stamp_comparison` gains `basis: "staged_model_inputs"` (plus optional
`client_stamp`, `differing`, `worker_file_count`) comparing the staged file
digests: the client's `staged_model_inputs` list against
`worker_environment.model_inputs_closure`, a digest the worker computes over
every staged file it hashed (issue #10090), so the comparison covers a
closure as large as the stager accepts. `image` also
arises without that option (issue #7981): on a deck-list batch job whose
`decks[]` holds a unit whose `.include`/`.lib` closure stages one of that
unit's declared `inputs[]`, the engine ran client-supplied bytes, so the image
stamp is not evidence about them. That condition alone leaves `models_staged`
at its worker-observed `false` and does not move `pdk_stamp_comparison` to the
digest basis -- only the option does, on corner-mode runs. A caller that
can name the revision behind those staged models sets `options.pdk_revision`
and gets it back as `environment.pdk_revision_asserted` (`{value, scope:
"caller-asserted"}`, issue #5325) -- a *claim*, kept out of the
worker-observed `worker_environment.pdk` so the two are never confused;
`cli/sim.md`'s option and `environment` tables are the field-level record.
Additive fields only; no `schema_version` bump (issue #4020).

`klt sim`'s `environment.ngspice_init` (issue #5648) records the ngspice init
file that was **in effect** -- always present on corner-mode runs, `null` for
`engine: "xyce"` -- as `{source, lines, sha256}`. `source` is a path-free label
(the same rule as `provenance.pdk.ambiguous_sources`: committed evidence must
not carry the resolving machine's `$HOME`): `"request"` (klt wrote a
`.spiceinit` including declared `options.ngspice_init` lines), `"thread_pin"`
(klt wrote only the `set num_threads=N` pin), `"home"` (klt wrote none and
`$HOME/.spiceinit` exists), `"none"`, or `"runner"` (off-host backends
`remote`/`batch`: the worker resolves the file, which the client cannot
observe). `lines` is the written file's lines for `request`/`thread_pin`, else
`null`; `sha256` is `sha256:<hex>` of the effective file's bytes, `null` for
`none`/`runner`. Additive; no `schema_version` bump.

For a local ngspice corner or deck-list run, `environment.threads_per_worker`
records the launch pin. A positive `options.threads_per_worker` sets it
explicitly. Otherwise klt pins to one for concurrent workers or when the
executing host's one-minute load average exceeds its logical CPU count. A
lone worker that keeps the ambient setting omits the field. A later init
line or netlist `.control` command can change the count after launch.

For corner-mode `batch` runs, the worker's own on-host report supplies
`environment.remote.worker_environment.ngspice_init` (and the same field on
each `fleet[]` member, issue #6045). It has the same `{source, lines, sha256}`
shape and path-free labels; `home` always has `lines: null`. The client's
`environment.ngspice_init` remains `source: "runner"`, with `lines` and
`sha256` still `null`. Missing, legacy, Xyce or malformed worker observations
are `null`; no client value is used as a fallback. This field comes from the
collected simulation report, independently of the preflight capture's
`capture` status. Additive; no `schema_version` bump.

That same `runner` block of a corner-mode `batch` run carries `observed`
(issue #11663): the worker's `{source, lines, sha256}` when **every** job of
the run -- the single job, or each `fleet[]` member -- reported the same
observation, else `null`. A run where the jobs disagree, where any job is
unobserved, or where `--collect-partial` left a shard uncollected
(`unfinished_shards[]`) surfaces nothing at the top level rather than one
member's value; the per-job blocks stay on `environment.remote`. "Every job"
includes the earlier jobs of corners `--resume` reused, as kept by the
checkpoint and completion record; a reused corner with no recorded observation
also makes `observed` `null`, and so does a report with no job record and no
reused corner. The block is
bounded again on the way: `observed.source` is a path-free label and a `home`
observation carries no contents. `observed.lines` of a `request` or
`thread_pin` observation is the file's lines verbatim, which may name paths. The `remote` (SSH) backend collects no worker observation, so its
`runner` block carries no `observed` key; deck-list reports are outside this
field's scope. Additive; no `schema_version` bump.

A collected corner-mode ngspice `batch` run where any job's worker (reused
corners' jobs included) reported
`source: "none"` on a request that declares no `options.ngspice_init` lines
also emits one `klt: warning:` on stderr, naming `options.ngspice_init` and
no path. `--batch-set` emits it once per member across automatic retries.
Unit statuses, the exit code and stdout JSON are unchanged. The
warning is absent when lines are declared, no job reported `none` (unknown,
`home`, `thread_pin`, `request`), the engine is Xyce, or the backend is not
`batch`.

When a collected corner-mode ngspice batch request declares
`options.ngspice_init`, top-level `diagnostics[]` includes a warning with
`code: "batch_ngspice_init_unverified"`, `feature: "options.ngspice_init"`
and `simulator_application: "unverified"`. Its `jobs[]` contains one record
per job, in fleet order. Each record has `job_id` (string or null),
`fleet_index` (zero-based integer for a fleet, null for a single job) and
`request_identity`. The two identity values are `"digest_reported"` when
the worker reports the requested lines and their matching digest, including
any worker thread pin, and `"unverified"` otherwise. The digest identifies
the reported contents. Application by ngspice remains unverified for every
job. This warning preserves the simulation grade and is absent when the
request omits the init lines.

When a deck-list (`decks[]`) ngspice batch request declares
`options.ngspice_init` and the fleet runner `klt` is `0.10.0` up to, but not
including, `0.10.8` -- releases that apply the lines on a deck list but do not
record `environment.ngspice_init` -- top-level `diagnostics[]` includes a
warning with `code: "batch_deck_ngspice_init_unrecorded"`, `feature:
"decks[] options.ngspice_init"`, `runner_klt_version`, `client_klt_version`,
`recording_min_runner_version: "0.10.8"` and `source` (issue #11353). `source`
is `"manifest"` when the version was read from the batch image pointer before
launch (a deck-list `--dry-run` report or `--submit-only` payload, beside a
stderr warning, and a collected report whose instance identity could not be
read) or `"runner"` when it was read from the instance's own identity after
collection. A collected report carries the entry only when the worker's
report had no init block. A merged split report carries one entry whose
`jobs[]` names each affected slice with `shard_index`, `job_id`,
`runner_klt_version` and `source`. The gap never refuses a submit, and
`environment.remote.worker_environment.ngspice_init` stays `null`. The entry
is absent for a runner below `0.10.0` (refused, or reported `unsupported`), a
runner `0.10.8` or newer, an unreadable runner version, a corner request, or a
deck list without init lines. Additive; no `schema_version` bump.

The same worker block carries `threads_per_worker`, the positive integer pin
from the worker report's `environment.threads_per_worker`. Each shard,
including a recovered failed job, reports its own value. An unpinned run or
a missing, legacy or malformed observation yields `null`. The client request
cannot supply a missing value. The sibling `omp_num_threads` records the
ambient variable at worker preflight, so a successful capture can report
`omp_num_threads: null` alongside `threads_per_worker: 2`.

`environment.remote` (and each `fleet[]` member) also gains the additive
`runner_models_lib_sha256` (string or `null`) and `models_lib_comparison`
(`status` `match` / `mismatch` / `not_comparable`); no `schema_version` bump
(issue #5321).

For a request that declares no `models.lib` because every selected section
names its own library (issue #2522), that hash pair is `null` on both sides by
construction, so `environment.remote` (and each `fleet[]` member) additionally
gains `runner_corner_section_libs` (`[{name, sha256}]` or `null`) and —
**only when the client or the runner reported per-section libraries** —
`corner_section_libs_comparison` (`status` `match` / `mismatch` with `names` /
`not_comparable` with `reason`), comparing by `(name, sha256)` pair
membership. `models_lib_comparison` gains the `no_models_lib` reason for that
case, previously reported as `runner_hash_unavailable`. A consumer that reads
a reason string must treat the reason set as open. Additive fields and a new
enum member on an existing optional field; no `schema_version` bump (issue
#5457). Field-level record: [`docs/cli/sim.md`](cli/sim.md) "Worker-observed
environment".

**Model inputs a collection could not read (#12558).** `klt sim --attach
<job_id>` from a host that does not hold a staged corner section library adds
`environment.unverified_model_inputs`: an array of `{field, kind, name, local,
sha256, job_staged_name, job_evidence}`, with `sha256` always `null`. The key
is present only on such a collection, and the report then omits
`environment.staged_model_inputs` and carries an
`attach_model_inputs_unverified` warning in `diagnostics[]`.
`corner_section_libs_comparison` gains the `not_comparable` reason
`client_libs_incomplete`. Additive fields and a new member of an open reason
set; no `schema_version` bump. Field-level record:
[`docs/cli/sim.md`](cli/sim.md) "Collecting a staged job from another host".

**Nested model library files (#12250).** In a local ngspice corner report,
`environment.model_library_closure` is an array of distinct model selections.
Each selection is an ordered array of `{library, name, section, files}` objects.
`library` is `"models.lib"` or `"corner_section_libs[N]"` for that host's
zero-based library index. `name` is the root basename. `files` maps each
dependency's path relative to the root library's real directory (possibly
starting with `../`) to its lowercase 64-hex SHA-256. An empty map is a
complete observation for a root with no dependencies. An empty outer array
means no selected model library. Missing or `null` means unknown.

The executing host resolves and hashes the files before dispatch. Batch
collection lifts that worker's value to `environment.remote.runner_model_library_closure`
or to the same key on its `fleet[]` member. A missing, incomplete or malformed
observation yields no evidence for that job. This field is advisory and
additive. Scope and search rules are documented in
[Model library dependency hashes](cli/sim.md#model-library-dependency-hashes).
A request can set `options.require_model_library_closure` to refuse a runner
that cannot report the field
([Requiring closure reporting](cli/sim.md#requiring-closure-reporting)); the
field's values and statuses do not change.

**Which `models.lib` a resumed corner ran under (issue #10653).** A corner
request's `models.lib` can be a file the `batch` worker reads from its own
PDK, which the submitting host cannot see. A job block that carries
`runner_models_lib_sha256` -- `environment.remote`, or a `fleet[]` member --
also carries `corner_ids`, the `corner_id` of each corner report the job
returned, in order. A `batch` `--resume` report with a corner that ran and
loads `models.lib` adds `environment.resume.models_lib_reuse`: `status`
`match` (one library) / `mismatch` (two or more, with `warning`) /
`not_comparable` (a corner's library is unidentified, with `reason` and
`warning`), and `libraries[]`, one `{runner_models_lib_sha256, corner_ids,
reused}` per library. A block that is not `match` adds one
`severity: "warning"` entry to top-level `diagnostics[]`, code
`resume_models_lib_mixed` or `resume_models_lib_unverified`. Neither changes
a status, an exit code or what is reused; the reason set is open. The
checkpoint file and the completion record `batch-complete.json` gain the
optional `worker_models_lib_sha256` key (`{corner_id: hash}`), so resuming a
finished run repeats its `status` and `libraries[]` hashes. Additive
fields and two new diagnostic codes; no `schema_version` bump. Field-level
record: [`docs/cli/sim.md`](cli/sim.md) "Wall-clock budget, orphan safety, and
resume".

**Which batch job ran a corner (issue #11576).** Every `corners[]` entry of
a `klt sim` report whose `environment.backend` resolved to `batch` gains the
additive `job_id` string: the fleet job the report came from -- the one that
ran the corner, or the one whose failure, timeout or interruption the report
describes. A split run (`batch.max_units_per_job`,
`batch.job_ceiling_check: "split"` or `remote.hosts > 1`) used to record
which job ran which units only in the `batch-shards.json` it drops on
completion, and `environment.remote` names jobs at run level alone, so a
corner could be attributed to its job only by parsing an `artifacts.*` path.
The key is absent -- never `null`, never a sibling's job -- on a corner no
job returned a report for (a lost shard, one never launched, one held back
for capacity or refused for credentials) and on every other backend; an
unsplit batch job's corners all carry that job's `environment.remote.job_id`.
It rides unchanged in `checkpoint.json`, `batch-complete.json` and a
`--resume` / `--attach` report, so a corner reused from an earlier run keeps
the job that ran it even when that job is absent from the final `fleet[]`
and `job_ids`. A completion record written before the field is reused with
it absent. The rows the client writes itself for a failed or timed-out job
name it only when the client can show the job was sent that unit and
launched: a bare `--attach <job_id>` with no shard-map row reads this from
the job's submit receipt, and without one those rows have no `job_id`.
Additive field only; no `schema_version` bump. Field-level
record: [`docs/cli/sim.md`](cli/sim.md) "Fleet sharding" and the `corners[]`
table under "JSON schema (the contract)".

**Capacity-wait provenance in `klt sim` batch reports (issue #9729).** For a
corner-mode `batch` job that the reporting client launched,
`environment.remote` (and each `fleet[]` member of a sharded run) gains the
additive `capacity_wait` object, `{requested_s, source, waited_s, attempts}`.
`requested_s` is the capacity-wait budget in seconds as configured --
`--wait-for-capacity`, else `batch.capacity_wait_s`, else `0` -- before any
shard's share of a run-wide deadline. `source` is `flag`, `request` or
`default`, which keeps an explicit `0` (a flag or a request field) distinct
from a setting that was never given. `waited_s` is the client's elapsed
backoff sleep after retryable capacity refusals (`batch_no_capacity` /
`batch_concurrency_cap`) and unconfirmed reservations
(`batch_reservation_unconfirmed`), rounded to a millisecond, and `attempts` the
re-launches that followed those sleeps; both are zero when the first launch
succeeded, and upload, the provisioner's own run and polling never count.
Each launched job carries its own observed values; a shard that a
`--capacity-retries` pass recovers reports the sum over every pass that
launched its job, and the pause between passes counts towards neither
field. The key is omitted for a
job this client only collected (`--attach`, or a shard `--resume` re-attaches
to), which has no original provenance, and for a shard that never launched; a
launch made during `--resume` reports its own values. Additive fields only; no
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md), "Three budgets, and
the fleet's whole-job ceiling".

A `mode: "decks"` batch report carries the same object (issue #9944): on the
`environment.remote` of the one job the reporting client launched, whichever
way the job ended, and on each `shards[]` entry of a split run for the slice
this client launched -- a slice held back or never launched has no key. The
precedence is the corner report's, `--wait-for-capacity` > `batch.capacity_wait_s`
> `$KLT_BATCH_CAPACITY_WAIT_S` > unset, and `source` says `flag`, `request`,
`env` or `default` accordingly. A report collected with `--attach` omits the
key. Additive field only; no `schema_version` bump.

**Capacity retry passes for a sharded batch request (#11287).**
A blocking corner or split deck run includes `environment.remote.capacity_retry_passes`.
Its keys are shard indexes as decimal strings. Each value counts the extra
passes that included that shard in this invocation. For example, `{"0": 2,
"1": 0}` means shard 0 joined two retry passes and shard 1 finished in the
initial wave. A shard that exhausts its retries still has a count. A deck
resume lists the shards dispatched on that invocation, using their map indexes.

**Worker pool width and recovered corners in `klt sim` batch reports (issues
#10376, #10420).** For a corner-mode `batch` job that the client saw reach a
terminal state, `environment.remote` (or the job's `fleet[]` member in a
sharded run) carries two additive fields. `requested_max_workers` is the
submitted `options.max_workers`, or `null` when the request sets none.
`worker_max_workers` is the pool width the worker observed: the
`environment.max_workers` of its collected report, or the width stated by a
verified completion record of a job that timed out. It is `null` when
neither supplies a positive integer, as for an older runner or a failed job
with no recovered corner. The effective width is then unknown, and the
requested value is never substituted. Both keys are absent from a block
built before the job was terminal, which is the case for a client-side
`batch_poll_timeout` or `batch_job_interrupted`.

A job that ended `state: "timeout"` and had at least one unit recovered from
a verified completion record gains `recovered_corners` on its own block
(`environment.remote`, or its `fleet[]` member). The value is the positive
count of that job's recovered units; the key is absent, never `0`, when
none was recovered. `runner_engine_version` (string) sits beside it only
when a recovered record states the worker's engine version. A single-job
report's `environment.engine_version` is then that value instead of `null`.

**A recovered job still fails the report.** When any job with
`state: "timeout"` carries `recovered_corners`, the report's `status` is
`"error"` (exit 4) whatever the per-corner verdicts are. A report can
therefore have every corner graded (`passed + failed == corner_count`,
`errored: 0`) and still be `"error"`. Read `status` or the exit code; do not
derive the outcome from the counts. Additive fields only; no `schema_version`
bump. See [`docs/cli/sim.md`](cli/sim.md), "Failed jobs: output recovery and
the diagnostic you get", for the recovery rules and what the record check
covers.

**Deck-list batch client timestamps (issue #10521).** For a single job,
`environment.remote` records `client_submitted_at`, `client_launched_at`,
`client_status_terminal_at` and `client_collected_at`. For a split run,
each polled shard records its own four fields in
`environment.remote.shards[i].remote`. Values are RFC3339 UTC timestamps
or `null` for phases this client did not observe. A deck-list attach leaves
submit and launch null. Best-effort recovery after a terminal failure leaves
collection null.

**Batch instance time and estimated cost (issue #12524).** The block of
every job a `klt sim --backend batch` invocation followed gains
`instance_time`: the single job's `environment.remote`, each `fleet[]` member
of a split corner run and each `shards[i].remote` of a split deck list. A
`run.jobs[]` entry of a `--resume` report carries the reading of the
invocation that followed that job. It is read from the fleet's launch and
completion records, not from `elapsed_seconds` (the runner's clock) or the
`client_*_at` times (the client's), both of which are unchanged.

| Field | Type | Meaning |
|---|---|---|
| `status` | `"complete"` \| `"partial"` \| `"unknown"` | whether every launch of the job has a valid completion record and the job is finished |
| `reason` | string \| `null` | why `status` is not `complete` |
| `estimated_instance_seconds` | number \| `null` | the job's total; `null` unless `status` is `complete` |
| `known_instance_seconds` | number \| `null` | the sum over the launches that have a record; a subtotal when `partial` |
| `source` | `"fleet_completion_record"` | where every second comes from |
| `basis` | `"launch_request_to_last_worker_status"` | what each record measures |
| `attempt_count`, `unknown_attempts` | integer \| `null` | launches listed, and those with no usable record |
| `attempts` | array \| `null` | `{launch_requested_at, status, reason, estimated_instance_seconds, instances, outcome, estimated_cost_usd}` per launch, oldest first; `status` is `recorded`, `no_instance` or `unknown` |
| `estimated_cost` | object | `{status, amount, known_amount, currency}`; `amount` is `null` unless every counted launch is priced, `currency` is `"USD"` |

Beside the list of jobs of a split run (`fleet[]` or `shards[]`),
`environment.remote.instance_time` sums them: `status`,
`estimated_instance_seconds`, `known_instance_seconds`, `source`, `basis`,
`estimated_cost`, plus `job_count`, `incomplete_jobs` and a positional
`jobs[]` of `job_id` and the fields above without `source` and `basis`, whose
member is `null` where the list has no job (a lost shard keeps its index). A
job id counts once. On `--resume` the sum covers the whole run: the run's
other jobs follow the listed ones in `jobs[]`, each with the reading the
invocation that followed it kept, or as `unknown` with
`reason: "job_not_followed"`. A resumed run that had more than its one
unsplit job has this sum at `environment.remote.instance_time` too, in place
of that job's own block. `status` is at most `partial` when a job may be
missing from the list. `environment.remote.run` gets no sum.

Every number is an estimate and is named as one; no field states an instance
launch time, a termination time or billed seconds. An unknown time is `null`,
never `0`, and a sum missing one is `null` with `status: "partial"` or
`"unknown"`: read `status` first. The read is one bounded, best-effort call
per job, changes no verdict or exit code, and copies no instance, image,
region or bucket identifier. The report written at collection often predates
the fleet's record; a later `--attach` follows the job again and reports it.
A `--resume` that replays a finished run reads nothing: it re-emits the
reading the run recorded. Additive fields only; no `schema_version` bump.
Callers must treat the field as optional: a report written by an older
client, by `--submit-only` or by another backend has none. See
[`docs/cli/sim.md`](cli/sim.md#batch-instance-time).

**Deck-list unit content hashes (issue #10397).** Each unit result in a
`klt sim` deck report carries five additive fields in `schema_version: 4`.
`output_sha256` maps every declared unit-relative output path to its raw-byte
SHA-256 or `null` for missing or unrecorded content. `stdout_sha256` and
`stderr_sha256` identify the captured stream bytes. `input_sha256` and
`include_sha256` map staged names to the declared input and include digests
from the completion key. A known empty map is `{}`.

Resume and recovery report the runner's recorded evidence. An older version
1 completion record supplies the output and closure digests and leaves the
stream digests `null`. A collected report from an older runner is completed
from the unit's verified completion record in that job's own download the
same way, with a `content_hashes_unavailable` diagnostic on each row no verified record could
complete (#11902). For a unit without completion evidence, both stream
digests and closure maps are `null`, and each declared output maps to `null`.
This includes partial streams recovered after interruption. See
[deck-list response](cli/sim.md#response) for the field definitions.

**Deck-list executing-host files (issue #12323).** Each unit result also
carries the additive `host_resolved_files`, in `schema_version: 4`:
`{"complete": <boolean>, "sha256": {<path>: <digest or null>}}` for the files
outside the unit directory that the deck loads through `.include`/`.inc`,
`.lib <file> <section>` and `pre_osdi`, hashed by the host that ran the unit.
Files under the PDK root are named `$PDK_ROOT/<relative path>`. `null` means
there is no evidence, which differs from a known empty map under
`"complete": true`. See
[the coverage and unknown cases](cli/sim.md#files-the-executing-host-supplied-12323).

**Deck-list worker-side reduction (issue #12336).** A unit that declares
`decks[].reduce` also carries the additive `reduce`, in `schema_version: 4`:
`{"status", "exit_code", "duration_s", "stdout", "stderr", "stdout_sha256",
"stderr_sha256"}`, where `status` is `pass`, `error`, `timeout` or `skipped` and
the other six are `null` for a reducer that never started. A reducer failure makes the unit
`status: "error"` with a `reducer_*` diagnostic. Refusals before anything runs
use the existing `command_approvals_missing`, `command_not_approved` and
`command_approvals_invalid` codes. A unit without `reduce` has no such field.
See [the worker-side reducer](cli/sim.md#reducing-large-outputs-on-the-worker-decksreduce-12336).

**Deck-list thread-pin provenance (issue #9908).** A `mode: "decks"` report
carries, for every run that launched units, the launch configuration a
corner report does:
`environment.threads_per_worker` (the pin klt launched each pending unit
with; absent when the ambient environment decided) and
`environment.ngspice_init` (`{source, lines, sha256}` of the init klt
generated -- `thread_pin` for the pin alone, `request` when declared
`options.ngspice_init` lines follow it; `null` when klt generated none, since
what ngspice then read, a unit's own staged `.spiceinit` or the host's
`~/.spiceinit`, is not observed). A single-job `batch` report -- the worker's
own, collected -- exposes both through
`environment.remote.worker_environment` (`threads_per_worker`, a
positive integer or `null`; `ngspice_init`, the same bounded shape as a
corner job's or `null`), read from the collected worker report -- for a
failed job that left a usable one too. A split report keeps each shard's own
`threads_per_worker` and `ngspice_init` beside its `unit_ids` on every
`environment.remote.shards[]` entry, on `--attach` as well, and carries
neither at the top level: one shard pins where another does not. When a job
is killed or fails before publishing a report (`batch_job_timeout`,
`batch_job_failed`), the client recovers both fields from the `launch` block
of its pool record ([#11552](https://github.com/2AMLogic/klayout-tools/issues/11552),
below). These are the same values the report would have carried, even when
no unit finished, in a blocking run, on `--attach`, and for each shard. A
collected report takes precedence over the record. Each field stays `null`
when the worker evidence for it is missing or malformed. Without a report,
the evidence is missing if the runner predates the launch block, the record
names another run's units, or the job's outputs were never collected. The
client's request is never used as evidence.

An explicit `options.threads_per_worker` on a deck list is a required runner
feature (issue #11400,
`decks[] options.threads_per_worker`, runner `0.10.8` or newer): a runner
that predates it drops the pin, so the submit is refused before launch under
`runner_version_check: "enforce"`, and under `warn` the report's
`environment.remote.runner_request_features` reads `status: "unsupported"`
with the row in `missing` while `worker_environment.threads_per_worker` stays
`null`. The fields describe the launch configuration. A caller init line or
a netlist `.control` command can override the pin afterwards. The fields
are additive and keep the same `schema_version`.

**Forwarded deck-list thread pin (issue #11748).** A `batch` deck-list job
that needs the implicit one-thread pin and ran on a runner predating it
carries `environment.remote.deck_thread_pin` (per job under
`remote.shards[].remote` for a split run): `{status, reason}`. `status` is
`forwarded` (`reason: null`; the instance added `set num_threads=1` to
`options.ngspice_init`), `unpinned` or `refused`; `reason` is then
`staged_spiceinit`, `runner_lacks_ngspice_init` or `pin_step_failed`. The key
is absent otherwise. When the job-wide pin is not supplied (some units may
still set their own),
`runner_request_features.missing` names `decks[] implicit thread pin` and
`status` is `unsupported`; a pre-launch refusal is
`batch_runner_feature_unsupported`, and a `warn` run carries
`batch_runner_request_feature_predated` with that name in `features[]`. See
`docs/cli/sim.md`, "Threads per worker". Additive; same `schema_version`.

**Deck-list pool width (issue #10710).** A `mode: "decks"` report's
`environment.max_workers` is the pool the worker ran, read from the worker's
own report or -- for a `batch` job killed before it published one
(`batch_job_timeout`, `batch_job_failed`) -- recovered from the pool record
(`pool.json` in the job's output root) the worker wrote before its first unit, which also
restores `mem_per_worker_mb` and `memory_cap` when the memory cap applied, and
whose `launch` block restores the thread-pin provenance above
([#11552](https://github.com/2AMLogic/klayout-tools/issues/11552)). A
runner image predating the record leaves `max_workers` `null`: unknown, never
taken from the request. A recovered width is compared with an explicit
`options.max_workers` exactly as a collected one is, so such a report can
carry `environment.remote.pool_diagnostic`. A split report carries each
shard's observed width as `environment.remote.shards[].max_workers`
(`null` when that shard's is unknown), on `--attach` as well, and its
top-level `environment.max_workers` is the one width every shard observed --
`null` when they differ or any is unknown, so the first slice's width is
never presented as the whole run's. `shards[].max_workers` is additive; the
top-level `max_workers` of a split report, formerly a copy of the first
slice's, keeps its type. No `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md), "The worker pool of a batch deck list".

`klt sim --backend batch --dry-run`'s `published_runner.images[]` entries
(issue #5851) gain the additive `ngspice_version` and `pdk_snapshot` fields
each AMI-manifest image publishes, `null` for a legacy entry — the same
identities the new pre-submit `engine_version` pin refusal reads. No
`schema_version` bump. See [`docs/cli/sim.md`](cli/sim.md)'s "`engine_version`
pin (#5851)".

**Why the published runner is `unknown` (issue #11336).** The same
`published_runner` object gains the additive `status_reason` string —
`"timeout"`, `"read_failed"` or `"invalid"` — exactly when a failed read of
the batch image pointer is why `status` is `"unknown"`: every attempt
outlasted `batch.image_pointer_timeout_s`; the read command exited non-zero
or could not start (credentials, profile and access errors included, so it
is never read as proof that no pointer is published); or a record was
fetched but is not a usable `eda-batch-image/1`. The key is absent for
`match` and `mismatch`, for a separate image profile such as
`ihp-sg13cmos5l` (nothing is read), and when images were read but no
version could be compared, so every payload that carried no such cause is
byte-identical to before. The `enforce` stderr warning names the same cause
and leads with its remedy. `batch.image_pointer_timeout_s` (default `5`,
then `$KLT_BATCH_IMAGE_POINTER_TIMEOUT_S`) bounds each attempt and a timed-out
read is retried once, so the read is bounded by twice the budget; nothing
refuses and no exit code changes. No `schema_version` bump. See
[`docs/cli/sim.md`](cli/sim.md), "Pre-launch check from the published batch
image".

**No bucket in batch reports (issue #3777).** `environment.remote` (and each
`fleet[]` member) no longer carries `bucket` on any batch verb. The bucket name
embeds the fleet's AWS account number and reports are committed as evidence.
`job_id` and `region` remain; see [`docs/cli/sim.md`](cli/sim.md) "Reports omit
the bucket".

**No cloud instance identity or submitter-side path in `klt sim` records
(issue #9187).** `environment.remote` (and each `fleet[]` member) carries no
`instance_id`, `availability_zone` or `ami_id`, on the `remote` backend and on
every batch verb that builds the block through `batch_environment`. The
`--job-status` payload's `instance` block forwards those three no longer, the
`--dry-run` response's `published_runner.images[]` omits `ami_id`, and an
off-host `klt sim` report no longer writes `environment.client_ngspice_binary`.
`job_id`, `region` and every provenance digest remain, and the pre-launch
runner-version messages name an image by PDK, region and runner version.
Records committed before the change are left as written; see
[`docs/cli/sim.md`](cli/sim.md), "Which machine ran it".

**No absolute client path in `klt sim` deck-list / command-list records
(issue #9226).** The `mode: "decks"` and `mode: "commands"` reports'
top-level `outdir` is the `{path, scope}` envelope rather than the
submitting machine's absolute artifacts directory (`schema_version` `4`;
see the envelope table under "Path fields: envelope vs. plain string"). A
client at `4` normalises a report collected from an older worker that
still wrote the absolute string, so stdout, `--report-out` and the Python
caller all see the `4` shape; records committed at `3` are left as
written. See [`docs/cli/sim.md`](cli/sim.md), "Resolving a list report's
`outdir`".

`klt erc` (issue #1968) is a partial exception on `pdk`: its `--pdk` selects
a built-in antenna-ratio limit table baked into `erc.py` itself (see
[`docs/cli/erc.md`](cli/erc.md)'s "Sky130 antenna-ratio limits"), not an
installed PDK directory resolved via `klayout_tools.pdk.find_pdk` the way
every other verb below populates this field — there is no `--pdk-root` for
`klt erc` to resolve against. Its `provenance.pdk.source` is therefore always
`"built-in"` rather than a filesystem-resolution method name, and `version`
is always `null` (no `SOURCES` stamp to read); `provenance.pdk` itself is
still `null` when `--pdk` was omitted, matching every other verb's
conditional population.

`klt ring-check --pdk` (issue #5650) is the same kind of exception: its
`--pdk` selects a seal-ring rule table baked into `seal_ring_rules.py`
(see [`docs/cli/ring-check.md`](cli/ring-check.md)), not an installed PDK
directory resolved via `find_pdk`, and there is no `--pdk-root` for it to
resolve against either. In `--pdk` mode `provenance.pdk` is therefore always
`{"name": "<pdk>", "source": "built-in", "version": null}`; in `--layers`
mode (no `--pdk`) it is `null`, matching the conditional-population
convention above.

`klt erc`'s `provenance.deck` (issue #2204) is, by contrast, populated
exactly the way every other `--deck`-taking verb below populates it (the
same `{name, content_hash, released}` shape) once `--deck` selects a curated
deck — see "Deck-driven device-marker auto-detection" in
[`docs/cli/erc.md`](cli/erc.md). Before that issue this field was always
`null` for `klt erc` (it applied no rule/model deck at all); `--deck` is
optional and independent of `--pdk`, and `provenance.deck` stays `null`
when it is omitted, matching this field's own conditional-population
convention everywhere else.

`klt erc` also carries one **extra** key no other verb emits (issue #2036):
`provenance.spec`, shaped `{content_hash, canonical_content_hash}`, with
`content_hash` exactly like `input`'s below and both `sha256:`-prefixed. An ERC run is validated against *two* inputs,
not one — the layout (`provenance.input`) and the stackup/vias/nets/ties
spec file — and its verdict is only meaningful relative to the declarations
it was run with, so pinning the layout alone leaves a committed report
re-verifiable only halfway: edit the spec (drop a `ties` entry, re-point a
`layer`) and the report goes on asserting a verdict for declarations it
never saw. The top-level `spec` field is the spec's *path*; this is its
content. It is a verb-local field, not a `build_provenance()` parameter —
the same choice `klt lvs` made for its own second input
(`environment.reference_sha256`).

`provenance.spec.content_hash` is the SHA-256 of the spec file's raw bytes.
`provenance.spec.canonical_content_hash` (issue #12244, additive) is the
SHA-256 of the **parsed** spec without its documentation, serialised as
compact JSON with `,`/`:` separators and ASCII escapes.

- Removed: the `_comment` key of every spec object in which
  [`klt erc` accepts it](cli/erc.md#spec-file), with its whole value.
- Kept: every other key and value. That includes a `_comment` key inside
  `nets[].expected_conductor_boxes`, which is keyed by `stackup` role name,
  so there it names a role.
- Spec fields and the role keys in `expected_conductor_boxes` are sorted.
  Array order is significant. Objects supplied where ERC expects a scalar
  retain their key order. For example, ERC stringifies an object-valued tie
  name, so sorting that object's keys can change the tie's work identity.
- Whitespace and annotation edits do not move the hash. Changing another
  value, including rewriting `1` as `1.0`, does.

`klt erc` takes both hashes from the one read of the file whose declarations it
grades, and `klt signoff` does the same for the revision it verifies, so a save
during either cannot pair one revision's verdict with another's hash.
`_comment` values are opaque to `klt signoff` too: a number there that
overflows (`1e400`) or is nonstandard (`NaN`) is ignored. Such a number
anywhere else makes the spec unreadable, even when a later occurrence of the
same key replaces the value containing it.

It is `null` only for a document nested too deeply to walk, and absent from
reports written before issue #12244. `klt signoff` item 11 accepts the spec
on disk when **either** hash matches; `klt erc --check` (cheap mode) compares
`content_hash` alone.

`klt lvs` carries its own extra key on the same footing (issue #2693):
`provenance.pin_order_sources`, present **only** when `reference.form` is
`"gate-level-verilog"`, is one `{library, path, cells, sha256}` record (plus
`includes` when the library `.include`s other files) per
`.spice`/`.cdl` pin-order file the run actually read, in read order
(`library: null` for a `reference.pin_order_files` entry, which belongs to no
named library). That form resolves each instantiated cell's pin order from a
PDK library rather than from the reference netlist, and a macro-backed design
resolves **several** libraries — the standard cells' aggregate file plus one
file per instantiated hard macro — so `provenance.pdk` alone cannot answer
"where did this cell's pin order come from". Like `klt erc`'s `spec`, it is a
verb-local field rather than a `build_provenance()` parameter, and it is
omitted entirely (never an empty list) for every reference form that reads no
pin-order source. A file under the resolved PDK root is recorded as the
string `"$PDK_ROOT/<relative>"` (issue #5812) rather than an absolute host
path, so a committed report does not leak where the PDK is installed (the PDK
identity is in `provenance.pdk`); a file inside the request's checkout is the
`{"path": "<repo-relative>", "scope": "repo"}` envelope every other input path
of the report uses (issue #9778), which `klt lvs --check` resolves from the
committed report's own repository, so the report verifies from any clone. A
file in neither scope (or with no checkout at all) stays absolute unless the
request sets `portable_paths: true`, which records it as
`{"path": null, "scope": "external"}`; that digest is then `unverifiable`
under `klt lvs --check` unless `--pin-order-file INDEX=PATH` supplies the file
or `--skip-external-pin-order` waives it (issue #9886). Both
`reference_conversion.pin_order_files`
and the library's hashed `includes[].path` entries follow these rules. The
schema accepts both string and envelope paths at these fields. See
"Digital gate-level LVS" in the [LVS CLI reference](cli/lvs.md).

Since issue #8493 the same token is how `klt drc --engine klayout` records the
deck it ran (`deck`, `native_deck.deck_file`) and `klt lvs --engine
klayout-runset` its runset (`deck_file`, `provenance.runset.deck_file`) when
the script sits inside the resolved PDK root -- whichever way that root was
given: `--pdk-root`, `$PDK_ROOT`, or the install the deck was found in. A
script outside the root stays absolute, as does a relative `--deck-file` echo.
`--check`/`--rerun` expand the token on the verifying host (its `--pdk-root`
first, then the recorded variant's install, then `$PDK_ROOT`), so a committed
report verifies from a relocated PDK mount; a report written before #8493
carries the producing host's absolute path and keeps verifying unchanged.
Same field types, no `schema_version` bump. See
[`docs/cli/drc.md`](cli/drc.md)'s "--check" and
[`docs/cli/lvs.md`](cli/lvs.md)'s "klayout-runset".

`klt pdk find --portable-paths` (issue #11261) writes `root` as `"$PDK_ROOT"`.
Asset targets and dangling link locations inside the store use
`"$PDK_ROOT/<relative>"`, preserving short in-store aliases. External targets,
external link locations and competing install roots (`ambiguous_roots[].root`)
use `~/...` under `$HOME` and `null` elsewhere. A `resolved_via` label uses
the home-relative search root when available, or just the search step for
an absolute location outside home. The report carries
`portable_paths: true` and passes `klt env-provenance lint-envelope` with an
empty allow-list; the default report is unchanged and `klt pdk env` keeps
absolute paths. See [`docs/cli/pdk.md`](cli/pdk.md)'s "Committable paths".

`klt lef-abstract` writes its `tech_lef` the same way since issue #9155: the
tech LEF it read, relative to the root `find_pdk` resolved for
`provenance.pdk` -- whichever way that root was given -- so a report written
from a repo-relative invocation passes `klt env-provenance lint-envelope` as
emitted. A report written before #9155 carries the producing host's absolute
path. Same field type, no `schema_version` bump. See
[`docs/cli/lef-abstract.md`](cli/lef-abstract.md)'s "Tech-LEF plumbing".

`klt signoff` emits **no** `provenance` block of its own — it resolves no
PDK, applies no deck, and reads no single input stream; the evidence it
aggregates carries its own. Its two doc-parsing modes (`--manifest`,
`--fleet`) do, since issue #2176, carry the half of that block they *can*
answer, under a separate top-level `build` key: `{version, package_version,
git_commit, git_tag, dirty, is_release}`, the same identity `klt version
--format json` reports and the same `build_identity` source
`provenance.klt_version` is resolved from. A tier report is committed and
read back later, and "which build graded this" bounds what the verdict could
have checked at all — those modes grade a doc-derived item list against
rules compiled into the running build, and `--tiers-doc`/`$KLT_TIERS_DOC`
lets the two be different versions (each T1 item's `graded_by_build` says
whether this build had rules for it; a cited item that it did not renders
`unmet`/`ungradeable_by_build` rather than borrowing a pass). Both fields
are additive — new keys, and a new value in the existing `reason` enum —
and earned no `schema_version` bump on either mode. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "An overridden doc can outrun the
build" and "Which build graded this".

Issue #2202 closes the reverse direction of the same skew with one more
additive key, `build_t1_item_count` (top-level in `--manifest`, per
`blocks[]` row in `--fleet`): how many T1 rows this build's *own* shipped
doc would have rendered, beside `t1_item_count`'s how many the parsed doc
did. A doc *older* than the build produces no wrong verdict — every
rendered row is correctly graded — but the report is silent about the items
it never listed, so `tier: "T1"` on a 9-item checklist reads exactly like
`tier: "T1"` on an 11-item one. `null`, never a fabricated number, when this
build cannot read its own doc, for the same reason `graded_by_build` claims
no divergence it cannot prove. A new key on an unchanged shape: no
`schema_version` bump on either mode. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "A doc the build has outrun".

Issue #9617 adds one more value to the `--manifest` report's existing
top-level `findings[]` (and, carried verbatim, to a `--fleet` `blocks[]` row's
`findings`): `{"finding": "unmatched_evidence_key", "key": "<the key as
written>"}`, one per manifest `evidence` key that no graded row reads — a
typo, an item id the tiers doc does not list, the other kind's partition
qualifier, or a combined-stream key such as `"3.top"` that no row exists for.
Such a key used to be dropped silently. It is report-only: no row, `tier`,
count or exit code changes, and a manifest whose keys are all read yields a
report byte-identical to before (`findings` stays omitted when empty). A new
value in an existing member on an unchanged shape: no `schema_version` bump
on either mode. See [`docs/cli/signoff.md`](cli/signoff.md)'s manifest
`evidence` field.

Issue #2718 lets T1 items 1, 2, 9 and 10 accept an artifact-anchored
`generic` envelope. The additions are: an optional `t1_item` key on the
generic envelope; a conditional `citation.artifact_binding` object, present
only on such a citation; and two new values in the existing `reason` enum,
`unanchored_evidence` and `wrong_item`. A native citation for those items
grades and renders exactly as before. A bare generic envelope cited for
them was already `unmet`, and its `reason` changes from `wrong_kind` to the
more specific `unanchored_evidence`. No `schema_version` bump. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "Items 1, 2, 9, and 10: bind them
to an audited artifact".

Issue #2844 adds `klt signoff --attest {1,9,10}`, which produces that
envelope, and restricts items 1, 9 and 10 to it. A native citation for those
three now renders `unmet`/`wrong_kind`, an existing `reason` value; this is a
**grading-rule change**, recorded in `CHANGELOG.md`, not a shape change, so
no `schema_version` bump (the `build.grading_ruleset_id` hash moves, which
is what it is for). `citation.artifact_binding` gains an optional
`attestation` object when the cited envelope came from `--attest`. Item 2 is
unchanged in grading; issue #4188 adds a producer for it,
`klt signoff --attest 2 --input STREAM [--generator CMD --regenerated-hash H
[--hash-kind {bytes,geometry}]]`, emitting the same `generic` envelope with
`attestation.checks[]` entries `stream_readable`, `top_cell_non_empty` and
`dbu_on_grid`, `provenance.klayout_version` populated, and an optional
`provenance.regeneration` (additive; no `schema_version` bump). The
inventory-driven producers — `klt signoff --attest ITEM` for items 1, 8, 9
and 10 (issue #5690) — populate `provenance.klayout_version` the same way:
the `klayout` build resolved into the attesting `klt` process (`null` when
`klayout` is not importable). That is *not* automatically the engine a
declared `checks[].argv` command that imports `klayout.db` ran against (issue
#8201): the command runs with the attesting venv's `bin` stripped from `PATH`,
so it imports whatever `klayout` its own resolved interpreter has, and the two
agree only when that interpreter carries the same `klayout` version klt
resolved — for a bare `python3`, whichever comes first on the caller's `PATH`
after the strip; outside a venv that `PATH` is unchanged, which is no guarantee
of agreement either
([cli/signoff.md](cli/signoff.md#item-2-declared-checks-optional---inventory-issue-4767),
"Pinning `klayout` for item-2 regeneration"). Like `klt_version`, it is
a version string in the `--check`/`--rerun` exclusion set, so committed
evidence re-checked across a klayout upgrade still reports `match`. Both
producers also write `provenance.klt_git_commit` and
`provenance.klt_reinstall_spec` (issue #8347; additive, no `schema_version`
bump) from the same helper and with the same semantics as every other
envelope (see the `provenance` field list below): `null` when the build
identity is unknown, never fabricated. Both are in the same exclusion set, so
evidence committed before #8347 (without them), or minted under a different
commit, still reports `match`; `build_drift` and `--require-build-match`
still compare `klt_version` only. The inventory `--attest` reads is its own versioned contract —
see "A versioned *input* contract" below.

Issue #3044 adds an optional `provenance.input.paths` set form to that
envelope and, on its citation, an additive `artifact_binding.members` list
(`[{path, content_hash, status}]`, since issue #11247 with a `reason` on
`unverifiable` working-tree rows; the item's `detail.artifact_binding.members`
when unmet). Single-path citations are byte-identical to before. No
`schema_version` bump.

Issue #11247 gives the `unverifiable` rows of that list an additive
`reason` (no `schema_version` bump): a set binding whose member could not be
re-hashed from the grading context used to render the bare `status`, so a
`klt signoff --attest 1` envelope over an inventory nobody `git add`ed
graded `unverifiable_provenance` with no stated cause while `--attest`
itself passed. `reason` is the issue #9471 vocabulary a single-path
binding's one member already carries — `untracked` (the graded checkout's
git index does not track the member, the grading basis since issue #5857;
`git add` and commit it), `not_found`, `unreadable`, `unresolvable_scope`,
`no_recorded_hash` — asked of each member separately, so with mixed causes
no cause is hidden. The unmet item gains `detail.hint`, the remedy the first
reasoned member's `reason` implies (the same text the single-path refusal
carries). `verified` and `stale` rows keep their shape, a Git member's row
(whose blob is read from an object database, not a working tree) carries no
`reason`, a `met` citation is byte-identical to before, and the verdict,
`citation: null` and the exit code do not change. The attested-checks
re-hash (`attestation.checks[]` `present` entries, issue #4197) reports its
`unverifiable` members the same way, with the same `hint` unless a glob
refusal (issue #10732) already named its own. See
[`docs/cli/signoff.md`](cli/signoff.md)'s `unverifiable_provenance`.

Issue #2887 adds an optional `provenance.regeneration` object
(`{generator, regenerated_hash}`) to an item-1/2 artifact-anchored
`generic` envelope. `klt signoff` never executes `generator`. On a matching
claim the citation's `artifact_binding` gains a `regeneration` object
(`{generator, regenerated_hash, executed_by_klt: false}`). A mismatched
claim renders the new `reason` value `stale_artifact`, and a malformed one
renders the existing `unanchored_evidence`. An envelope that makes no
claim grades and renders exactly as before. No `schema_version` bump.

Issue #5640 adds the item-1 coverage floor to the manifest grader: an
item-1 `generic` citation whose envelope enumerates at least one `present`
file in `attestation.checks[]` but declares neither
`provenance.input.paths` nor `provenance.input.records` (the pre-0.9.0
producer's inventory-only binding; the records reference is the record
format's per-member binding, issue #5945) renders the new `reason`
value `provenance_narrower_than_attested` with `detail` naming the breadth
gap (`missing`, `attested_members`, `bound_paths`). Post-#4764 envelopes,
hand-written envelopes without an `attestation` block, attestations with no
`present` check, and items 2, 8, 9 and 10 (single-artifact binding by
design) are unaffected. A new value in the existing `reason` enum, additive
like #2718's: no `schema_version` bump. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "Item 1's coverage floor".

Issue #3743 adds three additive, optional fields (no `schema_version`
bump; absent they change nothing): `provenance.regeneration.hash_kind`
(`"bytes"` default, or `"geometry"` to compare `regenerated_hash` with the
timestamp-independent layout geometry digest; echoed in the disclosure only
when `"geometry"`; unknown values are `unanchored_evidence`); `local_only`
(boolean) on an attestation-inventory command, also echoed on the emitted
`attestation.checks[]` entry; and `skipped_checks[]` in the
`klt signoff --attest --check` response, listing `local_only` commands that
were not run. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "Items 1 and 2: attesting that
the artifact was regenerated".

Issue #8413 adds `takes_candidate` (boolean) on an attestation-inventory
command of items 1, 8, 9 and 10 — item 2 refuses it — also echoed on the
emitted `attestation.checks[]` entry, and the `error` value
`candidate_mismatch` on such an entry: the command exited `0` while its own
run changed the envelope it was handed to audit (`exit_status` is `0`,
`passed` is `false`). Such a command runs after every unflagged one with the
envelope being minted staged for it as `$KLT_ATTEST_CANDIDATE`; the scratch
path never enters the envelope. Additive, no `schema_version` bump; an
inventory without the flag mints the bytes it always did. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "A command that audits the
committed baseline".

Issue #5460 adds an optional `check` object to a `drift[]` entry of the
`klt signoff --attest --check` response, naming the `attestation.checks[]`
entry the entry is about: its `role`, then the check's own kind (its `check`
value — `present`, `command`, `stream_readable`, …) when it carries one,
then whichever identity keys that check kind carries — `path` (a `present`
file check), `target` / `name` / `testbench` (a `command` or `recorded_hash`
check), `row` (an item-8 citation check), `corner` + `metric` (an item-8
metric check, one per corner × metric). The kind comes first so checks of
one role that carry no other identity key stay pairwise distinct — the three
`layout` stream checks of item 2, for example, are named by their kind alone.
A check with no identity key beyond its kind — item 9's `pdk` / `tools` pins
(`{"role": …, "check": "pin"}`), a top-level `cold_start`
(`{"role": "cold_start", "check": "command"}`) — stops there. **Additive; no
`schema_version` bump**: `field` stays the dotted positional pointer
(`attestation.checks.17.content_hash`) it has always been, and `committed` /
`fresh` are untouched, so a consumer that never reads `check` sees the bytes
it saw before. The key is **absent** on an entry that names no single check —
a whole-list `attestation.checks` entry (the index-by-index diff only applies
when both lists have the same length, so an inventory that *gained or lost* a
file still yields one whole-list entry), a `status` entry, anything outside
`attestation.checks`, and every `drift[]` entry the other `--check` verbs
produce. `--format text` renders it as a bracketed label after the pointer
(`attestation.checks.17.content_hash  [testbench present
sim/bin/sim_common.py]:`) so
a CI log names the file that moved without a second lookup — the index alone
is not even stable, since file-presence checks are sorted by path. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "CI usage: `--check`".

For item 1, `klt signoff --attest 1 --check` adds `shape_mismatch` when
the committed and fresh `provenance.input` key sets differ. Alongside
`field`, `keys_committed` and `keys_fresh`, it reports `attested_klt_version`
from the committed envelope (`null` when unrecorded) and `checking_klt_version`
from the running checker. Its `note` explains how to check with the recorded
producer or regenerate with the checker. The response has `status: "drifted"`,
exit 3, and a `drift[]` entry for each difference, including changes to evidence.

Issue #5463 adds two more additive, optional fields on the same principle (no
`schema_version` bump; absent they change nothing): `documented_argv` on an
item-9 `cold_start` in an attestation inventory — the full invocation that
reproduces a bench whose declared `argv` only validates it, recorded and never
executed — and, on the emitted `attestation.checks[]` entry for such a command,
`reproduces: "validates"` plus the `documented_argv` verbatim. A cold start
that does not declare it emits the entry it always did, so committed envelopes
show no `--attest --check` drift, and item 9's `status` and T1 grade are
unchanged either way. The two fields also appear on the matching
`skipped_checks[]` entry, taken from the current inventory rather than the
committed envelope. The key is refused (exit `1`) on any non-item-9 command.
See [`docs/cli/signoff.md`](cli/signoff.md)'s "A cold start that only
validates its bench".

Issue #5641 lets an item-9 `testbenches[]` entry declare its `cold_start` as a
**list** of named commands as well as the single object it always took
(additive; no `schema_version` bump): each member `{name, argv, ...}` — `name`
a non-empty string, unique within its entry; anything else refused, exit `1` —
yields its own `command` check (`role: "cold_start"`) carrying `testbench` and
`name` alongside the usual `argv`/`cwd`/`exit_status`/`passed`, and the entry's
file is still inventoried exactly once (one `present` check). An entry with a
single-object `cold_start` — or none, under a top-level one — emits the checks
it always did, with no `name` key, so a committed envelope re-checks `match`
unchanged. Because `name` joins the carried-check identity, `--attest --check`
and `--skip-local-only` deliver a `local_only` member's committed outcome to
the right member even when two members under one path declare identical
`argv`. Members are emitted in `name` order after benches sorted by path, so
check order does not depend on inventory listing order. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "Several cold starts over one file".

Issue #5563 adds the optional `resolved_from` field to an item-9 `pin` entry
in `attestation.checks[]` when at least one pin in that check uses a reference.
It maps each referenced leaf name (`name` or `revision` for the `pdk` role,
the tool name for the `tools` role) to its declared `{"from", "key"}` object.
On a passing check, the corresponding leaf in `value` holds the resolved
string. A literal-only check omits `resolved_from`. This field is additive
and requires no `schema_version` bump. See
[A pin declared by the file that owns it (issue #5563)](cli/signoff.md#examples).

Issue #9694 adds an additive `pin` check with `role: "unrecognized"` to an
item-9 `attestation.checks[]`: one per key under `pins` other than `pdk` and
`tools` (so `exceptions` included), sorted by `key`, shaped
`{"check": "pin", "role": "unrecognized", "key": "<name>", "passed": true,
"ignored": true}`; `key` is the inventory's original string (only the
`--format text` line escapes it). It states that klt does not read the key -- it is not
validated and not compared with cited evidence -- and never fails the
attestation; `ignored: true` marks a check that was reported, not graded. The
key's value is not echoed. An inventory whose `pins` has only `pdk` and `tools`
emits none, so its envelope is unchanged; no `schema_version` bump. An envelope
committed before this check existed re-checks as `drifted` (the whole-list
`attestation.checks` entry) until re-attested.

Issue #11262 adds the additive top-level `failed_commands` list to the
`klt signoff --attest --check` response (items 1, 2, 8, 9 and 10; no
`schema_version` bump), so a gate can tell a failed declared command from
input drift without matching a command's output: the two share
`status: "drifted"` and exit `3`. It holds one entry per `command` check
this run ran, or served from the ledger, and did not pass — `[]` when none
did — shaped `{"role", "target"?, "name"?, "testbench"?, "argv", "cwd",
"exit_status", "error"?}`; `error` is the check's own token where it carries
one (`timeout`, `launch_failed`, `candidate_mismatch`). A `local_only`
command carried under `--check` did not run and is never listed (it is under
`skipped_checks`), nor is a non-command failure (presence, pin, hash).
`status`, `drift[]`, `fresh_status` and the exit code are unchanged. See
[`docs/cli/signoff.md`](cli/signoff.md)'s "CI usage: `--check`".

Issue #5963 adds two additive, optional keys to a **file-backed**
`evidence[]` entry of the `klt signoff --manifest` request (no
`schema_version` bump; absent they change nothing): `artifact_manifest`
(repo-relative path to a committed artifact-store `*.manifest.json`) and
`artifact_member` (the manifest entry's `name`). For a `yield` entry whose
samples document is not on disk, the grader takes the recorded `sha256` of
the named member — `artifact_member`, else the entry whose `name` matches
the report's own `samples` reference (exact, then a single basename match)
— as the live hash the `content_hash` pin compares, reading only the
committed manifest: no broker, no network, no subprocess, so the grade
stays a pure function of the git tree. The citation discloses the basis
(`content_hash_basis: "artifact_manifest"`, additive like issue #4893's
`"evidence_file"`) and reports `input_verified: null` — the bytes were not
re-hashed. A store-resolved hash never supplies a verdict (operator ruling
2026-11-17, option `a`): the envelope itself stays committed and
file-backed. An unreadable/invalid manifest, a missing, duplicate-named or
basename-ambiguous member leaves the hash unresolved with a named reason in
`content_hash_unresolved` (`manifest_unreadable`, `manifest_invalid`,
`member_missing`, `duplicate_member`, or `ambiguous_member`). For any of
these failures, a pinned unmet item carries the same object in
`detail.content_hash_unresolved`. A non-string store-pin value or either
store-pin key on a command-backed entry yields `invalid_evidence` for that
item. A samples file present on disk always wins; entries that name no `artifact_manifest` are byte-identical to
before. See [`docs/cli/signoff.md`](cli/signoff.md)'s "Citing an object in
the artifact store".

Issue #12439 adds `mode: "store"` and `entries[].uri` to the schema-1
broker-backed `klt artifact verify MANIFEST --format json` result and
the standalone verifier. The URI contains the full logical key. Each
row identifies the object by `uri`, `name`, `size` and `sha256`. Only
`status: "ok"` on the exact row records a successful store read. A
completed report's counts and overall status must agree with its rows.
Each row needs a positive integer size, a URI whose key names its SHA-256
and a `name` field (`null` for an unnamed object). An unrelated failure
can leave the layout row `ok`. An error envelope,
`mode: "local"`, a schema check, a manifest alone or an older report
lacking the mode or URI cannot supply that observation.

For [offline item 2](cli/signoff.md#grading-a-store-held-layout-offline),
mint with `klt signoff --attest 2 --input layout/top.gds`. Recheck against
the same file with `--check`. The file-backed block entry adds
`artifact_verification` (report path) alongside `artifact_manifest`
(the path used in the store verification), `file` (the passing envelope)
and the required `content_hash` pin. All three files must be tracked.
The attestation's single repo-scoped path must match one entry name
exactly. The envelope and block pin both bind `sha256:<entry.sha256>`.
An identical release asset, untracked rebuild or regeneration claim
cannot replace the report. Conflicting tracked bytes, ambiguous layout
entries and same-partition physical report mismatches still withhold credit.

When grading uses that observation, `citation.content_hash_basis` is
`"artifact_verification"` and `citation.artifact_verification` carries
`{report, manifest, mode: "store", uri, name, size, sha256, status: "ok",
layout_read: false}`. Both `citation.input_verified` and
`citation.artifact_binding.input_verified` remain `null`. The text report
also identifies the prior verification and says the grader did not read
the layout. This makes no claim about current availability. A fresh
re-hash of tracked or fetched bytes can report `true`. Passing the same
manifest via `--artifact-manifest` requests a live fetch, whose failure
cannot be overridden by a prior result.

`klt erc` since issue #2183 also carries a second verb-local key,
`provenance.devices`: one entry per `devices[]` spec declaration (`{name,
body_layer, on, body_area_um2}`), `[]` when none were declared. A
`devices[]` entry subtracts a drawn device body's region from a declared
conductor role before connectivity is registered — it changes which nets
exist, and so which findings are reachable — and `body_area_um2` reports
the area each declaration *actually* removed — the marker intersected
with the declared role's own conductor region, not the marker layer's own
area (issue #2226) — so a declaration that subtracted nothing is
distinguishable from one that bit, whether it named the wrong role or
matched no geometry at all. Same rationale
as `provenance.spec` above: a report whose verdict depends on a
transformation of its input has to say what the transformation did. See
[`docs/cli/erc.md`](cli/erc.md)'s "Device bodies are not wires".

When `--deck` selects a curated deck (issue #2204), every
`provenance.devices` entry — both hand-declared and deck-detected — gains
two additional keys: `source` (`"declared"` vs `"deck"`) and
`superseded_by` (the hand-declared device name that pre-empted a
deck-detected carve-out for the same role, `null` otherwise). A
deck-detected device whose conducting-body layer matches no declared role
is still listed (`"on": null`), so a mis-scoped spec is visible rather than
silently invisible. Both new keys are **additive and conditional**: a run
that omits `--deck` produces `provenance.devices` entries with the pre-#2204
4-key shape, byte-identical to before this issue — no `schema_version`
bump, matching this block's own additive-envelope convention. See
[`docs/cli/erc.md`](cli/erc.md)'s "Deck-driven device-marker
auto-detection".

Issue #2524 adds a third verb-local key on the same principle,
`provenance.net_exclusions`: one entry per `nets[]` spec declaration that
carried `unlabelled_allowed_boxes` (`{net, boxes, excluded_islands,
excluded_area_um2}`), `[]` when none did. That key subtracts caller-declared
regions — legitimate unlabelled fill on a role a net declared it owns — from
the unlabelled remainder the `erc.unlabelled_conductor` finding is graded
on, so a declaration *suppresses a finding*, and the two `excluded_*` values
report what it actually removed. Same reasoning as `provenance.devices`'
`body_area_um2`, one level up: without the echo, two runs of the same layout
disagree about a finding with nothing in either payload to say why, and a
box over empty space is indistinguishable from one that bit. See
[`docs/cli/erc.md`](cli/erc.md)'s "The remainder gates".

Issue #4374 is additive on the same surface: an `erc.unlabelled_conductor`
finding now populates `islands[]` (previously `null` for that rule) with
`{bbox, layer, shape_count, kind}` entries, `kind` being `"device_connected"`
or `"floating"`; the optional spec key `nets[].unlabelled_allow_device_connected`
(default `false`) excuses the former; and a `provenance.net_exclusions` entry
gains `allow_device_connected` / `excluded_device_connected_islands` only when
that key is declared. Nothing is renamed or removed and `schema_version` is
unchanged.

Issue #10716 is additive on the same surface, for one rule and one
condition: a metal `erc.supply_short` (one whose finding carries
`via: "metal"`). Its `bbox` and `layer` go from `null` to the merged
island's extent and dominant `stackup` role -- the `erc.unconnected_net`
island convention -- and it gains `labels` (per name, the label positions on
the island), `label_count`, `path` (the role and box of each shape on *a*
shortest conductor path between the closest pair of a `net` label and an
`other_net` label), `path_shape_count` and `path_bbox`. The lists are
capped -- 16 labels per name, 256 shapes keeping the path's first and last
half -- and the count fields carry the true totals. No finding is added,
removed or regraded, `islands` stays `null`, `erc.multiply_driven_net` from
the same check keeps its `null` location, and a layout with no metal short
produces a byte-identical report. The one visible change to an existing
field is that `bbox`, so a report committed with a metal short before this
change reads `drifted` under `klt erc --check --rerun`. `schema_version` is
unchanged. See [`docs/cli/erc.md`](cli/erc.md)'s "Locating a metal
`erc.supply_short`".

Issue #8931 is additive on the same surface, and opt-in twice over: a spec
must declare the new top-level key `rail_bindings` *and* the run must select
`--deck gf180mcu` before any of it is reachable. A spec that does not
produces a byte-identical report, `schema_version` unchanged. What it adds:

- one `erc_findings[].rule` value, `erc.supply_domain`, whose entries carry
  five keys no other rule populates: `foundry_rule` (`"DF.15a"` /
  `"DF.15b"`), `instance`, `bound_rail`, `net_state` (`"wrong_rail"`,
  `"net_unnamed"`, `"net_unresolved"`) and `device_markers`. The last two
  `net_state` values are the **unknown** states — the contacted net could
  not be confirmed as the bound rail — and are reported as findings so an
  unconfirmed deep-well supply never reads as a pass.
- `erc_coverage` entries under the same domain: `checked` identities of the
  form `erc.supply_domain:["DF.15b","VDD"]`; `skipped` reasons
  `mv_device_unresolved` (an NCOMP under a marked 10 V device, which the
  foundry rows do not cover — neither passed nor failed) and
  `contact_layer_not_declared`; `inapplicable` reasons `rail_not_bound` and
  `no_checkable_geometry`.

See [`docs/cli/erc.md`](cli/erc.md)'s "Deep-well supply assignments".

Issue #2415 adds a fourth, `provenance.label_layers`: one entry per
`stackup` role that declares a `label_layer`, in stackup order (`{name,
label_layer, label_text_count}`), `[]` when no role declares one. Always
present on a successful report. `label_text_count` counts text
*occurrences* on that layer across the analysed top-cell hierarchy (each
repeated string and each child-cell instance separately), before any
conductor-overlap filtering. A declared label layer carrying no text
otherwise surfaces in the JSON only as `erc.unconnected_net` and `null`
gate nets — indistinguishable from a real supply defect — while its
issue #2401 warning goes to stderr, which a committed report does not
capture. `0` means no text was present (usually, not provably, a
mis-transcribed layer/datatype); a positive count does not show that the
labels touch the intended conductor. Evidence only — no finding, status
or exit-code change. Additive, no `schema_version` bump; a report
predating #2415 lacks the key, and a reader must treat that absence as
"evidence not recorded", not as an empty array. See
[`docs/cli/erc.md`](cli/erc.md)'s `provenance.label_layers` row.

`klt power` (issue #2349) emits the block for the same two-input reason
`klt erc` does — its IR/EM verdict is a joint function of the layout
*and* the spec's `stackup`/`vias` sheet-resistance and EM declarations,
its `pads`, and its `current_model`, none of which a committed report
could otherwise be re-verified against. `provenance.pdk`/`provenance.deck`
are always `null` (the verb resolves no installed PDK and applies no deck
— the spec declares its electrical numbers directly); the layout is
pinned under `provenance.input` and the spec under the same verb-local
`provenance.spec` `{content_hash}` shape `klt erc`'s issue #2036 added,
so a caller reads both verbs identically. It adds one verb-local key of
its own, `provenance.top_cell`: the solved network is `LayoutToNetlist`'s
output *for one cell*, and a stream can hold several. See
[`docs/cli/power.md`](cli/power.md)'s "Provenance".

`klt wave build`/`klt wave query` (Epic #1585) also emit this block, but
for a different reason: neither resolves a PDK nor applies a rule deck (a
waveform trace has neither), so `pdk`/`deck`/`klayout_version` are always
`null` for both verbs — `klt_version` and `input.content_hash` (the trace
file's hash for `build`, the store file's hash for `query`) are what
still earn the block its keep, the same reproducibility role it plays for
every other verb below. See
[`docs/design/waveform-query-contract-spike.md`](design/waveform-query-contract-spike.md)
section 2 and [`docs/cli/wave.md`](cli/wave.md).

PCell generators in `klt gen` and `klt gen-compose` (issue #2035) derive
geometry from parameters. Their `provenance.deck` and `provenance.input` are
`null`. Their `provenance.pdk` identifies the installed PDK and mirrors the
report's top-level `pdk`. PCell generator reports also carry the top-level
`subcell_naming_scheme` (issue #5808), a string id for the sub-cell naming
scheme or `null` when none remains.

[`klt gen cmos_row`](cli/gen-cmos-row.md) reads a SPICE netlist. Its
`provenance.input` has role `netlist` and hashes the exact bytes used to
generate the row. The top-level `pdk` names the family whose curated rules
supply the geometry. Both `provenance.pdk` and `provenance.deck` are `null`.

Both generator commands record `klt_version` and `klayout_version` so a
consumer comparing generated geometry can identify a change of tool version. **Generator geometry itself is
not guaranteed stable across releases before `1.0`** — only this block's
shape is covered by the additive-envelope guarantee above; see
[`docs/cli/gen.md`](cli/gen.md)'s "Semantics and guarantees" section for the
stability statement, concrete precedents, and drift-detection guidance, and
[`docs/cli/gen-compose.md`](cli/gen-compose.md).

```json
"provenance": {
  "klt_version": "0.4.2",
  "klt_git_commit": "<full sha> | null",
  "klt_reinstall_spec": "klayout-tools==0.4.2 | null",
  "klayout_version": "0.29.8",
  "pdk": {"name": "sky130A", "source": "volare", "version": "<stamp>"},
  "deck": {"name": "sky130", "content_hash": "sha256:<hex>", "released": true},
  "input": {"content_hash": "sha256:<hex>", "role": "layout"}
}
```

- `klt_version` — the running `klt` build identity (issue #2090), resolved by
  `build_identity.build_version()` exactly like `klt --version` and
  `klt version --format json`'s `version`: `X.Y.Z` for a confirmed clean
  release, `X.Y.(Z+1).devN+g<12-char sha>` for a post-tag build (or
  `X.Y.Z.devN+g<sha>` before the base version is tagged), an additional
  `.dirty` for uncommitted changes, or `X.Y.Z.dev0+unknown` when no git
  provenance can be recovered. Since issue #2823 this is the built
  distribution's own metadata version, so it equals
  `klayout_tools.__version__` and `klt version`'s `package_version` for every
  built distribution; editable installs recompute it live from their
  checkout. Reports from before #2090 carry only the static package version
  and cannot distinguish releases from post-tag builds; reports from builds
  between #2090 and #2823 carry the older `X.Y.Z+g<sha>` / `X.Y.Z+unknown`
  forms. **Contract change (issue #2823):** `package_version` (in `klt
  version` and `klt signoff`'s `build` block) is no longer the static base
  version on non-release builds — it carries the same dev form as `version`.
  Field names, types, and the definition (`klayout_tools.__version__`) are
  unchanged, so no `schema_version` bump; see `docs/cli/version.md`.
- `klt_git_commit`, `klt_reinstall_spec` (issue #4412, additive, no `schema_version` bump) — the
  full commit behind this build and the `uvx --from`/`pip install` spec that
  re-obtains it, with the same values as `klt version --format json`'s
  `git_commit` and `reinstall_spec`. `klt_git_commit` is `null` only when no
  commit is recoverable (tarball install, `X.Y.Z.dev0+unknown`) and stays
  populated on a dirty tree; `klt_reinstall_spec` is `null` when the tree is
  dirty or the commit is unrecoverable. Never fabricated. A `.devN+g<sha>`
  `klt_version` is not published to an index, so `uvx --from
  "klayout-tools==<version>"` fails by design; use `klt_reinstall_spec`. The
  spec re-obtains the **klt axis only**; the canonical both-axes
  reconstruction of a recording adds `--with "klayout==<klayout_version>"`
  (issue #5884) — see [`docs/cli/version.md`](cli/version.md)'s
  "Reproducing a recorded pin". Both are
  excluded from `--rerun`/`--check` drift like `klt_version`.
- `klayout_version` — the KLayout engine that actually produced the run.
  For `klt drc --engine klayout` (issue #5660) this is the standalone
  application's own `-v` version — the binary the deck ran under, tracked
  through `--klayout-binary`/`$KLT_KLAYOUT_BINARY`, probed once per run even
  without `--min-klayout-version`, `null` when the probe fails softly and no
  floor was declared — with the pip wheel's version recorded beside it as
  the additive `klayout_module_version` (`--engine klayout` only); the
  `--with "klayout==<klayout_version>"` pin (issue #5884) reproduces the
  *wheel* axis of a recording, not that engine — see
  [`docs/cli/drc.md`](cli/drc.md), 'Engine' -> 'klayout'. The
  `klayout-runset` engines of `klt lvs` and `klt extract` (and so the runset
  legs of `klt pex`) follow the same rule since issue #9670: the runset runs
  under the standalone application, so `klayout_version` is that
  application's own `-v` — the one value
  `provenance.runset.klayout_application_version` and (for `klt lvs`)
  `environment.engine_version` also carry, probed once per run and `null`
  when the probe fails — and the wheel moves to `klayout_module_version`.
  **A report written by an earlier build recorded the wheel in
  `klayout_version` for these engines; the field's meaning changed with this
  release.** For every other
  engine (`--engine curated`, `klt lvs`, `klt extract`, ...) this is the
  KLayout Python engine build (`klayout.__version__`), or `null` if
  unresolvable — the wheel genuinely is the engine there, and reproducing a
  recording byte-for-byte passes this recorded value to `uv`'s
  `--with "klayout==<klayout_version>"` next to `klt_reinstall_spec`
  (issue #5884) — see [`docs/cli/version.md`](cli/version.md)'s
  "Reproducing a recorded pin".
- `klayout_module_version` (issue #5660, additive, `klt drc --engine klayout`
  and, since issue #9670, the `klayout-runset` engines of `klt lvs`/`klt
  extract`) — `klayout.__version__`, the pip `klayout` wheel in klt's own
  environment, recorded next to `klayout_version` so the wheel's version is
  not lost without presenting it as the engine that ran the deck. Its
  presence is what marks a report *binary-backed* for `--check`'s version
  advisory and `klt env-provenance check-engine`. Absent for every other
  engine, so their provenance is byte-identical to before.
- `klayout_binary_source` (issue #8133, additive, `klt drc --engine klayout`
  verdict reports only) — `flag`, `env` or `path`: which input selected the
  standalone application `klayout_version` names — `--klayout-binary`
  (request `klayout_binary`), a nonempty `$KLT_KLAYOUT_BINARY`, or `klayout`
  on `PATH`, by that precedence. It follows the input, not the executable,
  so it is written even when every input names one binary or the version
  probe failed. An `--engine both` envelope carries it at
  `reports.native.provenance.klayout_binary_source`; `--engine curated`
  reports omit it, and `klt drc --check --rerun` excludes it from the diff,
  so a replay that reaches the same executable through another input — or a
  report committed before the field — still matches.
- `klayout_version_mismatch` (issue #1490, `klt drc`/`klt lvs`/`klt extract`
  — see below) — `true` when this run's `klayout_version` differs from
  `klayout_version_expected` (`klt version --format json`, next section):
  the version this `klayout-tools` build/commit was tested against, else
  `false`. Always a plain boolean, never `null`: an unresolvable expected
  version (e.g. an editable/dev checkout with no build-time record) renders
  as `false` — "no *confirmed* mismatch" — not a fabricated signal. A `true`
  result also prints a one-line warning to stderr, so the drift is visible
  even without inspecting the JSON — for `--engine klayout` runs the warning
  names the standalone application and its remedy, not `--with klayout==`
  (issue #5660: pinning the wheel does not pin that engine); for `klt
  extract` (default in-process engine, issue #7824) the consequence the
  warning names is the extracted netlist's own device parameters and
  parasitic R/C, not DRC/LVS report counts alone. Under
  `--format json` that warning follows the "Error shape" delivery rule
  above (issue #6935): still on stderr ahead of a report — any report,
  including a violations report's exit `3` — but dropped when the
  invocation ends in the error envelope, which keeps that stderr one
  parseable JSON document. See "Pinning the KLayout engine version" below.
- `pdk` — the resolved PDK, as `{name, source, version}` (`name` is the
  variant, `source` is how it was found, `version` is the `SOURCES` stamp), or
  `null` when the run resolved no PDK. `klt drc` (issue #1901) populates it
  when `--pdk`/`--pdk-root` is given (either engine), `null` when omitted;
  `klt lvs` (issue #1901) populates it only for a `"gate-level-verilog"`
  reference whose `reference.pdk`/`reference.pdk_root` resolve — a plain
  SPICE-vs-SPICE compare is topological and resolves no PDK, so `pdk` stays
  `null` there. See `docs/cli/drc.md`/`docs/cli/lvs.md` for each verb's exact
  condition.
  - `ambiguous_sources` (issue #2564) — present **only** when more than one
    candidate install on the resolving host held the resolved variant; the
    `source`-style search-order labels of the ones the first-match-wins
    resolution skipped, e.g. `["search root: ~/.volare"]`. Deliberately the
    path-free labels and not the absolute roots: this block is committed
    evidence, and a raw store path carries the resolving machine's home
    directory (the same reasoning behind the `{path, scope}` shape used for
    paths elsewhere). The roots are named in the accompanying stderr warning
    instead, with a root under the user's home directory shown as `~` (issue
    #8975). Absent in the ordinary single-install case, so
    an unambiguous run's `provenance` is byte-identical to what it was
    before this field existed and a stored-report diff cannot drift on it.
  - `compatibility` (issue #3427) — present **only** when the resolved
    variant's `SOURCES` stamp differs from the declared open_pdks pin
    (`klt pdk`'s `compatibility.status == "mismatch"`):
    `{status: "mismatch", package, expected}`. Absent when the status is
    `match`/`unknown`/`not_declared`, so a matching run's `provenance` is
    byte-identical to before.
    Populated by `klt sim` today; the underlying detection lives in
    `klayout_tools.pdk.find_pdk` (`ambiguous_roots`) and is available to
    every verb that resolves a PDK — see `docs/cli/pdk.md`.
  - `alternative_variants` (issue #3814) — additive field on `klt pdk find`'s
    payload (not part of `provenance`): sorted names of the other variants in
    the chosen root when no variant was selected (`--pdk`/`$PDK` unset);
    `[]` otherwise. Resolution and exit code are unchanged; text mode warns on
    stderr. See `docs/cli/pdk.md`.
  - `commit` (issue #3786) — present **only** when the install carries a
    `.fetched-commit` record (40-hex upstream commit, written by
    `scripts/fetch-*.sh` from the tarball's pax header); absent otherwise, so
    provenance for any other install is byte-identical to before. `version`
    stays `fetched:<tag>`. Like `version`, excluded from `--rerun` drift
    comparison. Additive; no `schema_version` bump. The fleet-bundle
    `.pdk-store.json` is read, never written, here (issue #5318).
  - `install` (issue #8007) — what the nearest `.pdk-store.json` records about
    the install: `{sha256, version, via, synced}`, each the marker's own string
    or `null`, and `null` when there is no usable marker evidence — so an
    install without a marker reports its placing tool as unknown rather than
    implying one. Carried from `klt pdk find` as reported (present whenever
    that report is; absent only for a hand-built `pdk` dict without it).
    Path-free: only the four named fields travel, never the marker's store
    `key`, and nothing is inferred from directory names or tools on `PATH`.
    Excluded from `--rerun` drift comparison like `source`: it records how
    this host came by the tree.
    `synced` is **host-local** (issue #11286): the local PDK store's own sync
    or install timestamp, the marker's own string. It says when *this* host
    received the tree, not which tree ran — two hosts that resolved the same
    pinned install (`sha256`, `version`, `via`) with the same KLayout binary
    produce reports that differ in that one value alone, and the difference
    never stabilises on a given host pair. `version` and `sha256` already pin
    the tree the deck ran against, so the timestamp is not evidence about the
    run. A consumer that regenerates a report and compares it with a
    committed one must not byte-compare the raw reports: compare the
    canonical view instead (`klt evidence canonicalize --kind drc REPORT`),
    or let `klt drc --check REPORT --rerun` do it — both drop the whole
    `install` object. See [Run-specific
    fields](#run-specific-fields-issue-5182).
  - `store_layout` (issue #8007) — the layout the tree was found in:
    `manager_family`, `legacy_manager` or `flat`, or `null` when it cannot be
    established (see [`cli/pdk.md`](cli/pdk.md) → "Install provenance").
    Same carriage and `--rerun` exclusion as `install`.
  - `version` (issue #3070) is a self-describing stamp, or `null` when no
    revision can be read mechanically (never guessed): an open_pdks `SOURCES`
    file (the lines joined with `"; "`, unchanged), else `fetched:<marker>`
    from the `.fetched-version` file `scripts/fetch-*.sh` writes (searched at
    the variant dir and up to two parents), else `git:<40-hex HEAD>` when the
    variant dir or its parent is a Git work tree root. The `-dirty` suffix
    marks changes in the index or to tracked files in the checkout. An
    untracked file leaves the stamp unchanged until it is added to the index.
    A variant nested inside an unrelated checkout skips the Git fallback.
    When the preceding sources yield no version, a `.pdk-store.json` string
    `version` at the real variant directory or its parent gives
    `store:<version>`. The final fallback is `null`.
  - `linked_trees` (issue #3070) — present **only** when the model library the
    run resolved (`provenance.deck`) realpath-resolves into a *different* PDK
    variant tree than `name` (a cross-variant symlink): a list of
    `{name, version}`, `version` read exactly as above. Path-free, absent
    otherwise, so a run without cross-tree resolution is byte-identical to
    before. Populated by verbs that pass a model library (`klt sim` today),
    and by `klt functional-verification` (issue #9600), whose first resolved
    cell-model file feeds this field alone: its `deck` stays `null`.
    Like `version`, it carries a revision and is excluded from `--rerun`
    drift comparison. Additive; no `schema_version` bump.
- `deck` — the rule (or model) deck the run used, as
  `{name, content_hash, released}`. `content_hash` is a `sha256:`-prefixed
  hex digest. For a built-in deck it covers the primary Python module and
  each deck-specific sibling that populates or modifies its curated DRC rules
  (including exemptions, notes and provenance IDs). Extraction-only siblings
  such as `sky130_lvt.py` fall outside the DRC pin. The hash covers all of
  `sky130_unmodeled.py` because it supplies rule provenance IDs, so edits to
  its disclosure data also change the pin. For multiple sources,
  hash the concatenation of each UTF-8 basename, a NUL byte and its raw
  32-byte SHA-256 digest, sorted by basename. A single source or an external
  deck file uses the SHA-256 of its raw bytes. An unreadable required source
  yields `content_hash: null`. The whole block is `null` when no deck was
  involved (e.g. LVS against a pre-extracted netlist given no `layout.deck`;
  the deck that extracted such a netlist is a separate block,
  `extraction_deck` — see `klt lvs` `provenance.extraction_deck` below).
  - **Pin migration (#6741).** Re-run reports that pin the named `sg13g2` or
    `sky130` deck and update expected pins when adopting the new identity.
    The `asap7`, `gf180mcu`, `sg13cmos5l` and external-file pins retain their
    values for identical source bytes. Historical release pins still resolve
    against the release that emitted them with `klt deck resolve`.
  - **Coverage disclosures are not guaranteed to be hashed (#6775).**
    `content_hash` identifies the rule set a run was checked against: the
    primary module plus the siblings its `DRC_RULE_SOURCES` names. The
    disclosure lists that ride in the same envelope —
    `coverage.unmodeled_rules`, `coverage.unmodeled_notes` (#8663), the
    geometry-scoped unmodeled-family records under `coverage.skipped`
    (#10032), and `coverage.unchecked_rules` (`klt drc`), and
    `unmodeled_rules` on `klt deck info` / `klt deck rules` — record what the
    deck does *not* check, and are covered only to the extent their source
    text lives in a hashed file.
    Where a deck assembles one from a sibling module `DRC_RULE_SOURCES` does
    not name (e.g. the `gf180mcu` disclosure lists, whose sibling modules the
    tuple does not list), adding or removing an entry can leave
    `content_hash` unchanged, so citing the hash next to such a
    list does not make that list drift-detectable. Compare the emitted list
    itself when its exact contents matter.
  - `path` (issue #3785, optional, additive) — the `{path, scope}` envelope
    (`env_provenance.repo_relative_path`) of the resolved deck file, emitted
    only by `klt sta` and `klt place-and-route` (whose Liberty is a resolved
    file). An out-of-repo file is `{"path": null, "scope": "external"}`; an
    absolute host path is never emitted. `content_hash` stays authoritative;
    no `schema_version` bump, and reports lacking it still verify.
  - `options` / `options_explicit` / `options_hash` (issues #595, #2394) —
    the deck-option flavour selection a run resolved, present together
    **whenever the deck declares at least one caller-selectable option**,
    whether or not the caller passed any, and omitted together for a deck
    that declares none (e.g. sky130). Carried by `klt extract` and `klt lvs`
    (and `klt pex`, which extracts through the former).

    ```json
    "deck": {
      "name": "gf180mcu",
      "content_hash": "sha256:<hex>",
      "released": true,
      "options": {"metal_top": "9K", "mim_cap": "cap_mim_2f0_m4m5_noshield", "poly_res": "3k"},
      "options_explicit": {"metal_top": false, "mim_cap": false, "poly_res": true},
      "options_hash": "sha256:<hex>"
    }
    ```

    `options` is the **fully resolved** set: every option key the deck
    declares, mapped to the value actually wired — *including* the ones the
    deck applied by default because `--deck-option` (CLI) /
    `request.layout.deck_options` (`klt lvs`) never mentioned them. It was
    caller-passed keys only before #2394, which made a run that silently
    took gf180mcu's `poly_res='1k'` default provenance-identical to a run
    against a deck with no selectable options at all — the stored device
    class and resistance were *one option's* answer with nothing in the
    record saying so.

    `options_explicit` maps the same key set to `true` (the caller pinned
    this value) or `false` (the deck applied its own default), so a consumer
    can tell "pinned `poly_res=1k`" from "defaulted to `1k`" with no
    deck-specific knowledge.

    `options_hash` is a `sha256:`-prefixed digest of the resolved **values**
    (never of `options_explicit`), so two records can be gated on
    option-for-option equality with a string compare instead of a structural
    dict diff. Two runs that extracted identically — one pinning a value,
    one defaulting to it — hash equal. `content_hash` deliberately does not
    fold options in: it pins the deck *source*, and is the value `klt deck
    resolve --content-hash` looks up in the released-deck history table.

    `klt extract --check --rerun` / `klt lvs --check --rerun` replay only
    the keys `options_explicit` marks `true`; re-pinning a defaulted key
    would replay over exactly the changed-deck-default drift those modes
    exist to surface. A report written before #2394 carries no
    `options_explicit` and reruns exactly as it used to (every key it
    recorded *was* caller-passed).

    See `docs/cli/extract.md`'s "Selecting a shared-geometry resistor
    flavour".
  - `klt drc --engine klayout` carries an `options` key of its own (issue
    #1306) when one or more `--deck-var NAME=VALUE` flags were passed,
    recording the extra `-rd` script globals that were threaded into the
    deck for that run (e.g. `{"feol": "true"}`) — likewise omitted entirely
    when no `--deck-var` was given. This path records **caller-passed keys
    only** and carries no `options_explicit`/`options_hash`: an external
    `.drc` file has no declared option surface klt can enumerate, so there
    are no defaults to resolve and none are invented. The one exception is a
    deck klt selected and defaulted on the caller's behalf, which records the
    *effective* set: the gf180mcu family script's `variant`, and the
    `beol`/`offgrid` values the sky130A `--deck-var feol=true` opt-in supplies
    beside the caller's globals (issue #9294). See `docs/cli/drc.md`.
  - A `klt drc --engine klayout` run given `--deck-define NAME=VALUE`
    (request field `deck_defines`, issue #11721) adds `provenance.deck.defines`
    — `{"source_content_hash", "launched_content_hash", "changes": [{"name",
    "from", "to", "line"}]}` — and nothing else changes: `name` and
    `content_hash` stay the **installed** deck's, so `--check`'s re-hash,
    `--expect-deck-hash`, `klt deck resolve --content-hash` and the batch deck
    pin keep naming the deck the request resolved. The flag overrides a
    boolean constant the deck hard-codes as a Ruby literal (sky130A's
    `sky130A.lydrc` ships `FEOL = false` and reads no `$feol`, so no
    `--deck-var` reaches it); klt launches a scratch copy with that one
    literal rewritten and never writes the installed deck.
    `source_content_hash` equals `content_hash`; `launched_content_hash` is
    the `sha256:` digest of the exact bytes `klayout -r` was given; each
    `changes[]` entry records one rewrite with the 1-based `line` it was made
    at (`from` is the deck's own literal, `to` the override — equal when the
    override matches the deck). Absent when no `--deck-define` was given or
    the run used the curated engine, so every earlier report is unchanged.
    `--check --rerun` replays `changes` as `{name: to}` and re-derives the
    copy; `--list-rule-categories` records the same block on its
    `provenance.deck`. Under `--engine both` the block is on
    `reports.native.provenance.deck`. See `docs/cli/drc.md`, "Overriding a
    deck constant".
  A pinned `content_hash` can be turned back into the klayout-tools git
  tag/PyPI version that shipped it with `klt deck resolve --content-hash
  <hash>` (issue #623) — a resolve-only lookup against a generated
  hash/version history table, not an in-process fetch of the historical
  deck; see `docs/cli/deck.md`. Note that `klt_version`/`klt --version`
  alone is *not* sufficient to confirm two runs used the same rule set (a
  rebuild of the same version can carry a different deck) — `content_hash`
  is the field that actually pins the rule set. The same hash can be obtained
  with no layout file and no check run at all from `klt deck hash --deck
  <name>` (issue #1202), whose payload is
  `{schema_version, deck, content_hash, released}` — the same `content_hash`
  and `released` values this block carries, so a consumer can gate on the
  deck a build will use *before* doing any work.
  - `released` (issue #1193) is that same `klt deck resolve` lookup run
    automatically, at generation time, so a "clean" report doesn't silently
    accumulate evidence against a deck revision no release ever ships. A
    tri-state signal, not a plain boolean: `true` when `content_hash` matches
    a released `klayout-tools` version; `false` when the deck history table
    loaded fine but confirms no release ships this hash (an unreleased dev
    checkout, an uncommitted deck edit, or a deck added after the last tag);
    `null` when the question is unanswerable — `content_hash` itself is
    `null`, or the generated history table
    (`src/klayout_tools/decks/_history.json`) is missing, unreadable, or
    malformed. `null` is deliberately distinct from `false`: a broken or
    absent history table must never be reported as a confirmed
    "this deck is unreleased" claim. `false` is a **non-fatal** signal — it
    never fails the run; it only makes an otherwise-invisible reproducibility
    gap visible in the output. No warning (`released: true`) is emitted for
    an ordinary run against a deck unchanged since its last release. For a
    **deck module** (issue #11060: `klt extract`/`klt lvs --deck-file
    <deck.py>` under `engine: klayout`) `name` is the file's stem,
    `content_hash` the SHA-256 of the file as imported, and `released` is
    always `false` — no release ships a user file; the additive top-level
    `deck_file` is the module's `{path, scope}`.
    A release build (built on this version's tag from a clean tree) also
    vouches for its **own** decks (issue #2451): the history table is
    regenerated after tagging and so never lists the release that ships it,
    so a hash equal to the deck hash this build recorded *at build time*
    resolves to `true` instead of `false`. An installed distribution compares
    against those recorded hashes, not the current on-disk deck bytes, so a
    deck module edited after install does not self-identify. `klt deck resolve` reports such a hit with an additive
    `self_identified: true` field (absent otherwise). Source, dirty, or
    untagged builds never self-identify and still report `false`.
    Both `content_hash` and `released` require a run against an actual input
    layout to see; `klt deck info` (issue #1209) reports this install's own
    deck `content_hash` plus its structural device-class coverage
    (`ExtractionDeck.device_classes`) directly, with no input layout needed —
    see `docs/cli/deck.md`. `klt deck rules` (issue #2308) reports that same
    `content_hash` alongside the deck's actual rule values (`id`,
    `description`, `value_um`, `provenance`), so a constant read out of the
    deck for pre-layout arithmetic can be pinned to — and re-checked
    against — the exact deck revision it came from. `klt deck devices`
    (issue #2365) reports it alongside the *drawn-layer predicate set* each
    device class is recognised by (marker layer + per-terminal
    `requires`/`excludes`, with layer/datatype numbers), so "what must a
    layout draw for this class to extract?" is answerable without reading
    the deck module's Python source.
- `input` — the single input artifact the run was made against, as
  `{content_hash, role}` (mirroring `deck`'s `{name, content_hash,
  released}`). `content_hash` is a `sha256:`-prefixed hex digest of the file,
  so a stale committed report is a one-line diff against a freshly computed
  hash instead of being byte-identical to a current run. Populated by `stats`, `drc`,
  `extract`, `pex`, and (since issue #1969) `lvs`, which records the hash of
  the layout side it compared — the same file and the same digest its own
  `environment.layout_sha256` records, in the `sha256:`-prefixed form this
  block uses. `lvs` deliberately populated `null` here until #1969, on the
  reasoning that `environment.layout_sha256`/`reference_sha256` already
  covered it; that was wrong for `klt signoff --manifest`, whose staleness
  gate reads `provenance.input.content_hash` generically across every check
  kind and cannot see an LVS-only field, so every `content_hash`-pinned "LVS
  clean" citation graded `stale_evidence`. `environment.layout_sha256` is
  unchanged (still a bare hex digest, no `sha256:` prefix). `sim` (since
  issue #2039) is populated the same way, duplicating
  `environment.netlist_sha256`'s digest of the netlist under test under
  `role: "netlist"` — `klt sim` was deliberately left `null` here by #2027
  (populating it before the `role` discriminator existed would have
  compared a netlist digest against a layout digest and refused every
  otherwise-consistent `drc` + `sim` bundle); #2039 closes that gap now that
  roles scope the comparison. `input` is still `null` for a verb with no
  single input artifact to pin this way.

  **A consumer may verify this hash against the artifact, not only against
  another claim** (issue #2196). `content_hash` is a *self-report*: it says
  what the producing run hashed, and comparing it against a manifest's
  pinned copy compares two statements about a revision, neither of which is
  the revision. Every verb that populates `input` also echoes the artifact
  it hashed under a top-level field of its own — `drc`/`extract`/`erc`'s
  `file`, `lvs`'s `layout` (the layout side; the reference netlist is pinned
  separately under `environment.reference_sha256`), `sim`'s `netlist`,
  `pex`'s `layout`, `sta`'s `def_path`/`verilog_path` — so the loop is
  closeable with no schema change: re-hash that file and compare. `klt
  signoff --manifest` does exactly this and reports the answer per citation
  as `input_verified: true | false | null` (see
  [`cli/signoff.md`](cli/signoff.md)); a verb that pins an `input` hash
  without echoing the path it covers leaves its consumers with `null` there,
  so **new verbs should echo the artifact path they hashed**. Inside a
  `klt signoff` report, a `generic`/`model-run` envelope that declares such
  a pathless hash is disclosed on its citation as the additive
  `input_verified_note: "declared_hash_unbound"` (issue #6403) — advisory,
  grading nothing — so the declared-but-never-checked case no longer reads
  as a binding.

  **That echoed path is the `{path, scope}` shape, not a bare string (issue
  #2659).** `input_verified` is only re-derivable where the echoed path still
  resolves, and a bare echo is anchored to the producing run's own
  filesystem: an absolute string names a directory that exists on exactly
  one machine, and a relative one is anchored to whatever cwd (or request
  file) that run happened to use. A committed `drc`/`extract`/`lvs` envelope
  cited by a block manifest therefore verified `input_verified: true` on the
  producing host and `null` from every other checkout, so `klt signoff
  --check` reported drift on `items.N.citation.input_verified` for a signoff
  record whose evidence was committed in full beside it. `drc`'s `file`,
  `extract`'s `file` and `lvs`'s `layout` now carry the same `{path, scope}`
  envelope `sim`'s `netlist` and `pex`'s `layout` adopted in issue #1261 —
  `scope: "repo"` is joined to the repo root `klt signoff` discovers from
  the evidence file's own location, which is what makes the citation
  portable. A **new** verb echoing an input path should emit that shape from
  the start. `lvs`'s `reference` is the one documented exception: it stays
  the verbatim request echo, because it is pinned by its own
  `environment.reference_sha256` digest rather than by `provenance.input`.
  - `role` (issue #2027) — **which kind of artifact `content_hash` covers**.
    One of:

    | `role` | Meaning | Verbs |
    |---|---|---|
    | `"layout"` | A layout stream (GDSII/OASIS, or a DEF) | `stats`, `drc`, `extract`, `pex`, `erc`, `economy`, `power`, `array-check`, `ring-check`, `lef-abstract` (layout-bearing mode only; layout-free `--no-layout` hashes a `source` instead — see [`cli/signoff.md`](cli/signoff.md#provenance-consistency)), `lvs` (`layout.file` shape), `sta` (`def` request) |
    | `"netlist"` | A netlist (SPICE, or a gate-level Verilog netlist) | `lvs` (pre-extracted `layout.netlist` shape), `place-and-route`, `sta` (`verilog` request), `sim` (issue #2039), `characterize` |
    | `"source"` | HDL source, or the socket descriptor hashed by layout-free `lef-abstract` | `synthesize`, `equiv` (both its `yosys` and `yosys-sequential` engines), `formal`, `functional-verification`, `lef-abstract` (`--no-layout` only) |

    The field exists because the hash alone is kind-blind, and one verb can
    pin either kind: `klt lvs`'s `layout.file` shape hashes the original
    GDS/OASIS stream (byte-identical to what `klt drc` hashes for the same
    file), while its pre-extracted `layout.netlist` shape hashes a *SPICE
    netlist*. **A consumer comparing `content_hash` across reports must
    compare only within one `role`** — `klt signoff`'s
    `provenance_consistency` gate does, the same way it compares
    `deck.content_hash` only among checks naming the same deck. Before this
    field, that gate compared a pre-extracted LVS run's netlist digest
    against a DRC report's layout digest and rendered `refused` for a
    consistent `drc` + `lvs` pair describing one design: a false alarm, not
    caught staleness.
    Adding `role` is additive — the key appears whenever `input` is
    non-`null` and nothing else about the block changed. An envelope
    committed before #2027 carries no `role`; read it as `"layout"`, the
    field's only documented meaning at the time (`klt signoff` does exactly
    that, so archived evidence keeps participating in the layout-side
    comparison rather than being exempted from it).

    **`sim` shares the `netlist` bucket with three other verbs (issue
    #2039).** `klt lvs`'s pre-extracted (`layout.netlist`) shape,
    `place-and-route`, `sta`'s `verilog` request, and `sim` are all
    `netlist`-role, so a bundle citing `sim` alongside any one of the other
    three is compared and refused unless they pin the same netlist file.
    This is deliberate: a post-layout `sim` run of the exact netlist `lvs`
    verified should bind to that digest. A schematic-level `sim` — which
    will not share an extracted netlist's hash — should not be bundled with
    a `netlist`-role `lvs`/`place-and-route`/`sta` citation of a later design
    stage; see `docs/cli/sim.md`.

    **`klt wave build`/`klt wave query` are a deliberate, permanent
    exception (issue #2039).** Their `input` block is built by the native
    `klt-wave` Rust binary (`native/wave/src/build.rs`), not by this
    module's `_input_block`, and stays `{content_hash}` with no `role` key —
    this was decided in #2039 rather than left silently unaddressed. Neither
    existing `role` value is honest for what either verb hashes (`build`
    hashes a waveform trace, `query` a built store — neither a `layout` nor
    a `netlist`), so closing the gap would mean extending `INPUT_ROLES` with
    a new value (e.g. `trace`/`store`) and threading it through the Rust
    binary's `InputProvenance` struct plus both `wave-*-response.schema.json`
    schemas — real cost for a discriminator neither verb's envelope
    currently needs: `klt signoff` recognizes no `wave` check kind, so the
    role-scoped cross-check never sees either block regardless. If a future
    `klt signoff` check kind for waveform evidence is ever added, that is
    the trigger to revisit this decision, add the vocabulary, and update
    this note — not a reason to add it speculatively today.
  - `aux_content_hash` (issue #9665, `klt equiv` only) — present **only**
    when a side of the request declares an input file besides `sources`
    (a side's `liberty` — its own, or the file the top-level `pdk`
    selector resolved for it, issue #10194 — its `liberty_fallback`,
    `blackbox_verilog` or `blackbox_liberty`), or — issue #10176 — the
    request's `fsm_encoding` map when the engine reads one, and absent
    otherwise, so a request without one keeps a byte-identical block. A `sha256:`-prefixed digest of
    those files, built the way `content_hash` is built for sources — a
    single file's own hash, several files' combined order-independent one —
    over content and never paths, so a remote-run envelope verifies from a
    local copy. It exists because `klt equiv`'s `content_hash` is defined
    over `sources` alone and that recipe is frozen: every committed report
    re-hashes under it in `klt equiv --check`. That check compares this
    digest whenever the committed report carries it, and names it under
    `skipped[]` when the report predates it (the `skipped[]` paragraph
    below). The `fsm_encoding` map is the exception: every report proved with
    one carries the digest, so a request that names a map drifts a report
    without it. Additive; no `schema_version` bump. See
    [`cli/equiv.md`](cli/equiv.md)'s "`--check` / `--rerun`".
  - `aux_hashes` (issue #12330, `klt equiv` only) — present exactly when
    `aux_content_hash` is, and its per-file breakdown:
    `{"gold": [{role, path, sha256}, ...], "gate": [...], "request": [...]}`,
    one entry per auxiliary file occurrence. `role` is the request field that
    named the file (`liberty`, `liberty_fallback`, `blackbox_verilog` or
    `blackbox_liberty` under a side; `fsm_encoding` under `request`, only when
    the engine reads the map). `path` is the original resolved absolute path,
    and `sha256` the bare hex digest of the bytes captured for the run. A
    report's digests are never `null`: a missing auxiliary file is a request
    error, and one that cannot be opened is an error too (at input capture for
    a liberty or blackbox file, at request resolution for the FSM map). Each
    exits `1` with no report. (A cheap `--check` can report `actual: null` on
    a drifted `aux_content_hash` entry, for a file that went after the request
    was resolved.) With no auxiliary input the key is absent. Cheap-mode
    `--check` compares the aggregate alone; full-mode `--rerun` diffs the
    entries once a report carries them, and leaves them out against a report
    committed before #12330. Additive; no `schema_version` bump. See
    [`cli/equiv.md`](cli/equiv.md)'s "Per-file auxiliary evidence".
  - `source_hashes` (issue #11252, `klt equiv` only) — **always present**
    beside `content_hash`: `{"gold": [{path, sha256}, ...], "gate": [...]}`,
    one entry per `sources` file of each side in request order, with the
    bare hex digest of each file. It is the per-file breakdown of the frozen
    combined recipe, so `content_hash` keeps its value and its meaning; it
    exists so a committed report can say which side changed without a caller
    re-hashing every input. Cheap-mode `--check` compares `content_hash`
    alone (nothing is left unverified: the entries are that digest's
    inputs); full-mode `--rerun` diffs it once a report carries it, and
    leaves it out against a report committed before #11252. Additive; no
    `schema_version` bump. See [`cli/equiv.md`](cli/equiv.md)'s "Coverage".
  - `opaque_cut_inputs` (issue #10869, `klt equiv` with `opaque_cut` only) —
    present **only** when Yosys opened a file no request field names (an
    included header, a memory image): an array of `{path, content_hash}`, the
    path relative to the request's directory (absolute on another drive).
    Lookup preserves path components such as `rtl/..` so that `--check`
    follows symlinks in the same order as Yosys.
  - `opaque_cut_input_path_version` (present with `opaque_cut_inputs`) is
    `2` for filesystem lookup paths. Cheap `--check` reports drift for an
    older dependency manifest whose paths may have been collapsed.
  - `opaque_cut_input_roots` (present with `opaque_cut_inputs`) — maps `gold`
    and `gate` to their resolved request file fields, each an ordered array of
    `{path, content_hash}` with request-relative paths. Cheap `--check`
    reports drift if this binding is missing or differs, since a changed
    source path can resolve a different dependency.
  - `elaboration_hash` pins the exact RTLIL consumed by mapped sequential
    proofs (issue #10176) and sequential proofs that elaborate once because
    their run path needs quoting (issue #10258). For mapless elaboration it
    covers both the coalesced RTLIL and the RTLIL retaining stored registers.
    It covers Yosys's resolved inputs, including Verilog includes and
    register initial values.
    `--resume` and `--check` re-elaborate the input to verify this digest.
    Moving input paths or changing Yosys builds can change the digest.

Fields that can't be resolved are `null` per the envelope convention — never
silently fabricated. The block is built once in
`src/klayout_tools/_provenance.py`; each verb's `docs/cli/<verb>.md` notes only
which of `pdk`/`deck`/`input` it populates.

**Verifying a committed report still reproduces.** A committed
`--format json` report (e.g. cited as `klt signoff` manifest evidence) is
only trustworthy for as long as its `provenance.deck.content_hash`/
`provenance.input.content_hash` still match the current deck/input — a
caller previously had to hand-roll that diff themselves. `klt drc`, `klt
lvs`, and `klt extract` (issue #1149, closing the gap the first two verbs'
issue #1106 left in the third) all support `--check <report.json>` (cheap:
re-hash and compare, no engine re-run) and `--check <report.json> --rerun`
(full: re-run and diff every verdict-bearing field, excluding
`klt_version`/`klayout_version`/`pdk.version`), reporting `status: "match"`
or `"drifted"` — see each verb's own `docs/cli/<verb>.md`, "`--check`
/ `--rerun`". This is what surfaces a curated deck rebuild that silently
changed device-recognition behavior (e.g. gf180mcu's substrate/well-tap
derivation) underneath a previously-committed report: since a deck is a
plain Python module, any byte change to it — cosmetic or
device-recognition-affecting — changes `content_hash`, and `--check`/
`--rerun` are what turn that into a caller-visible signal instead of a
silent mismatch.

`klt synthesize --check <report.json> --skip-deck` (issue #4315) adds an
optional top-level `skipped[]` (`{field, reason}` entries) to the cheap-mode
payload, naming checks deliberately not run; the key is absent otherwise. It is
an additive field — no `schema_version` bump. A consumer must treat a `match`
with a non-empty `skipped` as a partial verification. `klt equiv <request>
--check <report>` (issue #9665) emits the same list when the request declares
a liberty, fallback or blackbox file and the committed report predates
`provenance.input.aux_content_hash` — the sources verified, those files could
not — and the same reading applies.

`klt extract --check <report.json> --rerun` additionally normalizes every
**bookkeeping** field (issue #1559 — see `docs/cli/extract.md`'s "Field
classes: content, bookkeeping, tool metadata") before diffing, so a
committed/fresh pair differing only in `net_id`, an anonymous `$N` net-name
spelling, and/or `parasitics.nets[]` ordering no longer reports `status:
"drifted"` — only genuine **content** drift does.

### Pinning the KLayout engine version (issue #1490)

`klayout_version` above records which KLayout engine build a report was
generated against, but until this issue there was nothing to pin it *to*: a
`klayout-tools` git-commit-SHA install (the documented, recommended way to
reproduce a committed report byte-for-byte) resolves whatever `klayout` PyPI
release is current on the day of install — `pyproject.toml`'s own
`klayout>=0.30` dependency is deliberately an unbounded floor, not an exact
pin (see `docs/design/klayout-engine-version-pin.md` for the full rationale,
including why a hard pin was rejected).

`klt version --format json` reports both halves of the comparison:

```json
{
  "...": "... git_commit / git_tag / dirty / is_release, unchanged ...",
  "klayout_version": "0.30.12",
  "klayout_version_expected": "0.30.10"
}
```

- `klayout_version` — the `klayout` engine actually resolved into this
  process (same value as `provenance.klayout_version` above).
- `klayout_version_expected` — the `klayout` version this build/commit was
  tested against, recorded from the checkout's own `uv.lock` at build time
  (`uv sync --locked` is how this project's own CI installs, so the
  `klayout` entry `uv.lock` pins at a given commit *is* the version that
  commit's test suite ran against). `null` when unresolvable — a build made
  before this field existed, or a checkout with no reachable `uv.lock`.

A caller committing `klt drc`/`klt lvs`/`klt extract` output as evidence
does not need to
call `klt version` separately to detect drift: `provenance.klayout_version_mismatch`
(previous section) carries the same comparison inline on every report, with
a stderr warning when it is `true`. The warning prints the install command
for *your* build — for a released install the version-pin form, for a clean
dev checkout the git-commit form — derived from
`klt version --format json`'s `reinstall_spec` field (issue #5601). To
reproduce the exact engine a committed report was generated against:

```bash
# released install (the warning prints this when klt itself came from a pin):
uv tool install "klayout-tools==<klt version>" \
  --with klayout==<klayout_version_expected>

# dev/git checkout:
uv tool install "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<sha>" \
  --with klayout==<klayout_version_expected>
```

`uv`'s own `--with` flag overrides the resolved `klayout` version for that
install without any `klt`-specific flag — see
`docs/design/klayout-engine-version-pin.md` for why this, rather than a new
override mechanism, is the documented fix.

## Stream-stability contract: layout stream bytes are not stable across klt versions

Everything above contracts on JSON *report* payloads. The **layout streams**
(`GDS`/`OASIS`) that the write-side verbs produce are contracted separately,
and the contract is: **`klt` does not guarantee that a generated stream's
bytes are stable across `klt` versions.** The drawn geometry is meant to be
stable — every cross-version divergence on record is a reordering or a
bookkeeping change, not a geometry change — but *record order within a cell*
and the presence of non-geometry structures are KLayout-writer
implementation details that an upgrade may change.

Worked instance: #5499 (commit `7d1a262fb`, released in
[`CHANGELOG.md`](../CHANGELOG.md)'s `## 0.9.2 (2026-11-14)` section) pinned
`gen`'s layer table to a sorted order and stopped `write_layout()` from
emitting the `$$$CONTEXT_INFO$$$` structure. Streams written before and after
that commit are geometrically identical (zero XOR area on every layer) yet
differ byte-for-byte, so a consumer gate that regenerated a committed stream
and byte-compared it went red for a tool-churn reason indistinguishable from
a real generator regression.

**A raw byte hash (`sha256sum`, or `provenance.input.content_hash`) or a
`cmp` against a committed stream is therefore not a supported
reproducibility gate across a `klt` upgrade.** Within one pinned `klt` build
bytes *are* deterministic — stream write timestamps are suppressed — which is
what this repo's own within-version drift guard
(`tests/test_gen.py::test_dogbone_terminal_example_regenerates_byte_identical`)
relies on: a byte compare pins record order, which a geometry compare cannot
see. Across an upgrade, gate on one of the two supported
order-insensitive comparisons instead:

- **`klt diff a.gds b.gds`** ([`docs/cli/diff.md`](cli/diff.md)) — exit `0`/`3`
  answers "same layout?", ignoring stream timestamps and record order within
  a cell; equal `canonical_hash` with `stream_identical: false` is the
  precise "bytes reordered, layout unchanged" verdict. Two known limits, so
  the gate is not oversold: `klt diff` deliberately never ignores **cell
  names**, so a release that renames an emitted inner cell reports
  `equivalent: false` even with identical drawn geometry (open #5729; the
  live instance is #5627); and `canonical_hash` is this verb's own
  normalization — **not** interchangeable with the digest below (issue
  #5551), meaningful only against another `canonical_hash`.
- **`klt stats --format json | jq -r .geometry_digest`**
  ([`docs/cli/stats.md`](cli/stats.md) → "Geometry digest") — the
  `geometry_digest` field `klt stats` reports is a SHA-256 over the stream's
  **decoded geometry** that never reads the write timestamp, record order
  within a cell, cell-table indices or the stream format, and is the value
  `klt signoff --attest 2 --hash-kind geometry` is graded against. (Its
  computation costs runtime; #5583 proposes gating it behind a flag — phrase
  your gate around the field, which survives either way.)

Emission-affecting changes are called out in `CHANGELOG.md` as a practice,
and the #5499 entry above is the model — mechanism, every affected verb,
regenerated goldens — so a consumer pinning a version can see when an
upgrade will invalidate committed streams before taking it.

## Declared metric namespace (`metrics` block, issue #247)

Every verb's numeric fields are named ad hoc today (`violation_count`,
`device_count`, `instance_count`, ...), with no declared aggregation or
polarity semantics — nothing states how a metric rolls up across blocks
(sum? max?), whether a larger value is better, or which metrics are critical
enough to gate signoff. `src/klayout_tools/metrics.py` is a **data-only
registry** — declared name -> `{aggregator, higher_is_better, critical, domain}` —
that answers those questions mechanically, modeled on LibreLane/OpenROAD's
METRICS2.1 convention (hierarchical, double-underscore names such as
`design__instance__count`, `drc__error__count`). Full rationale, the
additive-vs-rename decision, and the naming grammar:
[`docs/design/metric-namespace.md`](design/metric-namespace.md).

**The convention is additive, never a rename.** A verb that adopts this
registry adds a parallel top-level `metrics` object re-keying a subset of
its *own already-emitted* fields under their declared name — it never
renames, removes, or retypes an existing field, and earns no
`schema_version` bump. `metrics` is omitted entirely when it would
otherwise be empty (mirroring this document's general omit-absent
convention).

```json
{
  "schema_version": 1,
  "...": "the command's own existing top-level fields, unchanged",
  "metrics": {
    "design__instance__count": 120,
    "drc__error__count": 0
  }
}
```

- Each key is a name declared in `klayout_tools.metrics.REGISTRY` — see that
  module (or `klt`'s own source) for the full registry, including each
  entry's `aggregator` (`"sum"`/`"min"`/`"max"`/`"mean"` — how per-block
  values roll up to a parent), `higher_is_better` (`true`/`false`/`null` —
  `null` for a purely structural/descriptive count with no declared quality
  polarity, not a placeholder), and `critical` (whether a failing value
  should mechanically gate signoff), plus `domain` (`"finite_number"` by
  default, or `"nonnegative_integer"` for declared critical error counts).
  Domains are independent of polarity: signed finite measurements remain
  valid values, while counts reject negatives, fractions, booleans, strings,
  nulls, arrays, and objects. A JSON `0.0` is a float, not an integer count.
- `klt signoff` fails malformed known-critical metrics with a structured
  `detail.critical_metric_blockers` entry containing `metric`, `value`,
  `higher_is_better`, `domain`, and `reason` (`expected_integer`,
  `expected_number`, `below_minimum`, or `non_finite`). The same detail is
  included on failed manifest tier items; their `citation` remains null.
  Ordinary threshold failures retain their existing blocker shape. Unknown
  optional metrics and legacy envelopes without metrics retain their grading.
- Signoff's envelope, manifest, fleet, and command-evidence readers reject
  `NaN`, `Infinity`, `-Infinity`, and numeric literals overflowing to infinity
  before grading. This includes stdin and nested fleet manifest files.
  Invalid top-level JSON produces the normal error envelope; unreadable
  manifest evidence leaves its item unmet. No nonfinite input is echoed into
  signoff output.
- **Adoption is per-verb and incremental.** `klt layout-metrics` was the
  pilot integration (see
  [`docs/cli/layout-metrics.md`](cli/layout-metrics.md)'s `metrics` field);
  `klt drc` adopted it next (issue #1847; see
  [`docs/cli/drc.md`](cli/drc.md)'s `metrics` field); `klt sim` adopted it
  after that (issue #1849; see [`docs/cli/sim.md`](cli/sim.md)'s `metrics`
  field), followed by `klt extract` (issue #1848; see
  [`docs/cli/extract.md`](cli/extract.md)'s `metrics` field — device/net/pin
  counts always, plus eight `--parasitics`-only entries). Each remaining verb
  adopts the registry — and grows its own `metrics` block — via its own
  follow-on issue; a verb that has not yet adopted it simply has no `metrics`
  field at all, same as any other not-yet-shipped optional field.
- A caller-supplied, per-run name (e.g. `klt sim`'s `measurements[].name`,
  which a request spec defines, not `klt` itself) is out of scope for this
  registry — it cannot be declared ahead of time because `klt` does not own
  the name.

### GF180 native DRC deck selection

The native GF180 verdict exposes `native_deck.deck_selection`. Fatal deck
errors expose `error.deck_selection`. A tolerated abort carries the same
object in `engine_deck_errors.deck_selection`. A symlink to the installed
GF180 main script carries the same selection as its target.

When the parallel runner names failed workers, `error.abort.decks` lists their
distinct deck IDs. A tolerated partial report uses `engine_deck_errors.abort.decks`.
A single identified failure also supplies `abort.deck`. For the recognized GF180
3LM abort (`deck: "mslot1"`, `symbol: "metal4_drawn"`), the optional
`error.abort.hint` points to the [deck selectors and their coverage](cli/drc.md#gf180-3lm-deck-selection).
A tolerated report carries that hint at `engine_deck_errors.abort.hint`.

The parallel runner
can start several decks before reporting a failure.

| Field | Meaning |
|---|---|
| `requested` | The supplied `decks` string, or `null` for the PDK default. |
| `selected` | Registry IDs resolved by the installed PDK for this selector, in runner order. |
| `omitted` | Sorted default registry IDs excluded by selection. Explicit `all` has an empty omission array. |
| `narrowed` | Whether the resolved selector omits any default IDs. |
| `started` | Registry IDs observed starting in the full run log, in observation order. |
| `not_reached` | Selected IDs outside the observed starts when the start log accounts for the full selection or a sequential abort prefix. |

If the registry cannot be resolved, `selected`, `omitted` and `narrowed` are
`null`. Missing or incomplete start evidence leaves `not_reached` null.
The report records unknown scope in `coverage.unknown`. Known exclusions
appear in `coverage.skipped` as namespaced `native_deck` work IDs with
reason `not_selected`. Unreached selected IDs use reason `not_reached`.
Narrowed reports also expose a top-level `rule_selection` for signoff.
These arrays name native registry IDs. `coverage.rule_categories` names
RDB categories, which can differ from the deck that emits them.

## Path fields: envelope vs. plain string (issue #2073)

`klt` reports a path — an output artifact it just wrote (a netlist, a DEF, a
GDS, a script) or an input it read and hashed — in one of two shapes today,
and the two coexist deliberately rather than by oversight:

- **`{path, scope}` envelope** — `{"path": "<repo-relative POSIX path>",
  "scope": "repo"}` when the artifact lives inside the invoking repo,
  `{"path": null, "scope": "external"}` when it does not, `{"path": null,
  "scope": "absent"}` when the field has no artifact to report. Built by
  `env_provenance.repo_relative_path()` (`src/klayout_tools/env_provenance_repo.py`,
  re-exported by `env_provenance.py`)
  — see that module's docstring for the full rationale (a repo-relative path
  is committable evidence; a machine-specific absolute path is not).
  `scope` is not decoration: the resolution rule differs per value — a
  `"repo"` path must be joined to *the invoking repo's* root (the cwd `klt`
  was run from), except for the request-anchored fields whose table rows
  below name their own resolution root (#6762, #6764) — those join to that
  root instead; `"external"`/`"absent"` carry no usable path at all. One
  field can carry a fourth value, and only on request: `"repo-ignored"` in
  `klt sim`'s `environment.netlist_closure[]` (#10246; see "`scope:
  "repo-ignored"`" below). `klt synthesize`'s `sources_unused[]` carries
  `"request"` for a source the request spelled relatively (#10945): the path
  is that spelling, joined to the request file's directory.
- **Plain string** — a bare absolute filesystem path (or `null` before the
  artifact exists), with no `scope` alongside it. The historical shape every
  path field used before the envelope existed.

**Resolved disposition (issue #2073): document the split, do not force a
migration.** A consumer chaining stages together needs to know *which* shape
a given field uses; it does not need every field to use the *same* shape.
Migrating the "plain string" column below to the envelope would touch 12
modules' `SCHEMA_VERSION` at once for fields whose consumers (`klt sta`,
`klt lvs`, downstream tooling) already parse them as plain strings — a much
larger blast radius and test-churn cost than documenting the existing,
stable split. The table below is the durable fix: it is the one place a
consumer (or a future migration) checks to know a field's shape without
probing the value's Python type at runtime.

**One class of field is exempt from "do not force a migration" (issue
#2659): an input path a verb echoes beside a `provenance.input.content_hash`
that covers it.** That field is not merely nicer as an envelope, it is the
*only* shape in which it works at all for its stated purpose — closing the
`input_verified` loop from a checkout other than the producing one (see
"Shared `provenance` block" above). So `drc`'s `file`, `extract`'s `file`
and `lvs`'s `layout` moved to the envelope column below even though #2073
left them alone, and a new verb echoing a hashed input emits the envelope
from the start rather than being added to the plain-string table.

**The exemption stops at inputs, deliberately.** It does not extend to an
*output* path in the same response — `extract`'s `netlist_path`, `spef_path`
and `abstracted_cells[].lef_path` all stayed plain strings through #2659's
bump (`spef_path` has since moved, see issue #9586, the other two with it,
see issue #9595, and `subcircuit.path` after them, see issue #9639; all
below). The envelope carries no repo root of its own, so a `scope: "repo"`
entry is resolvable only against *one* root per envelope, and for a cited
envelope that root is the input artifact's repo (the one the evidence is
committed in). An output written outside it would degrade to `path: null`
and leave a caller with no machine-readable handle on the file it just asked
`klt` to write — a real loss for an output, and no gain for `input_verified`,
which reads the input field only (`signoff.py`'s `_INPUT_ARTIFACT_FIELDS`).

**One output path moved to the envelope anyway, under a later ruling
(issue #9226).** The `klt sim` deck-list and command-list reports'
top-level `outdir` is the deliberate exception: the 2026-12-06 operator
ruling on #9187 is that `klt sim` evidence records stop carrying absolute
client paths, and a list report is committed as evidence exactly like a
corner report — an absolute `outdir` failed `lint-envelope` like any plain
string. The loss the paragraph above warns about is bounded here, because
the field is not the caller's only handle on the output: a caller that
controls the run chose the directory (`--outdir`, else `.klt/sim` beside
the request), `--format text` prints it, and a `scope: "repo"` entry
resolves against the checkout containing the request file. A directory
outside that checkout reports `{"path": null, "scope": "external"}`. The
retype is a `schema_version` bump (`3` -> `4`); reports committed before
it keep the absolute string. See [`docs/cli/sim.md`](cli/sim.md),
"Resolving a list report's `outdir`".

**A second output path followed it: `extract`'s `spef_path` (issue
#9586).** `klt extract --spef` reported the SPEF it wrote as a plain absolute
host path, so a committed `--spef` report carried its producing checkout —
the leak the envelope exists to avoid, and the same reasoning #9226 applied
under the #9187 ruling to the one extract output that is committed as
evidence. The #2659 loss argument is bounded the same way: the caller chose
`--spef`, so it already knows where the file is. `spef_path` is now
`env_provenance.repo_relative_path(...)` against the same repo root as
`file` (the checkout containing the input layout): `{"path": "<repo-relative>",
"scope": "repo"}` inside it, `{"path": null, "scope": "external"}` outside
(or in a git-ignored directory, #9460), and `null` — not `{..."absent"}` —
when `--spef` was omitted. A new top-level `spef_content_hash` (`sha256:<hex>`
of the written SPEF, `null` without `--spef`; the form `klt sta` already
reports) binds the report to the SPEF's bytes in place of a location; the
SPEF is reproducible (fixed `*DATE`, #1627), so the hash is stable across
checkouts at one klt version. The retype is a `schema_version` bump (`4` ->
`5`); reports committed at 4 keep the absolute string.

**A third and fourth followed it: `extract`'s `netlist_path` and
`abstracted_cells[].lef_path` (issue #9595).** After #9586 a default `--spef`
report still failed `klt env-provenance lint-envelope` on `netlist_path`, so it
was not committable without a hand-rolled root-strip. The same reasoning
applies and the loss is bounded the same way: the caller chose the netlist's
`-o` (or it defaults beside the layout) and chose each `--abstract-cell-lef`,
and `netlist_sha256`/`netlist_normalized_sha256` already bind the report to the
written bytes. Both are now `env_provenance.repo_relative_path(...)` against the
checkout containing the input layout: `{"path": "<repo-relative>", "scope":
"repo"}` inside it, `{"path": null, "scope": "external"}` outside it (or in a
git-ignored directory, #9460), and a bare `null` — not `{..."absent"}` — for
`netlist_path` under `--no-netlist` and for the `lef_path` of a cell no LEF
supplied pins to (an `in_cell_labels` cell with no LEF merge). The retype is a `schema_version` bump (`5` -> `6`); reports committed at 5
keep the absolute string, so a consumer reads either shape and keys on
`schema_version`. `--check --rerun` of a schema-5 report is `drifted` on
`schema_version` alone — `netlist_path` itself is never reported as drift.

**A fifth followed it: `extract`'s `subcircuit.path` (issue #9639).** After
#9595 a `--subcircuit` report still failed `klt env-provenance lint-envelope`:
the sliced deck's path, written only by `--subcircuit`, was not covered by
#9586 or #9595, and this document said nothing about its shape. The same
reasoning applies and the loss is bounded the same way: the caller chose
`--subcircuit-output` (or the deck defaults beside the flat netlist), and
`subcircuit.sha256` binds the report to the deck's bytes. It is now
`env_provenance.repo_relative_path(...)` against the
checkout containing the input layout: `{"path": "<repo-relative>", "scope":
"repo"}` inside it, `{"path": null, "scope": "external"}` outside it (or in a
git-ignored directory, #9460); the `subcircuit` block itself stays `null`
without `--subcircuit`. The retype is a `schema_version` bump (`6` -> `7`);
reports committed at 6 keep the absolute string, so a consumer reads either
shape and keys on `schema_version`.

**The retype is applied where the report is emitted, not inside `run_extract`.**
`run_extract` returns the real `netlist_path` (and `lef_path`, and
`subcircuit.path` since #9639): `klt pex` opens that file and the
`--check --rerun` replay names it, and an in-process caller
must not have to recover a filesystem path from a redacted envelope.
`klt extract --format json`/`--format text`, `--backend batch` and
`--check --rerun`'s embedded `fresh` report scope these fields through
`extract_output_paths.scope_output_paths(report, layout)`, which returns a copy
and is idempotent; a library caller committing `run_extract`'s dict calls it the
same way. `abstracted_cells` is copied rather than rewritten in place, because
`klt lvs` echoes the same list in its own report, where `lef_path` is out of
scope here and stays a plain string.

**`--subcircuit` slicing is local-only; `--backend batch` only upgrades a
collected report.** `--backend batch` refuses a request naming `subcircuit`
before upload (issue #9676), so a batch run never produces a `subcircuit`
block. `subcircuit.path` under `--backend batch` is therefore compatibility
handling of an already-collected runner report that carries the block (a
schema-6 runner's plain string): `scope_batch_report` scopes it to the
envelope and reports the runner's `schema_version` if that is newer than 7,
else 7.

**Extract runset input (issue #9677).** Version 8 records the resolved
`--deck-file` in both `deck_file` and `provenance.runset.deck_file` as a
`{path, scope}` envelope. A deck in the layout checkout has a repo-relative
path. An external or git-ignored deck has `{"path": null, "scope": "external"}`.
In either case, `provenance.runset.content_hash` identifies the deck bytes.
`klt extract --check` resolves a repo path from the saved report's checkout.
Reports through version 7 carry a string, which keeps its original meaning.

**Which checkout is "the checkout containing the request file" (issues
#9454, #9460).** The nearest `.git` ancestor of the request is the root, and
whether a path is `scope: "repo"` under it is decided **per path**, by git's
own answer (`git check-ignore`): a path the repository excludes is `{"path":
null, "scope": "external"}`; a path it tracks, or merely does not exclude,
keeps `scope: "repo"`. Tracked content is never "ignored" -- a file
force-added beneath an ignored directory is a `repo` path.

- A `.git`-less copy of a checkout staged under an unrelated repository, as a
  sandbox at `<repo>/loom-nt/<id>/<run>/baseline/` is, sits wholly inside the
  directory that repository excludes, so every entry of the copy is
  `external` rather than carrying the sandbox prefix under `scope: "repo"`
  (#9454) -- naming nothing in the checkout the report is committed into.
- A request run from an ignored scratch directory (`.gitignore` =
  `scratch/`) reports `scratch/top.spice` as `external`, while a committed
  `design/dut.spice` it `.include`s from outside that directory stays
  `{"path": "design/dut.spice", "scope": "repo"}` (#9460). A closure entry's
  `sha256` pins identity either way.
- This applies to the run's *input* fields (`netlist`,
  `environment.netlist_closure[]`, `models_lib`, `param_file`, the model
  files, ...). The run's *output* paths -- the list reports' `outdir` and
  `environment.resume.checkpoint_path` -- follow the request's directory
  instead: `external` only when the repository excludes *that* directory, so
  the default `.klt/` artifacts directory (ignored by convention) keeps its
  handle in an ordinary checkout.
- An input that git ignores in an ordinary checkout (a generated
  `.klt-*.spice` netlist) reports `external`; every tracked or un-ignored
  input, a `.git` entry with no repository behind it, git absent or failing
  or hung, and no git ancestry at all keep the previous output byte for byte.
  The closure is asked about in one batched `git check-ignore -z --stdin`
  per report, not one subprocess per entry.
- When the request's directory itself is excluded, so that the run's *output*
  handles are withheld, `klt` prints one `klt: warning:` line on stderr
  naming that directory (issue #10993): the redaction is otherwise silent,
  and the files are still written (under `<request dir>/.klt/<verb>/<run_id>/`,
  or the named `outputs.dir`; a verb whose layout differs names its own, as
  `klt functional-verification` does its `.klt/functional-verification/` or
  `-o/--outdir`). One line per directory per process; stdout JSON, exit codes
  and every `{path, scope}` value are unchanged. Under `--format json` it is
  flushed ahead of the report and dropped ahead of the error envelope, like
  every `klt: warning:` line (issue #6935).
- A withheld output handle is still located for the caller that has the
  request: beside the unchanged `{path, scope}`, `klt functional-verification`
  (issue #11483) adds `request_dir_path` to each output envelope — the file's
  POSIX path relative to the request's directory, never absolute and never
  naming a component above that directory, so a `.git`-less copy staged under
  an unrelated repository carries no sandbox prefix. It is `null` for an
  output directory outside the request's (`-o/--outdir` elsewhere), and the
  key is absent whenever the handle is kept. No field claims `scope: "repo"`
  for what git excludes; see `docs/cli/functional-verification.md`,
  "Artifacts".

**The request-anchored verbs ask the same question of the request (issue
#9510).** `klt synthesize`/`op-sanity`/`size`/`place-and-route`/`sta`/`em`/
`functional-verification` anchor on the request file's directory, and `klt
lef-abstract` on the layout's own, and the per-path rule above applies
unchanged: an input the repository excludes -- above all anything in a
`.git`-less copy of a checkout staged under an unrelated repository -- is
`{"path": null, "scope": "external"}` instead of carrying the sandbox prefix
under `scope: "repo"`. Their outputs (`netlist_path`, `script_path`, the
OpenROAD `engine_logs[]` records, `klt em`'s `artifacts`,
functional-verification's `results_xml` and transcripts, ...) follow the
request's directory like `klt sim`'s, so the default `.klt/` artifacts
directory keeps its handle in an ordinary checkout; so does the LEF stub
`klt synthesize` generates for a LEF-only macro (`blackbox_path`), while a
generated script's *text* still relativises an ignored source. An input git
ignores in an ordinary checkout (a generated `top.def`) reports `external`;
every tracked or un-ignored path is byte-identical. `klt place-and-route
--portable-paths` rewrites its absolute-path strings by the same rule.

**`klt lvs`/`klt drc --portable-paths` walk by the same rule (issue #9514).**
The opt-in rewrite measures every absolute-path string against the
request's (`klt lvs`) or the layout's (`klt drc`) *checkout* instead of the
nearest `.git`, so from a `.git`-less copy of a checkout staged under an
unrelated repository a rewritten path is `{"path": null, "scope":
"external"}` -- a string-typed leaf (`klt drc`'s `deck`, `deck_artifacts.dir`
and `--engine both` `file`) its basename -- rather than carrying the sandbox
prefix. Each run's artifacts follow its directory: `klt lvs`'s kept extracted
netlist (`environment.extracted_netlist`, under `.klt/lvs/`) and `klt drc`'s
retained `deck_artifacts.dir` keep their handle in an ordinary checkout
whatever git says about them. An input git ignores in an ordinary checkout
(a deck under `build/`) now reads `external` or its basename; every tracked
or un-ignored path, and everything git cannot answer for, is byte-identical,
and `--check --rerun` rewrites its own fresh report by the same rule.

No `schema_version` bump: the shape and the `scope` enum are unchanged, and
`external` is the value the contract already defines for a path that will
not resolve in the committed checkout.

**`scope: "repo-ignored"` (issue #10246).** The rule above stays the default
for every field of every verb. `klt sim --closure-ignored-paths` is the one
opt-in exception, and it touches one field: a hashed
`environment.netlist_closure[]` entry whose file is inside the checkout root
and excluded by git is recorded as `{"path": "<repo-relative POSIX path>",
"scope": "repo-ignored", "sha256": ...}` instead of `{"path": null, "scope":
"external", ...}`.

- The path is relative to the same root as a `repo` path, and the value is
  never `repo`. `repo` promises that the path resolves in any clone of the
  committed checkout; `repo-ignored` says git does not carry the file, so a
  clone may not have it.
- A path outside the root is still `external` with no path, a tracked or
  un-ignored one still `repo`, and everything git cannot answer for is
  unchanged. Order and every `sha256` are the default report's. The
  top-level `netlist`, `models_lib`, `param_file`, the model files and every
  other verb never carry the value.
- From the `.git`-less sandbox copy above, the excluded path is relative to
  the *enclosing* repository, so it carries the sandbox prefix
  (`loom-nt/<id>/<run>/baseline/...`). That is the disclosure the default
  prevents and the reason the value is written only when the caller asks.
- Readers: `klt sim --check` joins the path to the report's own checkout (or
  `--root`) as it does for `repo` and re-hashes the file, reporting it
  missing by name where it is absent. `klt signoff --manifest` does not read
  it; the include is `unverifiable` (`reason: "ignored"`).

No `schema_version` bump: the entry's shape is unchanged, and the value is
additive and opt-in (see "Pre-1.0 caveat: value sets within an unchanged
shape can grow"). A report written without the flag is byte-identical to
before, so a consumer meets the value only when the report's producer asked
for it. A reader that does not know the value should treat the entry as it
treats `external` — a path it cannot rely on — which is what `klt` readers
that predate it do.

**The layout-anchored verbs ask the same question of the layout (issue
#9457).** `klt drc`/`extract`/`lvs`/`erc`/`pex`/`array-check` anchor their
input `{path, scope}` fields (`file`, `layout`; for `lvs` also `reference`
on the curated engine; for `pex` also `reference_netlist` and
`testbenches[].{request,netlist,schematic_netlist}`) on the layout's own
directory, and the per-path rule above applies
unchanged: a layout the repository excludes -- above all a `.git`-less copy
of a checkout staged under an unrelated repository -- is `{"path": null,
"scope": "external"}` instead of carrying the sandbox prefix under
`scope: "repo"`, its `provenance.input.content_hash` still pinning it. An
input git ignores in an ordinary checkout (a generated layout under
`build/`) reports `external` here too, as `klt sim`'s ignored inputs do;
every tracked or un-ignored layout is byte-identical. `klt pex`'s *written*
netlists (`netlist`, `schematic_flatten.netlist`, `device_only_netlist`, each
multi-top `tops[].netlist`) and the whole `measurement.sides` block follow the layout's directory like
`klt sim`'s outputs, so the default `.klt/pex/` artifacts directory keeps
its handle in an ordinary checkout.

**`{path, scope}` envelope fields**, as of `dbb82fbe` (2026-10-02):

| Command | Field(s) | `SCHEMA_VERSION` | Originating issue |
|---|---|---|---|
| `synthesize` | `partial.netlist_path`, `partial.stats_path`, `netlist_path`, `script_path`, `run_script_path`, `restructuring.restructured_netlist_path`, `arithmetic.candidates[].measured.{netlist_path,script_path}` | 2 | #1844 |
| `synthesize` | `sensitivity.variants[].{source_path,script_path,netlist_path}` — present only under `--order-sensitivity`; `netlist_path` is bare `null` for a variant whose run failed. The whole block is dropped from `--check --rerun`'s comparison (it is not replayed). Additive `sensitivity.variants[].source_paths` (one `{path, scope}` per rewritten source, in `sources` order; `source_path` is its first entry) and `sensitivity.modules_not_permuted` (names of used modules left out of the measurement) since #10756 | 2 | #10226 (#10756) |
| `pex` | `layout`, `netlist`, `reference_netlist`, `testbenches[].{request,netlist,schematic_netlist}` | 2 | #1261 (`testbenches[].netlist` additionally #2875); additive `measurement.mode: "extract-only"` (`--extract-only`, #3739) carries `reference_netlist: {path: null, scope: "absent"}` and empty `testbenches[]`/`delta[]` |
| `sim` | `netlist`, `environment.models_lib`, `environment.resume.checkpoint_path`; `outdir` on deck-list, command-list and `--portable-paths` corner reports (the artifacts directory, anchored to the checkout containing the request file, or `{"path": null, "scope": "external"}` outside it or with no checkout). In a multi-shard merge with an external base or a mix of portable and unflagged reports, `corners[].outdir` and `plots[].outdir` carry the portable entries' source bases and the merged report omits top-level `outdir`. | 4 | #1261 (`models_lib` additionally #1274); #9226 (list `outdir`); #10968 (portable corner `outdir`) |
| `sim-replay` | `reports.a.path`, `reports.b.path` (the two hashed input reports, each beside its `content_hash`; both anchored on the checkout containing report A, so `{"path": null, "scope": "external"}` outside it) | 1 | #11154 |
| `sim-reassess` | `reassess.source_report.path`, `reassess.request.path` (the hashed source report and the request that produced it; both anchored on the checkout containing the source report, so `{"path": null, "scope": "external"}` outside it). The envelope is otherwise the source's own `klt sim` report | 1 (the additive `reassess` block) | #11395 |
| `size` | `models_lib` | 2 | #1274 |
| `em` | `artifacts.{mesh,spec,report,log}` (retained layout runs also `layout`, `mesh_report`, `mesh_log`), each with additive `sha256` — the hashed envelope #4931 defines. All of them use the repo containing the request file (#6764): same request, same report from any invoking directory; present paths outside that repo (or no repo at all) have scope `external` | 1 | #5616 |
| `place-and-route`, `sta` | `provenance.derived_macro_lefs[]` for a bound vendor LEF. Each entry carries the request-repo-scoped path, its `content_hash`, and the run-directory `filename` for use even when the path is external. | 1 (P&R), 2 (STA) | #9326 |
| `sta` | `macro_liberties[].path` — one record per macro liberty a corner's session `read_liberty`'d, with its `content_hash` pinning the bytes read and `lib_key` naming the `macros[].lib` entry it came through (the corner, or `default`). With it the additive digest `macros[].lef_content_hash` of the request's own macro LEF, also when a derived LEF was bound (`null` for a black box). Both always present, `[]` when a corner read no macro liberty. Resolved against the repository containing the request file, like `def_path` | 2 | #11038 |
| `place-and-route`, `sta` | New OpenROAD log fields `engine_logs[]` (P&R), `engine_log` / `corners[].engine_log` (STA): `script_path`, `metrics_path`, `directory`, `stdout_path`, `stderr_path`, `metadata_path`. Since #6764 every field resolves against the repo containing the request file (never the invoking cwd); an `outputs.dir` outside that repo makes the P&R fields `external` | 1 | #2124 |
| `characterize` | `cell.netlist`, `cells[].cell.netlist` | 1 | #2502 (`cells[]` #2503) |
| `drc` | `file` (the hashed input layout; both engines) | 3 | #2659 |
| `extract` | `file` (the hashed input layout; both response builders) | 4 | #2659 |
| `extract` | `spef_path` (the SPEF `--spef` wrote; `null` without it, `{path: null, scope: "external"}` outside the checkout containing the input layout), with additive `spef_content_hash` (`sha256:<hex>`, `null` without `--spef`; the same digest of the same bytes as `spef_sha256`, which is the bare-hex form `--backend batch` verifies against, while this prefixed form matches `klt sta`: a deliberate dual encoding, #9611) | 5 | #9586 (an output path moved to the envelope, as #9226 did for `sim` `outdir`; schema-4 evidence carries absolute strings) |
| `extract` | `netlist_path` (the written SPICE netlist; bare `null` under `--no-netlist`, `{path: null, scope: "external"}` outside the checkout containing the input layout), `abstracted_cells[].lef_path` (bare `null` when no LEF supplied the cell's pins). Scoped where the report is emitted; `run_extract` itself returns the real paths | 6 | #9595 (the remaining extract output paths moved to the envelope after #9586; schema-5 evidence carries absolute strings) |
| `extract` | `subcircuit.path` (the deck `--subcircuit` wrote; the `subcircuit` block is `null` without the flag, and the path is `{path: null, scope: "external"}` outside the checkout containing the input layout or in a git-ignored directory, #9460). Scoped where the report is emitted; `run_extract` itself returns the real path. Slicing is local-only (`--backend batch` refuses `subcircuit`, #9676): under batch the scoping is compatibility handling of an already-collected runner report that carries the block. Its sibling `subcircuit.sha256` is not a path and binds the report to the written bytes whatever the scope | 7 | #9639 (an output path #9595 did not cover, moved to the envelope after it; schema-6 evidence carries absolute strings) |
| `extract` | `deck_file`, `provenance.runset.deck_file` (the input deck used by `klayout-runset`, relative to the layout checkout or `{path: null, scope: "external"}`) | 8 | #9677 |
| `lvs` | `layout` (the hashed layout side, `schema_version` 2, #2659); `reference` (the resolved reference netlist, `schema_version` 3, #4984; the `klayout-runset` engine keeps both as plain strings). A `--backend batch` report (#10076) carries the same caller-checkout envelopes: the runner's git-less tree has none to anchor on, so both -- and `provenance.pin_order_sources[].path` / `reference_conversion.pin_order_files[]` -- are rebuilt on the caller from the staged files, and `provenance.input.content_hash` (role `layout`) is checked there against the uploaded bytes before the report is returned | 3 | #2659, #4984 |
| `erc` | `file` (the hashed input layout; `spec` stays a plain string) | 2 | #2703 |
| `lef-abstract` | `file` (the hashed input layout; `socket` and `output` stay plain strings; `{path: null, scope: "absent"}` under `--no-layout`, #5714) | 2 | #2703 |
| `place-and-route` | `netlist` — the input netlist `provenance.input.content_hash` pins (additive, no bump) | 1 | #3751 |
| `sta` | `def_path`, `verilog_path`, `spef_path` (`null` when the request does not use that input) | 2 | #2879 (moved from the plain-string table; schema-1 evidence carries absolute strings) |
| `sta` | `sdf` / `corners[].sdf` — a written output: the envelope plus `content_hash` (`null` unless `request.sdf: true`; additive, no bump) | 2 | #2886 |
| `functional-verification` | `environment.{results_xml,test_log,build_log}`, `environment.initial_state.runs[].results_xml`, `mutation_testing.results[].log_path` (`{path: null, scope: "absent"}` when there is none, e.g. `results_xml` on the Verilog-bench path, and every `initial_state.runs[].results_xml` there, issue #9111; `--format text` still prints the real paths), and (schema_version 3, #5784) the echoed *inputs*: `environment.sdf.file`, `environment.initial_state.netlist`, and `environment.source_defines` — the last retyped from an absolute-path-keyed object to a list of `{"source": <envelope>, "defines": {...}}` (an envelope cannot be a JSON object key, and a source outside the repo has no path to key on; `[]` when absent). The `environment.{results_xml,test_log,build_log}` and `initial_state.runs[].results_xml` envelopes also carry an additive `sha256` (`sha256:<hex>` of the file as written, `null` when it was not produced, #4931). Cocotb reports also record the entry file in `environment.testbench_module` (#12505), with the same bare SHA-256 hex digest format as `environment.sources[]`. All these fields use the repo containing the base for relative paths in the request. By default the base is the request file's directory, or the invoking directory for stdin and inline JSON, whose envelopes can therefore differ between invocations. `--base-dir` overrides either default. The same request file with its default base, or a fixed absolute `--base-dir`, keeps the classification repo stable. A relative `-o/--outdir` follows the invoking directory, so an artifact's path or scope can still change. If the base is outside every repo, present paths have scope `external` (#6762). Version 4 adds `coverage.info_path` in the same hashed envelope, anchored to the request repo | 4 | #4279 (moved from the plain-string table; schema-1 evidence carries absolute strings), #5784 (the echoed inputs; schema-2 evidence carries absolute strings) |
| `array-check` | `file` (the hashed input layout) | 2 | #5788 |
| `abut-check` | `files[].path` (each hashed input stream) | 1 | #12141 |

**Plain-string fields** — intentionally unchanged:

| Command | Field(s) | `SCHEMA_VERSION` |
|---|---|---|
| `place-and-route` | `odb_path` (additive in #11872, paired with `odb_content_hash`; `--eco` reports also pair `def_path` with `def_content_hash`), `def_path`, `unrouted_def_path`, `gds_path`, `verilog_path`, `library_limit_report_path` (also in the route stage and per-corner entries, null when no report is available, additive in #7588), `antenna_report_path` (also in the route stage and per-corner entries, null when no report was written, additive in #11119) (plain strings by default; a request with `portable_paths: true` rewrites these and the other path fields to `{path, scope}` / `$PDK_ROOT/...` so the report is committable, issue #3820 — see `cli/place-and-route.md` → Response) | 1 |
| `place-and-route` (nested `spef_sta` block) | `spef_path`, `sdf_path` | (parent's `SCHEMA_VERSION` = 1) |
| `sim` | a corner report's `corners[].artifacts.*` (log, raw, waveform, deck, values, ...), `corners[].passes[].raw`, `corners[].artifacts.plots[].path`, top-level `plots[].path` and `measurements[].plot` (absolute by default, a relative `--plot` as given). A report written with `--portable-paths` writes them relative to `outdir`, using the entry's own `outdir` if present after a merge. With a repo-scoped `outdir`, a file outside the checkout has a `null` path (#10968). | 4 |
| `equiv` | `artifacts.{script_path,netlist_path,log_path}`, `artifacts.stage2_{script_path,log_path}` | 1 |
| `gen` | `gds_path` | 1 |
| `gen-compose` | `gds_path` (top-level and per-block) | 1 |
| `draw` | `gds_path` | 1 |
| `layout-plan-execute` | `gds_path` | 1 |
| `layout-plan-check` | `gds_path` | 1 |
| `lef-abstract` | `output`, `socket` | 2 |
| `arith-gen` | `verilog_path`, `reference_path`, `testbench_path`, `techmap_path`, `equiv_request_path`, `output_dir` | 1 |
| `functional-verification` | `trace.path` (absolute waveform filename, which can trigger a provenance lint finding) | 4 (`coverage.info_path` moved to the envelope table in #6005) |
| `yield-campaign` | `campaign.sim_report_path`, `campaign.request_path` | 1 (`yield_analysis.py`) |
| `characterize` | `liberty.path`, `liberty.roundtrip.probe_netlist`, `simulation.{testbench,request,report}`, `cells[].simulation.{testbench,request,report}`, `comparison.{ours,reference}` | 1 |
| `device-limits` | `netlist` (the input path as given); `file` on `findings[]`, `not_evaluated[]`, `unread_includes[]` and `unfollowed_libs[]` (relative to the netlist) | 1 |

A field moving from this table to the envelope table above is a breaking
change to that field (a retype, `dict` in place of `str`) and earns a
`SCHEMA_VERSION` bump on its own module, following the `synthesize.py:246` /
`pex.py:160` / `sim.py:127` precedent — the same rule "Design: additive
envelope, not a wrapping envelope" states for the top-level envelope applies
per-field here too. There is no tool-wide signal for "which shape does field
X use today" beyond this table; re-check it (and this table's own `git log`)
before writing a consumer that assumes one shape tool-wide.

For `klt equiv` with `engine: "yosys-sequential"`, the optional boolean
`transition_first` (default `false`) tries the register-transition check
before stage 1. An early proof sets `transition_check.status` to `"proven"`.
Its evidence is in `artifacts.transition_*`. The skipped stage's
`artifacts.script_path`, `artifacts.netlist_path`, `artifacts.log_path`,
`coverage.equiv_cells` and `coverage.registers` are `null`. If the check falls back, stage 1 and
any bounded search keep their own budgets. A killed stage retains its
partial log for diagnosis. Only a completed stage-1 checkpoint can be
adopted by `--resume`. See [the sequential engine](cli/equiv.md#yosys-sequential--register-correspondence-sequential).

### Repo-relative provenance in *committed* artifacts (issue #2224)

The table above describes what `klt` **emits**. The rule for what a consumer
**commits** is stricter, and it is one rule:

> A committed artifact must contain no absolute host path. Reference an input
> by repo-relative path (`{path, scope}`) or by content hash
> (`provenance.input.content_hash` / `provenance.deck.content_hash`) — never
> by where it happened to live on the machine that produced it.

This is not style. A committed record embedding `/Users/<user>/…` regenerates
to *different bytes* on every other checkout, so any CI job that re-derives
the artifact and byte-compares it fails for a reason that has nothing to do
with the design — the failure mode 2AMLogic/gf180-surge#39 hit, and again in
a sibling repo the same week (SXT-013). A plain-string field from the table
above is the usual carrier: it is absolute by construction, so a consumer that
commits the envelope verbatim commits the absolute path with it.

`klt env-provenance lint-envelope FILE…` enforces the rule mechanically — it
walks a JSON envelope and fails (exit `3`) on any string field carrying an
absolute host path, naming the offending field by dotted path, with
`--allow-prefix` for genuinely machine-wide PDK/tool install roots. It is
deliberately broader than `klt env-provenance scan`, which answers the
*disclosure* question (home-shaped paths only): `/opt/build/out.def` names
nobody and breaks reproduction just as thoroughly. See
[`cli/env-provenance.md`](cli/env-provenance.md) → `lint-envelope` for the
full rule set, the comparison table, and the CI wiring. Since #2230 this
repo gates its own tree with it — `git ls-files 'examples/**/*.json' | xargs
klt env-provenance lint-envelope`, with an **empty** allow-list, in
`.github/workflows/ci.yml`'s `Lint (ruff)` job.

### Pinned derived artifacts: `pinned: true` (issue #2279)

Path hygiene is necessary but not sufficient. A committed artifact can be
path-clean and still carry bytes that depend on the *generating host's*
floating-point environment: a value computed through `math.pow`/`math.exp`
(or numpy `power`/`float_power`, whose `np.float32` result diverges from
double-pow-then-round under NEP-50) legitimately differs in the last ulp
between conforming libms, so the same generator on macOS/py3.14 and
ubuntu/py3.12 produces different committed bytes (the gf180-surge PR #49 /
PR #45 incidents). The rule this adds to the one above:

> An evidence-generating code path must be **integer-exact**, read its
> floats from a **committed pinned table** (a decimal literal parses to the
> same double on every host), or commit a **pinned artifact** — bytes
> written once, with the generator's identity + inputs recorded, so drift
> detection compares against the pin rather than silently regenerating.

A pinned artifact whose envelope is JSON carries:

| Field | Meaning |
|---|---|
| `pinned` | `true`. The committed bytes are the reference; nothing regenerates them silently. |
| `generator` | Repo-relative path of the generator script that produced the bytes. |
| `generator_sha256` | sha256 of that script's source at pin time — proves the committed generator is the one that produced the committed bytes. |
| `regenerate` | The command a human runs (on a trusted host) to regenerate before re-pinning. Recorded, never executed by tooling. |

The enforcement point is the artifact-determinism check
([`scripts/check_artifact_determinism.py`](../scripts/check_artifact_determinism.py)):
a manifest entry declares `float_discipline: "pinned-artifact"` plus the same
pin (`generator_sha256`, `regenerate`, per-artifact `artifact_sha256`); the
check then never regenerates that generator, verifies the pin instead, and
flags `stale_pin` (generator source moved after pinning) / `pin_drift`
(committed bytes moved after pinning) at exit `1`. Generators that do *not*
declare the escape hatch are statically scanned for host-libm float
computation and flagged (`host_float_op`). Full rules, the flagged/not-flagged
operator lists, and the negative controls:
[`guides/golden-artifact-determinism.md`](guides/golden-artifact-determinism.md)
→ "Float provenance rules for committed evidence".

## Path-only (non-result) keys (issue #2723)

`klt drc` and `klt extract` echo caller-supplied filesystem paths. Two analyses
of identical inputs run from different directories therefore never produce
byte-identical reports, even when every result is identical. A consumer that
hashes, diffs, or dedupes reports should drop the keys below rather than
hard-code names from observation. The lists are also importable constants in
`src/klayout_tools/_report_verify.py` (`DRC_PATH_ONLY_PATHS`,
`EXTRACT_PATH_ONLY_PATHS`, `PATH_ONLY_KEYS_BY_VERB`) with a helper
`strip_path_only_keys(report, verb)`; a test fails if a path-bearing key is
added without being registered. Paths use dotted notation, `*` standing for
any list index. The wildcard is meaningful only on this canonicalization
side: drift exclusion in `--rerun`/`--check` verdicts
(`diff_verdict_fields(exclude=...)`) matches by exact path, so a `*` entry
in an `exclude` set is rejected with a `ValueError` rather than silently
ignored (issue #5586) — a per-list-entry exclusion belongs in a
`strip_path_patterns` set passed via `committed_for_diff`/`fresh_for_diff`.

| Verb | Key | Meaning |
|---|---|---|
| `drc` | `file` | input layout, as provided by the caller |
| `extract` | `file` | input layout, as provided by the caller |
| `extract` | `netlist_path` | `{path, scope}` of the written SPICE netlist (explicit `--output`, else derived from `file`; a plain string in `schema_version` <= 5 reports); `null` only under `--no-netlist` (issue #2850), where `netlist_sha256` is `null` too. The `netlist_sha256`/`netlist_normalized_sha256` beside it are **not** path-only: they bind the report to the written bytes whatever the scope |
| `extract` | `netlist_normalized_sha256` | additive (issue #3407): SHA-256 hex of the flat `devices[]`/`nets[]` connectivity with anonymous-net (`$N`) numbering normalized away, so it is stable across `klayout` builds where `netlist_sha256` (written-bytes hash) is not; `null` exactly when `netlist_sha256` is, for a report this client derives; under `--backend batch` the report is the runner's, passed through, so the key is always present but may be `null` independently of `netlist_sha256` when the runner omits it (e.g. a runner behind the client under a relaxed `batch.runner_version_check`); no `schema_version` bump |
| `extract` | `spef_path` | `{path, scope}` of the written SPEF (`--spef`; a plain string in `schema_version` 4 reports), else `null`. Its sibling `spef_content_hash` is **not** path-only: it is a result, so a `--check --rerun` diff compares it like any other field |
| `extract` | `spef_sha256` | additive (issue #9587): SHA-256 hex of the SPEF bytes written. The same digest of the same bytes as `spef_content_hash` without its `sha256:` prefix: a deliberate dual encoding (#9611), this bare-hex form being the one `--backend batch` verifies the collected SPEF against (as `netlist_sha256` is) and `spef_content_hash` the one `klt sta` records; both are `null` without `--spef`, and neither is removed or renamed without a `schema_version` bump. `null` exactly when `spef_path` is, for a report this client derives; under `--backend batch` the report is the runner's, passed through, so the key is always present but may be `null` independently of `spef_path` when the runner omits it (e.g. a runner behind the client under a relaxed `batch.runner_version_check`); no `schema_version` bump |
| `extract` | `subcircuit.path` | `{path, scope}` of the written sub-circuit netlist (`--subcircuit`; at `--subcircuit-output`, else derived from the flat netlist's path; a plain string in `schema_version` <= 6 reports). Its sibling `subcircuit.sha256` is **not** path-only: it binds the report to the written bytes whatever the scope |
| `extract` | `resistance_subcircuit.path` | `{path, scope}` of the deck `--resistance-subcircuit` writes (issue #10677), present only when the flag was given and `null` when no net qualified. Its sibling `resistance_subcircuit.sha256` is **not** path-only: it binds the report to the written bytes whatever the scope |
| `extract` | `abstracted_cells.*.lef_path` | `{path, scope}` of the LEF file an abstracted cell's pins came from (a plain string in `schema_version` <= 5 reports), `null` when no LEF supplied the cell's pins |
| `extract` | `parasitics.coefficient_file.path` | `{path, scope}` of the `--parasitics-file` coefficient file (issue #11236), present only when the flag was given. Its sibling `parasitics.coefficient_file.sha256` is **not** path-only: it binds the report to the file's bytes whatever the scope |
| `extract` | `parasitics.resistance_temperature.coefficient_file.path` | `{path, scope}` of the `--resistance-tempco-file` temperature-coefficient file (issue #12122), present only when the flag was given. Its sibling `parasitics.resistance_temperature.coefficient_file.sha256` is **not** path-only: it binds the report to the file's bytes whatever the scope |
| `extract` | `pdk.root` | `{path, scope}` of the PDK install (never absolute, but host-dependent) |
| `extract` | `timing` | run-scoped, not a path (issue #3181): wall-clock seconds for this run, differs on every run |

Separately, `provenance.klt_version`, `provenance.klayout_version`, and
`provenance.pdk.version` (`VOLATILE_PROVENANCE_PATHS`) differ across tool
builds even when every path matches, so reports are comparable across
checkouts only for the same tool build; `strip_path_only_keys(...,
include_volatile_provenance=True)` drops those too. The default report shape
is unchanged: these fields are still emitted as before (no `schema_version`
change). A `--path-root` option that records them relative to a caller-given
root is tracked separately.

## Run-specific fields (issue #5182)

Some envelope fields describe the run or the machine, not the layout/input.
A consumer that commits an envelope as evidence and compares it with a fresh
run should drop these before comparing; `--check --rerun` already does
(`_report_verify.VOLATILE_PROVENANCE_PATHS` is the single source of truth, and
a test keeps this table equal to it). Dotted paths:

<!-- run-specific-fields:begin -->
| Run-specific path | Varies with |
| ----------------- | ----------- |
| `timing` | wall-clock of this run (issue #3181) |
| `provenance.klt_version` | tool build |
| `provenance.klt_git_commit` | tool build (issue #4412) |
| `provenance.klt_reinstall_spec` | tool build (issue #4412) |
| `provenance.klayout_version` | KLayout build |
| `provenance.klayout_module_version` | pip `klayout` wheel on a binary-backed report (issues #5660, #9670) |
| `provenance.pdk.version` | PDK release stamp |
| `provenance.pdk.commit` | PDK upstream commit (issue #3786) |
| `provenance.pdk.linked_trees` | host PDK install layout |
| `provenance.pdk.ambiguous_sources` | other PDK roots on this machine (issue #2564) |
| `provenance.pdk.source` | how the PDK was resolved — search roots vs `$PDK_ROOT` vs `--pdk-root` (issue #5863) |
| `provenance.pdk.install` | store marker's record of what placed the PDK tree on this host (issue #8007); its `synced` is that host's own install time, so the object differs across hosts at one pinned PDK (issue #11286) |
| `provenance.pdk.store_layout` | layout the PDK tree was found in on this host (issue #8007) |
<!-- run-specific-fields:end -->

No field is added or removed by this list; `schema_version` is unchanged.
Verb-specific extras (e.g. `engine_version` for the flow verbs) are
documented with their verb.

**`provenance.pdk.install.synced` is host-local, not run evidence (issue
#11286).** It is the local PDK store's own sync or install timestamp — when
*this* host received the tree — so two hosts that resolved the same pinned
PDK (`install.sha256`, `install.version`, `install.via`) with the same KLayout
binary write reports that differ in that one value alone, on an unchanged
stream, deck and verdict, and the difference never stabilises on a given host
pair. The exclusion above covers the whole `install` object, not just
`synced`: `klt drc --check REPORT --rerun` reports `match` on such a pair
with no drift, and `klt evidence canonicalize --kind drc REPORT` emits the
document without the object. A consumer that regenerates a report and
compares it against a committed one should therefore diff the canonical view,
never the raw report. This is a different source of raw-report variation from
`deck_output` (excluded by `klt drc`'s own rerun set because the deck log is
run-dependent): `synced` varies per host.

**Do not copy this table into a consumer.** `klt evidence canonicalize
--kind <verb> REPORT` emits the report with these paths (and the verb's own
extras and bookkeeping keys) already removed — the *static* view `--rerun`
diffs, as a document to commit and diff whole. `--rerun` additionally
tolerates directional, pair-dependent differences a single report cannot
express — see the caveats in
[`cli/evidence.md`](cli/evidence.md#klt-evidence-canonicalize) (issue
#5541).

## Verifying committed evidence: `--check` / `--rerun`

Eight verbs let a consumer verify that a previously committed `--format json`
report still reproduces, built on one shared implementation
(`src/klayout_tools/_report_verify.py`):

| Verb | Invocation | Issue |
|---|---|---|
| `drc` | `klt drc --check REPORT [--rerun]` | #1106 |
| `lvs` | `klt lvs --check REPORT [--rerun]` | #1106 |
| `extract` | `klt extract --check REPORT [--rerun]` | #1149 |
| `synthesize` | `klt synthesize REQUEST --check REPORT [--rerun]` | #2224 |
| `place-and-route` | `klt place-and-route REQUEST --check REPORT [--rerun]` | #2224 |
| `signoff` | `klt signoff --manifest\|--fleet M --check REPORT` | #2249 |
| `equiv` | `klt equiv REQUEST --check REPORT [--rerun]` | #2280 |
| `erc` | `klt erc --check REPORT [--rerun]` | #3060 |

**Seven of those eight also take `--rerun`** — every verb in the table except
`signoff`, which is in it as a `--check`-only verb because re-grading a
manifest *is* the whole verification (the `klt signoff` bullet below). So a
consumer asking "does my verb have a regenerate-and-diff mode?" reads yes for
`drc`, `lvs`, `extract`, `synthesize`, `place-and-route`, `equiv` and `erc`,
and no for `signoff`. A boolean `--check` elsewhere in the CLI is a different
mechanism and is deliberately absent above: `klt netlist --check` diffs a
regenerated netlist against the committed artifact at `-o`, and `klt evidence
render --check` is a doc-staleness flag — neither verifies a committed
`--format json` report.

All eight share one contract:

- **Cheap mode (`--check`)** re-derives the recorded input/deck content hashes
  and compares them. No engine runs.
- **Full mode (`--check … --rerun`)** re-runs the analysis and diffs
  verdict-bearing fields against the committed report.
- **The view full mode diffs is available on its own** (issue #5541): `klt
  evidence canonicalize --kind <verb> REPORT` emits a report reduced to the
  static fields full mode compares, so a consumer that commits a report and
  guards it with its own regenerate-and-diff check does not re-implement
  the exclusion list. The same definition feeds both, so they cannot
  diverge. Equal canonical views imply no drift; the converse does not
  hold, because full mode's comparison is directional and pair-dependent
  (committed-only `provenance` leaves are `not_compared`, issue #5866;
  `drc` across the #5660 version boundary; the `lvs` pair tolerance) —
  documented with the sub-verb in
  [`cli/evidence.md`](cli/evidence.md#klt-evidence-canonicalize).
- **`klt signoff` has one mode, not two** (issue #2249): re-grading the
  manifest *is* the whole verification — there is no engine run to hold back
  — so `--check` alone produces the full-mode `{status, drift, fresh}` shape
  under `mode: "check"`, and it takes its manifest the way the flow verbs
  take their request (a tier report echoes verdicts, not the manifest).
- **`status` is two-valued**: `"match"` (exit `0`) or `"drifted"` (exit `3`,
  naming which hash moved or which fields changed). A report that cannot be
  verified at all — missing, unparseable, missing the field needed to re-run —
  is exit `1` with an error envelope. **A missing recorded value is never a
  pass**: `hash_check()` renders `expected: null` as `match: false`, so a
  report predating the field it would be checked against renders `"drifted"`,
  never a false `"match"`. The cheap mode of a verb that re-hashes a file the
  report only names (`klt lvs`, `klt extract`, `klt synthesize`) adds a third
  value, `"unverifiable"` (exit `4`): a recorded digest whose file cannot be
  read, with no drift among the checks that could be made (issue #10946).
  `klt equiv` uses it for one digest, the elaboration one it asks Yosys to
  recompute: if that fails or times out, the entry carries `status:
  "unverifiable"` and a `reason` (issue #12009). Its other checks read a
  missing file as `"drifted"`.
- **`klt lvs --check` echoes the committed report's own verdict (issue
  #11112).** `klt lvs` is the one verb whose fresh report reuses the check's
  own `status` token for a different question: a committed `mismatch`
  report that still reproduces is `status: "match"` (exit `0`), which reads
  as a verified clean compare. Its `--check` payload — in both modes —
  therefore carries two additive, optional top-level fields copied from the
  **committed** report: `report_status` (its `status`) and
  `report_error_count` (its `error_count`), placed directly after `status`;
  each key is omitted when the committed report lacks its field, so a report
  predating either verifies exactly as before. `status` and the exit code
  are unchanged: they answer only whether the record still holds. A consumer
  gating on the LVS verdict reads `report_status`, never `status`. Cheap mode
  checks the recorded input digests and copies the stored verdict without
  recomputing it; only a completed `--rerun` compares a fresh LVS result,
  whose verdict stays in `fresh.status`, as before. A gate that requires a
  reproduced clean result needs both a successful `--rerun` (`status:
  "match"`) and `report_status: "match"`. No
  other verb carries the keys, so every other `--check` payload — and every
  text render — is byte-identical. Additive by the envelope rules above; no
  `schema_version` bump. See [`cli/lvs.md`](cli/lvs.md)'s "`--check` /
  `--rerun`".
- **`klt lvs --check` names curated-deck drift alone** (issue #11456). When
  every failed check compares two valid, different curated-deck hashes,
  cheap mode can add `deck_only_drift: true` to a `status: "drifted"` result
  (exit `3`). See the `deck_only_drift` entry under "Adding a new command".
- **A `{path, scope}` input field re-hashes from any checkout (issue
  #2659).** `drc`/`extract`'s `file` and `lvs`'s `layout` are the
  `{path, scope}` envelope, and both modes resolve `scope: "repo"` against
  the repo root discovered from **the committed report's own directory** —
  the identical resolution `klt signoff`'s `input_verified` gate applies to
  the same shape — so a report committed beside its inputs verifies from any
  clone and from any working directory. A `scope: "external"`/`"absent"`
  entry names no path by construction: `--check` reports it as the same
  unverifiable `actual: null` an absent field gets, and `--rerun` as the
  same clean "no `file`/`layout` field to rerun" error, never a traceback.
  A `scope: "repo"` entry whose report sits outside every checkout is a
  different failure -- it records a path, and it is the checkout that is
  missing -- so `--rerun` exits `1` naming the recorded path and the report's
  directory instead of a missing field (`drc`, issue #11361; `erc`,
  `extract` and `lvs`, issue #12427).
  A report predating #2659, whose field is a bare string, keeps the old
  anchoring described in the next bullet exactly as before.
- **An explicit input restores the non-repo workflow (issue #2699).** For
  `drc`/`extract`/`lvs`, the caller may supply the echoed input alongside
  `--check`/`--rerun` — `klt drc <file> --check REPORT`, `klt
  extract <file> --check REPORT`, `klt lvs --check REPORT --layout PATH` —
  for use when the report cannot locate the input (`scope: "external"`) or
  the grading clone is laid out differently. `klt erc --check REPORT
  --layout PATH` accepts a layout override in cheap mode only (#12520).
  **The explicit input always overrides the report's recorded value** even
  when that value resolves. The check compares its hash to the recorded
  `content_hash`/`layout_sha256`, so a file that disagrees reports `drifted`.
- **`klt extract --check` can suggest a positional layout (issue #11243).**
  When the report records an input hash, the caller omits `<file>` and the
  check cannot hash the layout using the report's `file` field, the
  `unverifiable` entry for `provenance.input.content_hash` includes a
  `reason` naming the positional `<file>`. This covers missing or redacted
  paths and stale repo-scoped or legacy paths after a layout moves.
  `--format text` prints the same hint. The hint leaves `status`, the exit
  code and `expected`/`actual`/`match` unchanged. See [`cli/extract.md`](cli/extract.md).
- **An unresolvable input path is named, not silently `null` (issues #2595
  for `lvs`, #6466 for `drc`, #6655 for `erc`).** A
  committed report that echoes an input back exactly
  as the request gave it re-hashes a *relative* echoed path against the
  **current working directory** of the `--check` invocation — a deliberate,
  shared convention, not an oversight, and unchanged here. Since #2659 above
  this covers only the echoes that are still a bare string: `erc`'s `spec`,
  the `reference` and `deck_file` of a runset-engine `lvs` report, and any
  pre-normalisation report's bare-string field. A non-runset `lvs` report
  echoes its `reference` as the `{path, scope}` object, like its `layout`,
  and `erc`'s `file` is that object too (#2703), so those re-anchor to the
  repo root like `drc`'s `file`. But a
  path that resolves to no existing file
  re-hashes to `null`, which alone reads as "the recorded hash moved". `klt
  lvs --check` (its layout, reference and runset-deck lines), `klt drc
  --check` (its `provenance.input.content_hash` line, on a top-level report
  and on each `reports.curated.`/`reports.native.` side of an `--engine both`
  envelope) and `klt erc --check` (its `provenance.input.content_hash` and
  `provenance.spec.content_hash` lines) therefore attach an
  **additive, optional** `input_not_found`
  block to such a `checks[]` entry. The block has five keys on `drc` and
  `erc` (`path`, `resolved`, `found_relative_to_report`, `resolved_against`,
  `hint`); each of `lvs`'s three entries (layout, reference, runset deck)
  adds a sixth, `resolved_repo_root` (#5845): the repo root a repo-scoped
  echo resolved against, `null` for a bare-string echo or an explicit
  override. `expected`/`actual`/`match`/`status` are
  unchanged, and the key is absent on a genuine content mismatch, on an
  echo that names no path (`scope: "external"`/`"absent"`, or no field) and
  on a path that resolves to an existing file. An explicit input override
  (`klt drc <file> --check`, `klt lvs --layout`/`--reference`, or
  `klt erc --check REPORT --layout PATH`) still wins and
  is the path diagnosed when *it* is missing. With the input beside the
  report, `hint` names the report's directory to run `--check` from, and
  adds an "or pass …" clause only where the verb has an override: `lvs`'s
  layout and reference, `drc`'s input and `erc`'s layout. The remedies for
  the LVS runset deck and ERC spec name only the report's directory.
  The remedy names both roots (#10218), the current directory a plain path was
  resolved against, and the report's checkout root that a repo-scoped echo
  uses (or an explanation naming the report directory if no checkout
  contains it). A plain relative path missing everywhere gets that
  explanation alone. A repo-scoped echo whose report sits outside every
  checkout resolves to no
  path at all and is diagnosed from what it recorded: `resolved` is the
  recorded path, `resolved_against` is `null`, and the hint says to run
  `--check` on a report kept inside the checkout. `hint` is `null` for an
  absolute path that is not beside the report, for a `$PDK_ROOT/` token no
  root could place, and for a repo-scoped echo whose checkout exists but
  does not hold the recorded file: that file is looked for under the
  checkout as an absolute path, which both `path` and `resolved` then carry
  (`resolved_against` is `null`). `klt drc --check`'s other
  echoed-path line, `provenance.waivers.content_hash`, and `klt erc
  --check`'s deck line carry
  no such block (they are not routed through the same resolution; the deck
  line resolves packaged decks by name, and DRC's deck line has its own
  `deck_not_found` block). Additive by the envelope
  rules above — no `schema_version` bump, and a consumer that never reads the
  key sees the bytes it saw before. See
  [`cli/lvs.md`](cli/lvs.md)'s "`--check` / `--rerun`",
  [`cli/drc.md`](cli/drc.md) and
  [`cli/erc.md`](cli/erc.md).
- **Tool identity is excluded from the diff**, and only tool identity:
  `provenance.klt_version`, `provenance.klayout_version`,
  `provenance.pdk.version`, plus (flow verbs only) `engine_version` — the
  Yosys/OpenROAD build string, which stands in the same relation to a flow
  verb that the KLayout engine build does to `klt drc`. The engine *identity*
  (`engine`) is not excluded: swapping engines is a different run. For
  `signoff` the same rule lands on the field *its* reports carry tool
  identity in — the whole `build` block (issue #2249), which `--check`
  additionally reports (report-only, never touching `status`) as the
  additive `build_skew` field: `same`/`build_only`/`ruleset`/
  `unverifiable`/`unknown` over the block's fields, with the difference
  states naming what moved (issues #5868, #5852).
- **A provenance field the fresh run does not emit is `not_compared`, not
  drift (issue #5866).** A committed report may carry `provenance` keys the
  re-running `klt` never writes — spliced in by a downstream wrapper
  (`provenance.gds_sha256`), or emitted by a newer/older version of the
  tool. Such a key is collected into an additive, optional `not_compared`
  list of `{field, committed}` entries (dotted field names exactly like
  `drift[]`'s; emitted only when non-empty, so every existing payload
  stays byte-identical) and influences neither `status` nor the exit code:
  only a field both reports actually carry can drift. The rule is
  deliberately provenance-only and one-directional — a verdict-bearing key
  missing from the fresh report (`violation_count`, `violations`,
  `coverage`, …) still drifts, because dropping a verdict-bearing field is
  exactly the regression the diff exists to catch; a key the *fresh*
  report grew (schema evolution in the other direction) still drifts; a
  fresh report missing its entire `provenance` block still drifts; and
  the carve-out covers scalar keys only — a committed `provenance`
  *sub-block* (a dict or list, e.g. a `regeneration` claim the fresh run
  declined to adopt) absent from fresh is one absent verdict-bearing
  structure and still drifts. The `provenance.regeneration` subtree
  (`klt signoff --attest`'s caller-supplied claim) is excluded from the
  carve-out entirely — its `hash_kind` leaf is written only when it
  differs from the default (`bytes`), so absence there encodes a default
  *value*, not an unproducible field, and any leaf disagreement inside a
  declined claim still drifts (the explicit `--hash-kind` cross-check of
  issue #5572). One further case files a field a report *does* carry
  there: `klt drc --check --rerun` reports a committed
  `provenance.klayout_version_mismatch` as `not_compared` when the
  committed `--engine klayout` report predates issue #5660 (no
  `provenance.klayout_module_version`) — that change redefined the flag's
  input from the pip wheel to the standalone binary, so a pre- and a
  post-change value are not comparable. One case moves a field the other
  way: with a `shape_mismatch` present, `klt signoff --attest --check`
  reports a committed-only scalar under `provenance.input` in `drift[]`
  (issue #6627) — there the binding's key set is itself the evidence that
  changed — so that response never pairs `shape_mismatch` with
  `status: "match"`. The
  `--format text` renderer lists the skipped field names in a
  `not compared:` block, so a non-zero exit always means "something that
  could be compared did not match".
- **`provenance.pdk.source` is excluded as resolution provenance (issue
  #5863).** It records *how* the PDK install was found (search roots vs
  `$PDK_ROOT` vs `--pdk-root`), in the shared
  `VOLATILE_PROVENANCE_PATHS` set: the identical install (same
  `provenance.pdk.version` hash) resolved through a different mechanism on
  another host must not read as drift — the same rationale one field over
  for `provenance.pdk.ambiguous_sources` (issue #5182).
- **Flow-verb output paths compare by file name (issue #5863).** A consumer
  commits lint-clean evidence with output paths rewritten repo-relative or
  to `~/`/`$PDK_ROOT/...`-form (what `env-provenance lint-envelope`
  requires), while the fresh side of a `--rerun` diff echoes absolute host
  paths — the directory is host- and scrub-shape-specific and never
  verdict-bearing. `klt place-and-route --check --rerun` therefore reduces
  every output-path field (`netlist`/`provenance.deck.path`/`layer_map.path`
  `{path, scope}` envelopes, `odb_path`/`def_path`/`unrouted_def_path`/
  `gds_path`/`verilog_path` at the top level, under `power.placed` and inside every
  `corner_runs[]` entry, `corner_runs[].output_dir`, `macros[].lef`/`.lib`,
  `spef_sta.spef_path`/`sdf_path`) to its file name on **both** sides
  before diffing. The identity check stays: a different file *name* drifts,
  and so does an artifact going `null` ↔ path (missing or newly appearing).
  `odb_content_hash` (issue #11872) is dropped from both sides: no output
  artifact is compared by content.
  Message prose is not reduced, so it must not carry a path in the first
  place: the DEF-derived `power.placed.unavailable_reason` strings (and the
  `warnings[]` that quote them) name the DEF by file name only (issue
  #6146), so a lint-clean envelope reproduces exactly. The other flow
  verbs (`synthesize`) and the analysis verbs
  (`drc`/`lvs`/`extract`/`equiv`/`erc`) have not needed this and are
  unchanged; a follow-up issue covers them if reproduced.
- **`klt signoff` excludes one more surface, and reports it separately**
  (issue #2526): the report's verbatim quotation of the checklist doc — each
  `items[]` entry's `title`/`text`/`notes`, and `source_doc_content_hash`.
  A tier report inlines that prose, and a `klt` version pin does not pin the
  doc, so an upstream *rewording* alone used to render `"drifted"` —
  indistinguishable from a real grading change, which is the one distinction
  the mode exists to make. It is excluded from `status` only: every excluded
  field that moved is still reported, in a `doc_drift_fields` list (same
  `{field, committed, fresh}` shape as `drift`) with a `doc_drift` boolean,
  so a consumer can warn on "the yardstick was reworded" while failing only
  on "the evidence moved". A checklist that *gained, lost or renumbered* an
  item still fails, via the counts and per-item `id`s that stay compared.
  See [`cli/signoff.md`](cli/signoff.md)'s "A reworded checklist is not
  evidence drift".
- **`klt signoff --check` also carries a report-only `build_skew`** (issue
  #5868; additive, no `schema_version` bump): `{state, fields}` where `state`
  is `"same"`, `"build_only"`, `"ruleset"` (`build.grading_ruleset_id`
  differs) or `"unknown"` (the committed report has no `build` block), and
  `fields` lists each differing `build.*` field in the `{field, committed,
  fresh}` shape of `drift`. It never affects `status` or the exit code.

**Build identity is route-dependent, so committed reports must not be
byte-compared (issue #2249).** A `klt signoff` tier/fleet report's `build`
block (and `provenance.klt_version` elsewhere) records the state of the tree
the running install was *built from*, at build time — not a property of the
commit. Two byte-legitimate installs of the **same pinned commit** can
therefore emit different bytes for identical evidence: a
`git+https://…@<sha>` install records real git facts (`.devN+g<sha>`), while a
`pip install` of a source tarball of that same `<sha>` has no `.git` at build
time and honestly records none (`.dev0+unknown`, `git_commit: null`,
`is_release: null`). The second case cannot be fixed by tightening `dirty` (issue #2248) —
the facts were never present to record. So "does this committed evidence
still hold" is answered by `--check`, which excludes exactly the identity
surface, **not** by `diff`-ing a committed report against a fresh render. See
[`cli/signoff.md`](cli/signoff.md)'s "`build` describes the *install*, not
only the commit".

**The flow verbs take the request back.** `drc`/`lvs`/`extract`/`erc` echo
their own inputs into the report, so `--check REPORT` is self-sufficient. A
`synthesize`/`place-and-route`/`equiv` report echoes *outputs* and
provenance hashes but never the request document or the source paths it
resolved — so those three keep their positional `REQUEST` argument
alongside `--check`, and the question answered becomes "does this
committed record still reproduce *from this request*". Run-scoped
bookkeeping is canonicalized out of the `--rerun` diff on both sides
(`synthesize`'s per-run `run_id` and the artifact paths under it;
`place-and-route`'s `engine_logs[]`, keyed by a fresh `uuid4` per
OpenROAD invocation; `equiv`'s `elapsed_s` and its `resume` block,
issue #2280) — without that, `--rerun` would report `"drifted"`
unconditionally. `place-and-route --resume` (issue #4411) adds an optional
`resume: {resumed_stages: [...]}` object, present only when the flag was
given (see [`cli/place-and-route.md`](cli/place-and-route.md), "Resuming an
interrupted run"). `klt signoff` is the same shape one level up: a
tier/fleet report echoes graded verdicts, never the manifest, so
`--check` sits beside the `--manifest`/`--fleet` argument it re-grades.
Per-verb detail:
[`cli/drc.md`](cli/drc.md), [`cli/lvs.md`](cli/lvs.md),
[`cli/extract.md`](cli/extract.md),
[`cli/synthesize.md`](cli/synthesize.md),
[`cli/place-and-route.md`](cli/place-and-route.md),
[`cli/equiv.md`](cli/equiv.md),
[`cli/erc.md`](cli/erc.md),
[`cli/signoff.md`](cli/signoff.md).

## Functional-verification run identity (**proposed** — not yet emitted, issue #2097)

> **Status: contract ratified, producer not implemented.** The v1 pilot
> ([#2097](https://github.com/2AMLogic/klayout-tools/issues/2097),
> Candidate A, operator-ratified 2026-09-22) ships the contract, reference
> fixtures and contract tests — *not* a producer. `klt
> functional-verification` emits no `run_identity` field today, and this
> document must not pretend otherwise. The authoritative contract record
> is
> [`docs/design/functional-verification-run-identity-v1.md`](design/functional-verification-run-identity-v1.md).

When the producer follow-up lands, `run_identity` will be an **additive,
opt-in** sibling block on the functional-verification envelope
(`schema_version: 1`, `input_manifest`, `input_sha256`, plus a
non-identity `input_locators` block): by the envelope rules above it earns
no `schema_version` bump on the verb, because every request/response valid
before is still valid and means what it meant — the block appears only
when a request explicitly asks for identity collection via the proposed
`options.evidence` object, exactly like the pre-existing additive
`options.trace`/`environment.sdf` fields (issue #1002's precedent).

Compatibility boundaries fixed by the ratified contract:

- **Request side**: no `options.evidence` → byte-identical behavior today;
  a request using the new value set is rejected (exit 1, error envelope)
  by an older `klt` rather than silently mis-executed.
- **Hash roles stay disjoint**: `input_sha256` is domain-separated by the
  `klt-functional-verification-input-v1` prefix and must never be
  compared with a `provenance.input` layout/netlist/DEF content hash
  (#2027/#2058's roles), a deck hash, or another run's digest; it is not
  added to `provenance.input` in v1.
- **Closure is structurally `partial` in v1** and the manifest's
  `closure.reasons` name the uncovered classes (Python/native imports,
  ambient environment/external reads, unbound tool binaries, plus
  missing-seed/tool-identity/dirty-build disclosures as applicable). A
  declared-mode `complete` claim is rejected by the contract checker, not
  scored.
- **Consumer verification is separately scoped**: a caller-owned expected
  manifest, current input-root re-hash, externally held report/artifact
  byte pins, and explicit `allow_partial_inputs` acceptance (default
  false). Missing legacy identity cannot satisfy the opt-in policy;
  #2094/#2096's independent checks are not replaced by it.

The reference checker (`tests/helpers/identity_contract_v1.py`) and the
golden vectors it validates are the executable form of this section until
the producer follow-up moves that core into `src/` with tests.

## Checked-work coverage (`coverage.schema_version: 1`)

The [checked-work coverage contract](coverage-contract.md) defines required
common fields, stable work identities/reasons, applicability, unknown engine
coverage and Phase 1 refusal semantics. The machine schema is
[coverage.schema.json](schemas/coverage.schema.json); Python validation also
enforces identities being disjoint across work categories.

Curated DRC, external KLayout DRC, ERC antenna, power EM, simulation sweeps
and PEX comparisons adopt it in #2108. They preserve their existing coverage
fields alongside the common version. Known zero checks produce
`status: "not_checked"` (exit 4) unless an actual failure/error already wins.
Uninstrumented external KLayout reports have unknown execution, regardless
of whether RDB categories exist: absent findings their status is
`coverage_unknown` (exit 4), never `clean`. DRC envelope v2 versions the
correction to `coverage.rules_checked`; category declarations move to
`coverage.rule_categories`.

**Caller-vouched rule-category assertions** (issues #2697, #2806) are the one
opt-in exception: the additive top-level `coverage_assertion` field, present
only when the caller supplied an assertion, records which one was used and
whether it held. Two variants, distinguished by `kind`:

- `{"kind": "expected_rule_categories", "expected": <int>, "observed":
  <int>, "satisfied": <bool>}` — `--expect-rule-categories N` (unchanged).
- `{"kind": "expected_rule_category_names", "expected_names": [<str>],
  "observed_names": [<str>], "missing_names": [<str>], "unexpected_names":
  [<str>], "satisfied": <bool>}` — `--expect-rule-categories-file PATH`. All
  name lists are sorted and deduplicated. This variant never carries the
  integer `expected`/`observed` keys, so a consumer must dispatch on `kind`
  rather than read `expected` blindly.

On a narrowed GF180 native selection (issue #8338) either kind also
carries `omitted_decks` (`[<str>]`, or `null` when the registry was
unreadable), and a match whose selection was not fully measured records
`satisfied: false` with `unsatisfied_reason: "unmeasured_deck_selection"`.

The set variant also carries `proven_by_negative_control` (`[<str>]`,
sorted, present only when non-empty; issue #8979): manifest names the report
did not declare -- the deck declares them only on a finding -- whose
execution the same run's passed `--negative-control` proved by firing them.
They join `coverage.rules_checked` only while `satisfied` is true. A control
alone never satisfies the assertion and leaves the run `coverage_unknown`.

A satisfied assertion of either kind marks the declared categories checked
and clears the `unmeasured_rule_execution` sentinel; it is caller-supplied
evidence, not proof of execution (see `docs/cli/drc.md`, "Engine" →
`"klayout"`).

For `--engine klayout`, optional `violations[].values` contains the
verbatim XML character data of each non-geometry RDB value in document
order, including any tag such as `[#RATIO]`. Only findings with such
values carry the field. `--engine both` retains it in
`reports.native.violations[]`. `--check --rerun` compares the strings.
They provide evidence only and do not affect the coverage verdict,
`coverage_unknown`, or `--expect-rule-categories`.

With `--keep-deck-artifacts DIR`, the native DRC report adds
`deck_artifacts.dir` and `deck_artifacts.files`. The latter maps
`report.lyrdb`, `deck-stdout.log` and `deck-stderr.log` to objects with a
`sha256` string (prefixed with `sha256:`) and an integer `bytes` count.
With `--engine both`, the manifest is `reports.native.deck_artifacts`.
When `--repeat N` is also given, the files are from native run 1. The CLI
keeps the directory locked through the verdict write. A completed run that
fails `--expect-deck-hash` leaves the previous verdict and raw files intact.
`--check --rerun` excludes this optional field from its diff.

**Deck stdout as additive evidence** (issue #6613): every `--engine
klayout` DRC report carries a top-level `deck_output` object —
`{"stdout": <str>, "truncated": <bool>, "line_count": <int>}` — holding
the deck's own captured stdout (tail-capped at 500 lines, temp work-dir
paths scrubbed to a placeholder; `line_count` counts the whole stdout).
Like `coverage_assertion` it is additive and optional from a consumer's
perspective, but unlike it the field is present on every klayout-engine
report that produced a verdict, unless the caller passed
`--omit-deck-output` (request field `omit_deck_output`, issue #11117), which
leaves it out (from `reports.native` under `--engine both`) so that runs
whose logs differ only in timing and memory values write identical reports.
It is execution evidence to cite, never a
status upgrade: a zero-finding, zero-category run stays `coverage_unknown`
(exit 4) and `--expect-rule-categories 0` remains rejected. `--rerun`
excludes `deck_output` from the drift diff.

For the native gf180mcu runset, `provenance.deck.options_effective` records
settings echoed at startup, even when that part of the log is outside the
stored tail. For example, a gf180mcuD run can report
`{"workers":1,"threads":32,"run_mode":"deep","mim_option":"B","metal_level":"5LM","metal_top":"11K"}`.
The two counts are integers. Each setting requires an observed value, and
the whole object is absent when none were observed. Under `--engine both`,
`identity.native_deck` and `reports.native.provenance.deck` carry the same
settings. Replay uses the globals in `provenance.deck.options`. A rerun
compares effective settings when the committed report recorded them.

**The klayout binary's build identity** (issue #8141): every `klt drc --engine
klayout` report's `environment` block carries `klayout_binary_sha256` beside
`klayout_binary` — the lowercase bare-hex SHA-256 of the file that path names,
or `null` when it is not a readable existing file (recorded, never a failure;
the field name carries the algorithm, like `klt sim`'s `binary_sha256`). It is
the build axis `provenance.klayout_version` cannot see: two KLayout 0.30.12
builds that print the same `-v` returned different marker counts on identical
input, so `klayout_version` alone does not identify the engine. A wrapper
script on `PATH` is hashed as the wrapper. `--list-rule-categories` records
`klayout_binary` only.

**Committed `--engine klayout` reports** (issue #8986): by default `deck`
(a packaged deck's install path) and `environment.klayout_binary` are absolute
host paths. `--portable-paths` / `request.portable_paths: true` — the opt-in
`klt lvs` and `klt place-and-route` already honour — rewrites the returned
report only: `environment.klayout_binary` to its basename, `deck` to
`klayout_tools/decks/<name>`, a repo-relative path or a basename (still a
string, as are `native_deck.deck_file`, `deck_artifacts.dir` and an
`--engine both` envelope's own `file` — the schema types them `string`), and
every other absolute path string (`negative_control.file` and
`provenance.waivers.file` are the usual ones) to the `{path, scope}` envelope,
a `$PDK_ROOT/<relative>` token, or `<external>` inside free text; `--check`
and `--check --rerun` resolve those envelopes against the committed report's
own repository, as they do `file`. The report carries `portable_paths: true`.
A `--backend batch` report is rewritten the same way, on the caller rather
than the runner (issue #9007), so `environment.remote.batch_root` -- the
caller's own host path -- becomes that envelope too; see
[`cli/drc.md`](cli/drc.md) → "Batch backend". `klt lvs --backend batch`
(issue #10076) applies `portable_paths` on the caller the same way, after
rebinding the collected report's `layout` / `reference` / pin-order paths to
the caller's checkout; see [`cli/lvs.md`](cli/lvs.md#batch-backend).
Default output is unchanged, so no field moves between the tables below and
there is no `schema_version` bump; see [`cli/drc.md`](cli/drc.md) → "Pinning
the KLayout application".

**Repeated native runs** (issue #8141): `klt drc --engine klayout --repeat N`
adds one top-level `repeat` object — `{"requested": N, "stable": <bool>,
"distinct_marker_sets": <int>, "runs": [{"violation_count": <int>,
"marker_set_sha256": <hex>}, …]}` — after running the deck `N` times in fresh
KLayout processes. `marker_set_sha256` is the SHA-256 of the canonical JSON
(sorted keys, compact separators) of that run's serialized `rule_counts` and
`violations`; `stable` is `distinct_marker_sets == 1`. Every other field is
run 1's, byte-for-byte as a single run writes it, so `status` and the exit
code never follow `repeat` — `repeat.stable` is the machine-readable signal,
and an unstable set also emits one `klt: warning:` stderr line (deferred
under `--format json`, like every warning). Absent without the flag; additive,
no `schema_version` bump. `--rerun` excludes it (a replay is a single run)
and the digest (a report committed before it never carried one).

With `--engine both --repeat N`, the same block is nested at
`reports.native.repeat`. The curated deck runs once. Native run 1 supplies the
findings compared against it and the native contribution to the status and
exit code. If any native run fails, `reports.native` is `null` and
`comparison` records the failure.

`nothing_checked` and `nothing_checked_reasons` remain available. In a v1
coverage block, zero means **known** zero actual checked work. It is not a
synonym for partial, unknown, attempted, or inapplicable work. Real errored
runs can have zero checked work, while retaining their error verdict.
Missing legacy coverage does not assert full coverage. Old explicit
`nothing_checked: true` remains nonqualifying, and old external KLayout
category lists do not establish execution. Optional Verilator coverage
percentages remain distinct from executed functional-verification tests.

`klt signoff` refuses zero, unknown and malformed common coverage in plain,
numbered and compound evidence while preserving actual failure precedence.
The full [compatibility mapping and public-path inventory](coverage-contract.md)
also records which per-path adapters remain outstanding.

**One envelope may carry more than one scope** (issue #2179). `klt erc`
reports an antenna scope at `coverage` and a connectivity scope at
`erc_coverage`, each with its own roll-up (`status` and `erc_status`
respectively) — it performs two independent bodies of checked work, and only
the antenna one needs a PDK limit table. The refusal above is a question
about the *artifact*, so a consumer reads every scope an envelope declares
before calling it empty; the exit code still follows the top-level `status`
alone. See [`cli/erc.md`](cli/erc.md)'s "Two verdicts".

**Summarised `klt sim` coverage** (issue #11820). `request.options.
summarise_coverage: true` (boolean, default `false`) folds the `sim`
envelope's per-corner checked-work rows into one group row per
`(measurement, bound, outcome)`, so a Monte Carlo run's `coverage` block no
longer grows with `n`: `checked` holds `limit_group:[name, key]` (and
`measurement_group:[name]/observation`, `corner_group:[]/waveform_capture`)
instead of one `limit:[corner_index, corner_id, name, key]` per sample;
`skipped`/`inapplicable` hold one `{"id": "limit_group:[name, key,
reason]", "reason", "count"}` per group and reason; and the block gains
`summary: {"checked_units", "skipped_units", "inapplicable_units"}` — the
three list lengths the unsummarised block has for the same run. Grid-wide
identities and `corners_simulated`, `measurements_declared`,
`measurements_with_limits`, `unrecognized_limit_keys`, `known`,
`nothing_checked`, `nothing_checked_reasons`, `status` and the exit code are
unchanged, and `klt signoff` grades the two forms identically. An opt-in
additive field set on the sim (v3) envelope; no `schema_version` bump, and
a request without the option is byte-identical to before.
`coverage.schema.json` describes `summary`: exactly those three keys, each a
non-negative integer. Signoff credit from a summarised block also needs every
reported corner's own measurement graded `pass`/`fail`.
Field-level record: [`cli/sim.md`](cli/sim.md), "Summarised coverage for
large sample sets"; the identity rule is
[coverage-contract.md](coverage-contract.md)'s "Summarised sample groups".

### The common rollup rule (#2109)

One decision table maps a producer's own outcome plus its coverage state onto
eight rows — `errored`, `failed`, `malformed`, `unknown`, `zero`, `partial`,
`legacy`, `full` — each with a stable `reason` code and an exit code (`0`
success, `3` findings, `4` no verdict reached). Errors and real failures are
decided before coverage, so a defect is never masked by a coverage gap and a
gap is never dissolved by a clean status.

Successful checks alongside a nonempty list of skipped *requested* work are
`partial`: a real, exit-0 result that is **not** the verb's unconditional
success token. Adapters report `f"{success}_partial"` (`clean_partial`,
`pass_partial`) for it. Curated DRC is the first adopted adapter (#2110):
`klt drc --engine curated` derives its `status` and exit code from this
table, reports `clean_partial` for the partial row, and classifies a rule
skipped for an absent input layer as `inapplicable` when running it could
not have reported a violation — see
[the contract](coverage-contract.md)'s producer mapping. Only `full` asserts positively established complete
applicable coverage; missing common coverage (`legacy`) keeps grading by the
verb-specific rules that always governed it and is never counted as proof of
completeness. Optional Verilator code-coverage percentages are `legacy` and
are never a requested-check claim. The
[full table, field names and adapter migration contract](coverage-contract.md)
are normative.

## A success payload that is itself an input document (`klt yield-samples`, issue #2563)

Most payloads are reports a person or tool reads. `klt yield-samples`'
payload is also a **document another verb consumes**: its `--format json`
output is a `klt yield` sample-set document, redirected to a file and passed
to `klt yield` unchanged. It needs no exception to this contract, because
the envelope is additive and flat:

```json
{
  "schema_version": 1,
  "measurements": [ "... sample-set entries, see docs/cli/yield.md ..." ],
  "derivation": { "nominal": {"path": "...", "content_hash": "sha256:..."},
                  "negative_control": {"path": "...", "content_hash": "sha256:...", "description": null},
                  "measurements": [ "... per-measurement control disclosures ..." ] }
}
```

- The success payload is emitted through `emit_success()` like every other
  verb; `schema_version` (this command's own, `1`) sits beside the
  sample-set's `measurements`, and `derivation` is an additive audit block.
  `klt yield`'s sample-set reader reads `measurements` and ignores both
  extra top-level keys, so **no result wrapper and no extraction step** sits
  between the two commands.
- Errors use the shared error shape below (`error.command:
  "yield-samples"`) on stderr with stdout empty, exit `1`; a missing
  `--negative-control` is an argparse usage error, exit `2`. Because stdout
  is empty on failure, `klt yield-samples ... --format json > samples.json`
  leaves an empty file rather than a partial sample set — still, check the
  exit code before using the file.
- The output is deterministic (no timestamps), so a CI job can re-derive and
  byte-compare a committed copy. Field-level documentation, the matching
  rules, and the signoff freshness consequence are in
  [`cli/yield.md`](cli/yield.md#deriving-a-sample-set-from-two-klt-sim-reports-klt-yield-samples).

## A versioned *input* contract: the attestation inventory (`klt signoff --attest`, issue #2844)

`klt signoff --attest {1,9,10} --inventory FILE` reads a document a block
repo authors and commits: the **attestation inventory**
(`"kind": "t1-attestation-inventory"`). Unlike a request document consumed
once, it is a public, versioned contract in its own right, because the
envelope `--attest` emits pins its raw-byte hash and a fleet of block repos
depends on its meaning staying fixed:

- The inventory carries its own `schema_version`, independent of `klt signoff`'s
  output `schema_version`. New inventories use version `2`, and this build
  reads versions `1` and `2`. A build refuses (exit `1`) any version it does
  not read rather than guessing at its semantics.
- Within a version, the inventory is **closed**: unknown top-level fields
  are refused, so a typo cannot silently drop a check. Adding a new optional
  field or a new item therefore lands as a new inventory `schema_version`,
  not as an additive change. A build that adds version `2` keeps reading
  `1`.
- The emitted envelope is an ordinary `generic` evidence envelope plus an
  additive `attestation` block (`producer`, `inventory_schema_version`,
  `hash_algorithm`, `check_count`, `passed_count`, `checks[]`). Its fields
  follow this document's usual additive rules. The tier record's flat
  `artifact_binding.attestation.inventory_schema_version` is resolved from
  that key when present, else from `attestation.inventory.schema_version`
  (the item-2 `--input`+`--inventory` shape, issue #5571), so a committed
  envelope in either shape discloses its inventory contract without a
  re-attest.
- Hashes are `sha256:<hex>` of raw bytes (`hash_algorithm:
  "sha256-raw-bytes"`). Introducing any normalisation would be a new named
  algorithm recorded in the envelope, never a silent change to this one —
  the one such algorithm is `sha256-canonical-yaml-v1` (issue #5862): an
  inventory `hygiene` entry `{"attest": "yaml", "select"?}` records it,
  with `attest` and `select`, beside that check's own `content_hash` (the
  digest of the canonical parse — type-tagged keys, sequences recursed
  element-wise, sorted, compact — of the whole file or the `select`
  subtree; a node with no deterministic canonical form, e.g. `!!set`, is
  an error naming the path) plus an informational
  `raw_content_hash`, which the `--check` drift diff excludes and reports
  as a live note instead. The envelope-level `attestation.hash_algorithm`
  stays `sha256-raw-bytes` for every other check, and no inventory
  `schema_version` bump carries the entry: within version 1 the per-entry
  accepted keys are part of the `hygiene` entry's documented shape, and a
  build that does not read `attest: "yaml"` refuses it explicitly (exit
  `1`, naming the accepted values) rather than byte-hashing it.

Issue #5945 adds an opt-in second committed shape, **record format**
(`klt signoff --attest {1,8,9,10} --records FILE -o ENVELOPE`). Additive,
no `schema_version` bump, and the classic envelope is unchanged:

- The envelope's `kind` is `"generic-records"` (a classic one stays
  `"generic"`), so a grader that predates records files refuses it as
  `unrecognized_envelope` rather than verifying the inventory alone. It
  grades as generic evidence, and citations report `kind: "generic"`.
- The envelope carries `attestation.record_format: 2` and no `check_count`,
  `passed_count` or per-file `present` check; `summary` states no count.
  Every remaining `attestation.checks[]` entry carries an `id` (its kind,
  role and identity keys, e.g. `command:audit:name=ci-run`) and the list is
  sorted by `id`. `attestation.covered` lists the member paths after glob
  expansion. The records file must contain the same members. For item 1 the
  pinned inventory is authoritative in both directions: every explicit local
  source, pinned Git source and derived artifact it declares has a line
  (else `records_incomplete`), no line names a member it neither declares nor
  matches with a source glob (`records_surplus`), and a Git line's `sha256`
  is the declared one (`record_pin_mismatch`). Each grades
  `unverifiable_provenance`, naming the member.
  It refuses the same way, naming the `reason` in
  `detail.artifact_binding.members[]`: `record_format_unsupported` (an unread
  `record_format`, no records reference, or records-format keys without a
  format), `records_coverage_unstated` (`covered` absent or malformed),
  `records_untracked` (issue #11578: the graded checkout's git index does not
  track the records file -- the state right after `--records` wrote it, since
  that command stages nothing; `git add` the records file, which is all that
  needs staging), `records_unreadable` (the file is missing, empty or
  malformed -- a tracked one never reads `records_untracked`),
  `records_owner_mismatch` (the records file's owner
  line names another inventory), `inventory_schema_mismatch`
  (`attestation.inventory_schema_version` is not the pinned inventory's
  `schema_version`), and `record_rule_mismatch` (a line's `attest`/`select`
  is not what the pinned inventory declares).
- `provenance.input` is `{"path": {"path", "scope": "repo"},
  "content_hash", "records": {"path", "scope": "repo"}}` for every item:
  `content_hash` is the inventory's own SHA-256 -- what a manifest pins --
  and `records` names the records file. Item 1's combined input-set digest
  is not committed in this format.
- The records file is one compact, key-sorted JSON object per line, with a
  blank line between entries (readers skip blank lines, so split on newlines
  and ignore empty ones). The first is the owner line, `{"inventory": "<path>"}`,
  naming the inventory whose audit the pins belong to; `--records` refuses
  (exit `1`, nothing written) to replace a non-empty file owned by another
  inventory or whose first non-blank line is no owner line. That line is
  how a records file is recognised, by itself: a file that keeps its owner
  line is the audit's own even when a merge left conflict markers further
  down, and `--records` regenerates it (exit `0`); markers above the owner
  line hide it, and the run is refused. The member lines follow, sorted by UTF-8
  path bytes -- `{"path", "role", "sha256"}` (`role` is a
  sorted list when one member is attested under several), with
  `"attest": "yaml"` and an optional `"select"` (the line's `sha256` is then
  the `sha256-canonical-yaml-v1` digest of that subtree),
  `"attest": "presence"` (no `sha256`: the entry pins nothing), or a Git
  locator as `path` (`{"scope": "git", "repo", "commit", "path"}`). Closed,
  like the inventory: an unknown key, a null field, a non-hex digest, a
  `select` outside a yaml line or a member listed twice makes the file
  malformed, which grades `unverifiable_provenance`.
- Each committed judgment check carries `id`:
  `<check>:<role>[:<key>=<value>]...`, with `%` and `:` inside a value
  percent-encoded (`%25`, `%3A`), so distinct checks have distinct ids.
- A record-format envelope is held to its records verdict on every item that
  cites it, item 8 included. An unverifiable raw-byte local member carries the
  same `reason` as a member of a `provenance.input.paths` set. On
  `unverifiable_provenance`, the first such reason supplies `detail.hint`
  unless a glob refusal already supplied one; so does the records file's own
  `records_untracked` (issue #11578), whose hint is the `git add` remedy.
  `--format text` lists `member <records file>: unverifiable (<reason>)` and
  a `hint:` line under it, as for any unmet item carrying a `detail.hint`.
- A met citation discloses `record_format: 2` -- under
  `artifact_binding.attestation` for items 1, 9 and 10, under
  `citation.attestation` for item 8. Its `check_count` / `passed_count` there
  are `null`, because the envelope commits none.
- `klt signoff --attest --check` of a record-format envelope adds `drift[]`
  entries whose `field` is `records.<path>.<field>` (or
  `records.<records file>` for a whole-file failure), each carrying the
  additive `check` object that names the member. A records file the git
  index does not track is one whole-file entry, first in the list (issue
  #11578): `{"field": "records.<records file>", "committed": "untracked",
  "fresh": "tracked by the git index"}`, with `status: "drifted"` and exit
  `3` whatever its lines say -- the manifest grader refuses that file, so
  `--check` requires it tracked too. The other whole-file entries keep their
  `committed` word (`missing`, `empty`, `malformed`, `non-canonical bytes`).
  A tree with no git index reports none of this.
- `--resolve` (issue #5946, with `--records` and `--output`) adds a live-only
  `resolve` object to the generate-mode result, never written into the
  envelope: `merge` is `{ours, theirs, base}` -- `HEAD`, `MERGE_HEAD` and
  their merge base as full SHAs, `base` `null` for unrelated histories --
  or `null` outside a merge; `members` is `{changed_on_both_sides: [{path,
  base, ours, theirs, accepted}], changed_on_one_side: [{path, side, change}],
  same_on_both, missing: [{path, base, ours, theirs, accepted}], altered:
  [{path, attested, resolved, accepted}]}` where each side's value is that
  side's records line (or `null`), `side` is `ours`, `theirs` or `both`, and `change` is `added`,
  `renewed` or `removed`; `missing` holds members the resolution dropped
  that neither branch removed, `altered` those it attests under another role
  or hashing rule, and a member listed in either is in no other list.
  Where distinct members share a display label, each
  decision entry also carries `selector`, the unambiguous `--accept-member`
  value (`./` for the local file, `git://` for the Git source).
  `judgments` is `{shared, from_ours, from_theirs,
  removed, new, incompatible, missing, altered}`, lists of check ids except
  `incompatible` and `altered`; those two and `missing` are always empty on
  success. A restored ID is attributed to the branch that retained it.
  `new` lists IDs absent from both parents, and `removed` lists IDs the
  resolution omits following a branch deletion. On refusal the command exits
  `1`, leaves both files intact and reports reconciliation findings under
  `error.resolve` --
  `members.changed_on_both_sides[]`, `members.missing[]` or
  `members.altered[]` entries with `accepted: false` naming each member to
  review, or `judgments.incompatible[]` (`{id, base, ours,
  theirs}`), `judgments.altered[]` (`{id, attested, resolved}`: a branch's
  entry and the one the resolution produces) and `judgments.missing[]`
  naming the ids to settle. `judgments.duplicates` lists the repeated IDs
  when a single parent or merge-base envelope contains duplicates.
  `--accept-member PATH` is repeatable; nothing else on the envelope
  changes. See
  [`cli/signoff.md`](cli/signoff.md#resolving-a-merge-conflict---resolve-issue-5946).

A `takes_candidate` command of a record-format attest is also handed
`$KLT_ATTEST_CANDIDATE_RECORDS`, a scratch copy of the records about to be
written. The two files are published together, and a destination that is an
attested input is refused (exit `1`). A plain or `--skip-local-only` refresh
whose `-o` names a record-format envelope also exits `1` (issue #11724).
For items 1, 8, 9 and 10, pass `--records <path>` to renew the pair.
For item 2, name a different output, using its committed stream envelope
with `--skip-local-only`. The error identifies the destination. The CLI
checks its format before running inventory commands and again at
publication. An unreadable destination also produces an error.
An item-9 pin update with `--output` over a record-format envelope exits
`2` and preserves the inventory and the pair.

`--check` reads the format off the committed envelope, so a classic
envelope is checked byte for byte as before. See
[`cli/signoff.md`](cli/signoff.md#record-format-evidence-that-git-can-merge---records-issue-5945).

Issue #5947 adds `klt signoff --migrate-records --manifest FILE`, which
converts a manifest's classic attestation envelopes to record format in
place (the `<envelope>.records` file, the judgment envelope, and each
citation's `content_hash` moved to the inventory hash) without re-attesting:
every judgment is carried verbatim. Its `schema_version: 1` payload carries
`status` (`"migrated"` / `"unchanged"`), `manifest`, `block`, the three
counts, and `migrated[]` (`item`, `index`, `file`, `records`, `members`,
`judgments`, `old_content_hash`, `new_content_hash`), `skipped[]` (`reason`:
`already_records`, `not_an_attestation`, `stream_attestation`)
and `refused[]` (`reason`, `detail` naming the artifact), through the shared
envelope; exit `3` when any citation was refused (an unreadable cited file or
a planned write that would change what another citation reads included), the
others still converted. A refused citation's files and pin are
byte-identical. Field
table, reasons and prerequisites:
[`cli/signoff.md`](cli/signoff.md#migrating-classic-evidence-to-the-record-format---migrate-records-issue-5947).

Field-level schema, path rules, examples and exit codes:
[`cli/signoff.md`](cli/signoff.md#attesting-items-1-8-9-and-10---attest-issues-2844-4311).

Two behaviours worth knowing when running `--attest` or grading a manifest:

- **Declared commands see the caller's `PATH` — except that `klt` stays the
  attesting `klt`.** Inventory commands run with the invoking environment,
  except that when `klt` itself runs inside a venv
  (`sys.prefix != sys.base_prefix`, as under `uvx`/pipx) that venv's `bin`
  directory is removed from `PATH`, so a bare `python3` is whichever
  `python3` comes first on what remains — never klt's own interpreter, and
  with klt in the repository's own `.venv` the *system* one unless the caller
  puts another first (issue #8201; see
  [cli/signoff.md](cli/signoff.md#item-2-declared-checks-optional---inventory-issue-4767)).
  The one name the stripping must not remove is restored: a run-scoped shim directory holding a single `klt`
  symlink to the venv's entry point is **prepended** to the declared
  command's `PATH`, so `klt` on it is always the `klt` running the
  attestation — the venv's when attesting from a venv, the host's when not.
  The shim is prepended and so takes precedence over a `klt` the caller
  placed earlier on `PATH` (issue #5565). No other executable from the
  venv's `bin` (`python`, `python3`, `pip`) is re-exposed; the per-run shim
  path never enters the envelope. Outside a venv the environment is
  unchanged.
- **Manifest evidence paths are cwd-relative.** A relative `file` evidence
  path resolves against the process cwd, not the manifest's directory. When a
  file-backed entry grades `unreadable_evidence`, the item's `detail` carries
  `path` (the resolved absolute path) and `cwd` (the process cwd) — additive
  fields; no existing field changes.

## Error shape

Under `--format json`, errors are also JSON — not a plain-text line — written
to **stderr**, with **stdout left empty**. This means a caller never needs to
inspect stdout content to tell success from failure under `--format json`;
the exit code alone is authoritative. If the stderr reader closes before the
error envelope is delivered, the command keeps its exit code. An argparse
usage error still exits `2`, and a PEX report with errored rows still reaches stdout
and exits `4` if its stderr summary cannot be delivered (issue #10317).
Progress written to stderr while a command runs is dropped the same way once
its reader has gone, and the command finishes with the exit code a connected
reader gets: the `klt lvs`, `klt extract` and `klt pex --resistance-graph`
heartbeats, the `klt drc`
slow-rule and checkpoint lines, the batch backends' job lines and notices,
`klt signoff --attest` item 9 progress, `klt artifact verify` progress and
forwarded native KLayout diagnostics (issue #10414).
Progress is never waited for either: while stderr is a pipe that is full and
not being read, the `klt erc`, `klt extract` and `klt lvs` heartbeats, the
`klt sim` batch job lines and heartbeat, the `klt drc` slow-rule and
checkpoint lines, `klt signoff --attest` item 9 progress, the
`klt functional-verification` slow-annotation warning and a `klt: warning:`
held back until the report is due are skipped until there is room again, and
stdout and the exit code stay those of a run whose stderr is read (issues
#10747, #10881). A line longer than the room left in the pipe can be cut short
instead, always between two characters, so what stderr holds still decodes. A
full disk drops these lines the same way.
The same holds for a diagnostic line that follows a report: `klt version
--require` still emits its report and exits `3` for a missing command, and
`klt pdk find --expect-version` still exits `6` for a mismatch (issue #10342).

If the stdout reader closes before a report is delivered, or the command
starts with stdout closed (`klt drc --check report.json >&-`), the command
keeps its verdict exit code in both text and JSON formats (issue #10424).

A `klt` started with file descriptor 2 already closed (`klt ... 2>&-`) behaves
as if its stderr were the null device: what it would write there is dropped,
none of it is written to stdout instead, and the exit code is the one a
connected stderr gets (issue #10415).

**Warning delivery (issues #6935, #7203).** The CLI defers `klt`'s
human-readable warning lines for the duration of a `--format json`
invocation; every emitter that can fire ahead of an application error
routes through the one deferral (`klayout_tools._warn`): the engine-version
mismatch warning (see [shared `provenance`](#shared-provenance-block)); the
`klt drc --engine klayout` probe-budget fallback warning (an invalid
`$KLT_KLAYOUT_PROBE_TIMEOUT_S` on a run that declared no
`--min-klayout-version`, issue #8383, or on any other soft `klayout -v`
probe, issue #8726); the
`klt sim` advisories for ambiguous PDK installs and an ambient ngspice init
file; the `klt sim` batch-planning warnings (runner-version,
runner-feature and job-ceiling checks under `warn`, features the client
could not verify, an over-the-serial-bound job split, and a batch receipt
that could not be written); the `klt sim` request-lint and disclosure
warnings (`--meas-at` lint echoes, the local worker-pool clamp notice,
unseeded transient-noise sources, and the device-multiplier findings
summary); the `klt extract` job-ceiling warning; `klt netlist` batch
warnings; and the `klt erc`/`klt power` stackup and `devices[]` warnings
(an empty `label_layer`, a body layer whose carve-out subtracted nothing,
and a stackup no antenna-rule layer matches). When a command emits a JSON
error, the CLI discards these warnings so the
caller can parse the whole error stream as one JSON value. When a command
produces a report, the CLI sends the warnings to stderr, including for a
violations report with exit code `3`. Under `--format text`, and for
library callers that never arm the deferral, the warnings print as they
happen, byte-identical to before, ahead of the plain-text error line.

One warning is not lost with the rest: `klt sim`'s unknown `remote` key
warning (issue #12019), because the run it fails may already have submitted a
job. Its error envelope, on stderr and in a saved report, lists each message in
`error.warnings[]` (additive; absent otherwise).

Not deferred, by design: streaming batch progress/heartbeat lines, the
curated `klt drc` engine's slow-rule progress lines (issue #8307, see
[`klt drc`](cli/drc.md) → "Large layouts"), the per-pass lines of
`klt place-and-route`'s post-route DEF→GDS merge (issue #10927: `klt
place-and-route post-route: <pass> started|finished …`, on the full flow and
on `--from-def` alike, ahead of the envelope when a pass fails; see
[`klt place-and-route`](cli/place-and-route.md) → "Passes, progress lines
and the record file") and `klt sim: notice:` lifecycle
narration print as they happen (they are progress, not one-shot warnings),
as does the `klt sim: notice:` line naming a runner-resolved
`options.osdi_preload` entry, which has to reach the submitter before the
result (issue #11825). The ngspice batch client also prints its
`par_call_cap` warning before the first upload so the submitter sees it
before waiting for capacity (issue #12419). A dry run carries that warning
in the report's `diagnostics[]` instead. The batch recovery hints
(`warn_unlaunched`, `apply_unrun_signal`) also print immediately.
`klt functional-verification`'s slow-annotation warning (issue #12559, see
[`klt functional-verification`](cli/functional-verification.md#runtime-of-a-large-annotated-run-and-splitting-it-per-test))
prints before the build too: the `$sdf_annotate` it announces can outlast the
caller's time budget, and a run that is stopped writes no report to carry a
deferred warning. A run that prints it and then fails leaves that one line
ahead of the envelope.
So does a `klt pex --measure-command` harness's own stderr (issue #10124, see [`klt pex`](cli/pex.md#measuring-with-a-caller-supplied-command---measure-command)),
and this one is not rare: `klt pex` forwards progress lines to its stderr as
`[<side>] <line>` while the command runs (overlong lines are split into
side-prefixed pieces, and klt keeps the exact bytes as
`$KLT_PEX_ARTIFACTS_DIR/klt-measure-stderr.log`), so **under `--format json`
a failed measure run's stderr is the harness's forwarded lines followed by
the error envelope**, and nearly every failing harness prints something
first. Live progress is best effort when the stderr reader falls behind
(#10134). The per-side log still records the full byte stream.
This is a deliberate contract change: before #10124 that stderr was
the envelope alone. Stdout is untouched and no report field changes. To find
the envelope in any of these cases, take the trailing JSON object that starts
at column 0: the envelope is printed last, as an indented object whose first
line is `{`, and no forwarded measure-command line can start with `{`
(each starts with `[`). For example,
`err[0 if err.startswith("{") else err.rindex("\n{") + 1:]` parses as the
envelope. One residual: a resume-path
hint can fire just before an error envelope while an exception propagates;
it stays direct on purpose, because dropping it would lose the only pointer
to the resume path for a sweep whose process died mid-submit. A consumer
parsing stderr as one JSON document after such a `klt sim` failure may
therefore still see that one hint line ahead of the envelope — and, for the
same reason, the slow-rule lines of a `klt drc` run that fails after
printing them (a `--negative-control` whose own run printed lines, then
failed its grading). Native KLayout reader diagnostics are a further case:
the engine writes a reader's `Warning: ...` lines to file descriptor 1, and
`klt lvs` (issue #9083), `klt place-and-route`'s DEF merge read (issue
#7202) and every stream read through the shared `load_layout` helper
(`klt cells`, `layers`, `stats`, `clip`, ...; issue #9530) forward them to
stderr as they happen, so a run that prints one and then fails leaves that
line ahead of the envelope. So do the stream reads that bypass
`load_layout` (issue #9534): the `geometry_digest` reads behind `klt stats
--geometry-digest` and `klt cell-hash`, the preflight read `klt extract`
and `klt pex` share, `klt gen-compose`'s block reads, `klt layout-plan
check`, the `klayout-runset` LVS engine's text-layer scan, the
`klt place-and-route` pin-connectivity audit, `klt render` and `klt signoff
attest`'s stream checks.

**A local `klt lvs` heartbeat can precede the error envelope (issue #12211).**
These lines are not deferred, so a run that writes one and then fails leaves it
ahead of the envelope. Read the envelope as the trailing object, as above.

- With `--progress`, or by default when stderr is not a TTY, every 30 s the
  open stage writes `klt lvs: <stage> still running (…)`, or
  `klt extract: <stage> still running (…)` during the inline layout extraction.
  `--progress` also writes each stage's start and finish lines, so those can
  precede the envelope of a run that fails at once. `--no-progress` writes none
  of these.
- The `klayout` engine's compare heartbeat, `klt lvs: comparing netlists, …`,
  follows neither rule: a compare that runs for 30 s can write it under
  `--no-progress`, or on a TTY.

See [`klt lvs`](cli/lvs.md#large-flat-designs-deadline-heartbeat-and-manual-hierarchy-issue-4165).

```json
{
  "schema_version": 1,
  "error": {
    "command": "layers",
    "message": "file not found: missing.gds"
  }
}
```

- `error.command` — the subcommand name (e.g. `"layers"`).
- `error.message` — a concise, human-readable description of what went wrong.
  No Python traceback is ever emitted.
- A capacity refusal from a `klt sim` batch launch includes three fields under
  `error`, also present on a batch-set member that reports that launch error.
  `image_profile` is the submitted image profile (default `sim`). `limit` is
  one of `spot_pools`, `shared_vcpu_budget`, `profile_vcpu_slice`, `instance_cap`
  or `unidentified` (unrecognized temporary refusal). `pool_error_counts` maps
  each printed Spot error code to a positive integer count for the final
  launch call. It is `{}` for other limits or when no pool rows were printed.
  See the [counting rule and example](cli/sim.md#capacity-refusal-and-batch_no_capacity).
- When a split deck-list or corner `--submit-only` exits 1 with
  `batch_no_capacity` or `batch_concurrency_cap`, check `error.launched_job_ids`
  before retrying. This array lists the string job IDs of all `launched` shards
  in shard index order, including launches from earlier attempts. It excludes
  `pending`, `submitted`, `launching` and `collected` rows and is absent when
  no shard is `launched`. The IDs confirm launch only, regardless of current
  job status. Eligible `--report-out` and implicit `report.json` copies carry
  the same evidence. Keep the shard map and retry in the same `-o` directory
  to avoid duplicate jobs.
- When a single-job corner or deck-list `--submit-only` launch ends with
  `batch_no_capacity` or `batch_concurrency_cap`, `error.job_id` is the
  string ID of the uploaded job. `error.jobs_prefix` is its resolved jobs
  prefix with each occurrence of the configured bucket name replaced by
  `<bucket>`. `error.region` is the configured region (string or `null`).
  These fields also appear with a zero wait budget and in an eligible
  `--report-out` copy. A refusal before upload omits them.
  To use the ID with `--job-status` or `--cancel`, resolve
  the same fleet settings through the original request or the environment
  and fleet configuration. Cancellation requires the bucket and jobs prefix
  to match the provisioner's `batch-fleet.env`.
- For `batch_launch_unknown`, `error.job_id` is the string ID of the job
  whose paid launch could not be confirmed. A batch-set member carries the
  same field in its error.
- When a split deck-list or corner `--submit-only` finishes dispatch with
  any shards still `launching`, `error.unconfirmed_job_ids` is an array of
  the string job IDs of exactly those shards, in shard index order. It
  includes launches left unconfirmed by an earlier submit. This error omits
  `error.launched_job_ids` even if other shards launched. The command exits
  1 with `batch_launch_unknown` and sets `error.job_id` to the first ID in
  the array, even if another shard was refused for capacity. Two cases keep
  the array but use another code, without `error.job_id`. An interrupted submit
  reports `batch_client_interrupted`. If the fleet refused every shard in the
  array because its job had used all its paid launches (exit 76), the code is
  `batch_launch_attempts_exhausted`. Those refusals launched nothing.
  With no shards left `launching`, the array is absent. The message identifies
  every unfinished shard and the retained map.
- `error.collected_report` — **optional** string. When `klt sim` refuses a
  collected deck-list report with `engine_version_unmet` or
  `engine_version_unreported`, this field names the copy kept beside the
  unit trees as `<outdir>/report.unvouched.json` (issue #10833). The file has
  the shape of a returned report and records what the units produced. The
  pin refusal still applies to its results. `error.message` includes the path,
  and the field is omitted if the copy could not be written. A `--batch-set`
  member's `error` can carry the same field.
- `error.last_progress` — **optional** string (issue #12297). When a `klt drc
  --engine klayout` run exceeds its time limit after the deck printed a
  progress line, this is the name of the last rule or section it reached.
  Absent (not `null`) otherwise. See
  [`klt drc`](cli/drc.md#engine).
- `error.progress`, `error.progress_omitted`, `error.peak_rss_bytes`,
  `error.deck_execution` — **optional** (issue #12373), on the same
  time-limit failure of a local `klt drc --engine klayout` run, each absent
  (not `null`) when there is nothing to report. `progress` is an array of
  `{"name": string, "elapsed_s": number}`, the deck's progress lines in order
  with the seconds since launch at which each was seen (the latest 1000;
  `progress_omitted`, an integer, counts earlier ones dropped).
  `peak_rss_bytes` is an integer, the KLayout process's peak resident memory,
  present only where it could be measured (Linux). `deck_execution` is the
  report's object of the same name (packaged ASAP7 deck only). See
  [`klt drc`](cli/drc.md#engine).
- `error.code` — **optional**, a stable machine-readable classification of the
  failure, present **only** when the command classified it (absent — not
  `null` — otherwise). It lets a caller tell, e.g., a retryable infrastructure
  condition from a request error without parsing `error.message`, whose prose
  is not part of the contract. Added additively (issue #2721): every error
  without a code keeps exactly the two-field shape above, and
  `schema_version` is unchanged. Consumers must ignore codes they do not
  recognize. Codes defined today:

  | Command | `error.code` | Meaning |
  |---------|--------------|---------|
  | `sim` | `engine_version_unmet` | The request's `engine_version` pin -- exact (`"MAJOR"` or `"MAJOR.MINOR"`) or a minimum (`">=MAJOR"` or `">=MAJOR.MINOR"`, [#11215](https://github.com/2AMLogic/klayout-tools/issues/11215): that version or newer; the message shows the `>=`) -- is not satisfied by the engine that would run it. Raised before any corner simulates on the `local`/`local-parallel` backends — where an engine version that cannot be read or parsed fails closed under this code too — and before submission when every published batch image runs a version the pin excludes. On `remote`/`batch` the pin travels with the job: the runner's own `local-parallel` `klt sim` raises it there before any corner simulates (0.8.0+ runners), surfacing per unit as `batch_job_failed` with `runner_code: "engine_version_unmet"` and then as this top-level code if any shard reports that refusal, with its cause in `error.message`; a collected report whose `environment.engine_version` the pin excludes raises it as well. The *tool* is unavailable. See [docs/cli/sim.md](cli/sim.md) "Pinning the simulator version". |
  | `sim` | `engine_version_unreported` | An off-host (`remote`/`batch`) run under an `engine_version` pin produced a report carrying no `environment.engine_version`, and no unit names the runner's own pin refusal (issue #11029): the job failed before `klt sim` wrote a report — a runner preflight reject (exit `87`), such as a client/runner `klt` version skew — or a runner too old to know the field finished. The pin could not be checked, and that fails closed (exit `1`); the pin is not known to be unmet. `error.message` includes the first job failure in report order: the job's state, the exit code when the harness supplied one, and with a recovered runner envelope its message and `(runner_code: <code>)`. Under `--batch-set` it is the member's `error.code`. **Changed in #11029:** this case was reported as `engine_version_unmet` before; a caller matching that code for a missing version now sees this one. See [docs/cli/sim.md](cli/sim.md) "Pinning the simulator version". |
  | `sim` | `pdk_version_unmet` | The request's `models.pdk_version` pin is not satisfied by the installed PDK (`mismatch` or `unknown` identity), the PDK could not be resolved, or the pin was given with neither `models.pdk` nor `models.pdk_root`. Raised before any corner simulates on `local`/`local-parallel`; `remote`/`batch` reject the field with an uncoded request error (worker-side check tracked in #3462). See [docs/cli/sim.md](cli/sim.md) "Pinning the PDK revision". |
  | `sim` | `unsupported_analysis` | The request names a periodic analysis (`pss`, `pnoise`, `pac`) that `klt sim` does not implement. The *capability* is absent regardless of simulator build. Raised before any corner runs. See [docs/cli/sim.md](cli/sim.md) "Supported analyses". |
  | `sim` | `model_option_excluded` | `options.fail_on_diagnostic` / `--fail-on-diagnostic` names this pre-flight diagnostic code and the check emitted it (issue #10314): the netlist instantiates a model the resolved PDK variant's own LVS option selection does not build (a gf180mcuD 2k poly resistor under `poly_res=1k`). Raised while the request is prepared — before any corner simulates or any batch job is submitted, on every backend and for `--dry-run` — and by `klt sim --check-models`. Additive `error.diagnostics[]` carries the warning records the report would otherwise hold (`variant`, `model`, `instances`, `option`, `selected`, `required`, variant-relative `evidence`). Without the selection the same records are top-level `diagnostics[]` warnings and the exit code is unchanged. Not retryable: change the netlist, the variant, or the selection. See [docs/cli/sim.md](cli/sim.md) "Models the variant's options exclude". |
  | `sim` | `batch_no_capacity` | `--backend batch`: 2am's fleet launcher refused the job for a Spot pool shortage or a temporary capacity limit. Exit `75` covers the shared vCPU budget (`BATCH_MAX_VCPU`) and profile-specific vCPU slices. The fleet instance cap has its own code below. Returned after any configured `batch.capacity_wait_s` budget is spent. See [docs/cli/sim.md](cli/sim.md) "Batch backend". |
  | `sim` | `batch_concurrency_cap` | `--backend batch`: 2am's fleet launcher refused the job because the shared fleet is at `BATCH_MAX_CONCURRENT_INSTANCES` (after any `batch.capacity_wait_s` budget was spent). Transient slot contention, distinct from a Spot shortage; retrying later is reasonable. See [docs/cli/sim.md](cli/sim.md) "Batch backend". |
  | `sim` | `batch_budget_exceeded` | `--backend batch-service`: the launch service refused the request because its hold does not fit what is left of the requesting repository's monthly compute budget. The message names the repository, the month and the totals, and `error.details.budget` carries them as integers in millionths of a dollar. Nothing was held or launched. Not retried, and not subject to `--wait-for-capacity`. See [docs/cli/sim.md](cli/sim.md#batch-service-backend). |
  | `sim` | `batch_binding_no_live_dispatch` | `--backend batch-service`: the launch service found no live dispatch of this host on the named issue, so the run cannot be charged to that repository. `error.details.check` names the failed check. Nothing was held or launched. |
  | `sim` | `batch_binding_issue_not_found` | `--backend batch-service`: the named issue or pull request does not exist in the named repository. `error.details.check` names the failed check. Nothing was held or launched. |
  | `sim` | `batch_service_unconfigured` | `--backend batch-service`: `$KLT_BATCH_SERVICE_URL` or `$KLT_BATCH_SERVICE_KEY_FILE` is unset or unusable (the key file is missing, empty, or readable by other users). Raised before any network call. |
  | `sim` | `batch_service_issue_required` / `batch_service_repo_required` | `--backend batch-service`: no issue (`--issue`, `$LOOM_ISSUE`) or repository (`--repo`, `$LOOM_REPO`, the `origin` remote) could be resolved, or the value is malformed. Raised before any network call. |
  | `sim` | `batch_service_refused` | With `--backend batch-service`, the launch service refused a call for a reason with no code of its own. The message names the error. On `admission_changed` the client rereads the request and stops without repeating the change against a new admission. |
  | `sim` | `batch_service_unavailable` / `batch_service_unreachable` | `--backend batch-service`: the launch service kept answering "not now", or could not be reached, through the bounded retries. The request, if it was stored, is still with the service: the same command again re-attaches to it. |
  | `sim` | `batch_service_upload_failed` / `batch_service_download_failed` | `--backend batch-service`: an input could not be uploaded, or an output downloaded, through the presigned URLs the service relays, after fresh URLs were requested. A failed upload withdraws the request, and the message says whether the service confirmed that. |
  | `sim` | `batch_service_staging_expired` / `batch_service_launch_refused` | `--backend batch-service`: the request expired before its inputs were staged, or ended without its job being launched for a reason other than capacity. |
  | `sim` | `batch_service_launch_unconfirmed` | `--backend batch-service`: the service granted the job an attempt but did not say within `batch.poll_timeout_s` whether its instance was started. The request is left open and may still run: the same command again re-attaches to it. |
  | `sim` | `batch_service_record_unusable` | `--backend batch-service`: `<outdir>/batch-service-requests.json`, the record of requests that may still hold budget, could not be read, is not valid, holds a request that was altered or is not this run's, or could not be saved. Raised before anything is submitted or cancelled. Restore it, or move it away once the requests it names are finished or cancelled. |
  | `sim` | `batch_service_request_open` | `--backend batch-service`: an earlier run of the same request left a job open, the inputs have changed since (or the service disputes the job), and the service has not confirmed that the earlier job ended and released its budget. Nothing new was submitted. The message names the job: wait for it, or cancel it, and run again. |
  | `sim` | `batch_service_unsupported` / `batch_service_shape_unavailable` / `batch_service_input_limit` / `batch_service_bad_response` | `--backend batch-service`: the request asks for something the backend does not serve yet, names a shape the service has disabled, has more or larger inputs than the service accepts, or the service's answer could not be used. The client keeps the job ID on `batch_service_bad_response`, including an invalid request state, missing or malformed attempt history, or invalid billing fields. |
  | `sim` | `batch_receipt_unwritable` | `--backend batch`, unsharded: the submit receipt (`batch-receipt.json`) could not be written to the artifacts directory before the launch, so the job was not launched and nothing was spent (issue #10567). Make the directory writable, with free space, and run again. See [docs/cli/sim.md](cli/sim.md#submit-receipt-and-client-termination-3065). |
  | `sim` | `batch_job_status_unreadable` | `--backend batch --resume`, unsharded: the receipt does not say whether the recorded job was launched, and the job's `status.json` could not be read to find out (issue #10567). The job was not launched again, since it may be running or finished. The message names it. Run `--resume` again later, or collect the job with `--attach`. See [docs/cli/sim.md](cli/sim.md#submit-receipt-and-client-termination-3065). |
  | `sim` | `batch_receipt_unreadable` | `--backend batch --resume`: `batch-receipt.json` exists but cannot be read or parsed as a JSON object, so the job it records cannot be identified (issue #10663). Raised before dispatch: nothing is uploaded, launched or billed by this invocation, and a recorded job may still be running. Not retryable unchanged: restore read access or the file's contents, then `--resume`. Removing the file makes the next run submit afresh, which can pay twice for the same corners. A corner request submitted without `--resume` (blocking or `--submit-only`) raises it too, rather than replace such a receipt (issue #10591): its inputs are staged but nothing is launched. Restore the file, or move it away once its job is accounted for. |
  | `sim` | `batch_report_invalid` | `--backend batch`: the collected `report.json` is not valid JSON, not a JSON object, or is neither a report with a non-empty `corners` list of objects nor a klt error envelope (issue #10663). The job ran and was billed; no result is taken from it. Reading it again with `--attach` does not help. `--resume` of a recorded job replaces it with a new, billed job, at most once per invocation. A report that fails the runner option-echo or staged-netlist check keeps that check's diagnosis and is not replaced. With `--backend batch-service`, the client also rejects missing, duplicate, unexpected or ungradable corner rows, repeated measurement names within a corner, and failed job verdicts that the collected rows cannot explain. The client retains the job IDs for another collection. |
  | `sim` | `batch_outputs_missing` | `--backend batch`: the job's outputs hold no `report.json` (issue #10663; this error had no `error.code` before). The job was billed. `--resume` of a recorded job replaces it with a new, billed job, at most once per invocation. A download failure that leaves the report's availability uncertain does not carry this code. `netlist`, `drc`, `lvs`, `extract` and `place-and-route` can also emit it, when a download fails only because the `report.json` object is missing. |
  | `sim` | `batch_submit_record_unwritable` | A single-job `--submit-only` could not write `batch-submit-<job-id>.json` into its artifacts directory, or could not sync it and its directory entry to disk (issue #10745). Refused before any upload or launch, so no job exists. Retry once the directory is writable. See [docs/cli/sim.md](cli/sim.md#submit-record). |
  | `sim` | `batch_submit_token_invalid` | `--submit-token` is not 1 to 128 letters, digits, `.`, `_` or `-` (issue #10745). Refused before any upload or launch. See [docs/cli/sim.md](cli/sim.md) "Asynchronous submit, status and cancel". |
  | `sim` | `batch_submit_token_unsupported` | `--submit-token` names one job, and the `--submit-only` request is split into several, or is a deck list whose `-o` directory already holds a `batch-shards.json`, even one listing a single job (issue #10745). The Python API also raises it for a token without `submit_only` or with `dry_run`, which the CLI reports as usage errors without a code. `sim_decks.run_deck_request` raises it for a backend other than `batch`; the CLI and `sim.run_sim` report that case as `submit_only_unsupported`. Refused before any upload or launch. See [docs/cli/sim.md](cli/sim.md) "Asynchronous submit, status and cancel". |
  | `sim` | `batch_reservation_unconfirmed` | `--backend batch`: 2am's fleet launcher refused the job because it could not confirm the reservation record it writes before requesting an instance (an S3 error, a denied write, throttling, or a credential lookup that timed out on the submitting host; the launcher does not say which). No instance was requested and the submitted job is intact. Used only for the launcher's own refusal (exit status `1` and its `error: cannot confirm this launch's ... refusing to launch` line): the same text as a warning, inside another error, or beside a signal or another exit status never gets this code and is never launched again. Returned after the client re-launched the same job id up to 3 times within any configured `batch.capacity_wait_s` budget; never treated as a capacity refusal. See [docs/cli/sim.md](cli/sim.md) "Capacity refusal and `batch_no_capacity`". |
  | `sim` | `batch_fleet_status_unreadable` | `klt sim --list-jobs` could not obtain a valid inventory from the fleet provisioner. A successful empty inventory returns `jobs: []` and the fleet capacity figures. |
  | `sim` | `find_completed_unsupported_request` | `klt sim --find-completed` was given a `decks` or `commands` request, which it does not search (issue #12097). See [docs/cli/sim.md](cli/sim.md#finding-completed-jobs-by-their-inputs---find-completed-12097). |
  | `sim` | `find_completed_store_unreadable` | `klt sim --find-completed` could not list or read the batch job store, and the failure had no more specific code (issue #12097). Never reported as "no match". See [docs/cli/sim.md](cli/sim.md#finding-completed-jobs-by-their-inputs---find-completed-12097). |
  | `sim` | `batch_launch_unknown` | The paid launch may still start. The job status and fleet inventory could not confirm the launch after a client timeout or while resuming a receipt or shard map entry with an unknown outcome. A deck-list `--resume` also reports it when the inputs of an unconfirmed job's decks have changed. A split deck-list or corner submit also reports this code for unconfirmed launches in its shard map, unless the fleet refused all of them at the job's launch limit (`batch_launch_attempts_exhausted`). Use the recovery commands in the message before considering a new submission. |
  | `sim` | `batch_cancel_nothing_to_cancel` | `klt sim --cancel JOB_ID`: the fleet's cancel verb refused with "nothing to cancel" -- an unknown job id, or an unfinished job with no pending or running instance -- and wrote nothing (issue #4351). A finished job (`done` / `failed` / `timeout`) is refused in other words: that error has no `error.code`, and the refusal may report that it released the job's stranded launch reservation (issue #11897). An already cancelled job is not refused. Not an infrastructure failure. A shard-map cancel (`--cancel <dir>/batch-shards.json`, #12375) reports this per job as `jobs[].outcome: "nothing_to_cancel"` in a stdout report. Only a terminal `jobs[].status_state` resolves the refusal. A pending or inconclusive status leaves the report incomplete (exit `4`). See [docs/cli/sim.md](cli/sim.md#cancel-shard-map). The optional string `error.hint` explains that a queued job needs fleet-side cancellation (issue #8359). It appears only if `status.json` explicitly reports `pending`, or if S3 confirms that `status.json` is missing and `job.json` exists. Other states and inconclusive reads omit the hint. Exit code and `error.code` unchanged. See [docs/cli/sim.md](cli/sim.md) "Asynchronous submit, status and cancel". |
  | `sim` | `batch_set_manifest_invalid` | `klt sim --cancel <dir>/set-manifest.json` found a missing or malformed manifest, duplicate JSON keys, non-finite numbers, an unsupported `schema_version` or inconsistent members. Each member must be in position and list valid `job_ids` including its non-null `job_id` and every ID in its saved `cancel` records. Refused before any cancel or manifest write (issue #12616). See [docs/cli/sim.md](cli/sim.md#cancel-set-manifest). |
  | `sim` | `batch_set_destination_unverified` | `klt sim --cancel <dir>/set-manifest.json` could not verify one fleet for all jobs. A member's records (including archived deck locations), request or inherited fleet settings conflict, a required file is unreadable, the region is unknown, or a read-only check for a job whose bucket or prefix is uncertain failed or found no `job.json`. Refused before any cancel or manifest write (issue #12616). See [docs/cli/sim.md](cli/sim.md#cancel-set-manifest). |
  | `sim` | `batch_job_cancelled` | `--backend batch`: polling (a blocking run or `--attach`) observed `status.json` state `cancelled` — the job was cancelled through the fleet; nothing is re-launched and no results are coming (issue #4351). See [docs/cli/sim.md](cli/sim.md) "Asynchronous submit, status and cancel". |
  | `sim` | `batch_runner_version_mismatch` | `--backend batch` under `batch.runner_version_check: "enforce"` (the default): the AMI manifest publishes a runner `klt` whose major.minor differs from this client's, for every image the request could boot. Refused once, before any upload or launch, so no report and no per-corner diagnostics exist (issue #2851). Not retryable without a matching runner image or client. A mismatch found only on the runner (refused with exit `87`) keeps reporting through per-corner `batch_job_failed` diagnostics with `runner_code` and, additively, one top-level `diagnostics[]` entry with this code (severity `error`, `accepted_client_release`, remedy in `message`; issue #5061). See [docs/cli/sim.md](cli/sim.md) "Pre-launch check from the AMI manifest". |
  | `netlist` | `batch_no_capacity` | `--backend batch`: the fleet launcher refused the job for a temporary capacity limit, including Spot availability, the shared vCPU budget, or a profile’s vCPU slice. Usually transient; retrying later is reasonable. Nothing ran locally. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `sim` | `batch_runner_feature_unsupported` | `--backend batch` under `batch.runner_version_check: "enforce"`: the request uses a feature (currently `analysis_steps`) that every runner image the AMI manifest publishes predates. Refused once, before any upload or launch (issue #3249). The same code appears as `runner_code` on per-corner `batch_job_failed` diagnostics when the runner-side preflight finds it. Those diagnostics also carry additive `missing_features[]` (the request-feature keys the runner predates; issue #4863). See [docs/cli/sim.md](cli/sim.md) "Request-feature capability check". |
  | `sim` | `batch_runner_request_feature_predated` | A **warning** (top-level `diagnostics[]` entry, not an error code): `--backend batch` under `batch.runner_version_check: "warn"` and the request uses fields (`options.osdi_preload`, `measurements[].expr`, ...) the fleet runner `klt` predates. Lists `features[]`, `runner_klt_version`, `source` (`manifest` before launch, `runner` post-run). Carried by corner and deck-list reports and by a `--submit-only` payload alike, each only when an entry was lifted (issues #2901, #9040). See [docs/cli/sim.md](cli/sim.md) "Request-feature capability check". |
  | `sim` | `batch_runner_lacks_engine_version_minimum` | A **warning** (top-level `diagnostics[]` entry, not an error code): `--backend batch` under either `batch.runner_version_check` and the request's `engine_version` pin is a minimum (`">=MAJOR"` / `">=MAJOR.MINOR"`) that at least one published candidate image's released `klt` is known to predate. Lists `engine_version`, `first_supporting_release` (`"0.10.14"`), `images[]` with per-image `support`, `runner_klt_version`, `client_klt_version`, `source: "manifest"`. The submission proceeds; a runner without the form would reject the pin after launch (issue #11264). Carried by corner and deck-list reports and by a `--submit-only` payload alike, only when there is one. See [docs/cli/sim.md](cli/sim.md) "Pinning the simulator version". |
  | `sim` | `batch_runner_engine_version_minimum_unverified` | A **warning** (top-level `diagnostics[]` entry, not an error code): as above, but no candidate is known to predate the form and at least one's support cannot be verified -- no published runner identity (a failed pointer read, a separate image profile), an unreadable `klt` version or a development build. Same fields; `images[]` entries carry `support: "unknown"`, or the list is empty when nothing was published (issue #11264). |
  | `netlist` | `batch_concurrency_cap` | `--backend batch`: the fleet launcher refused the job because the shared fleet is at `BATCH_MAX_CONCURRENT_INSTANCES`. Usually transient; retrying later is reasonable. Nothing ran locally. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `sim` | `batch_runner_lacks_decks` | `--backend batch` with a deck-list (`decks[]`) request: the AMI manifest publishes only runner images whose `klt` predates `decks[]` support, so the request was refused once, before any upload or launch (issue #3303). Also the `error.code` of a runner-side preflight envelope (exit 87) when the runner's own `klt --version` lacks `decks[]`; `runner_version_check: "warn"` does not relax it. Not retryable without a rebuilt runner image. See [docs/cli/sim.md](cli/sim.md) "Runner support for `decks[]` on the batch backend". |
  | `sim` | `batch_shard_manifest_filename` | `--attach <path>` with a shard map (any `*.json` argument) whose basename is not exactly `batch-shards.json`. Refused before the file is opened, so a nonexistent path under the wrong name reports this code too. Distinct from `resume_fingerprint_mismatch`, which keeps its documented meaning (a `request_sha256` / fingerprint mismatch, or an unreadable correctly named map); `error.message` names the required basename, the offending one and the fix. Nothing is uploaded or launched. See [docs/cli/sim.md](cli/sim.md) "Asynchronous submit, status and cancel" (issue #8503). |
  | `sim` | `batch_launch_record_failed` | A state of a shard's job was read, but `batch-shards.json` could not be rewritten to record the shard as `launched`, after retries. The job is paid for and may still be running. `error.message` names the job, the map and the edit to make before the next `--resume`. Where this happens inside a dispatched or attached shard, the same message is that shard's `lost_shard` reason instead. See [docs/cli/sim.md](cli/sim.md) (issue #10670). |
  | `sim` | `batch_submitter_live` | `--backend batch` sharded `--resume` or `--submit-only` retry while another invocation of the run holding the same shard map wrote its heartbeat less than 300 s ago. Nothing is launched. `error.message` names the invocation id, host, pid, last-seen time and the `KLT_BATCH_TAKE_OVER` override. `--attach` is never refused. See [docs/cli/sim.md](cli/sim.md#submitter-heartbeat) (issue #12049). |
  | `sim` | `batch_retry_record_failed` | `--resume --retry-errored` could not save its recovery state before submission: `checkpoint.json` could not save the harvested results or retry ledger, `batch-complete.json` could not be rewritten to drop the re-opened units, or `batch-shards.json` / `batch-receipt.json` could not mark the superseded job. Nothing was submitted. `error.message` names the file; make it and its directory writable (a completion record can instead be deleted to run the request again) and rerun with `--resume --retry-errored`. See [docs/cli/sim.md](cli/sim.md) (issue #11689). |
  | `place-and-route` | `report_missing_status` | The run ended with a report that carries no `status` string (empty or truncated), so nothing was written to stdout and the command exits `1` instead of emitting a payload an exit-code-only caller could read as success (issue #9493). A failure in a step after the route stage is reported through `error.step` and `error.message`, not through this code. See [docs/cli/place-and-route.md](cli/place-and-route.md) "Failures after the route stage". |
  | `place-and-route` | `batch_runner_lacks_place_and_route_backend` | `--backend batch` (a `pdk.rebuild_corners` request): the runner's `klt` predates `place-and-route --backend` (older than `0.7.1.dev1091`, which includes `0.7.0`), so every corner's job would fail on the argument (issue #4124). Raised once as an error envelope before any upload or launch when the AMI manifest publishes only such images; otherwise the runner-side preflight exits 87 with an envelope carrying this code, recorded as each `corner_runs[].error_code`. `runner_version_check: "warn"` does not relax it. Not retryable without a rebuilt runner image. See [docs/cli/place-and-route.md](cli/place-and-route.md) "Runner support for `--backend`". |
  | `netlist` | `batch_runner_version_mismatch` | `--backend batch`: the runner's `klt` version differs from this client's; the job was refused before netlisting, or before submission when the AMI manifest already publishes the mismatch (issue #2851). Nothing ran locally. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `netlist` | `batch_runner_version_unknown` | `--backend batch`: the runner's `klt` version could not be read; the job was refused before netlisting. Nothing ran locally. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `netlist` | `batch_poll_timeout` | `--backend batch`: the job did not finish within the client's poll budget. It may still finish on the runner; nothing was collected. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `sim` | `batch_job_interrupted` | `--backend batch` (a per-unit diagnostic code, not an `error.code`): the job stayed `interrupted` (Spot-reclaimed, no re-launch seen) longer than `batch.interrupted_grace_s`, so polling stopped before `batch.poll_timeout_s`. See [docs/cli/sim.md](cli/sim.md) "Batch backend". |
  | `netlist` | `batch_job_interrupted` | `--backend batch`: the job stayed `interrupted` past the default grace; nothing was collected. It may still be recoverable on the runner. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `netlist` | `batch_job_failed` | `--backend batch`: the job failed, or left no usable report or netlist. When the runner's own `klt netlist` reported an error, its message is quoted and, if that error carried an `error.code`, the runner's code is passed through in place of `batch_job_failed`. Nothing ran locally. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). When the runner left no klt error envelope, `error` also carries `remote_stderr_tail` (last 2 KiB of the runner's `stderr.log`, sanitized), `remote_exit_code`, `remote_state` and `harness_log` (additive; absent otherwise). |
  | `netlist` | `batch_job_timeout` | `--backend batch`: the fleet harness stopped the job at its `timeout_seconds` (`--timeout-s` plus headroom). See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `netlist` | `batch_input_too_large` | `--backend batch`: the input tree's uncompressed size is above the batch cap. Raised before any archive is built or anything is uploaded. Not retryable without shrinking the tree. See [docs/cli/netlist.md](cli/netlist.md#batch-backend). |
  | `functional-verification` | `missing_optional_dependency` | The `functional-verification` extra (cocotb) is not importable in the interpreter running `klt`. The message names that interpreter and the remedy per install route: put `klayout-tools[functional-verification]` on the install spec for `uv tool install` / `pipx install` / `uvx --from`, or `uv sync --extra functional-verification` for a source checkout. See [docs/cli/functional-verification.md](cli/functional-verification.md#requirements). |
  | `extract` | `finfet_malformed_geometry` | A FinFET deck (`--deck asap7`) found device geometry it refuses to approximate (no crossing fin, clipped fin, wrong gate length, missing select, VT conflict, ...). `error.message` lists each finding with its bounding box. Not retryable: the layout must change. See [docs/cli/extract.md](cli/extract.md) "ASAP7 FinFET extraction". |
  | `extract` | `finfet_dbu_mismatch` | A FinFET deck was run on a layout whose database unit differs from the deck's; it is refused rather than rescaled. See [docs/cli/extract.md](cli/extract.md) "ASAP7 FinFET extraction". |
  | `extract` | `lvs_report_unreadable` | `--net-names-from-lvs` (issue #9334) names a file that is missing, a directory, not JSON, not a `klt lvs` report (no string `status`, no `net_correspondence` array, or a row without `layout`/`reference` keys), or a `netgen`-engine report, which records no correspondence. Exit `1`, raised before any extraction work. See [docs/cli/extract.md](cli/extract.md) "Reference net names from an LVS report". |
  | `extract` | `lvs_report_not_matched` | The `--net-names-from-lvs` report's `status` is not `"match"` (issue #9334). Exit `1`, before any extraction work. |
  | `extract` | `lvs_report_net_unknown` | A `net_correspondence` row of the `--net-names-from-lvs` report names a layout net this extraction does not have: a report for another layout, or one produced with different net-naming options (issue #9334). Exit `1`; no net is renamed and no netlist is written. |
  | `extract` | `lvs_report_net_ambiguous` | The report's rows cannot be attributed to one net: a layout name two top-circuit nets share, or one layout name paired with two reference names (issue #9334). Exit `1`; nothing is renamed. |
  | `extract` | `lvs_report_net_conflict` | Applying the report would put two nets of the top circuit under one name: one reference name for two layout nets, a reference name another net keeps, or a reference name containing `.` (issue #9334). Exit `1`; nothing is renamed. |
  | `pex` | `pin_name_mismatch` | `--bind-pins-by-name` (issue #11157): the schematic DUT and the extracted netlist do not name the same ports (a parasitic substrate reference absent from the schematic excepted), a name repeats on one side, or the schematic declares no `.subckt <top>`. Raised before anything simulates. See [docs/cli/pex.md](cli/pex.md) "Binding the DUT's ports by name". |
  | `pex` | `schematic_flatten_cycle`, `schematic_flatten_pin_count_mismatch`, `schematic_flatten_unsupported_card`, `schematic_flatten_wrapper_pin_unconnected`, `schematic_flatten_malformed` | `--flatten-schematic` (issue #2889): the schematic DUT could not be flattened faithfully — a subcircuit instantiation cycle, an `X` call whose node count differs from the subcircuit's pin count, a card the flattener cannot rename safely, unbalanced/duplicate `.subckt` definitions, or (issue #4625) a fragment DUT with no net for a pin of the synthesized `.subckt <top>` wrapper. Raised before anything simulates; no partial flatten is written. Not retryable without changing the DUT netlist. See [docs/cli/pex.md](cli/pex.md) "Flattening a hierarchical schematic DUT". |
  | `drc` | `klayout_unavailable` | `--engine klayout` (issue #3076): the standalone `klayout` application binary is missing or could not be launched (run or `--min-klayout-version` probe) — the second opinion could not run. Exit `1`, never a verdict; not a bad-input error. See [docs/cli/drc.md](cli/drc.md) "Machine-readable failure codes". |
  | `drc` | `klayout_version_too_old` | `--engine klayout`: the `klayout` application (`--klayout-binary`, `$KLT_KLAYOUT_BINARY` or `PATH`; the resolved binary is recorded as `environment.klayout_binary` on every run, issues #4950/#5844) is older than `--min-klayout-version`. Exit `1`; the deck is never launched. See [docs/cli/drc.md](cli/drc.md) "Machine-readable failure codes". |
  | `drc` | `klayout_crashed` | With `--engine klayout` (issue #11340), KLayout died by signal before writing a report file. The evidence is a negative exit status or a complete `ERROR: Signal number: N` line in KLayout's output. Exit `1` indicates failure to reach a verdict. The crash can be intermittent, so the same invocation may succeed on a rerun. `error.message` names the signal, keeps KLayout's output and suggests lowering the thread count using the deck's own variable. See [docs/cli/drc.md](cli/drc.md) "Engine crash: `klayout_crashed` and the deck's thread count". |
  | `drc` | `negative_control_failed` | `--negative-control` (both engines): the known-bad fixture produced no violations (or missed a `--negative-control-categories` entry) under the same deck, so a clean verdict cannot be trusted. Any other error of the fixture run keeps its own code and is prefixed `negative control '<path>': ` (issue #8218). See [docs/cli/drc.md](cli/drc.md) "Negative control". |
  | `drc` | `batch_job_failed`, `batch_job_timeout` | `--backend batch`: the job failed or the fleet stopped it, so no report came back. The fleet harness files the runner's own `timeout` (exit 124) under its `timeout` state, so a stopped run reports `batch_job_timeout` (`remote_state: timeout`, `remote_exit_code: 124`) whichever timer ended it. Nothing ran locally. When at least one rule had completed, `error` also carries `partial_report` (the path of a `klt.drc.partial/1` artifact holding the completed rules' findings, the pending rule ids and a `--rules` continuation) and `partial_rules` (`completed`, `skipped`, `pending` counts and the `interrupted` rule id), or `partial_report_error` when it could not be written. A stopped run with no recoverable checkpoint also carries `partial_report_error` when the runner image's klt predates the checkpoint (older than 0.10.2) (issue #9786, additive; absent otherwise). See [docs/cli/drc.md](cli/drc.md#partial-results-after-a-timeout). |
  | `drc` | `batch_input_fetch_failed` | `--backend batch` with a layout URL (issue #12363): the runner could not download it. The message carries `curl`'s exit status and the HTTP status; `error.job_id` names the job. DRC was not run. See [docs/cli/drc.md](cli/drc.md#release-layout-by-url). |
  | `drc` | `batch_input_digest_mismatch` | `--backend batch` with a layout URL (issue #12363): the downloaded bytes do not have the `--expect-input-hash` digest (the message names both), or the collected report records another input digest. No verdict is returned. See [docs/cli/drc.md](cli/drc.md#release-layout-by-url). |
  | `lvs` | `batch_job_failed`, `batch_job_timeout` | `--backend batch` (issue #10076): the job failed -- the runner's own `timeout` killed `klt lvs` (exit 124), its `klt lvs` reported an error (carried in `error.message`), or the fleet stopped it -- so no report came back. Nothing ran locally. See [docs/cli/lvs.md](cli/lvs.md#batch-backend). |
  | `lvs` | `batch_report_input_mismatch` | `--backend batch`: the collected report's input digests (`provenance.input.content_hash` and its role, `environment.layout_sha256`, `environment.reference_sha256`, and the `sha256` of each staged pin-order source) are not those of the bytes the job was given, so the report is not evidence about those inputs; `error.input_mismatches[]` names each. Exit `1`, never a verdict; nothing ran locally. See [docs/cli/lvs.md](cli/lvs.md#batch-backend). |
  | `lvs` | `lvs_async_unsupported` | `--backend batch` with `--submit-only` or `--attach` (issue #11486): a flag combination the submit-and-collect-later forms cannot represent -- the two together; `-o`, `--markers` or `--expect-deck-hash` with `--submit-only` (no report exists yet); `--wait-for-capacity`, `--batch-timeout-s`, `--batch-include`, `--batch-exclude`, `--progress` or `--no-progress` with `--attach` (it launches and uploads nothing). Refused before the request is read; exit `1`. See [docs/cli/lvs.md](cli/lvs.md#submit-now-collect-later). |
  | `lvs` | `attach_request_mismatch` | `--backend batch --attach JOB_ID` (issue #11486): the job is not the one this request was submitted from -- another request (`error.message` names the fields that differ), another verb's job (its `job.json` `tool`, no uploaded `tree.tar.gz`, or a `request.json` that is not a `layout.file` request), or a request naming an input the job did not upload. Refused, naming `error.job_id`, before anything is polled; nothing ran locally and nothing was submitted. Exit `1`. See [docs/cli/lvs.md](cli/lvs.md#submit-now-collect-later). |
  | `lvs` | `batch_unknown_job`, `batch_job_id_invalid` | `--backend batch --attach JOB_ID`: the configured bucket holds no `job.json` for the id (never submitted, wrong bucket/profile/region, or expired), or the id is malformed. Exit `1`, naming the id; nothing ran locally. |
  | `sim-replay` | `init_settings_differ` | The two reports drew under different ngspice init settings (issue #11959): the effective lines of `environment.ngspice_init` (its `observed` block on a batch report) differ, setting aside a leading `set num_threads=N` pin that nothing after it could read, or two recorded home init files have different `sha256`. The same seed draws different samples under a different compatibility mode such as `set ngbehavior=hsa`, so equal seeds do not pair the samples. `error.message` names the difference and says whether the draws differ (`ngbehavior`) or are not known to agree. Exit `1`; nothing is compared. Settings a report does not record are not this error: the payload reports them as `init_settings.status: "unknown"`. See [docs/cli/sim-replay.md](cli/sim-replay.md#ngspice-init-settings). |
  | `pex`, `sim`, `place-and-route`, `netlist --output-dir`, `drc --keep-deck-artifacts`, `sta`, `equiv` | `outdir_locked` | Another cooperating `klt` run owns this run's persistent output directory (or an ancestor/descendant of it). Exit `1`, empty stdout. Transient: retry after the owner finishes. See "Output-directory ownership" below. `equiv` alone waits up to 10 minutes for the owner first (issue #11349). |
  | `pex`, `sim`, `place-and-route`, `netlist --output-dir`, `drc --keep-deck-artifacts`, `sta`, `equiv` | `outdir_lock_unavailable` | Ownership could not be established for a reason other than contention (unwritable lock registry, no `flock` on this platform or filesystem). Not retryable without changing the environment. Exit `1`, empty stdout. |
  | `cut` | `nothing_removed` | The `--remove-layer` rules (narrowed by `--remove-box`) matched no shape in the edited cell, so nothing was removed and no output file was written — an unchanged copy must not be committed as a negative control. Not retryable: the request's cell, layers or box must change. Every other `klt cut` error (unknown cell or layer, a malformed box, an `--output` that is the input) carries no code. See [docs/cli/cut.md](cli/cut.md) (issue #9567). |

Under `--format text` (the default), errors remain the pre-existing
plain-text stderr line: `klt <command>: <message>`. Text is a courtesy
rendering, not the contract, so this shape is not versioned.


### Output-directory ownership (`outdir_locked`, issue #2770)

`klt pex`, `klt sim`, `klt place-and-route`, `klt sta` and `klt equiv` (and
the `run_pex` / `run_sim` / `run_place_and_route` / `run_sta` / `run_equiv`
library entry points) take a non-blocking, OS-backed advisory lock on each
persistent artifact root for the run's whole lifetime. A second cooperating
run fails fast instead of interleaving artifacts — `klt equiv` alone waits
a bounded time for the owner first (see "Which roots" below):

```json
{
  "schema_version": 1,
  "error": {
    "command": "pex",
    "message": "output directory '/w/.klt/pex' is owned by another run (pid 4242 since 2026-10-12T10:00:00+00:00); wait for it to finish and retry",
    "code": "outdir_locked"
  }
}
```

For `outdir_locked`, `klt pex` and `klt equiv` additionally include the
lock's structured owner fields in `error`. They are `owner_pid` and
`owner_acquired_at` (`null` when unknown), `locked_directory` and `relation`
(`same`/`ancestor`/`descendant`).

`klt sim` appends its own remedy to `message` when a run starting new work is
refused on its default artifacts directory, `<request dir>/.klt/sim`, which
every request in that directory shares (issue #11323): `...; wait for it to
finish and retry, or, when starting a different request, pass a distinct
-o/--outdir (every request in one directory defaults to the same .klt/sim;
--attach takes the same -o)`. A command-list request, which has no `--attach`,
omits `; --attach takes the same -o`; a `--plot` run appends `, and a --plot
directory of its own outside that .klt/sim`. A run that continues work
appends nothing, so wait and retry: `--resume`/`options.resume`, `--attach`,
or a deck-list `--submit-only` beside its own earlier shard map (or one it
cannot read). A run refused on a directory it chose with `-o`, or on an
ancestor or descendant of another run's, also keeps the first sentence;
`error.code` and the exit code are the same in every case, and no other
command appends a remedy. A `--batch-set` refused because another set owns the
same `set-manifest.json` appends `, or when starting a different set, pass a
distinct -o/--outdir` (issue #12616).

- **Exit code and streams.** Contention is an application error without a
  report: exit `1`, stdout empty, the envelope above on stderr (`--format
  text`: `klt <command>: <message>`). The exit-code table is unchanged; tell
  contention apart by `error.code`, not by a new exit code. Library callers
  get `klayout_tools.output_lock.OutputDirLockedError` (attributes
  `directory`, `locked_directory`, `relation` = `same`/`ancestor`/
  `descendant`, `owner_pid`, `owner_acquired_at`) or
  `OutputLockUnavailableError`; both derive from `OutputLockError` (`.code`).
- **Diagnostics are best effort.** PID and acquisition time come from an
  owner record that may be missing, malformed or momentarily unreadable, in
  which case the message says `owner unknown`. The record is never used to
  decide whether a lock may be broken: ownership is the OS lock, so a killed
  owner releases it automatically and no PID-liveness or PID-reuse guesses
  exist. A refused run changes nothing under the protected directory.
- **Which roots.** `pex`: `--outdir` (default `.klt/pex/` beside the layout).
  `sim`: `--outdir`/default `.klt/sim/` beside the request, but only
  for runs that write there (`options.keep_artifacts`, `--resume`, `--plot`
  (the plot directory), or the `remote`/`batch` backends that collect results
  locally); a temporary-only run takes no lock. A `--batch-set` also owns its
  `set-manifest.json` path from before it is first written until the set ends,
  and `--cancel` of that file owns its directory. `place-and-route`: the
  existing `.klt/place-and-route/` beside the request (no new flag).
  `sta`: `--work-dir DIR` (default `.klt/sta/` beside the request), taken
  before the directory is created (issue #10330). Every session's script,
  metrics and SDF is named after the input stem and the corner, so without
  that ownership two runs writing the same names at once had a session
  execute whichever script was on disk when it started. `equiv`:
  `.klt/equiv/` beside the request (the stdin/inline forms: the current
  working directory), likewise taken before the directory is created
  (issue #11349). Each invocation also holds an independent writer claim on
  that root, including when a PEX measurement command delegated its ancestor
  lock. Engines write into separate attempt directories. The flat report
  and checkpoint paths follow the selected attempt. The wait is bounded at
  ten minutes. A fresh proof and `--check --rerun` both acquire this lock.
  Input-only `--check` takes no lock.
  Library callers get that refusal as `klayout_tools.equiv.EquivError`
  with the same `.code` and structured owner fields in `.details` on contention.
- **Identity and policy.** Paths are canonicalised (relative, `..` and
  symlink aliases contend). Same root: exclusive. Ancestor and descendant
  exclude each other (a `klt sim` on `<pex outdir>/<testbench>/schematic`
  is refused while `klt pex` owns `<pex outdir>`). Unrelated roots, and
  distinct siblings under a common ancestor, run concurrently. `run_pex`'s
  own `run_sim` calls inherit its ownership and never self-contend; within
  one thread, re-entry on an owned root or its descendants is free, while
  owning a descendant and then requesting its ancestor is refused (acquire
  outermost first). Acquisition never blocks, so it cannot deadlock (`klt
  equiv` retries that non-blocking acquisition for a bounded time instead). A
  child
  process does not inherit a lock, with one additive exception (#3291):
  `klt pex --measure-command` exports `KLT_OUTDIR_LOCK_INHERIT=<canonical
  $KLT_PEX_ARTIFACTS_DIR>`, and a `klt` run whose output directory is that
  directory or a descendant is covered by the parent's ownership. Ancestors,
  siblings and unrelated roots are refused as usual; `error.code` values and
  `schema_version` are unchanged.

  Existing components use their on-disk spelling when the parent can be
  listed. On volumes macOS reports as case-insensitive, an additional lock
  uses Unicode normalization and case folding, so aliases such as `Work`
  and `work` contend even before creation. Each component follows its
  parent's lookup rules, including across mount points. When case sensitivity
  cannot be detected, use the same spelling for any components that are
  missing or whose parent cannot be listed. The ordinary lock keys remain
  compatible with older runs using the same canonical spelling.
- **Scope and limits.** Cooperating `klt` writers on one host that resolve
  the same lock registry (`$KLT_LOCK_DIR`, default `/tmp/klt-locks-<uid>`)
  on a filesystem where `flock` works. Other tools, writers that do not use
  `klt`, and distributed remote writers are not covered; there is no
  cross-host lock service. Lock files live in the registry, never in the
  artifact root, and are never deleted (so all processes lock the same
  inode). The run fails with `outdir_lock_unavailable` if it cannot identify
  the directory, use the registry, or obtain `fcntl.flock` (Windows).
  A `fork()` without `exec` shares the lock descriptor, so workers that
  outlive a killed owner keep the lock until they exit.

### Aggregate (set) envelopes: `klt sim --batch-set` (issue #2869)

A verb that submits several independent requests in one invocation emits one
aggregate payload with its own `schema_version` (versioned like any command
payload), a rollup `status`, and a `requests[]` array of per-request entries
(`status`, `exit_code`, `job_id`, `error.{message,code}`). A request-level
failure is an entry, not a command error: the command exits with the **worst
per-request code** (a partial set exits `4` for `klt sim`), which is `>= 3`,
so the "a report was emitted" rule below holds. See
[`docs/cli/sim.md`](cli/sim.md) "Submitting a set of requests" and
`docs/schemas/sim-set-report.schema.json`.

Entries carry additive fields that appear only when they apply, never a
renamed or retyped one: `interrupted: true` (the client stopped the member),
`shards[]` (per-shard summary), `expected_report` (a `not_launched` member
holding a job) and, with `klt sim --batch-set --retry-interrupted`
([#9310](https://github.com/2AMLogic/klayout-tools/issues/9310)), the integer
`interrupted_retries` -- how many Spot-interruption resumes the set spent on
that member, present only when at least one was used (a recovered member reads
`status: "pass"` with `interrupted_retries: 1`; a member still interrupted
after the budget reads `status: "error"`, `exit_code: 4` and the budget's
count). Without the flag (or with `N = 0`) no entry carries `interrupted_retries`
and the payload is unchanged. Likewise `capacity_retries` -- how many
`--capacity-retries` re-submits the set spent on that member, present only
when at least one was spent, whether the member then finished, failed or
ended `not_launched`
([#9993](https://github.com/2AMLogic/klayout-tools/issues/9993); additive, no
`schema_version` bump).

A matching failed receipt or a structured runner error can establish that a
shard failed when its `status.json` is unreadable. The shard row then has
`last_state: "failed"`. When the client recovers a structured runner error,
`shards[].error` contains its `message` and `code` (possibly null). If a
pending sibling exhausts the member's launch budget, the member's
`error.code` is the failed shard's runner code when available or
`batch_job_failed`. A shard still pending past the launch budget triggers
`not_launched` when the member has no observed failure.

`klt sim-merge` (issue #3045) emits a single `klt sim` report over the union of
several per-request reports, plus an additive `merge` block; it defines the
refusal exit codes `5`-`10` (a set that is not exactly the planned one; stdout carries a
`status: "refused"` payload whose `refusal.code` names the class) alongside `klt sim`'s
`3`/`4` verdicts. See [`docs/cli/sim.md`](cli/sim.md) "Merging per-request
reports" and `docs/schemas/sim-merge-report.schema.json`.

`klt sim --shard`/`--units` (issue #12425) runs one contiguous slice of a
request's expanded units on a local backend and records it as the additive
`environment.slice` (`offset`, `count`, `total`, `expansion_sha256`,
`netlist_closure_sha256`, `grading`, `shard_index`/`shard_count` for `--shard`, and
`replacement_identities` with `netlist_overrides`); a `--dry-run` plan carries the
same block as top-level `slice`. The local include digest covers nested
netlist includes resolved under the run's PDK pin. `klt sim-merge --slices`
requires original slice reports and rejects `reassess` reports, malformed
rows, checks the request does not declare and unreadable include trees with
exit `1`. It recombines the saved
slices into the unsliced report, with `merge.kind: "unit_slices"`, and adds
the refusal exit code `11` (`overlapping_slices`). See
[`docs/cli/sim.md`](cli/sim.md) "Running one slice per job".

`klt sim-replay` (issue #11154) reads two saved `klt sim` Monte Carlo
reports and grades whether they agree sample by sample. It exits `0`
(`status: "pass"`), `3` (`"fail"`: a difference above tolerance), `4`
(`"inconclusive"`: not every selected value could be compared), `1` (could
not compare, including a different or incomplete seed list or ngspice init
settings known to differ, `error.code: "init_settings_differ"`; error
envelope on stderr) or `2` (usage). Its payload carries the additive
`init_settings` block `{status, a, b}` (issue #11959): whether both reports
drew under the same ngspice init settings, which decides whether equal seeds
are equal draws. `status` is `match` (both record lines or no init file, they
agree, an unread leading `set num_threads=N` pin aside, and nothing they read
is left out) or `unknown` (a report records nothing usable or only a digest,
or the lines read a file, the shell or the environment); `a` and `b` say what
each records (`lines`, `none`, `digest` or
`unrecorded`). Settings known to differ are the error above. Additive; no
`schema_version` bump. See [`docs/cli/sim-replay.md`](cli/sim-replay.md).

`klt sim-reassess` (issue #11395) reads a saved `klt sim` report and the
request that produced it, and re-grades its archived corners offline under
`on_unreached: "null"` for named top-level `.meas` cards; it starts no solver.
It emits the `klt sim` report itself (`schema_version` `4`, unchanged: every
aggregate is recomputed over the re-graded corners) plus one **additive**
top-level `reassess` block (`schema_version` `1`) naming the source by
`content_hash`, the applied policy, and each candidate's outcome; a report
without `reassess` was not produced by this verb. It exits with `klt sim`'s
own verdicts, taken from the derived report's `status` -- `0`, `3` (`fail`),
`4` (`error`/`inconclusive`/`not_checked`) -- or `1` (could not reassess: a
request that does not correspond to the report, an out-of-scope input; error envelope on stderr
with `error.command: "sim-reassess"`) or `2` (usage). See
[`docs/cli/sim-reassess.md`](cli/sim-reassess.md).

`klt sim-plan` (issue #3423) writes the shard requests and `sim-merge` manifest
beside a request and prints `{schema_version, axis, manifest, shard_count,
shards[]}` (`id`, `request`, `request_sha256`, `corner_count`). It exits `0` or
`1` (error envelope on stderr) only. See [`docs/cli/sim.md`](cli/sim.md)
"Planning shards".

## Exit codes

| Exit code | Meaning                                                                                     |
| --------- | -------------------------------------------------------------------------------------------- |
| `0`       | Success. The documented success payload was written to stdout.                               |
| `1`       | Application-level error (e.g. missing/unreadable file). Documented error shape on stderr.     |
| `2`       | Usage error (missing required argument, invalid `--format` choice, etc.) — usually raised by argparse before a command's handler runs; a command may also detect one itself (see the carve-out below). |

Codes `0`/`1`/`2` mean the same thing for every verb. A command may define
**additional** codes above `2` for outcomes that are neither success nor
tool failure, documented in its own `docs/cli/<verb>.md` — e.g. `klt drc`
exits `3` when the deck ran successfully but found violations (a successful
run, so the documented success payload is still on stdout). Extensions never
redefine `0`/`1`/`2`.

`klt synthesize` exits `4` with `status: "inconclusive"` and
`reason: "abc_timeout"` when its optional generic ABC budget expires.
The `partial` block identifies the retained generic netlist and statistics.
Under cheap `--check` it exits `4` with `status: "unverifiable"` when the
report records a `netlist_sha256` whose netlist cannot be read and no check
drifted (issue #10946).

Under cheap `--check`, `klt equiv` exits `4` with `status: "unverifiable"`
when it cannot recompute a recorded `elaboration_hash` (issue #12009). That
case used to exit `3` with `status: "drifted"`.

**The exit-code contract is additive, and a consumer must treat it that way.**
A command may ship a new code above `2` in a later release for an outcome
that previously did not exist — e.g. `klt lvs` adding exit `4`
(`status: "inconclusive"`) alongside its original `0`/`1`/`2`/`3` (issue
#1370). A script that allowlists a fixed set of "acceptable" codes (e.g.
`returncode not in (0, 3)`) treats every new code as a crash, because the
allowlist itself is not additive even though the codes it is checking
against are. This broke a real downstream pipeline mid-run when `4` shipped
(issue #2172) — the fix is architectural, not a one-time allowlist update:

- **There is a stable "a report was emitted" class.** Any exit code `3`
  and above means the command ran to completion and its documented JSON
  payload (with a `status` field or equivalent verdict) is on stdout — the
  new code is a *new verdict*, not a new failure mode. Only exit `1` means
  no report was written (`2` is a usage error from argparse — see the
  carve-out below — and also writes no report). A consumer that wants to
  keep working across new codes should branch on "`1`: no report, handle as
  a failure" vs. "anything else: a report was written, parse it" instead of
  enumerating every code it currently knows about.
- **`status` is the verdict of record; the exit code is a shortcut.** Every
  command's JSON payload carries a `status` (or equivalently-named verdict)
  field that is the authoritative outcome — the exit code is a
  process-level convenience for shell scripting (`if klt lvs ...; then`),
  derived from the same `status`, not an independent signal. A consumer
  that gates CI/pipeline behavior on outcome should read `status` from the
  parsed JSON, not maintain its own exit-code allowlist; `status`'s
  possible values are documented per-verb and grow the same way exit codes
  do (a new named value, never a redefinition of an existing one), so
  reading it directly does not need updating each time a verb adds an
  outcome.

**Carve-out:** exit code `2` and its accompanying stderr output are argparse's
own behavior, produced before any subcommand's `run()` executes. They are
deliberately out of scope for the shared `output.py` helper — argparse always
writes plain text for usage errors, in both `--format text` and `--format
json` modes, since format-specific handling would require parsing the
arguments before the parser itself has rejected them.

**The carve-out is about argparse, not about exit code `2`.** A usage error a
command detects *itself*, inside its own `run()` — e.g. `klt gen` rejecting a
generator name passed alongside `--pdk-pcell` — is past the parser, so
`args.format` is known and the documented envelope is owed: emit it with
`return output.emit_error(name, message, args.format,
exit_code=output.EXIT_USAGE_ERROR)`. The envelope shape and the exit code are
independent — `emit_error` writes the same envelope either way, and returns
whatever code the caller asks for (default `ERROR_EXIT_CODE`, `1`). A
plain-text `print()` + bare `return 2` in a command's `run()` is a contract
violation (issue #2029).

## `--format text` vs `--format json`

- `text` (default) — a human-readable rendering. Its exact layout is **not**
  part of the contract and may change between releases without notice. A
  character the stdout encoding cannot represent prints as a `\uXXXX` escape
  rather than aborting the render with a traceback (a stdout error handler the
  caller chose, e.g. `PYTHONIOENCODING=cp1252:replace`, is honoured); the JSON
  keeps the original string.
- `json` — the stable API. Breaking a JSON field (renaming, removing, or
  retyping it) is a breaking change per CLAUDE.md; adding a field is not.

## Response schemas (`docs/schemas/<verb>-response.schema.json`)

A verb's success payload may ship a machine-readable JSON Schema (Draft
2020-12) alongside its prose in `docs/cli/<verb>.md`. Today `klt layers`,
`klt cells`, `klt stats`, `klt drc`, `klt lvs` and `klt polygons` have one:
[`layers-response`](schemas/layers-response.schema.json),
[`cells-response`](schemas/cells-response.schema.json),
[`stats-response`](schemas/stats-response.schema.json),
[`drc-response`](schemas/drc-response.schema.json) (verdict reports from both
engines plus the non-verdict `--list-rules` and `--list-rule-categories`
listings; its `coverage` block
`$ref`s [`coverage.schema.json`](schemas/coverage.schema.json)),
[`lvs-response`](schemas/lvs-response.schema.json) and
[`polygons-response`](schemas/polygons-response.schema.json).

- **Naming.** `docs/schemas/<verb>-response.schema.json`, one file per verb.
- **Required means always present.** Every field the verb always emits is in
  `required`; fields that appear only under a flag (e.g. `klt layers
  --flattened`) are declared in `properties` but not required. Nullable
  fields are typed explicitly (`["string", "null"]`).
- **Version pin.** The top-level `schema_version` is pinned with `const`.
- **Extensibility.** Object boundaries keep `additionalProperties: true`, so
  additive pre-1.0 fields stay compatible. That does not excuse leaving a
  documented field out of `properties`.
- **Version-bump rule.** Renaming, removing or retyping a field, or making an
  optional field always-present, changes the shape: bump the verb's
  `schema_version` and the schema's `const` together. Adding an optional
  field does not bump it, but the schema must be updated to describe it.
- **Testing.** The verb's existing `test_json_*` module loads the shipped
  schema, runs `Draft202012Validator.check_schema` on it, validates real CLI
  output for each option-dependent shape, and asserts that deleting a
  required field raises `jsonschema.ValidationError`.

## Adding a new command

1. The library function backing the command returns a plain dict payload
   including `schema_version` (see `layers_report()` in
   `src/klayout_tools/layers.py` for the pattern) — not the CLI layer, so the
   version travels with the payload wherever it's reused (e.g. a future MCP
   server, per `docs/ARCHITECTURE.md`).
2. The `*_cmd.py` module's `run()` calls `output.emit_success(payload,
   args.format, text_renderer)` on success and `return output.emit_error(name,
   message, args.format)` on the documented error path.
3. Document the command's fields in `docs/cli/<verb>.md`, including its
   `schema_version`.
4. If the command wraps an external tool, meet the four requirements in
   [Wrapping an external tool](#wrapping-an-external-tool).

See `src/klayout_tools/cli/layers_cmd.py` and `docs/cli/layers.md` for a
worked example.

### `klt pex --flatten-schematic` (issue #2889)

`klt pex` adds the always-present boolean `flatten_schematic` echo and the
`schematic_flatten` block (`null` unless the flag is given; otherwise the
flattened schematic DUT's `{path, scope}` `netlist`, its `netlist_sha256`
under the issue #2875 `sha256:<hex>` convention, and an inlining summary).
Both are additive under the opt-in-flag rule above: no existing field
changes name, type or meaning — `reference_netlist` and
`testbenches[].schematic_netlist*` still name the caller's own DUT — so
**no `schema_version` bump**. See [`cli/pex.md`](cli/pex.md).

### `klt pex --bind-pins-by-name` (issue #11157)

`klt pex` adds `port_binding` only when the flag is given: `{mode, subcircuit,
schematic_pins, extracted_pins, grounded_ports}`. It is additive under the
opt-in-flag rule, and a run without the flag is unchanged, so **no
`schema_version` bump**. A dry run adds `bind_pins_by_name` to `not_checked[]`.
See [`cli/pex.md`](cli/pex.md).

### `klt pex --digital-in-place` (issue #10244)

`klt pex` adds the always-present `digital_in_place` field: `null` unless
`--digital-in-place CELL` with `--digital-switch-source NAME` is given;
otherwise `{top, cell, instance_count, stimulus, boundary_paths}`. A declared
run also adds `extraction.top`. Passing runs carry `stimulus.legs`.
Failed or incomplete runs use `stimulus.planned_legs` to identify the
requested legs, including any skipped in preflight. `klt signoff` quotes the block as
`citation.digital_in_place` on a `pex` citation. All are additive, so **no
`schema_version` bump**. See [`cli/pex.md`](cli/pex.md).

Issue #10301 adds `tran_stop_s` (number or `null`) to each
`stimulus.cards[]` entry: the transient stop time the card's first edge was
checked against. On the `klt signoff` side it adds the optional
evidence-entry key `digital_in_place_cell` (string) and, beside a
`digital_not_in_place` refusal for a cell mismatch, `detail.expected_cell`
and `detail.reported_cell`. All additive, **no `schema_version` bump**. Two
verdicts tighten: `require_digital_in_place: true` on item 7 of a block that
is not `mixed-signal` is now `invalid_evidence`, and a cited report whose
quoted switching card is provably static is now `digital_not_in_place`. See
[`cli/signoff.md`](cli/signoff.md).

Issue #10445 adds, removes and renames no field. A declared `klt pex` run
now refuses a testbench whose request states no readable transient stop time
(another analysis kind, `analysis_steps`, `commands` / `decks`, or a stop
time that is not a plain positive number), so every
`stimulus.cards[].tran_stop_s` it writes is a number. `null` stays readable
on a report saved before then and grades in `klt signoff` as it did. **No
`schema_version` bump**.

### `klt pex` schematic-side content digests (issue #2875)

`klt pex` adds `testbenches[].{request_sha256,netlist_sha256,
schematic_netlist_sha256}`, `testbenches[].netlist` and
`reference_netlist_sha256` (`sha256:<64 lowercase hex>`). This is an
**additive** change, so `SCHEMA_VERSION` stays `2`: no existing field changed
shape, and consumers must already ignore unknown fields. These are distinct
roles from `provenance.input.content_hash` (the layout) and must not take
part in layout-consistency comparisons; `klt signoff` verifies them per role
(`citation.pex_inputs`). Pre-change envelopes omit them and stay readable.
See [`cli/pex.md`](cli/pex.md).

### `klt signoff` `citation.pex_layout_verified` (issue #11577)

A `pex` citation that carries `pex_inputs` (issue #2875) also carries
`pex_layout_verified`: the layout's own `true`/`false`/`null` verdict, which is
`input_verified` before the schematic-side inputs were folded into it. The fold
alone read "layout verified, schematic inputs unverifiable" exactly like
"nothing was re-hashed", and a stale testbench exactly like a changed layout;
this key tells them apart, and the `--format text` `input:` line reads it. This
is an **additive** change to the signoff output, so no `schema_version`
changes; the key is absent on a legacy `pex` envelope with no schematic-side
digests and on every other kind. Disclosure only: `input_verified` folds as
before, no grading rule reads the new key, and `--repin` still gates on
`input_verified`. Under `klt signoff --check` a report committed before the key
existed is not drift (the issue #10448 rule); a committed key is compared like
any other field. See [`cli/signoff.md`](cli/signoff.md).

### `klt signoff` `citation.sim_closure` (issue #7860)

A `klt sim` citation gains `sim_closure`: `{status, includes, stale[],
unverifiable[]}` (or `{status: "not_recorded", reason}` when the cited report
records no `environment.netlist_closure`), the re-hash of the report's recorded
`.include` closure. This is an **additive** change to the signoff output, so no
`schema_version` changes; the key is absent on every other kind. No `klt sim`
report field is added and `provenance.input.content_hash` keeps meaning the top
deck only. A stale include sets `citation.input_verified` to `false` without
changing the item's status. See [`cli/signoff.md`](cli/signoff.md).

### `klt signoff` `items[].unverified_inputs` (issue #12416)

A tier-report item with `status: "met"` gains `unverified_inputs` when one of
its `pex` or `sim` citations records an input that did not verify:

```json
{"stale": 0, "unverifiable": 1, "inputs": [
  {"member": 1, "citation": "evidence/sim.json", "kind": "sim",
   "role": "include", "path": "sub.spice",
   "status": "unverifiable", "reason": "not_found"}]}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `stale` | integer | Rows whose `status` is `"stale"`. |
| `unverifiable` | integer | Rows whose `status` is `"unverifiable"`. |
| `inputs[].member` | integer | The citation's 1-based position in `citations[]`; `1` for an item with a single `citation`. A list's primary is `citation` and `citations[0]` and is read once. |
| `inputs[].citation` | string | That member's `file`, or its `command` for a command-backed entry. |
| `inputs[].kind` | string | `"pex"` or `"sim"`. |
| `inputs[].role` | string | `"layout"` (`pex`) or `"netlist"` (`sim`) for the input the cited report names; a `pex_inputs[].role`; or `"include"` for a `sim_closure` entry. |
| `inputs[].path` | string \| null | The recorded path when it is a string, otherwise `null`. The `layout` and `netlist` rows always use `null`. |
| `inputs[].status` | string | `"stale"`: the file was read and differs from its recorded digest. `"unverifiable"`: nothing was compared. A missing file is never `"stale"`. |
| `inputs[].reason` | string \| null | The `sim_closure.unverifiable[].reason` of an include when it is a string, otherwise `null`. |

The object restates `citation.input_verified`, `pex_layout_verified`,
`pex_inputs` and `sim_closure` at the item and adds no result of its own. Not
listed: an input with no recorded digest (`content_hash: null`), the includes
of a `not_recorded` closure, and the top deck of a `sim` citation that has a
`stale` include (that include alone makes `input_verified` `false`). This is
an **additive** change to the signoff output, so no `schema_version` changes.
The key is absent when every recorded input verified, on every item that is
not `met`, and for citations of any other kind. Disclosure only: `status`,
`reason`, every count, the exit code and every citation field are unchanged.
`klt signoff --check` leaves the key out of its comparison, so a report
committed before it existed still matches, and keeps comparing the citation
fields it restates. See
[`cli/signoff.md`](cli/signoff.md#unverified-inputs-behind-a-met-item-issue-12416).

### `klt lvs` `provenance.extraction_deck` (issue #11045)

A `klt lvs` request on the pre-extracted `layout.netlist` shape may name the
`klt extract` report that wrote the netlist with `layout.extract_report`.
Once that report's `netlist_sha256` is shown to be the layout netlist's
digest (`environment.layout_sha256`), the deck it records is inherited under
`provenance.extraction_deck`: `{name, content_hash, report}`, with `name` and
`content_hash` copied from the extract report's `provenance.deck` and
`report` the extract report's own location in the `{path, scope}` envelope
form `layout` uses. `provenance.deck` is unchanged: `null` unless
`layout.deck` is given, where it keeps meaning the LVS-time deck. A request
without the key writes the report it always did.

`klt lvs --check` compares the inherited hash against the installed deck it
names under `provenance.extraction_deck.content_hash`, the row `klt signoff`'s
`citation.deck_drift` agrees with, and `--check --rerun` re-reads `report` as
`layout.extract_report`. `--expect-deck-hash` reads `provenance.deck` only.
This is an **additive** change: no `schema_version` changes and the key is
absent on every other report. See [`cli/lvs.md`](cli/lvs.md).

### `klt lvs --check` `deck_only_drift` (issue #11456)

Cheap mode's result (`mode: "check"`) gains `deck_only_drift: true` when at
least one check fails and every `checks[]` row with `match: false` compares
two valid, different curated-deck hashes (`provenance.deck.content_hash`
or `provenance.extraction_deck.content_hash`). Both `expected` and
`actual` must have the `sha256:<64 lowercase hex>` form. The key covers
only the checks that ran and is reserved for engines other than
`klayout-runset`. When the report names a `deck_file`, its
`provenance.deck.content_hash` is an input-file check and must match for
the key to appear. `status` stays `"drifted"` and the exit code stays `3`.
The key is **additive** and keeps the existing `schema_version`.

Verifying the verdict under the installed extraction deck requires a
fresh extraction. For inline layouts, `--check --rerun` extracts and
compares again. For pre-extracted layouts, run `klt extract` on the source
layout and compare the new netlist. See [`cli/lvs.md`](cli/lvs.md).

### `klt signoff` `citation.deck_drift` (issues #9550 and #9650)

Every `drc`, `lvs`, and `erc` citation in a tier report (`--manifest`)
carries `deck_drift` with `state`, `cited_deck_content_hash`,
`running_deck_content_hash`, and `cited_klt_version`. The rendered state
compares the cited report's `provenance.deck.content_hash` with the hash the
running klt derives for that deck. `"current"` means both hashes match.
`"stale"` means both are known and differ, matching the cited verb's
`provenance.deck.content_hash` row when it reports `DRIFTED`.
`"unverifiable"` means the comparison lacks a hash or a resolvable deck.
LVS runset citations also report `"unverifiable"`. Their `--check` compares
the runset under `provenance.runset.content_hash`.

Under `klt signoff --reproducible` (issue #11337) every entry instead
reports `"not_recorded"` with `running_deck_content_hash: null`, whether
the live comparison would have said `"current"`, `"stale"` or
`"unverifiable"`. The comparison depends on the grading host — a
`klayout`-engine report's deck is a script path from the producing host —
so without the flag the same manifest and evidence rendered different bytes
from host to host. Each deck retains its `cited_deck_content_hash` and
`cited_klt_version`. With all states tied, the top-level fields come from
`engines.curated` for a DRC cross-check or `decks.extraction` for two-deck
LVS. A default render can select a different member. Read `engines` or
`decks` for a particular deck's provenance. `"not_recorded"` is the
deliberate omission of the comparison under the flag. It is distinct from
`"unverifiable"`, which says the default mode lacks the inputs or the
readable deck needed to establish a comparison; neither confirms a match.
The live comparison is the cited verb's own `--check`
(`klt drc --check <report>`), which the mode does not touch.

An `lvs` citation whose report records `provenance.extraction_deck`
(issue #11045: a pre-extracted `layout.netlist` request that named its
`klt extract` report) compares that deck too, against the installed deck it
names. `state`, `cited_deck_content_hash` and `running_deck_content_hash`
are those of the deck that decides — the extraction deck alone when the
report records no `layout.deck`, otherwise the worse of the two states
(`stale` > `unverifiable` > `current`) — and the entry also carries `decks`,
`{"lvs": <four-field entry> | null, "extraction": <four-field entry>}`, so
"no LVS-time deck" stays tellable from "a deck this klt cannot hash". A
`stale` extraction deck matches the `klt lvs --check`
`provenance.extraction_deck.content_hash` row reporting `DRIFTED`.

A DRC cross-check (`--engine both`) citation adds one such entry per side
under `engines`. Per-cell lists carry the field on each member in
`items[].citations[]`, and compound power-delivery citations carry it on
their LVS and ERC parts. The field is report-only. The cited evidence
determines `status`, `reason`, and `tier`, and `signoff --check` excludes
the field wherever it appears on a citation or compound part.

The field is additive under the existing `schema_version`. Every other
citation kind, including `extract`, `sim`, and `pex`, omits it. Only an
explicit `state: "current"` confirms a deck match. See [`cli/signoff.md`](cli/signoff.md).

### `klt signoff` `citation.reference_drift` (issue #9684)

An `lvs` citation in the tier-verdict report (`--manifest`) gains
`reference_drift`: `{state, reference, cited_reference_sha256,
current_reference_sha256}`, the cited report's own
`environment.reference_sha256` against the hash of the reference netlist now
placed from the grading context (`reference` is the path the report recorded).
`state` is `"current"` (a placed reference matches), `"stale"` (reference files
were read and none matches — the `klt lvs --check`
`environment.reference_sha256` row, `DRIFTED`) or `"unverifiable"` (no recorded
hash, or no readable, git-tracked reference can be placed; never `"stale"`).
This is an **additive** change to the signoff output, so no `schema_version`
changes; the key is absent on every other kind, and item 11's `lvs` part
carries it in `citation.parts[]`. Unlike `citation.deck_drift` it **is
graded**: a `"stale"` reference makes the item `unmet` with `reason:
"stale_evidence"`, `detail.reference_drift` (the same entry), a `detail.hint`
and a `detail.artifact_binding.members[]` row naming the reference, because the verdict then describes a netlist no longer in the tree;
`"current"` and `"unverifiable"` leave `status` and `reason` as they were.
`--check` leaves the disclosure out of its record comparison. No `klt lvs`
report field is added or re-typed. See [`cli/signoff.md`](cli/signoff.md).

### `klt sim --check`: PDK-stamp acceptance and the not-recorded identity (issue #9462)

A `klt sim` closure entry left to the executing host
(`{"target", "sha256": null, "unhashed_reason"}`) has no content to re-hash,
and its run records `environment.netlist_identity: null` with
`netlist_identity_error`. `klt sim --check <report>` reads both additively;
no existing field changes name, type or meaning, and no `schema_version`
changes:

- `skipped[]` rows keep their `{"field", "reason"}` shape. A row whose entry
  has `unhashed_reason: "pdk_root"` **and** whose report records a PDK
  revision gains `accepted_by: "pdk_stamp"`, and its `reason` names the stamp
  and says nothing was hashed. The stamp is the first of
  `environment.remote.worker_environment.pdk.stamp_sha256` (under sharding,
  every `environment.remote.fleet[].worker_environment.pdk` must carry one,
  each with `capture: "ok"`, **and all of them must be equal**, issue #9474),
  else `provenance.pdk.version`, `commit`, `install.sha256`,
  `install.version`. A variant name alone is not a stamp.
  Issue #9468 extends the same `accepted_by` to one more row shape, with no
  new field: an `env_var` row whose entry `target` is `$PDK_ROOT/<relative>` or
  `${PDK_ROOT}/<relative>`, with `<relative>` staying inside the root, gains
  `accepted_by: "pdk_stamp"` when the stamp taken is a **worker-observed** one
  (`environment.remote...`, every capture `ok`). The submitter's
  `provenance.pdk` never accepts it, because the executing host expands
  `$PDK_ROOT` and only its own stamp describes that tree; without a worker
  stamp the row gains nothing and its `reason` says no worker-observed PDK
  stamp was recorded. "Inside the root" is judged on the normalized
  `<relative>`: a `..` that walks back out (`$PDK_ROOT/../x`), an empty or `.`
  `<relative>` (the root itself) and a `<relative>` holding a second `$` gain
  nothing either. Any other `env_var` row (`$HOME/...`, `$PDK_ROOTX/...`), or
  a `pdk_root` row with no stamp, gains nothing and still prevents `status:
  "match"`. Fleet members that recorded different stamps leave no stamp at
  all -- `provenance.pdk` does not stand in for them -- so a `pdk_root` row,
  or an `env_var` row of the shape above, gains nothing either, and its
  `reason` says the workers disagree and lists each recorded stamp with its
  dotted field (`reason` text only; no new field). A member with no stamp does
  not make the others agree: if the stamps that were recorded differ, the same
  holds.
- `pdk_stamp` — `{"field", "value"}` (dotted field name as in `skipped[]`
  reasons, the recorded string verbatim) for the stamp that accepted those
  rows. Present only when at least one row carries `accepted_by:
  "pdk_stamp"`; absent from every other payload.
- `pdk_stamp.covers` (issue #12399) —
  `{"corner_ids": [string], "uncovered_corner_ids": [string]}`, present only
  when the stamp is worker-observed and some corner of the report never ran.
  `corner_ids` ran in a job whose own capture holds a stamp; the other list is
  every other corner that has a `corner_id`. On such a report a `fleet[]` slot
  whose shard supplied no result (`null` for one that never returned) does not
  have to carry a stamp, provided at least one corner ran and every
  `corners[]` row has its own `corner_id`, says whether it ran and, if it did,
  names in `job_id` a recorded job that produced it (see
  [`klt sim`](cli/sim.md)).
- `checks[]` row for `environment.netlist_identity` — unchanged
  `{"field", "expected", "actual", "match"}` with `expected` and `actual`
  both `null` and `match: false`, plus `status: "not_recorded"` when neither
  the run recorded an identity nor `--check` could recompute one (and the
  recorded `error`, when present). It is a non-match that is a disclosed gap,
  not drift: it does not by itself make `status` `"drifted"`. A recorded
  `null` with a recomputed identity stays an ordinary non-match row with no
  `status`.
- `status` is `"match"` when every re-hashed entry matches, every unhashed
  entry is stamp-accepted, and the identity is `not_recorded`; `diagnosis`
  is then `intact` and `note` says what the verdict rests on. Raw drift in
  that state is `drifted` with `diagnosis: "indeterminate"` (text renders the
  row `[NOT RECORDED]`, a new label beside `[OK]`/`[DRIFTED]`/
  `[UNVERIFIABLE]`). Every `diagnosis` token is unchanged.

See [`cli/sim.md`](cli/sim.md)'s `--check`.

### `klt pex --dry-run` (issues #5464, #5511)

`klt pex --dry-run` emits a **different payload** from a graded run, not a
superset of one: `dry_run: true`, `status: "valid"`, `layout`, `deck`,
`top`, `tops` (`null` on a zero- or one-`--top` dry run, or
`[{"top": "<resolved cell name>"}, ...]` in `--top` order when two or more
`--top` values are given; issue #5511), `deck_options`, `declared_pins`,
(`top_cell_pins`, `def_pins`, `pin_source_cells` too, each only when its flag
was given — issue #9556, below), `legs`, `reference_netlist`, `testbenches[]` (each `{request,
schematic_netlist, sim}`, where `sim` is the nested `klt sim --dry-run`
report verbatim) and `not_checked[]`. It rides the same envelope at the same
`SCHEMA_VERSION` (`2`) — **no bump**.

This is additive under the opt-in-flag rule above: the payload exists only
when `--dry-run` is given, no field of the graded report changes name, type
or meaning, and a consumer that never passes the flag sees a byte-identical
report. `dry_run` is the discriminator — it is absent from every graded
report, so a reader can tell the two apart without looking at the argv.
`not_checked[]` is a closed set of fixed string codes (new codes are
additive); it exists so a dry run states what it did not verify rather than
letting a `"valid"` status imply more than it earned. See
[`cli/pex.md`](cli/pex.md)'s "Validating an invocation without running it".

### `klt pex` pin-promotion control echoes (issue #9556)

`klt pex` gained the three `klt extract` controls that decide *which net a
promoted pin is* — `--top-cell-pins`, `--def-pins` and `--pin-source-cells` —
forwarded to the DUT extraction (and the `--device-only-leg` one) with the
syntax and semantics they have on that verb. The disclosure is additive,
under the opt-in-flag rule above: `extraction` gains **one key per control
given and none otherwise** —

| Field | Present | Value |
| --- | --- | --- |
| `extraction.top_cell_pins` | only with `--top-cell-pins` | `true` |
| `extraction.def_pins` | only with `--def-pins` | the DEF `PINS` names the flag declared, sorted — not the path |
| `extraction.pin_source_cells` | only with `--pin-source-cells` | the cell names, sorted |

— identically in the top-level `extraction` object and in each multi-top
`tops[].extraction`, since every top is extracted with the same flags.
`klt pex --dry-run` reports the same three optional keys at its top level,
beside `declared_pins`. A run with none of the flags carries none of the
keys, so its envelope is byte-identical to one produced before they existed:
no existing field changes name, type or meaning, and **`schema_version`
stays `2`**. The two `--engine klayout-runset` shapes cannot honour the
controls and refuse each by name (exit `1`, no `code`), like every other
curated-deck-only option under that engine — never a silent drop. See
[`cli/pex.md`](cli/pex.md), "Choosing which net becomes a pin".

### `klt pex --resistance-graph` echo fields (issue #5894)

`extraction.resistance_graph.nets[]` entries — present only with
`--resistance-graph` — additively gain `terminals` and `pair_resistance_ohm`,
copied verbatim from `klt extract`'s per-net `resistance_graph`.
`terminals` lists the sorted geometry-derived names available when the
calculation stopped. The names are `via@x,y` (a cut where current leaves the
modelled conductor), `device@x,y` (a device card terminal's port),
`pin:<name>@x,y` (a promoted pin) and, additively, `plate@x,y` (issue #10577:
a MiM capacitor plate's attachment to a modelled conductor, owned by its
card terminal; no existing name changes and the `schema_version` stays the
same).
A skipped net with one terminal retains that name.
An unsupported solve can retain both terminal names, while a graph that
failed before terminal discovery has an empty list.
Each entry also carries `diagnostics` (issue #10135), the extract report's
per-net `resistance_graph.diagnostics` verbatim with their structured
`detail`: a `graph_too_large` net names there the cap it hit and, for the
terminal cap, `raw_terminals` and `adjusted_terminals` (`null` when
ownership or connectivity cannot be verified; `adjusted_terminals_reason` then
says which), and
`terminals_disconnected` surfaces the same way.
`pair_resistance_ohm` is the symmetric effective-resistance matrix. A
solved matrix uses `null` for a disconnected pair. A `skipped` or
`unsupported` net has an empty matrix (`[]`). This closes an honesty gap in the
extraction-to-simulation loop: the lumped `resistance_ohm` a `legacy` net
keeps is a series sum of *all* the net's fragments, so a tree-routed net's
total overstates the terminal-to-terminal path (stub arms to terminals
carrying no DC current are summed in), and nets with three or more terminals
keep the `legacy` scalar. The pair matrix gives the path resistance between
two named terminals there. With the graph flag alone, PEX uses that scalar
in the netlist even when the multi-terminal graph solved. No existing field changes
name, type or meaning, output without the flag stays byte-identical, so
**no `schema_version` bump**. See [`cli/pex.md`](cli/pex.md) and
[`cli/extract.md`](cli/extract.md)'s "Terminal-aware resistance graph"
section.

With `--resistance-graph`, `extraction.resistance_graph.graph_derived_nets`
and `legacy_nets` count entries in `nets[]`, including skipped and
unsupported graphs (#9965). The graph flag alone counts the scalar
`resistance_source`. Network mode counts `network.written`, with both
`scalar` and `reduced` contributing to `graph_derived_nets`. The same
rule applies to the combined extraction and to each `tops[].extraction`.

### `klt pex --resistance-network` per-net network disclosure (issue #6899)

`--resistance-network` (requires `--resistance-graph`) writes the
Kron-reduced terminal network of the solved graph in place of the star for
every net whose graph solved `ok` with three or more terminals and whose
graph ports can be mapped to its emitted terminals. Several owned faces or
landings can share a card terminal. The card terminals on one diffusion
region shared by abutting fingers own its contacts together and are written
on one node (issue #12535). A two-port graph with such a region is reduced
as well, with zero resistors if both contacts belong to the same region.
Other one-sided landings can remain internal to the reduction. The flag
adds the following fields.

- `parasitics.nets[].resistance_graph.network` (from `klt extract`, echoed
  verbatim into `extraction.resistance_graph.nets[].network`):
  `{written, resistor_count, fallback_reason}`. `written` is `reduced`
  (the network was written; `resistor_count` pair resistors, at most
  `T(T-1)/2` = 2016 at the graph's 64-terminal cap), `scalar` (a
  two-terminal graph net kept issue #4037's `selected_resistance_ohm`) or
  `legacy`. `fallback_reason` reuses issue #5747's vocabulary
  (`resistance_source_reason`, first `unsupported` diagnostic `code`) and
  uses `terminal_mismatch` when ownership, pin location, an unidentified
  capacitor plate attachment (issue #10577) or the remaining
  placement match prevents reduction. It also reports `mom_rlc_override` (a
  `--mom-rlc-resistance-ohm` substitution won) and `parasitic_variant` (a
  `--parasitic-variant` drop kept the star) for emission-time overrides. A
  written reduced network reproduces the pair resistances between retained
  terminals after applying their ownership ties, within 1e-6 relative tolerance.
  Card terminals 0 ohm apart share one node (issue #10576): their
  `parasitics.nets[].terminals[]` entries carry the same `leg_net`, and
  `resistor_count` is `0` when the whole net is one node. A `null` pair does
  not rule out `reduced`: a device face alone on its conductor is left out
  when its card terminal has another, connected face. A disconnected filtered
  network reports `pair_resistance_unavailable`, and an inaccurate connected
  reduction reports `singular_system`. Both keep the existing fallback model.
  The net's ground capacitance splits equally across its emitted nodes (the
  documented first-increment rule; per-node capacitance from the graph itself
  is the roadmap's open question).
- `network.pin_labels` (issue #10720, additive): present only on a pin net
  with two or more labels that may name a pin. `{labels, separate_pins,
  reason, pins}`. `separate_pins` is `true` when the netlist has one
  `.SUBCKT` pin per label position; `pins[]` then lists them, the pin that
  replaced the joined one first, as `{pin, labels, graph_terminal}`. When it
  is `false`, `pins` is `[]`, the labels share one pin, and `reason` says why:
  `repeated_label`, `coincident_labels`, `unplaced_label`,
  `spreading_mesh_reduced`, `point_label_spreading`, `point_probe_unavailable`,
  `name_unavailable`, `subcircuit_pins` or a `fallback_reason` value. For
  point-attached labels, the split checks every terminal pair, including device
  terminals, against lower and upper resistance bounds for centred 0.5 µm
  square probes (issue #10739). All solves must identify the same open paths.
  The isolated-device-face rule above applies to the split, and a disconnected
  pin stays joined.
  `spreading_mesh_reduced` means a mesh was cut back to fit the budget.
  `point_label_spreading` means a solved pair differs from at least one probe
  bound by more than 30 %, so the split cannot be verified.
  `point_probe_unavailable` means a distinct probe cannot fit the grid and
  conductor, or the split would short device paths that were checked separately.
  Solve failures retain their graph reasons. A refused split keeps any
  `--tie-declared-pins` ties.
  `parasitics.nets[].net` keeps the joined name; `hub_net` and `spice_name`
  name the first pin.
- `parasitics.nets[].resistance_graph.legacy_star_comparison`, echoed verbatim
  into `extraction.resistance_graph.nets[].legacy_star_comparison`, compares
  the whole-net series sum (`legacy_resistance_ohm`) with the largest graph
  resistance between distinct terminals (`max_pair_resistance_ohm`).
  `terminal_pair` names those two terminals in matrix order. Ties use the
  first pair in the upper triangle, read row by row. Both values are in ohms.
  The field is `null` when `network.written` is `reduced` or `scalar`.
  For a `legacy` network, `null` means the comparison is unavailable because
  the graph was skipped, was unsupported, or lacks a complete set of solved pairs.
- `extraction.resistance_graph.resistance_network`: `true` when the request
  enables the reduced network. The field is absent otherwise.
- `parasitics.model.resistance_network` (echoed in
  `extraction.model`): a string stating the mode, so a
  `klt signoff --manifest` item-7 citation can tell a graph-derived
  network extraction from a series-sum one.
- `parasitics.nets[].rc_model` gains a third value, `"reduced"`, beside
  `"lumped"` and `"distributed"` — only for nets that took the network;
  their `integrity.open` runs the real terminal-connectivity check.

No existing field changes name, type or meaning, so **no
`schema_version` bump**. See [`cli/pex.md`](cli/pex.md)'s
`--resistance-network` and [`cli/extract.md`](cli/extract.md)'s "Reduced
terminal networks" paragraphs.

### `klt pex` `delta[].error.remote` job reference (issue #9142)

`remote` on an errored `delta[]` row **narrows** from a verbatim copy of the
blamed side's whole `environment.remote` to a reference to its jobs:
`{"job_id": "<id>"}` for a single job, or `{"job_ids": [...]}` for a sharded
`fleet[]` — one slot per shard in fleet order, `null` where a shard was lost
or reports no usable job id (a nonempty string). The key is omitted when the
side names no usable job id: a local run, an empty fleet, a fleet of only lost
or instance-only shards, a single record without a job id. Before this change
a sharded batch leg repeated every shard's job record and
`worker_environment` on each of its errored rows (one run reported in issue
#9142: 180 byte-identical 14.5 KB blocks, 2.68 MB of a 4.77 MB envelope).
The job identity [`cli/pex.md`](cli/pex.md) documented for the key — the
batch job id — is kept (`job_id` for a single job, `job_ids` for a fleet's
shards), and nothing leaves the envelope: the complete record was never
row-only and stays once per leg at
`testbenches[].sides.<side>.environment.remote`. A consumer that read other
keys off `error.remote` (a `fleet[]` entry, `worker_environment`, instance
metadata) must read them from that side record instead, so this is a
narrowing rather than a purely additive change. The top-level payload shape
and the documented job identity are unchanged, so **no `schema_version`
bump**: `klt pex` stays at `2`.

### `klt corner-matrix check` coverage verdict (issue #5865)

`klt corner-matrix check` adds the always-present boolean
`coverage_complete` next to `complete`: true iff `missing[]`, `extra[]` and
`duplicate[]` are all empty — *did the run exercise the declared matrix,
once each*. `complete` keeps its published meaning (coverage **and**
outcome quality: no `not_simulated[]`, no `non_finite[]`, no
`out_of_bounds[]`), so a report that covered its matrix but recorded one
legitimate failing corner is `coverage_complete: true` with
`complete: false`. The field is emitted in both modes; in `--request` mode
`coverage_complete == complete` by construction. Exit codes are unchanged,
which is the point: the exit status follows `complete` and cannot serve as
a coverage gate. Additive — no existing field changes name, type or
meaning, so **no `schema_version` bump** (the command's success payload
carries none today). See [`cli/corner-matrix.md`](cli/corner-matrix.md).

### `klt sim` gate-level mixed-signal caveat (issue #8340)

`klt sim` adds one top-level `diagnostics[]` code,
`gate_level_mixed_signal_caveat`, with `severity: "warning"`. It appears
only on an ngspice run (or `--dry-run`) whose request declares
`netlist_source: "gate-level"` and whose deck has a `d_genlut` or
`d_dff` model in scope (top level or a subcircuit reached from a top-level
`X` call; see the scope rules and the nested-subcircuit limitation in
[`cli/sim.md`](cli/sim.md)) beside an analog element. Its code-specific fields are
`gate_model_types`, `analog_element`, and, when they apply,
`analog_element_file` and `not_scanned`. The entry is advisory. `status`,
corner grades, measurements and exit codes do not change. A new code in an
existing diagnostics list is additive, so there is **no `schema_version`
bump**. See [`cli/sim.md`](cli/sim.md), "Gate-level decks beside an analog
partition".

### `klt sim` `environment.remote.unconfirmed_launches` (issue #12626)

**An additive field, so no `schema_version` bump.** A blocking sharded `batch`
run, of corners or of a deck list, that ends with a shard whose paid launch
is unconfirmed lists each such job in
`environment.remote.unconfirmed_launches`: an array of `{"index", "job_id"}`
objects in shard order, taken from the `batch-shards.json` rows that read
`state: "launching"` with `launch_outcome_unknown: true` (the launch command
timed out, or an earlier client stopped before recording its outcome, and
nothing has confirmed the job since). A `--resume` or shard-map `--attach`
that still cannot confirm a job lists it again. `index` is the row's index in the
map as that run left it, and a corner `--resume` can renumber it, so match a job
by `job_id`. The field is absent otherwise. Exit codes, `status`, the units'
diagnostics and the map are unchanged. The CLI prints the `--job-status` and
`--cancel` command of each listed job on stderr after the report; a
`--batch-set` member's report carries the field without that notice. See
[`cli/sim.md`](cli/sim.md), "A blocking sharded run names its unconfirmed
jobs".

### `klt sim` `environment.remote.recovery_action` (issue #12042)

**An additive field, so no `schema_version` bump.** An incomplete sharded
`batch` corner run keeps `unrun_units`, `resumable: true` and `shard_map` as
before, plus `unlaunched_shards` / `unfinished_shards` where they applied.
When `--resume` would refuse that shard map (a worker-read `.include` or a
worker-resolved `.lib`) and at least one shard was lost, `environment.remote`
also carries `recovery_action: "attach_shard_map"`: rerun the same request and
`-o` with a plain `--attach <shard_map>`. It is the only value. An absent
field leaves `--resume` as the command for a `resumable` report. The stderr
hint changes with it. A new shard-map key, `worker_libraries`, lists the
deck's worker-resolved `.lib` files so that a later report can tell. See
[`cli/sim.md`](cli/sim.md), "Which command finishes an incomplete sharded
run".

### `klt sim` worker-skipped corners and `unrun_units` (issue #10998)

**A count-semantics change inside an unchanged shape.** On a `batch` run that
ends incomplete, `environment.remote.unrun_units` (beside `resumable: true`
and `shard_map`; both as before) now counts **every corner that never ran**:
the batch-synthesized codes it always counted (`lost_shard`,
`batch_launch_credentials`, `batch_job_failed`, `batch_job_timeout`,
`batch_poll_timeout`, `batch_job_interrupted`) **plus** the three a worker
reports for a corner it skipped itself (`budget_exceeded`, `orphaned`,
`timeout_budget_unreachable`). Before #10998 those three raised no signal at
all: a lost-shard-only report keeps its value, a report with worker skips now
carries `unrun_units` where it carried none, and a run mixing lost shards
with worker skips reports one total for both. A caller that needs the
split reads `corners[].diagnostics[].code`. No key changes name or type and
`resumable`/`shard_map` keep their meaning, so there is **no `schema_version`
bump**. Two related behaviours change with it: a `timeout_budget_unreachable`
corner now keeps the checkpoint and shard map and blocks the
`batch-complete.json` record exactly as a budget skip does, and the one stderr
`--resume` hint names the request option to raise first. Exit codes are
unchanged (still `4`). `environment.budget.corners_skipped` is **not** changed:
it still counts `budget_exceeded` and `orphaned` only. See
[`cli/sim.md`](cli/sim.md), "Worker-skipped corners are resumable too".

### `klt extract --net-names-from-lvs` (issue #9334)

`klt extract` adds one top-level `net_names_from_lvs` block, present **only**
when `--net-names-from-lvs` was given, so every other report is
byte-identical to before the flag existed (additive under the opt-in-flag
rule; **no `schema_version` bump**). Its fields are `renamed_count` (integer,
the full tally), `renamed_sample` (at most five `{from, to}` objects sorted
by `from`), `unapplied` (`{no_reference, heuristic, other_circuit}`, each a
count of `net_correspondence` rows that named no top-circuit rename) and
`report_sha256` (the bare 64-hex SHA-256 of the LVS report file read;
informational, not re-verified by `--check`). No existing field changes
shape, but with the flag on, the *values* of every field that spells a net
name follow the rename: `nets[].name`, `devices[].nets`, the `parasitics`
block and the written netlist all carry the reference name, so
`netlist_sha256` and `netlist_normalized_sha256` differ from an unflagged
run of the same layout. A `renamed_count` of `0` is still a successful run
(exit `0`, names unchanged) and adds exactly one `warnings[]` entry naming
the three `unapplied` counts (issue #9371); a positive count adds none. The
flag's refusals are the five `lvs_report_*`
codes above, each exit `1`. See [`cli/extract.md`](cli/extract.md),
"Reference net names from an LVS report".

### `klt extract --load-solve` (issue #12099)

`klt extract` adds one top-level `load_solve` object, present **only** when
`--load-solve` (request field `load_solve`) was given, so every other report is
byte-identical to before the flag existed (additive under the opt-in-flag rule;
**no `schema_version` bump**). Its keys are `status` (`ok` | `incomplete` |
`not_converged` | `unsupported`), `net` (string), `ports[]` (`{name, voltage_v,
current_into_net_a, status}`), `terminals[]` (`{name, current_into_net_a,
voltage_v, status}`, one per load), `conservation`
(`{terminal_current_into_net_a, port_current_into_net_a, residual_a,
unsolved_current_into_net_a}` or `null`), `solver` (`{method, iterations,
residual}` or `null`; `method` is `direct` or `iterative`), `nodes` and `edges`
(integers) and `diagnostics[]` (`{code, message, detail}`). Every current is
into the net. `voltage_v` of a load and `current_into_net_a` of a port are
`number | null`; a load with no voltage is reported with a `status`, never as
`0` and never dropped. A per-entry `status` is `ok`, `unattached`,
`no_path_to_port`, `not_converged`, `conflicting_port_voltage` or
`not_solved`. The exit code stays `0` for every `load_solve.status`. See
[`cli/extract.md`](cli/extract.md), "Load-vector DC solve".

### `klt lvs` `net.merged` / `net.split` `layout_locations` and `--markers` (issue #9502)

A `mismatches[]` entry of category `net.merged` or `net.split` gains an
optional `layout_locations` array on an inline-extraction run
(`layout.file`, `"klayout"` engine), saying where in the layout the nets the
entry's own compare events tie it to are drawn -- the position the report
never gave the extra connection or the break. One item per located layout
net, `{"net", "cell", "layer", "datatype", "bbox_um": {"left", "bottom",
"right", "top"}}`: `net` is the located layout net under the report's own
net-name spelling (so a `net.merged` entry, whose `net.layout` is `null`,
still names the net that absorbed the reference net), and `bbox_um` is the
net's **first drawn conductor shape** in top-cell coordinates, in
micrometres -- the same `{left, bottom, right, top}` shape `klt extract`'s
`bbox_um` fields use. "First" is fixed: the first of the deck's interconnect
layers in stack order the net has a shape on, then the shape whose box sorts
lowest. For `net.merged` the items are the absorbing layout net; for
`net.split` the entry's own leftover fragment first, then the fragment the
comparer still paired. The key is **omitted, never `null`**, when nothing
was located, on every other category, for a pre-extracted `layout.netlist`
compare (no layout was read), and on `"engine": "netgen"` /
`"klayout-runset"`; an entry that carries none is byte-identical to its
pre-issue shape, so **no `schema_version` bump**.
`status`, `mismatch_count`, `category_counts` and every existing entry field
are unchanged; the shipped `lvs-response` schema describes the field.
`klt lvs --check --rerun` compares it like any other field, except against
a committed report that carries it nowhere -- the rule every additive field
follows. `--markers PATH` writes the same locations to a KLayout report
database (`.lyrdb`) beside the report and changes nothing in the envelope
(never combinable with `--check`; an unwritable `PATH` is the usual error
envelope at exit `1`). See [`cli/lvs.md`](cli/lvs.md), "`net.merged` /
`net.split`: layout locations and `--markers`".

### `klt lvs` net rows: owning circuit and layout anchor (issue #9810)

Every pair-shaped net object of the `"klayout"` engine -- each
`mismatches[].net` and each `net_correspondence[]` row -- gains four optional
keys beside the ids of #5833/#9342: `layout_circuit` and `reference_circuit`
(string or `null`, the name of the circuit that side's net belongs to, read off
the compare scope the pairing was logged in), `layout_anchor` (object or
`null`) and `reference_anchor` (always `null`). `layout_anchor` is the
`{cell, layer, datatype, bbox_um: {left, bottom, right, top}}` payload of a
`layout_locations` item without its `net` name: one deterministic conductor
bounding box **of that very net**, in top-cell coordinates, in micrometres, so
nets that share a name, a `layout_id` and a circuit still get different
anchors. It is `null` for a missing layout net, a net with no conductor shape
(a substrate net), and every row of a run whose layout was not extracted inline
(`layout.netlist` reads no layout); `reference_anchor` is `null` because the
reference input is a netlist. The anchor is a position in this run's extraction,
not an identity across extractions (issue #5735). The keys are **omitted** on
`"engine": "klayout-runset"` and `"netgen"`, whose rows keep their own shapes,
and every `"klayout"` row carries all four, `null` where a side has nothing to
say -- including the producers that name nets only (`hints.rejected`,
`net.supply_fragmented`, the pre-compare `device.combine_incomplete`). All four
are declared as optional properties in the shipped `lvs-response` schema and the
`schema_version` is unchanged (additive, **no bump**). `klt lvs --check --rerun`
tolerates a version-3 report that lacks them (a key the committed row never
carried cannot have drifted) and compares a key it does carry like any other
field. See [`cli/lvs.md`](cli/lvs.md), "`net_correspondence[]` entries".

### `klt lvs` `--backend batch` `--submit-only` and `--attach` (issue #11486)

`klt lvs REQUEST --backend batch --submit-only` launches the job and returns,
in place of the `lvs` report, a `status: "submitted"` document at
`schema_version: 1`: `job_id`, `job_uri`, `bucket`, `region`, `jobs_prefix`,
`launched_at` (`YYYY-MM-DDTHH:MM:SSZ`), `request_sha256` (SHA-256 of the
`request.json` the job carries) and `job_ceiling` (the pre-submit assessment,
`check: "enforce"`). It is its own document, so the `lvs` report's
`schema_version` is untouched. Exit `0`.

`klt lvs REQUEST --backend batch --attach JOB_ID` emits the ordinary `lvs`
report -- the job's verdict bound to the caller's checkout,
`environment.remote` included -- and the exit code the submitting run would
have given (`0` / `3` / `4`); no field changes shape. On an attached report
`environment.remote.capacity_wait_s` is `0` (the attach launches nothing),
and `timeout_s` / `job_ceiling` are the job's own, read from its
`job.json`. No `schema_version` bump.

Every batch run, blocking ones included, also writes `klt lvs: batch job <id>
submitted to <job uri, bucket elided>` to stderr once the job is uploaded: a
diagnostic, never on stdout.

See [`cli/lvs.md`](cli/lvs.md), "Submit now, collect later".

### `klt render --preset` / `--pdk` (issue #9383)

`klt render` adds two always-present top-level echoes: `preset` (string or
`null`, the built-in palette used — `"showcase"` today) and `pdk` (string or
`null`, the open-PDK deck whose palette was drawn). Both are `null` unless
`--preset showcase --pdk <deck>` was given, and a run without them is
unchanged apart from those two keys, so **no `schema_version` bump**
(`klt render` stays at `1`). The palette is a packaged `.lyp` loaded through
the `--lyp` path, so every other field — `layers[]`, `rendered_count`,
`actual_extent` — keeps its meaning: a layer the preset hides is reported
like one a `--lyp` file hides (`rendered: false`, `path: null`, shape count
kept). `--preset` without `--pdk`, `--pdk` without `--preset` and `--preset`
together with `--lyp` are refusals at exit `1` through the usual error
envelope; an unknown preset or deck name is argparse's exit `2`. See
[`cli/render.md`](cli/render.md), "Built-in palettes".

### `klt inspect` (issue #9529)

`klt inspect` is a new read-only verb that lists a stream's individual
records — `shapes[]`, `labels[]` and `instances[]` — for one cell, in the
shared envelope at `schema_version: 1`. Its contract is additive-only and
follows the rules above:

- The three `<kind>_count`/`<kind>s` pairs are present only for the kinds the
  caller selected with `--shapes`/`--labels`/`--instances`; with none given,
  all three are present. A pair is absent, not `null`, when not selected.
- `shape_count`/`label_count`/`instance_count` are always the full number of
  matching records, even when `--max-items` cut the array beside them;
  `truncated` is `true` exactly when a returned array is shorter than its
  count, and `max_items` echoes the cap in effect.
- `--flattened` changes what the arrays hold — the cell's subtree in the
  described cell's frame, every array expanded — and the always-present
  `flattened` boolean says which; no field changes type.
- Instance transforms are reported in GDSII's terms (`origin_um`,
  `magnification`, `angle`, `reflect_x`, plus the derived `mirror_y`). An
  array record in an un-flattened report additionally carries
  `columns`/`column_pitch_um`/`rows`/`row_pitch_um`, which are absent from a
  plain reference and from every flattened entry.

A consumer must treat the arrays as sorted, the grid fields as optional and
every key it does not know as ignorable. No existing command's
`schema_version` moves. The verb also forwards the KLayout reader's own
`Warning:` lines for the stream to stderr, as `klt lvs` does for a netlist, so
its stdout is one JSON document whatever the stream. See
[`cli/inspect.md`](cli/inspect.md).

### `klt polygons` (issue #11108)

`klt polygons` is a new read-only verb that returns the flattened,
boolean-merged polygons of a layout's layers — the geometry `klt stats`
measures for `merged_area_um2` — in the shared envelope at `schema_version:
1`. Its contract is additive-only and follows the rules above:

- `layers[]` holds one entry per reported `(layer, datatype)`, sorted, each
  with `merged_area_um2`, `polygon_count` and `vertex_count` — always the
  full figures — and `polygons[]`, each entry `{hull_um, holes_um}` as
  micrometre vertex lists. Without `--layer` only layers with merged
  geometry are listed; an explicitly requested layer with none is present
  with an empty `polygons`.
- A hull runs clockwise and each hole counter-clockwise; every loop starts at
  its lexicographically smallest vertex, and layers, polygons and holes are
  sorted, so output is deterministic and identical for a GDSII and an OASIS
  copy of one layout.
- `--region` clips the geometry to a window (`region_um` echoes it as given,
  `null` without one); `merged_area_um2` is then the clipped area.
- `--max-polygons` and `--max-vertices` bound `polygons[]` only; the caps in
  effect are echoed as `max_polygons`/`max_vertices` (`0` = none) and
  `truncated` is `true` exactly when a layer's `polygons` is shorter than its
  `polygon_count`. A left-out polygon is omitted whole, never cut.

A consumer must treat the arrays as sorted and every key it does not know as
ignorable. No existing command's `schema_version` moves; `klt stats`'
`merged_area_um2` is unchanged and is the same region this verb reports the
polygons of. Like `klt inspect`, the verb forwards the KLayout reader's own
`Warning:` lines to stderr. See [`cli/polygons.md`](cli/polygons.md).

### `klt cut` (issue #9567)

`klt cut` is a new stream-writing verb: it copies a GDSII/OASIS layout with
selected shapes removed and reports what it removed, in the shared envelope
at `schema_version: 1`. Its contract is additive-only — no existing command's
JSON changes — and follows the rules above:

- `rules[]` holds one entry per distinct `--remove-layer`, in the order
  given, each `{layer: [layer, datatype], removed: <int>}`; `removed_total`
  is their sum and is always at least `1` on a successful run. `removed`
  counts geometry shapes only: text labels and instances are never removed.
- `cell` is the cell that was edited (the `--remove-cell` value, else the top
  cell) and `cell_count` counts every cell of the output stream, which the
  copy preserves. `top` is a string or `null`, `box_um` an array or `null`;
  neither changes type with the flags given.
- A run whose rules match no shape is an error, not an empty success: exit
  `1`, empty stdout, no output file, `error.code` `nothing_removed`. A rule
  that matched nothing while another removed shapes is not an error; it
  reports `removed: 0`.
- As with every verb, KLayout's reader warnings for the stream go to stderr
  (issue #9530), so stdout is one JSON document whatever the stream.

See [`cli/cut.md`](cli/cut.md).

### `klt restore-cells` (issue #12614)

[`klt restore-cells`](cli/restore-cells.md) returns a version 1 report with
the merged `file`, original `source` and verified `output` paths, and `cells`
in first-requested order. A failed check exits `1` without publishing a
copy. The merge and DRC reports are unchanged.

### `klt rescale` (issue #10340)

`klt rescale` is a new stream-writing verb: it copies a GDSII/OASIS layout
with its database unit rewritten to a coarser whole multiple of the
stream's own, exactly, and reports the two units and the factor, in the
shared envelope at `schema_version: 1`. Its contract is additive-only — no
existing command's JSON changes — and follows the rules above:

- `source_dbu_um` is the input stream's database unit in micrometres as
  KLayout read it (same semantics as `klt cells`' `dbu_um`), `target_dbu_um`
  the `--dbu` value as given, and `factor` the whole number
  `target_dbu_um / source_dbu_um` every stored value was divided by — `1`
  when the target equals the source unit. `cell_count` counts every cell of
  the output stream, which the copy preserves.
- An off-grid cell-local outline vertex or stored value (including path
  parameters, text anchors and sizes, and instance and array vectors)
  causes exit `1`. A target that is outside the supported whole multiples
  of the source unit also causes exit `1`. On error stdout is empty, any
  existing output file is preserved, and the envelope has no `error.code`.
- An OASIS output (`-o *.oas`, `*.oas.gz`) whose rescaled stream has a cell
  spanning more than 2,147,483,647 database units on an axis, the cell
  origin included, causes exit `1` naming the cell (issue #10534), by the
  rule `klt draw` applies to its output; KLayout would otherwise write the
  copy with wrong geometry or as a stream it cannot read. A GDS2 output of
  the same stream is written.
- As with every verb, KLayout's reader warnings for the stream go to stderr
  (issue #9530), so stdout is one JSON document whatever the stream.

See [`cli/rescale.md`](cli/rescale.md).

### `klt artifact` test store marker (issue #12467)

`klt artifact test-store` serves a stand-in for the artifact store that a
repo tests its artifact scripts against
([`docs/cli/artifact.md`](cli/artifact.md#testing-against-a-test-store-test-store)).
A report made against it is not evidence that the fleet store holds anything,
so every such report says what it is. The client knows from the broker URL
alone, whose path ends in `/klt-test-store`, so the marker does not depend on
the store answering.

- **Success reports.** `klt artifact put`, `preflight`, `get`, `get --all`,
  `verify` and `delete` add `test_store: true` at the top level. A marked
  `preflight` confirms access only to the test store.
- **`verify`.** The report also carries `mode: "test_store"`. It never
  carries `mode: "store"`, the value that records a verification against the
  fleet store, so a consumer that requires `mode: "store"` rejects it without
  knowing about test stores. The standalone `artifact_verify.py` emits the
  same report.
- **Error envelope.** `error.test_store: true`, beside `error.code`. It is
  set whenever the run names a test store's URL, including
  `broker_unreachable`, where nothing answered, and the `output_exists` of a
  `get` that stops before it sends anything. A usage error (exit `2`) is not
  marked.
- **Text.** A report, or an error, ends with the line `test store: not
  evidence storage`. `get -o -` keeps stdout for the object's bytes alone and
  writes `klt artifact get: test store: not evidence storage` to stderr.
- **Absent otherwise.** A report from any other broker has no `test_store`
  field, its `verify` report is unchanged, and every `schema_version` stays
  `1`: the fields are additive and appear only against a test store.

A consumer that accepts `klt artifact` reports as evidence must reject one
with `test_store: true`. For [offline item 2](cli/signoff.md#grading-a-store-held-layout-offline),
`klt signoff` requires both `mode: "store"` and the absence of the
`test_store` field.

`klt artifact test-store` itself prints one report, `{schema_version: 1,
status: "serving", test_store: true, broker, dir, port, pid}`, then serves
until interrupted. Under `--format json` that report is on **one line**, the
exception noted under [Success shape](#success-shape). `broker` is the URL
the commands under test are given. A store that cannot start exits `1` with
the shared error envelope and `error.code: "test_store_failed"`.

### `klt artifact verify` presence reports and stopped runs (issue #12599)

Two additive outputs of `klt artifact verify`
([`docs/cli/artifact.md`](cli/artifact.md#quick-presence-check---presence-issue-12599)).
A full verify that completes is unchanged: its report, its text and its exit
codes are what they were, and no `schema_version` moves.

- **`verify --presence` report.** The shape of a verify report with `mode:
  "presence"` and a new top-level `rehashed: false`. `mode` gains that one
  value: it was `"store"`, `"local"` or `"test_store"`. A row's `status` is
  `ok`, `missing`, `size_mismatch` (with `stored_size`) or `key_mismatch`,
  and `ok` means present under the exact key with the recorded size, not
  re-hashed. Against a test store `mode` is `"test_store"` and `rehashed:
  false` remains. Exit `0` or `3` as for a full verify.
- **`error.partial`.** The error envelope of a broker-backed verify that
  stopped after checking at least one entry carries `partial: {incomplete:
  true, entry_count, checked_count, failed_count, entries: [...]}`.
  `entry_count` is the number of entries the run set out to check, so it
  differs from `len(entries)`; the rows are report rows. A stopped presence
  check adds `rehashed: false` to the block. The error's own `code`,
  `message` and other fields are unchanged, and an error met before any
  entry was checked has no `partial`. The standalone `artifact_verify.py`
  writes the same envelope.
- **`error.code: "interrupted"`.** SIGINT or SIGTERM during a broker-backed
  verify, with `error.signal` naming it. The process exits `128` plus the
  signal number (`130`, `143`), the status a shell reports for a process the
  signal killed. As with exit `1`, **stdout is empty**: these two codes are
  not the "a report was emitted" class of [Exit codes](#exit-codes), and
  before this change the same signals ended the process with the same shell
  status and nothing written.

A consumer that takes `klt artifact verify` reports as evidence of re-hashed
bytes must require `mode: "store"`, as `klt signoff` does for
[offline item 2](cli/signoff.md#grading-a-store-held-layout-offline). A
presence report and a stopped run's error both fail that test. `klt signoff`
also rejects a document that carries `rehashed`, `incomplete`,
`checked_count` or `partial` at its top level, whatever its `mode`.

## Static typing of the envelope

The envelope modules (`klayout_tools.cli.output`,
`klayout_tools.signoff_envelopes`) are held to `disallow_untyped_defs` under
mypy and the package ships `py.typed`. The rest of the code is covered by a
baseline ratchet; see [`type-checking.md`](type-checking.md).

In report mode, `errored[]` contains the expected corner IDs whose error row
records an engine attempt, in matrix order. It is a subset of
`not_simulated[]`. A report without attempted errors emits an empty array.
Request mode omits this field. Both verdicts and the exit status retain
their existing meanings (#7008).
