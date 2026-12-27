- **`klt functional-verification` passes `options.defines` values to a cocotb
  bench as raw macro text** (#11146). With cocotb 2.0.x each value was quoted
  as a string literal, so `"UNIT_DELAY": "#0.05"` or a numeric `"1"` broke the
  compile of the cell models that read it; cocotb 2.1.x already passed values
  raw. `klt` now emits the `-DNAME=VALUE` arguments itself, so both behave the
  same. **Behaviour change on cocotb 2.0.x:** a request that relied on the
  implicit quoting to get a string macro must now put the double quotes in the
  value (`"\"data.hex\""`). A `-D` in `options.build_args` still overrides a
  valued `options.defines` entry of the same name; on Verilator a conflicting
  duplicate is also a `REDEFMACRO` warning, fatal unless relaxed.
