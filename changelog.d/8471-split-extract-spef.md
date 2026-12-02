- refactor(extract): split `extract_spef.py` into a standard-library-only
  `extract_spef_def.py` (SPEF identifier spelling and the DEF `NETS` scanner)
  and a grown `extract_spef_rc.py` (per-`*D_NET` node planning and
  `*CONN`/`*CAP`/`*RES` block formatting), leaving `extract_spef.py` a
  short orchestrator under the 500-line limit with no complexity-baseline
  debt. No behaviour change: emitted SPEF, DEF parse results and error
  envelopes are byte-identical, and every symbol previously importable from
  `klayout_tools.extract_spef` is still re-exported there (#8471).
