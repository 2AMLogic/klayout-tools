- **`klt place-and-route` accepts `request.library.extract_deck`** (#11834), so a
  custom standard-cell library on a supported process can use `post_route_spef`
  and `post_route_sdf`, and gets the routed pin-connectivity audit. The name must
  be a registered parasitics deck of the resolved PDK's process family, and for a
  built-in library it must be that library's own deck.
