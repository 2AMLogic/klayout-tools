- `klt lvs` now names value-only R, C and L cards before `sg13cmos5l.lvs`,
  like `sg13g2.lvs`, drops a device or aborts on mixed element types
  (#9779). `reference.ideal_passives` binds ideal R/C instances on either
  IHP runset, and the error envelope opens with the runset's file name.
