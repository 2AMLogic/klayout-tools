"""The run's output directory from creation until the pre-flights complete.

Split out of ``place_and_route.py`` (issue #9424) as a self-contained leaf.
:func:`klayout_tools.macro_lef_binding.bind_macro_lefs` materializes a
derived LEF in the output directory ahead of the joint floorplan/PDN
pre-flight, because that pre-flight sizes a ``utilization`` floorplan from
the bound masters. A request the pre-flight then rejects would leave the
file behind, and ``_own_stage_root`` -- reading a populated ``outputs.dir``
as retained evidence -- refuses the retry with "prior evidence is retained"
instead of the request's real error. :func:`preflight_output_dir` owns that
window: it creates the directory, and a raise inside it removes what the run
added, never a file that was there before, so ``--rerun``/``--resume``
evidence and a caller's own files survive.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from collections.abc import Iterator

from .place_and_route_base import PlaceAndRouteError


@contextlib.contextmanager
def preflight_output_dir(output_dir: str) -> Iterator[None]:
    """Create ``output_dir`` and, should the body raise, restore its listing.

    The body is everything between the directory's creation and the end of
    the pre-flights (macro-LEF binding and the pre-flight checks); assembling
    the first stage's script runs after it, outside the window. Once a stage
    has written, a failed run keeps its artifacts as it always has.
    """
    try:
        os.makedirs(output_dir, exist_ok=True)
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not create output directory '{output_dir}': {exc}"
        ) from exc
    found = set(os.listdir(output_dir))
    try:
        yield
    except BaseException:
        for name in set(os.listdir(output_dir)) - found:
            path = os.path.join(output_dir, name)
            with contextlib.suppress(OSError):
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
        raise
