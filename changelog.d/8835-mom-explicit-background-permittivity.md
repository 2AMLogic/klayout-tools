- **`klt mom` honors an explicit `background_permittivity` over the PDK dielectric
  slabs** (#8835). A spec setting both `stackup_from_pdk` and
  `background_permittivity` no longer raises the mixed-permittivity error when
  the named conductors sit in slabs with differing ε_r: the slabs are consulted
  only to derive a value the spec omitted, as `docs/cli/mom.md` always
  documented. Conductor lookup, geometry, conductivity and the `stackup_from_pdk`
  echo are unchanged on both paths; omitting the field still raises for a
  PDK whose named conductors span differing slabs.
