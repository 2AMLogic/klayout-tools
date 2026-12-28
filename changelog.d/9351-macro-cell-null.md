- An explicit JSON `null` in `macros[].cell` means the same as omitting the
  field in `klt synthesize`, `klt sta` and `klt place-and-route`: the LEF's
  own `MACRO` name is used. `klt sta` and `klt place-and-route` had rejected
  it since #9326 (#9351).
