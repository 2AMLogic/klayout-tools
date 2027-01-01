- **`klt lef-abstract --antenna` writes partial metal side area** (#12434).
  On sky130 and gf180mcu routing layers with a side-area limit, the abstract
  includes `ANTENNAPARTIALMETALSIDEAREA` from the connected metal perimeter
  outside the pin's ports and the layer's thickness. If the technology LEF
  omits that thickness, the report identifies the affected pin and layer.
