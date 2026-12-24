- **`klt gen --pdk-pcell` refuses the gf180mcu `diode_dw2ps` and `diode_pw2dw`
  sizes that never return** (#10532; no JSON field change). At the vendor's
  default `l` and `w` (`0.36` µm, `0.22` µm) the vendor's draw computed a
  negative contact count, which KLayout read as a very large one, so the
  process stayed at full CPU and wrote no file and no output. klt now refuses
  the request before the draw starts with the usual JSON error envelope (exit
  `1`), naming `l` and `w`, the value used for each and the limit that was
  missed; a parameter the request omits counts at the vendor's default. The
  limits in µm: `diode_dw2ps` needs `l` > 0.66 and `w` > 1.60 with `volt`
  unset or `3.3V`, and `l` > 0.74 and `w` > 1.68 with `5/6V`; `diode_pw2dw`
  needs `w` > 0.60 and `w` > 0.68 at those two voltages and has no limit on
  `l`. They were measured on open_pdks `f6eeac7`. A size above the limits is
  drawn, but is not necessarily a usable or DRC-clean diode. Of the
  library's other 29 cells, only `nfet` and `pfet` have a length check
  (#10768). See `docs/cli/gen.md`, "PDK-shipped
  PCells".
