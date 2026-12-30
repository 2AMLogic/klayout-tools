- **`klt synthesize` can keep every register and state encoding** (#12093).
  The new opt-in `request.synthesis.preserve_state` keeps every flip-flop and
  latch Yosys infers: `case`-coded state registers at their RTL width and
  encoding, duplicate, unread and constant registers, in submodules too, with
  no change to the RTL. Memory arrays are not covered and are reported by a
  `preserve_state_memory` warning; a latch nothing reads is not kept. The report records
  `synthesis.preserve_state` and `--check` compares it; without the option the
  generated script is unchanged.
