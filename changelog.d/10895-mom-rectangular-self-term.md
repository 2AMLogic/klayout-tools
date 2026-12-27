- **`klt mom` gives every panel the self term of its own rectangle**
  (#10895). The self term replaced each panel by the square of equal area,
  whose average potential is far above a long rectangle's, so a flat
  conductor meshed into long, narrow panels lost most of its capacitance
  with no warning: a 0.02 × 10 µm strip 1 µm above a ground plane read
  0.079 fF against 0.230 fF, and two 0.1 × 10 µm strips at 0.2 µm pitch
  read 0.404 fF self and −0.140 fF coupling against 0.621 and −0.296 fF.
  The homogeneous and layered self terms now use the closed form over the
  panel's real rectangle, for the charge, its images and the layered
  remainder alike, and a thick conductor's side faces too. Square panels
  are unchanged to round-off. JSON fields are unchanged;
  `capacitance_matrix_ff` and the `shunt_sweep` matrices move wherever a
  panel is not square, most for a narrow strip at a `panel_size_um` larger
  than its width.
