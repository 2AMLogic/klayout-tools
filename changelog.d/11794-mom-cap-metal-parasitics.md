- **`klt extract --parasitics` says how it treats MoM capacitor metal, and can leave it out** (#11794).
  A recognised `cap_cmomi`/`cap_cmomf` device's own finger metal is still counted in interconnect RC by
  default (values unchanged), now disclosed in `warnings` and `parasitics.mom_capacitor_metal`. The new
  `--parasitics-exclude-mom-cap-metal` flag (request field `parasitics_exclude_mom_cap_metal`) removes it
  from ground C, series R and coupling while keeping the routing outside the marker.
