- **`klt equiv` no longer rejects stable inputs because unrelated entries
  appeared above them** (#11866). On a shared machine, files created or removed
  in an ancestor of a source or include directory (for example `/tmp`) could use
  up every validation retry, ending an opaque-cut run with `input directories
  changed during planning` before the solver started; the opaque-instance check
  and the private input copy used the same comparison. On Linux a directory now
  counts as moved only if its identity differs, or both it and its parent
  changed. Edited or replaced inputs and swapped directories are still refused.
  Other platforms keep the earlier, stricter comparison.
