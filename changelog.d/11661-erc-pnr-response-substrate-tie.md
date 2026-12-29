- **`klt erc --pnr-response` emits the substrate tie beside `nwell_tap`**
  (#11661). The generated supply spec's `ties[]` held the n-well tie only,
  and `docs/cli/erc.md` told every Sky130 HD block to add its own substrate
  region after inspecting the layout — the hand-transcription the generator
  exists to remove, since #3750 made the entry a PDK constant plus facts the
  response already carries. Every accepted response now emits a second
  entry, `substrate_tap`: `well_layer: null`, `well_complement_of` naming
  the `nwell_tap` entry's own `well_layer` (64/20), the same dedicated
  `tap_layer` (65/44), `connect_to: "li1"`, `through: "licon1"` and `net`
  equal to `power.ground_net` (a renamed ground such as `VSS` included), with
  no `well_boxes`, `tap_boxes` or `isolation_boxes`. It assumes a bulk
  p-substrate and grades the selected top cell's extent minus the drawn
  n-well, so it follows the routed rows with no design-specific input, and
  `klt signoff` T1 item 11 reads both ties. The doc no longer says the
  substrate is uncovered or must be added by hand: it states the assumption,
  links the row-boundary clipping caveat (#9176), and tells anyone appending
  a substrate tie to a generated spec to drop that step. It also notes that
  the `label_layer` the generator declares on every conductor level can
  leave a level with no text, whose #2401 stderr warning is advisory. On a
  fixture with both taps, both ties are `checked`, neither is skipped, and
  removing one side's tap or licon1 cut reports `erc.missing_tie` for that
  tie alone (`tests/test_erc_pnr.py`).
