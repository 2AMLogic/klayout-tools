- **`klt gen --pdk-pcell` can select a vendor PCell's choice parameters, and
  no longer silently draws the default choice for them** (#9390, 2026-12-07;
  additive — **no** `schema_version` bump). gf180mcu's KLayout-API library
  declares `volt` and `bulk` on `nfet`/`pfet`, `volt` on the `cap_nmos_*`
  cells and the resistor `res_type` as a `TypeList` plus `add_choice(...)`,
  and compares the parameter against a choice string
  (`if self.volt == "6V"`). `--params` accepted only a JSON array for a
  `TypeList`, and KLayout forwarded that array to the vendor unchecked as a
  list that matched none of its comparisons: `{"volt": ["6V"]}` produced
  geometry identical to the default-choice device — no `Dualgate` marker —
  with `"warnings": []`, while the choice string itself was refused with
  `params.volt must be an array`. A `list` parameter that declares choices
  now takes **the choice value itself** (`--params '{"volt": "6V"}'`) and
  refuses everything else — an array, a value that is not a choice — with an
  application error (exit `1`) naming the parameter and listing its choices,
  before the vendor PCell runs or any GDS is written. A `list` parameter
  with no choices still takes a JSON array unchanged. `klt gen
  --list-pdk-pcells` reports each parameter's choice values in a new
  additive `params[].choices` array (`[]` when it declares none), and its
  text listing shows them too. A request is matched against each choice as
  that listing spells it and the vendor receives its own declared value: a
  non-JSON choice such as a `LayerInfo` is requested by its listed string
  (`"9/1"`), numbers match by value and arrive in the declared type (`5.0`
  selects the declared integer `5`), and a JSON boolean never selects a
  number, at any depth (`[true]` is not `[1]`).
