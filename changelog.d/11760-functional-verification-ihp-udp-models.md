- **`klt functional-verification` resolves IHP's UDP file** (#11760). With
  `request.pdk` naming `sg13g2_stdcell` or `sg13cmos5l_stdcell`, the
  `sg13g2_udp.v` / `sg13cmos5l_udp.v` sibling of the library model is now
  compiled ahead of it, so gate-level runs no longer fail elaboration with
  `Unknown module type: ihp_dff_r`. Listing the UDP file in `request.sources`
  as a workaround still compiles it once, including through a symlink or hard
  link, and an `options.source_defines` entry for it still applies.
