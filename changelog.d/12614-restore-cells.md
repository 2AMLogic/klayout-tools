- **`klt restore-cells`** copies named GDSII structures from a macro library
  into a merged layout, preserving source record order after the final
  rewrite. It checks the elements and compares the whole hierarchy at zero
  tolerance before publishing the copy (#12614).
