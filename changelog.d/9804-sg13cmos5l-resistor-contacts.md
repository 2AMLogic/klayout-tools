- `klt gen res_array --pdk ihp-sg13cmos5l` now draws 0.16 µm square contacts,
  encloses the heads with the flavor's implant and `EXTBlock` masks, and gives
  `rppd` and `rhigh` the required `SalBlock` clearance. A 4.0 × 1.0 µm stripe
  of each resistor class passes the PDK's maximal DRC deck (#9804).
