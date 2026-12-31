- **`klt synthesize` `arithmetic` accepts RTL that instantiates a library
  cell by name** (#12332): the adder-width probe now reads the request's
  cell library, so `hierarchy -check` no longer rejects the instance.
