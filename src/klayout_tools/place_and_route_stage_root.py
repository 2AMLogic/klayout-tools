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
from typing import Any

from . import output_lock
from .place_and_route_base import PlaceAndRouteError


def _stage_root(request_dir: str, request: dict[str, Any]) -> str:
    """The directory every artifact of this request is written under: the
    request's ``outputs.dir`` (relative to the request file's directory
    unless absolute) or, by default, ``.klt/place-and-route/`` (#4231).

    Moved here from ``place_and_route.py`` (issue #10883, that file's size
    ceiling) and still importable from ``klayout_tools.place_and_route``.
    """
    out_dir = request.get("outputs", {}).get("dir")
    if out_dir is None:
        return os.path.join(request_dir, ".klt", "place-and-route")
    return os.path.normpath(os.path.join(request_dir, out_dir))


def _own_stage_root(
    ownership: contextlib.ExitStack,
    request_path: str,
    request: dict[str, Any],
    *,
    reuse_outputs_dir: bool = False,
) -> None:
    """Own the stage root (#2770): ``.klt/place-and-route/`` or the request's
    ``outputs.dir`` (#4231).

    A fresh run must not write into a populated ``outputs.dir`` (prior
    evidence is retained); ``reuse_outputs_dir`` (``--rerun``) lifts that,
    since a re-run deliberately overwrites the artifacts of its own report.

    Moved here from ``place_and_route.py`` (issue #11290, that file's size
    ceiling) and still importable from ``klayout_tools.place_and_route``.
    """
    stage_root = _stage_root(os.path.dirname(os.path.abspath(request_path)), request)
    if (
        "dir" in request.get("outputs", {})
        and not reuse_outputs_dir
        and os.path.lexists(stage_root)
        and (not os.path.isdir(stage_root) or os.listdir(stage_root))
    ):
        raise PlaceAndRouteError(
            f"could not claim outputs.dir '{stage_root}': it must not exist or "
            "be an empty directory (prior evidence is retained)"
        )
    ownership.enter_context(output_lock.hold_output_dir(stage_root))


def route_guides_path(output_dir: str, hdl_toplevel: str) -> str:
    """The ``"route"`` stage's as-built global-route guide file (issue
    #11364). A DEF carries no guides, so this is the file ``klt
    place-and-route --eco`` reads back with a routed DEF."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route.guide")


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
