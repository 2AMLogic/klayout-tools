- **A symlinked `.lib` file stages, reports and resumes from its real
  file's directory** (#10636). ngspice opens a library by its real path and
  searches that directory for the library's own relative `.include` and
  `.lib` targets; an included file searches the directory of the path as
  written. `klt sim`'s closure walk used the written path for both, so with
  `lib/models.lib -> ../shared/models.lib` the `batch` and `remote` stager
  shipped `lib/corner.inc` where the engine loads `shared/corner.inc` (a
  different model file, with no error), refused a file that existed only
  beside the real library (the `$PDK_ROOT` layout), `options.stage_model_inputs`
  did the same for a symlinked `models.lib`, and the local `--resume` key
  hashed the unloaded file, so editing the one ngspice read kept a stale
  corner. The walk now records which directive reached each file and
  searches beside the real file for a `.lib` and beside the written path for
  an `.include`: `models.lib` and the per-section libraries follow the first
  rule and `models.param_file` the second, as the corner deck reads them.
  A library the design reaches through a link into the PDK (`models/` linked
  to the PDK's `libs.tech/ngspice`, or a link to the one file) ships with the
  relative files below it, so the job does not need the same tree on the
  runner; a path the design writes under the PDK root still resolves there.
  Staged names, the reported paths of the library itself and the resume key
  of a library that is not a symlink are unchanged. `docs/cli/sim.md` states
  the rule under "A symlinked library searches its real file's directory".
