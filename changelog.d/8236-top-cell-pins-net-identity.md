- **`klt extract --top-cell-pins` keeps a disconnected child net internal
  when it shares a drawn name with a top-level port** (#8236). The exported
  port keeps the plain name. A device-bearing island retains its drawn label
  in JSON and gets a distinct node name in SPICE. The same fix applies to
  `klt lvs` requests with `layout.top_cell_pins` enabled.
