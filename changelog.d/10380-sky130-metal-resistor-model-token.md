- **`klt extract --deck sky130 --pdk` writes a drawn metal resistor under the PDK's own model name** (#10380, 2026-12-22).
  sky130's `res_generic_m1`..`m5` have no `.subckt` (issue #1621), so they were
  written as a primitive `R` card whose model token was the bare class name,
  `R$96 a b 857.16 res_generic_m1 L=1000.02U W=0.14U`. Nothing under the PDK's
  `libs.tech/ngspice` defines that name: `sky130_fd_pr__model__r+c.model.spice`
  declares only `.model sky130_fd_pr__res_generic_mN r ...`, so every
  `sky130.lib.spice` corner made ngspice stop at netlist load with
  `unknown parameter (res_generic_m1)`, `klt sim` reported `ngspice_fatal` on
  every unit and `klt pex --measure-command` left the extracted leg unresolved.
  With a resolved sky130 PDK the card now carries that model name,
  `R$96 a b 857.16 sky130_fd_pr__res_generic_m1 L=1000.02U W=0.14U`; value,
  nodes, `L=`/`W=` and the `* device instance` class comment are byte-for-byte
  what the bare form writes, and `devices[].class`/`device_counts` still report
  `res_generic_mN`. Without `--pdk` the bare class token is unchanged, as is
  every other deck and class (sg13g2's `res_metal1`/`res_metal2` name no model
  its install defines, so they keep the documented consumer-supplied token).
  The model is a curated binding held in a new `pdk_resistor_models.py`, not an
  `_RESISTOR_MODEL_TABLE` entry, so the writer still never emits an `X` call for
  these classes and `klt lvs`'s ingestion map is unchanged. `klt lvs` reads the
  new card back as `res_generic_mN` on both sides of a compare, so a `--pdk`
  layout netlist reaches `match` against a schematic that names either the bare
  class or the model, valueless or valued, with `options.compare_parameters`
  comparing `R`/`L`/`W` as before. Verified with a local ngspice `.op` of an
  extracted card against the `tt` corner's resistor block of the PDK's own
  `sky130_fd_pr__model__r+c.model.spice`: the bare-token deck fails at load
  with `unknown parameter (res_generic_m1)`, the new deck runs.
