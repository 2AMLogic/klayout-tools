- **Local `klt sim` requests accept a netlist `.lib` with an absolute path in
  more places** (#10617). `netlist_overrides` and `mismatch_sensitivity` refused
  a netlist whose `.lib` named a file outside `$PDK_ROOT` by absolute path, on
  one line or split over a `+` line, with a message about an off-host runner.
  They now leave the library to ngspice, as they do for a relative path. For
  such a netlist, the mismatch family scan and `environment.device_multiplier`
  now read the `.include` files instead of reporting the include closure as
  unresolved. Uploaded requests are still refused.
