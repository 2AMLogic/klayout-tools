- **`klt gen --pdk-pcell` refuses a non-positive gate length on a gf180mcu
  guard-ring FET** (#10768; no JSON field change). `gf180mcu_klayoutapi/nfet`
  and `gf180mcu_klayoutapi/pfet` raise `l` to the cell's minimum only when
  `volt` is set. With `volt` unset and `bulk` set to `"Guard Ring"`, a request
  such as `{"bulk":"Guard Ring","l":-2}` used to stay inside the vendor's draw
  at full CPU, allocating memory without end and writing no file and no
  output. klt now exits `1` with the usual JSON error envelope, naming `l` and
  its value, before the vendor's draw starts and without writing a file. Every
  `l` ≤ 0 is refused in that configuration, including `l` = 0 and `l` = -1 at
  the default `nf`, which used to draw a file. A positive `l`, any `l` with
  `volt` set, and any `l` with `bulk` `"Bulk Tie"`, `"None"` or omitted are
  drawn as before. No other cell or library is length-checked. See
  `docs/cli/gen.md`, "Non-positive gate length on gf180mcu `nfet` and `pfet`
  with a guard ring".
