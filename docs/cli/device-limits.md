# `klt device-limits`

Check a SPICE netlist's device sizes against the PDK's **per-device geometry
limits**, before any layout exists. A SPICE model simulates a device of any
size; a limit that lives only in the DRC rules otherwise surfaces at layout
DRC, after simulation evidence has been built on a device that cannot be drawn.

The check is opt-in: `klt netlist` and `klt sim` do not run it.

```
klt device-limits <netlist> [--pdk <variant>] [--format text|json]
```

- `<netlist>` — the SPICE netlist to check, hand-written or exported by
  [`klt netlist`](netlist.md). Its `.include` closure is read too.
- `--pdk` — the PDK variant whose limits apply (`ihp-sg13g2`, or the family
  name `sg13g2`); overrides `$PDK`. One of the two is required. No PDK needs to
  be installed: the limit data ships with `klt`.
- `--format` — `text` (default) or `json`.

```bash
klt netlist design/tb.sch -o design/tb.spice --rcfile design/xschemrc
klt device-limits design/tb.spice --pdk ihp-sg13g2 --format json
# exit 0 clean, 3 a device is outside a limit, 4 not fully verified
```

## Limits checked

| PDK family | Devices | Rule | Bound | Limit |
| --- | --- | --- | --- | --- |
| `sg13g2` | `cap_cmim`, `cap_rfcmim`, `rfcmim` | `MIM.f` | minimum `w*l` | 1.30 um² |
| `sg13g2` | `cap_cmim`, `cap_rfcmim`, `rfcmim` | `MIM.g` | maximum `w*l` | 5625.0 um² |

`rfcmim` is the name IHP's `cap_rfcmim.sym` puts on its LVS-format `C` card.

A value exactly at a limit is within it. The area is compared in exact decimal
arithmetic, so `w=75u l=75u` is 5625 um², not 5625.000000000001.

Both values come from the open IHP-Open-PDK
(`IHP-GmbH/IHP-Open-PDK`, commit
`5cccb161f7492697cfa52eb14dc03beb00bdca9e`, tag v0.3.0), rules `MIM.f` and
`MIM.g` of
`ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc` (also
`Mim_f`/`Mim_g` in `sg13g2_tech_default.json` beside it). The curated
`klt drc --deck sg13g2` deck does not transcribe the `maximal`-only MIM rules,
so a clean run of that deck does not cover them.

Not checked:

- `MIM.gR`, a recommended whole-chip MIM area total, not a per-device limit.
- `cap_rfcmim`'s model validity ranges for `w`, `l` and `wfeed` (stated in
  `capacitors_mod.lib`; they are not DRC rules).
- Every other PDK family and device. See `checked_devices` and
  `unchecked_devices` in the report.

## How instances are read

- **Which cards:** `X` subcircuit calls and native `C` cards whose subcircuit
  or model name is a covered device. Names and parameter names are matched
  case-insensitively. Comments and `.control` blocks are skipped.
- **Units:** SPICE values. `w=80u`, `w=80e-6` and `w={80u}` are the same size.
- **`.option scale`:** applied to every size, written or defaulted, as ngspice
  does, in exact decimal arithmetic (`500n` and `5e-7` are the same). A value
  that is not a single positive number (an expression, or two different
  declarations) leaves every covered instance not evaluated.
- **Omitted `w`/`l`:** an `X` call takes the subcircuit's default. A
  `.subckt` of that name in the netlist's own closure wins; otherwise the PDK
  model's `7u` (`capacitors_mod.lib`, same commit). A native `C` card has no
  default.
- **Nested `.subckt`:** a definition is local to the body it is written in. A
  call uses the definition in its own subcircuit, else the nearest enclosing
  one. If one body defines the name twice with different defaults for an
  omitted size, that call is not evaluated.
- **`.if` / `.elseif` / `.else`:** a card in a branch that is not taken is
  left out. Only a condition written as a plain number (`.if (0)`) is decided;
  a covered card under any other condition is listed under `not_evaluated`. As
  in ngspice, the blocks apply within one `.subckt` body: a block around a
  whole `.subckt` does not remove that subcircuit's cards.
- **Expressions:** parameters are not evaluated. A size written as a parameter
  reference or an expression (`w={cw}`, `w='2*40u'`) is listed under
  `not_evaluated`. This includes a size passed down from a parent subcircuit.
- **`m=` / `mf=`:** ignored. The limits are per device, so a multiplier does
  not multiply the area.
- **Includes:** `.include` / `.inc` are followed, relative to the including
  file, with `$VAR` and `~` expanded. A target that cannot be read is listed
  in `unread_includes` and the run is not `clean`. ngspice search paths
  (`sourcepath`) are not consulted.
- **`.lib <file> <section>`** references (the PDK model libraries) are **not
  followed**. They are listed in `unfollowed_libs` and do not change the
  verdict, so devices of your own that are only reachable through a `.lib` are
  not checked.

## JSON output

```json
{
  "schema_version": 1,
  "netlist": "design/tb.spice",
  "pdk": "ihp-sg13g2",
  "pdk_family": "sg13g2",
  "status": "violations",
  "checked_devices": ["cap_cmim", "cap_rfcmim", "rfcmim"],
  "limits": [
    {
      "rule": "MIM.g",
      "devices": ["cap_cmim", "cap_rfcmim", "rfcmim"],
      "quantity": "area",
      "bound": "max",
      "limit": 5625.0,
      "unit": "um^2",
      "source": {
        "source_repo": "IHP-GmbH/IHP-Open-PDK",
        "source_path": "ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc",
        "rule_id": "MIM.g",
        "commit": "5cccb161f7492697cfa52eb14dc03beb00bdca9e"
      }
    }
  ],
  "scale": null,
  "instance_count": 1,
  "evaluated_count": 1,
  "finding_count": 1,
  "findings": [
    {
      "instance": "XC1",
      "subckt": "filter",
      "file": null,
      "device": "cap_cmim",
      "rule": "MIM.g",
      "quantity": "area",
      "bound": "max",
      "measured": 6400.0,
      "limit": 5625.0,
      "unit": "um^2",
      "w_um": 80.0,
      "l_um": 80.0,
      "defaulted_params": []
    }
  ],
  "not_evaluated": [],
  "unchecked_devices": [],
  "unread_includes": [],
  "unfollowed_libs": []
}
```

(`limits` carries one entry per rule; `MIM.f` is omitted above.)

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `netlist` | string | The netlist path exactly as given. |
| `pdk` / `pdk_family` | string | The selected variant and the family whose limit table was used. |
| `status` | `"clean"` \| `"violations"` \| `"incomplete"` \| `"not_checked"` | See [Exit codes](#exit-codes). |
| `checked_devices` | array\<string\> | Device names that have limit data for this PDK. `[]` means none. |
| `limits` | array\<object\> | Each rule checked: `rule`, `devices`, `quantity`, `bound` (`"min"` \| `"max"`), `limit`, `unit`, and its upstream `source`. |
| `scale` | number \| null | The netlist's `.option scale`; `null` when it declares none or it cannot be applied (the latter shows in `not_evaluated`). |
| `instance_count` | integer | Cards that name a covered device, one per card as written (a card inside a `.subckt` counts once however often the subcircuit is called). |
| `evaluated_count` | integer | How many of those were sized and compared. |
| `finding_count` | integer | Length of `findings`. |
| `findings` | array\<object\> | One per instance and violated rule: `instance`, `subckt` (innermost enclosing `.subckt`, `null` at top level), `file` (`null` for the netlist itself, else the included file relative to it), `device`, `rule`, `quantity`, `bound`, `measured`, `limit`, `unit`, `w_um`, `l_um`, and `defaulted_params` (which of `w`/`l` came from a default). |
| `not_evaluated` | array\<object\> | `instance`, `subckt`, `file`, `device`, `reason`, `detail`. `reason` is `unresolved_expression`, `unresolved_condition`, `ambiguous_definition`, `missing_size`, `non_positive_size`, `out_of_range` or `invalid_scale`. |
| `unchecked_devices` | array\<string\> | Lower-cased names called by `X` cards that are neither covered devices nor subcircuits the closure defines: no limit data was applied to them. |
| `unread_includes` | array\<object\> | `target`, `reason` (`not_found`, `unset_variable`, `unreadable`), `file`. |
| `unfollowed_libs` | array\<object\> | `target`, `section`, `file`. |

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | `clean`: every covered instance was evaluated and is within its limits, and every `.include` was read. A netlist with no covered instance is `clean` with `instance_count: 0`. |
| `1` | Failed to run: the netlist is missing or unreadable, or is an xschem `.sch` / `.sym` file. |
| `2` | Usage error: argparse's own, or neither `--pdk` nor `$PDK` (reported through the [error envelope](../json-contract.md#exit-codes)). |
| `3` | `violations`: at least one instance is outside a limit (whatever else was not evaluated). |
| `4` | `incomplete`: no finding, but an instance was not evaluated or an `.include` was not read. `not_checked`: there is no limit data for this PDK. |

Gate on `status`: the exit code is a shortcut derived from it.
