- **`klt synthesize --order-sensitivity N` measures a hierarchical design**
  (#10756). The flag used to permute only the top module's `reg`
  declarations, so a design whose registers sit in submodules had nothing to
  permute and reported `no_movable_declarations`. It now permutes the
  eligible declarations of every module the design uses under
  `hdl_toplevel`, each within its own module, and the band stays the whole
  design's `instance_count`/`area_um2`. The used modules are read from the
  as-written run's own `stat -json`: a module nothing instantiates is left
  as written and not counted, and one elaborated under several
  parameterisations (`$paramod…` in the stats) is reordered once.
  `movable_declarations` is now the total over those modules, and
  `no_movable_declarations` is returned only when no used module has two or
  more eligible lines. A used module that `sources` do not declare literally
  and exactly once (from an `` `include `` or macro, escaped name, or two
  definitions) is not permuted and is listed in a new additive
  `sensitivity.modules_not_permuted`. A variant that rewrites several sources
  stages one
  copy of each, read with `` -I `` its own directory, and lists them in a new
  additive `sensitivity.variants[].source_paths` (`source_path` is its first
  entry). A design whose only module is the top is permuted exactly as
  before.
