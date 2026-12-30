- **`timing_checks` no longer reads `module` or `endmodule` in a comment or
  string as code** (#12086). A cell header such as `// module name : foo`
  left every check `unresolved` with `evaluated: 0`. The same text could also
  drop pins from the input-race watch without saying so, or change which
  module `options.sdf.scope` named. A comment between
  `module` and its name no longer hides the declaration from these lookups.
