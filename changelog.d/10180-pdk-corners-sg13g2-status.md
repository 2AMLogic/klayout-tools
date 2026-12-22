- **`klt pdk corners` reads `ihp-sg13g2`, and says why an answer is empty**
  (#10180, additive — `schema_version` unchanged). SG13G2 keeps one corner
  deck per device family, so the report now lists every section name the
  installed `libs.tech/ngspice/models/corner*.lib` decks declare, and each
  family entry (`mos_lv`, `mos_hv`, `resistor`, `mim_cap`, `bjt`, `diode`)
  carries a new `model_lib`: the deck to name in `.lib '<model_lib>'
  <section>`. `mos_ss` binds both MOS decks and leaves the other four
  families at `section: null`, so it reports `complete: false`; the
  top-level `model_lib` is `null` for this PDK. A new top-level `status` is
  present on every report: `"ok"` (the deck was scanned), `"unsupported"`
  (the PDK family has no corner grouping, so an empty list is not an answer
  about the PDK) or `"no_model_deck"` (a supported family whose install has
  nothing to scan). The exit status stays `0` for all three. `ihp-sg13g2`
  used to report `corners: []`; the text form gains a `status:` line.
