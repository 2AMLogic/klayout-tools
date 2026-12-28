- **`klt erc --deck` severs a drawn poly resistor's terminal-enclosure band,
  so the two verbs agree on what a terminal is** (#11508). A resistor an
  enclosure rule makes you draw with conductor past its marker (gf180mcu
  SB.10, `poly2.enclosing.sab.1`: 220 nm of Poly2 beyond SAB, on every
  `ppolyf_u`/`ppolyf_u_1k`) has an unmarked band that touches both leads.
  `--deck` subtracted only the recognised body, so the band read as a wire
  between the terminals: a gate net reaching one terminal walked through to
  the other's net, and the two merged into one `gates[]` entry with one
  summed Poly2 area, while `klt extract` reported the same device as a
  two-terminal resistor and `klt lvs` matched. A resistor spanning two
  declared supplies also raised a false `erc.supply_short`. `klt erc` now
  applies `klt extract`'s own `sever_terminal_enclosure_bands` (#5889) to
  the conductor it walks, after every body on the role is removed: the band
  flanks leave the role (in the net graph and the `ties[]` graph alike), the
  leads crossing the band stay connected to their terminal, two resistors in
  series on one bar keep their shared middle node, and a wire drawn past the
  resistor is still a short. `provenance.devices[].body_area_um2` is
  unchanged -- the recognised body, never the band. Unchanged, deliberately:
  a run without `--deck`, and a role a hand-declared `devices[]` entry wins
  (it has no enclosure value), both still read the band as wire. No
  `schema_version` bump. `sever_terminal_enclosure_bands` is now public
  (`klayout_tools.extract_passive_regions`); the former private name is gone.
