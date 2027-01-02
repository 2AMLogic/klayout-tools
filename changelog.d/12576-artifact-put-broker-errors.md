- **`klt artifact put` identifies the file when a broker request fails**
  (#12576). The message includes the entry name and full SHA-256. JSON
  errors also include `name`, `path` and `sha256` alongside the broker details,
  including when the client requests a fresh URL after a store `403`.
