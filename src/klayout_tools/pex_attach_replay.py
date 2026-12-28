"""Keep a submitted extraction intact across ``klt pex --attach`` (issue #11175).

``--attach`` extracts again and then checks that the result is the netlist the
jobs were submitted for. A per-net time budget would make that depend on the
host's speed, so the submit manifest records which nets ran out of time and
every later extraction for that manifest repeats those choices. The netlists
already on disk are put back if the run fails before the manifest is verified.
"""

from __future__ import annotations

import contextlib
import functools
import os
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any

from .extract_graph_budget import budget_decisions
from .extract_netlist_target import default_output_path
from .extract_resistance_graph_caps import NET_SECONDS_KEY

#: Manifest key: the nets the submit run's time budget skipped, as
#: ``[top, cluster id]`` pairs. Present only when a budget was set.
SKIPS_KEY = "graph_time_budget_skips"

_originals: ContextVar[dict[str, bytes] | None] = ContextVar(
    "klt_pex_attach_originals", default=None
)


def keeps_submitted_netlist(run: Callable[..., Any]) -> Callable[..., Any]:
    """Decorate ``run_pex``: restore what :func:`replayed_extraction` set
    aside when the run fails before :func:`netlist_verified`."""

    @functools.wraps(run)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        originals: dict[str, bytes] = {}
        token = _originals.set(originals)
        try:
            return run(*args, **kwargs)
        except BaseException:
            for path, data in originals.items():
                with contextlib.suppress(OSError), open(path, "wb") as handle:
                    handle.write(data)
            raise
        finally:
            _originals.reset(token)

    return wrapper


def _set_aside(netlist_path: str) -> None:
    """Remember the netlists this run is about to write over."""
    originals = _originals.get()
    if originals is None:
        return
    stem, ext = os.path.splitext(os.path.abspath(netlist_path))
    for path in (f"{stem}{ext}", f"{stem}.device-only{ext}"):
        with contextlib.suppress(OSError), open(path, "rb") as handle:
            originals[path] = handle.read()


def netlist_verified() -> None:
    """The extraction matches the manifest: keep what was written."""
    originals = _originals.get()
    if originals is not None:
        originals.clear()


def replayed_extraction(
    extract: Callable[..., Any],
    layout_path: str,
    *args: Any,
    manifest: Mapping[str, Any],
    attaching: bool,
    **kwargs: Any,
) -> tuple[Any, list[list[Any]] | None]:
    """Run ``extract`` with ``manifest``'s recorded time-budget choices and
    return its result with the choices to record, ``None`` without a budget."""
    if attaching:
        _set_aside(kwargs["output"] or default_output_path(layout_path))
    with budget_decisions(manifest.get(SKIPS_KEY)) as decisions:
        result = extract(layout_path, *args, **kwargs)
    caps = kwargs["options"].resistance_graph_caps or {}
    if caps.get(NET_SECONDS_KEY) is None:
        return result, None
    return result, [list(key) for key in sorted(decisions.skipped)]
