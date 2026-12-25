- **`klt mom` computes capacitance and shunt admittance for a dielectric
  stack** (#10059). With dielectric layers, `capacitance_matrix_ff` now
  gives the real part of the layered capacitance at the first frequency.
  A lossy stack requires a positive frequency. A lossless stack also
  supports a static solve. The new `shunt_sweep` reports complex
  capacitance (fF) and admittance (S) per frequency. Set `shunt_only: true`
  to sweep plate geometries or omit the full-wave calculation.
