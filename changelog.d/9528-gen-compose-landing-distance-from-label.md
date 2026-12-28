- **`klt gen-compose` reports how far a `ports_from_labels` landing is from
  its label, and warns when it is off the label's own pad** (#9528): the
  `access` search enumerates the label's net from a `LayoutToNetlist` over
  the deck's `metals`/`vias` only, which registers no devices, so that net
  can include a conductor `klt extract` keeps separate (sky130's MiM cap:
  the `via3` landing its `capm` top plate on `met4` overlaps the `met3`
  bottom plate in plan view -- one net to this model, two to the extractor).
  The nearest legal point can then stand on the other plate's routing and
  the request succeeds with nothing that says so; in the reported macro, two
  label-derived ports landed 3.75 um and 5.05 um from their labels, both on
  the same third net. `blocks[].derived_ports[].landing` gains
  `distance_from_label_um` (the Euclidean distance from `label_um`, the same
  in the source and composed frames), and a landing more than one ladder
  footprint from its label -- the largest `pad_sides_um` entry -- adds a
  `warnings[]` entry naming the block, the port and the distance and
  advising `klt extract --probe` on the label and on the landing; a landing
  at or within a footprint adds none (without a ladder, `up_to` being the
  label's own metal, there is no footprint and nothing is far). The
  candidate-cap warning is unchanged and separate (both can fire). Which
  point is chosen does not change, the
  request is not failed, and no flag or config key is added: additive, **no
  `schema_version` bump**. The disagreement is reproduced in a synthetic
  sky130 macro (a label pad filled by its own via1 escape; a met1 strap 3 um
  away, reached from the far side of a MiM cap): the search's model reads the
  pad and the strap as one net, `klt extract --probe` reports two with one
  `sky130_fd_pr__model__cap_mim` between them, and the landing -- the same
  (5.04, 11.97) um it certified before -- is now reported at 3.04 um with
  the warning. Docs: `docs/cli/gen-compose.md`'s "Landing distance" note,
  the `distance_from_label_um` field, and "Label to net" saying the pass
  registers no devices.
