- **`klt erc` exempts a gate net that is a declared supply from antenna
  grading, and discloses the exemption** (issue #9453, 2026-12-08; additive
  — **no** `schema_version` bump): a constant-bind (tie) cell such as
  `sky130_fd_sc_hd__conb_1` ties its output to the supply rail inside the
  cell, so after extraction every gate the constant drives sits on the rail
  and inherits its conductor area. On the issue's routed sky130 block
  (~900 instances, `--pdk sky130 --deck sky130`) one gate net labelled
  `D,HI,VPWR` reported a li1 ratio of 3.41e3 against 75 — the whole VPWR
  grid over one 0.504 um^2 gate — and turned the envelope `status:
  "violations"` (exit 3) on every such block, deterministically: no diode
  credit exists in the sky130 table and, unlike the GF180 path (#7243),
  nothing disclosed the diffusion the net contacts. A gate net is now
  exempt when any of its labels is a `nets[]` entry with
  `kind: "supply"`, or is tied to one by `nets[].same_net_as` (the same
  transitive grouping the short rules use). The gate stays in `gates[]`
  with `antenna_verdict: "unchecked"`, the `--findings-only` shape of null
  `levels[]` (the rail-wide accumulation is not performed), and a new
  `antenna_exemption: {reason: "supply_net", nets: [<the supply
  declarations>, sorted]}`; its levels are one `coverage.inapplicable`
  record (`antenna:["<gate_id>"]`, reason `supply_net`) — inapplicable, not
  skipped, so an exemption never turns `clean` into `clean_partial`, and a
  run in which every gate is exempt reports `not_checked` with
  `nothing_checked_reasons: ["supply_net"]`. Verified on synthetic tie-cell
  fixtures (with and without `active_layer`) only; the issue's ~900-instance
  routed stream was not re-run, so a consumer should confirm that block's
  `status` after upgrading. The
  exemption needs no `--pdk`, moves no `erc_findings`/`erc_status`, leaves
  `--findings-only` reports unchanged, and follows the declaration only: the
  same rail with no `kind: "supply"` entry (or declared `signal`) is still
  `violate`, a genuinely violating signal gate beside it is still
  `violate`, and a declared supply whose label the layout never draws is
  still `erc.unconnected_net`. Diode-credit modelling and a sky130
  contacted-diffusion disclosure remain out of scope. See
  `docs/cli/erc.md`, "Declared-supply gate nets are exempt" and
  "Checked-work coverage".
