- **`klt equiv` no longer refuses unchanged inputs because an unrelated
  entry appeared in a shared ancestor directory** (#11850). Each input's
  private copy is read through its opened file descriptor and checked by
  that descriptor's identity, so a file created or removed in `/tmp` or
  another ancestor while the inputs are copied is not mistaken for an input
  change. A directory swapped away and back around a read (#10887) is still
  refused, because the descriptor names the substituted file. In CI this was
  the intermittent `an equivalence input changed during the proof: the inputs
  could not be read at one revision` from
  `test_integration_clock_gate_equiv_refuses_a_changed_gated_clock`.
