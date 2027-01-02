- **`klt equiv` keeps the requested top when Yosys reprocesses a parameterized design** (#12625).
  Both engines now compare the elaborated module with its overrides and apply
  gate port mappings even when Yosys changes the module's name.
