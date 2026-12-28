- **`klt equiv`'s `yosys-sequential` register-transition check proves pairs
  where synthesis merged registers on one side only** (#11227, additive --
  `klt equiv` `schema_version` unchanged). Synthesis, and the check's own
  `opt -noff`, merge flip-flops whose inputs are visibly identical and leave
  `assign b = a`: the RTL side has two registers, the netlist side one under
  both names, and the check's register map was `ambiguous` -- so a pair stage
  1 could not finish ended `"inconclusive"` with `ambiguous register map: 2
  gold and 1 gate registers share a stable name`. A plain N-to-1 map would be
  unsound (it proves two independent toggles against one flip-flop), so
  before such a group counts as one state bit the check now proves its
  members duplicates: a circuit of that side alone, every flip-flop removed
  and every state bit a free input of its own, asserts each member's input
  ports equal to the first member's, in one `sat` run per side for every such
  group (a found model names the members that differ; those stay ambiguous).
  Members must also start at the same defined value, or at most one of their
  Q nets may feed a primary output or cell input. This preserves observations
  before the first edge and on independent clocks. Because `opt -noff` has
  already merged registers that can start apart, a map that needs a join is
  made and checked on a second analysis of both sides without that pass
  (artifacts `equiv_seq_transition_stored.*`); where the stored registers
  cannot be read back (`fsm_encoding`), nothing is joined.
  That comparison also asserts that no flip-flop input can be `x`, and an
  asynchronous reset to `x` is `unsupported`, since a register that loads
  `x` leaves the two-valued states the proofs cover. It shares identical
  cells across the sides (`opt_merge`), so the reproduction in #11227 proves.
  The map is tried again after any group joins, so a duplicated pipeline
  stage proves once the stage before it is one state bit. Groups are also
  found under the `/`-read-as-`.` reading of #11218 when the exact names
  join nothing. Every duplicate
  proof run and its post-processing are charged against the check's stage
  `timeout_s` like the proof's own, and its circuit, script and log sit
  beside the proof's artifacts as `equiv_seq_transition_duplicate_<side>_<n>.*`.
  In `transition_check`, `registers.gold`/`gate` are now each side's true
  flip-flop count (they were both the pair count) and each `mapping` entry
  gains `gold` and `gate`, one list of stable names per flip-flop on that
  side of the pair. A one-to-one design runs no duplicate proof and reports
  exactly what it did. See `docs/cli/equiv.md`, "Register-transition check".
