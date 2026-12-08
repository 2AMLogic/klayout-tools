"""Opt-in ``portable_paths`` rewrite for ``klt lvs`` reports (issue #3798).

``request.portable_paths: true`` swaps every absolute host-path string in
the *returned* report -- ``provenance.pin_order_sources[].path``,
``environment.extracted_netlist``, ``environment.netgen_binary``, paths
embedded in messages -- for the committable form
:mod:`klayout_tools.place_and_route_portable` defines, through the one
walker ``klt drc`` and ``klt place-and-route`` use too; the compare itself
runs on the real paths, and the default report is unchanged.

Which repository a value is measured against is the request's *checkout*
(issue #9514), as it is for the ``{path, scope}`` fields #9457 fixed: the
walk is given the run's artifacts directory, which switches it from the
nearest ``.git`` to the checkout, where git decides each path (#9460). For
a ``.git``-less copy of a checkout staged under an unrelated repository (a
sandbox at ``<repo>/loom-nt/<id>/<run>/baseline/``) every path is
``external`` instead of carrying that repository's sandbox prefix under
``scope: "repo"``; an input git ignores in an ordinary checkout is too.
The one on-disk artifact, the kept extracted netlist under ``.klt/lvs/``,
is an output and follows the request's directory, so it keeps its handle
in an ordinary checkout whatever git says about ``.klt/``.

Both the writer of that artifact and the two walks -- a run's own and
``--check --rerun``'s -- name its directory through
:func:`lvs_artifacts_dir`, so the walk always judges the artifact an
output. The rerun anchors on the committed report's directory, not the
original request's.
"""

from __future__ import annotations

import os
from typing import Any

from .place_and_route_portable import portable_response


def lvs_artifacts_dir(request_dir: str) -> str:
    """The directory ``options.keep_extracted`` writes the extracted netlist
    under: ``<request_dir>/.klt/lvs/``."""
    return os.path.join(request_dir, ".klt", "lvs")


def portable_lvs_response(
    response: Any, *, request_dir: str, pdk_root: str | None = None
) -> Any:
    """The walk over a ``klt lvs`` report, given the run's artifacts
    directory under ``request_dir`` (issue #9514)."""
    return portable_response(
        response,
        request_dir=request_dir,
        pdk_root=pdk_root,
        output_dir=lvs_artifacts_dir(request_dir),
    )
