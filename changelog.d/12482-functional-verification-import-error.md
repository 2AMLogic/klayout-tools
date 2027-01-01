- **`klt functional-verification` quotes the Python exception when a testbench
  import fails and cocotb writes no results file** (#12482). The error now
  names the missing symbol or module. A normal Python startup banner no
  longer triggers an interpreter mismatch warning.
