- **`klt lvs` fails a layout that shorts two reference ports** (#11759). A new
  `pin.short` error names the layout net, the ports and their drawn labels when
  top-cell labels of two separately declared reference ports sit on one
  conductor. A routing-only cell previously compared `match`; such inputs now
  report `mismatch` (exit 3). Inline extraction, `engine: "klayout"` only.
