- **`klt layout-plan execute` no longer tells a `cap_array` bank to set the
  plate keys it already set** (#8642). A `connect: "parallel"` / `stack > 1`
  bank skips the netlist plate solve because its `A`/`P` describe the whole
  bank, and warned `set params.plate_w_um/plate_h_um explicitly (the generator
  default applies otherwise)` even when the group set both, so `warnings[]`
  asked for action already taken and claimed a default that did not apply. The
  entry now fires only while at least one of the two keys is missing; the
  wording for that case is unchanged, and `resolved_params` was and is the
  explicit values.
