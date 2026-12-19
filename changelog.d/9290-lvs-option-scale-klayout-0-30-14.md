- **`klt lvs` applies a declared `.option scale` once under KLayout 0.30.14**
  (#9290): 0.30.14 reads `.option`/`.options` instead of skipping them, so a
  `subckt-call` reference whose directive `klt lvs` had already applied to the
  device sizes (#9069) was scaled a second time by the reader and reported a
  `mismatch`. The converted reference now omits the `scale=` it has applied
  (other options on the card stay). Mixed references apply the same scale to
  plain devices and converted calls. Conflicting assignments on one options
  card or its continuations raise a conversion error. A directive
  that sits only in an `.include`d file is still not read by `klt lvs`, and the
  0.30.14 reader now applies it to the converted sizes: state it in the
  reference file itself.
