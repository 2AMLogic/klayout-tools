- **`klt sim` judges `if`/`unless`-gated extraction, not only `case`-switched**
  (#10341). The option-exclusion check of #10314 read a variant's rule decks
  for `case <CONST>` / `when '<value>'` branches only, so a model the deck
  gates another way was passed as `clean`: gf180mcu's `res_extraction.lvs`
  builds `rm2`..`rm5` under `unless METAL_LEVEL == '3LM' || ...` blocks, and
  `klt sim --check-models` on a netlist instantiating `rm3`/`rm4` reported
  `clean` for gf180mcuA (which builds neither) and `rm4` for gf180mcuB. The
  deck reader now also reads a top-level `if`/`unless` block whose condition
  compares a bound option constant to literals (`C == 'a' || C == 'b'`,
  `C != 'a' && C != 'b'`) together with its `else`, so gf180mcuA/B get a
  `model_option_excluded` warning with `option: metal_level` (`required`
  naming the stacks that build the model), and C/D, which build `rm3` and
  `rm4`, get none; `rm1` and the `CONSIDER_DN_DW_FEATURES`-gated `nplus_u`
  keep their verdict. A gate on a bound option whose condition is not read
  (another shape, two constants, an `elsif`) leaves every option it names `unknown`
  (`branch_values_not_literal`), so its models are listed in `unjudged[]`
  (`not_checked`, exit `4`) rather than `clean`; a gate on a name bound to no
  `-rd` switch is still no option's. `capability.options[].values` stays the
  `case`-declared models, so a gate-built option such as gf180mcu's
  `metal_level` carries `{}` there and lists its models under `excluded` /
  `undecided`. sky130A, whose deck gates its fuses on `FUSE` by an `if`/`elsif`
  chain, is `not_checked` as before, now with reason `unread_declaration`
  (was `no_option_families`): the family makes the reader reach the deck's
  `Extractor::new` declarations it cannot attribute.
