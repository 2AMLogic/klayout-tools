- **`klt functional-verification` can narrow Verilator signal visibility** (#11911).
  `options.public: "top"` leaves only the top module's own signals public, which
  shortens the build of a large gate netlist; signals below the top level are then
  inaccessible to the bench. The default, `"all"`, leaves the Verilator command
  line unchanged, and the report records the visibility as `environment.public`.
