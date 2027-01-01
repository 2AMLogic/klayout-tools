- **`klt lvs`: `device.series_fold_offset_absorbed` now reports every series resistor fold, including those in a labelled cell placed more than once** (#12456).
  The warning counted a chain's primitives by walking the pre-combine netlist
  and matching nets by name. Two nets can share a name: a labelled cell
  placed twice in an inline layout flattens to two nets of each label. A
  two-segment sg13g2 `rhigh` cell with its ends labelled `A` and `B`, placed
  twice, folded twice and reported no warning; beside a third, differently
  labelled chain it reported one of three. The same walk dropped the warning
  when another resistor of the class joined the chain's two end nets on a
  different bulk net, which KLayout never merges with it.
  N now comes from the fold lineage that `device.parallel_fold_offset_absorbed`
  and `details.constituents` already use. It tells nets apart by position and
  is checked against KLayout's own fold. Expect more warnings on such
  layouts. Nothing else moves: `status`, exit codes, `error_count`, the
  compared values, the entry's `details` keys and its severity are unchanged.
  Two kinds of entry go away. The walk could give a survivor the count of a
  different chain: when exactly one pure chain joined two end nets by name,
  every surviving resistor of the class on those nets was reported with that
  chain's N, including a series-parallel group on another bulk net and the
  one device a chain and a series-parallel path folded into. Such a survivor
  is not a series chain and now gets no entry. And a circuit holding two
  devices of one class and one name cannot be verified by the lineage, so its
  series folds are no longer reported, as its parallel folds already were
  not. `docs/cli/lvs.md` lists both among the cases that emit no entry.
  A report committed before this change, for a layout where the set of
  entries differs, replays as `drifted` under `klt lvs --check --rerun`
  until it is regenerated.
