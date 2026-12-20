- **`klt place-and-route` accepts per-layer global routing capacity reductions
  and a separate clock routing range** (#10009). For sky130hd, set
  `"route_layer_adjustments": {"met1-met5": 0.2}` and
  `"route_clock_layers": "met3-met5"` in a local or batch request.
