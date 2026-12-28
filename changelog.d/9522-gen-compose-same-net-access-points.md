- **`klt gen-compose` promotes one net at several points of a composed block, each addressable by
  name one level up, and lets a promoted port state the side it faces** (#9522).
  A composed block reported one addressable port per promoted name and a parent-level leg could
  approach a port only from the side it faces, so a net shared by three sibling blocks in a row had
  no hierarchical wiring: the middle block's single port faced one neighbour and the leg arriving
  from the other side was declined. `pins[].name` (optional) now names the promoted port in the
  composed cell's `ports[]` independently of its `net`, so two `pins[]` entries for one net give
  two addressable access points (for example `BUS_W` on the west edge and `BUS_E` on the east
  edge) while both GDS labels still read the net. `pins[].request.direction_deg` (optional) states
  the side a promoted port faces for the level above instead of the sub-block port's inherited
  one; a request naming only `direction_deg` draws nothing, and the response reports it in the
  existing `requested` / `achieved` objects. A stated direction must face the nearer half of the
  port's sub-block and of the composed cell; one pointing into either interior is the new
  `port_request_direction_inward` error, since it would fund a parent-level leg across the cell.
  A `pins[].name` repeating another entry's promoted name is an application error. Requests
  without `name` or `direction_deg` produce byte-identical output.
