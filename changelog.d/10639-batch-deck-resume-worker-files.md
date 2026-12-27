- **`klt sim --backend batch --resume` names the worker-only files it could
  not check** (#10639). A finished deck-list unit whose `.include`, `.lib` or
  `pre_osdi` target is under `models.pdk_root` or named through `$PDK_ROOT` is
  skipped even if that file changed on the worker, for example with a new
  runner image. The report could then combine results from two versions without
  a word. Such a unit is still reused at no cost, but now lists those files
  under `units[].unverified_files`, and a notice on stderr names them. Run
  without `--resume` if one of them changed.
