- **`klt gen --pdk-pcell` refuses negative array and finger counts on gf180mcu
  cells** (#10730; no JSON field change). A negative `array_x` or `array_y` on
  a resistor, or a negative `nf` on `nfet`, `pfet` or `nfet_06v0_nvt`, used to
  leave the vendor's draw allocating memory without ever returning. klt now
  exits `1` with the usual JSON error envelope, naming the parameter and its
  value, before the draw starts and without writing a file. Counts of `0` and
  above draw as before. See `docs/cli/gen.md`, "Negative counts on gf180mcu
  cells".
