- docs: Correct the list of inputs that reach a `post_route_sdf` file (#11545).
  The post-route session applies the `constraints` input transitions, driving
  cells and output loads when the request gives them, and they change SDF
  values.
