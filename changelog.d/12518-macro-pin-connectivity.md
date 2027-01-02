- **Place-and-route checks hard-macro signal pins without usable GDS labels**
  (#12518). The audit uses placed LEF ports to locate metal in the final
  stream. A disconnected unlabeled pad now fails the route.
