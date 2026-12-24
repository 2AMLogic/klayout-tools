- **`klt place-and-route` warns when the signal range includes a layer below
  the platform's minimum signal layer** (#10008), such as `li1` on sky130hd,
  whose default range starts at `met1`. The warning names the layer, the
  effective range and the `library.route_layers` value that corrects it. It
  appears on stderr before the first stage and in the response's `warnings`.
  The requested range is still applied: OpenROAD routes on the lower layer.
