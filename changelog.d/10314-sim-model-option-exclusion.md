- **`klt sim` warns when a netlist instantiates a model the PDK variant's
  options exclude** (#10314). An open PDK's SPICE library defines every model
  the process family ships, while a variant's physical design kit is written
  for one set of mutually exclusive process options: gf180mcuD's
  `sm141064.ngspice` defines the 1k, 2k and 3k high-sheet-rho poly resistors
  side by side, but its LVS runner binds `poly_res=1k`, so a 2k resistor
  simulates and cannot be built in that variant. `klt sim` now reads what the
  resolved `models.pdk` variant builds from the variant's own artifacts —
  the LVS runner's per-variant `-rd` switch bindings and the option-controlled
  `extract_devices` declarations of the runset's `%include`d rule decks,
  statically, never a table in `klt` — scans the request's netlist for the
  models it instantiates, and emits one report-level `model_option_excluded`
  warning per excluded model (`variant`, `model`, `instances`, `option`,
  `selected`, `required`, variant-relative `evidence`; `$PDK_ROOT/...` for a
  deck the variants share). The warning is in
  `--dry-run` (JSON `diagnostics[]` and a text `diagnostic:` line) and in the
  real report's top-level `diagnostics[]` on every backend, and never changes
  a corner's status. `options.fail_on_diagnostic` / `--fail-on-diagnostic`
  naming the code turns an emitted warning into exit `1` before any engine or
  batch dispatch, with the records under `error.diagnostics`. A new netlist-only
  form, `klt sim --check-models <netlist.spice> --pdk <variant> [--pdk-root
  <dir>]`, runs the same check without a request or an engine and reports
  `clean`, `findings` (exit `0`) or `not_checked` (exit `4`: the variant's
  runset cannot be read, or a referenced model is listed in `unjudged[]`
  because its option is unknown or it sits inside `.if`). It needs `--pdk`
  or `$PDK` (exit `2` otherwise), and an option whose runner binding cannot be
  read is `unknown`, never the deck default, with `runner_cause` in the
  `capability.options[]` entry saying what was not read. A switch
  mapping not shown to become the runner's `-rd` flags, an unattributed
  `extract_devices`, a mapping changed after the flags read it, a computed
  `when` value, a class declared only behind a guard, a deck include
  behind a condition, conflicting deck defaults, a deck that overwrites its own
  option and a runset the runner is not shown to launch by path are likewise
  unknown.
