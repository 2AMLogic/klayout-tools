- **`klt functional-verification` refuses a `-T` in `options.build_args`
  when `options.sdf` is set** (#10476). The build args follow the
  `-T <corner>` that `options.sdf.corner` selects and Icarus honours the last
  `-T` it is given, so `["-Tmax"]`, `["-T", "max"]` or `["-vTmax"]` simulated
  that corner while `environment.sdf.corner` still echoed the request's, at
  exit 0. **Behaviour change:** such a request, which used to run, now exits 1
  at request validation, before anything is built, also when the `-T` names
  the same corner. The message names the entry; set `options.sdf.corner`
  instead. A `-T` without `options.sdf` is accepted as before.
