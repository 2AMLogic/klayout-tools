- **ASAP7 FinFET post-route SPEF keeps named routes connected only to abstract-only hard macros** (#10321).
  Port-to-macro and internal macro-to-macro nets now retain their routed wire
  parasitics and DEF-derived connections when extraction purges device-free
  macro instances. Only nets with a port appear in `*PORTS`. The fix applies
  to FinFET extraction with `--def-net-names`, which the post-route pass uses.
