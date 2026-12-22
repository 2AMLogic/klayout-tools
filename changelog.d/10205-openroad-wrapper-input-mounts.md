- **The installed OpenROAD Docker wrapper mounts individual request inputs
  outside the working directory read-only** (issue #10205). A request in
  `work/route` can use a macro LEF or Liberty in `work/views` from either
  directory. `klt sta` can also use a sibling SPEF. Each launch lists the
  absolute file paths its Tcl reads in `KLT_OPENROAD_INPUT_FILES`, including
  the paths reached through symlinks. An input directly under the home
  directory adds only that file. Files under existing mounts keep their
  access mode. The mount list stays in the launch environment so STA reports
  keep artifact URIs as input identities. Regenerate the wrapper with
  `scripts/install-openroad-docker.sh`, or run an older wrapper from a
  common ancestor of the request and inputs. See the Docker recipe in
  `docs/cli/place-and-route.md`.
