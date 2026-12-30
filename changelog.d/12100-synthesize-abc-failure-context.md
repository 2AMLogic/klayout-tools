- **`klt synthesize` names the module and ABC's cause when ABC fails**
  (#12100). A constrained run `tee`s the `abc` pass into `<top>_abc.log`, so
  Yosys's `ERROR:` line never reached the streams the error was built from:
  the message was the last three stderr lines, typically just
  `cmd error: aborting 'source .../abc_mapping.script'`. The error now reads
  that log (only what this run wrote), and every ABC failure, constrained or
  not, ends with `-- ABC failed while mapping module '<name>': <ABC's last
  lines>`. The existing ABC library hints (#11667) now also apply to
  constrained runs. Message text only; no new fields.
