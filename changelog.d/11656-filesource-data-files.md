- **XSPICE `filesource` data files run on every `klt sim` backend** (#11656). A
  relative `file=` is resolved beside the request's netlist, staged to
  batch/remote workers, hashed into the netlist closure and linked into each
  corner directory. A job that ships one requires the `filesource_data` runner
  feature, so an older worker is refused before it simulates.
