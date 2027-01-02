- **`klt place-and-route` warns when a placed macro lacks a GDS view** (#12594).
  Both `route` and `--from-def` name each affected master once and explain
  why routed vias can remain without the macro pin metal. LEF-only placement
  still succeeds. Supplying `macros[].gds` on one placement covers all
  instances of that master. A master that the standard-cell library GDS draws
  in the merged stream is not reported.
