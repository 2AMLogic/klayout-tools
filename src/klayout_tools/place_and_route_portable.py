"""Opt-in committable-evidence rewriting for ``klt place-and-route`` responses
(issue #3820).

The default response echoes absolute host paths (``def_path``, ``gds_path``,
``verilog_path``, ``layer_map.path``, per-stage and power-audit ``def_path``,
...) because they double as functional hand-offs (``klt extract --def-pins``,
``klt signoff``). A request carrying ``portable_paths: true`` swaps every such
string for a machine-independent form *at the point the response is returned*;
the flow itself keeps working on the real paths.

- inside the repo      -> ``{"path": "<repo-relative>", "scope": "repo"}``
- inside the PDK root  -> ``"$PDK_ROOT/<relative>"`` (the token
  :mod:`klayout_tools.synthesize` already uses)
- anywhere else        -> ``{"path": null, "scope": "external"}``

The walk is by value (any string that is an absolute path), not by a field
list, so a path-bearing field added later is covered without touching this
module. The exception is ``antenna_violations`` (issue #11119) and ``--eco``'s
violating-net lists (issue #11829): they hold only design-object names, and a
hierarchical name such as ``g[0]/u/x`` would otherwise be rewritten as if it
embedded a host path. Which repository a value is measured against is
:func:`portable_response`'s ``output_dir`` argument to say (issue #9510).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from .env_provenance import (
    absolute_paths_in,
    find_checkout_root,
    find_repo_root,
    repo_relative_path,
)
from .env_provenance_repo import output_root
from .pdk_root_token import PDK_ROOT_TOKEN, path_under_root

#: Response keys whose values are design-object names, never host paths.
_NAME_ONLY_KEYS = frozenset(
    {
        "antenna_violations",
        # `--eco`'s before/after split of the violating nets (issue #11829).
        "new_violating_nets",
        "fixed_violating_nets",
        "persisting_violating_nets",
    }
)

#: The ``repo_root`` for one absolute path. A by-value walk cannot tell an
#: input from an output by its field, so the root is chosen per value.
RootOf = Callable[[str], Any]


def _portable_value(value: str, *, root_of: RootOf, pdk_root: str | None) -> Any:
    if pdk_root is not None:
        relative = path_under_root(value, pdk_root)
        if relative is not None:
            return PDK_ROOT_TOKEN if relative == "." else f"{PDK_ROOT_TOKEN}/{relative}"
    return repo_relative_path(value, repo_root=root_of(value))


def _portable_text(text: str, *, root_of: RootOf, pdk_root: str | None) -> str:
    """``text`` (a message, not a bare path) with each embedded absolute path
    replaced by its string form: ``$PDK_ROOT/...``, a repo-relative path, or
    ``<external>``."""
    for found in sorted(set(absolute_paths_in(text, ())), key=len, reverse=True):
        value = _portable_value(found, root_of=root_of, pdk_root=pdk_root)
        if isinstance(value, dict):
            value = value["path"] if value["path"] is not None else "<external>"
        text = text.replace(found, value)
    return text


def _under(value: str, directory: str) -> bool:
    """Whether the absolute path ``value`` names ``directory`` or something
    below it, both ``realpath`` resolved as the normalizer resolves them."""
    resolved = os.path.realpath(value)
    return resolved == directory or resolved.startswith(
        directory.rstrip(os.sep) + os.sep
    )


def portable_response(
    response: Any,
    *,
    request_dir: str,
    pdk_root: str | None = None,
    output_dir: str | None = None,
) -> Any:
    """``response`` with every absolute-path string replaced per the module
    docstring. Returns a new structure; the input is not mutated.

    ``output_dir`` names the run's artifacts directory and makes the
    request's *checkout* the repository (issue #9510): git decides every
    other path (#9460), so a request run from a copy of a checkout staged
    under an unrelated repository is wholly ``external`` instead of carrying
    that repository's sandbox prefix -- while a path under ``output_dir`` is
    an output and follows the request's directory, so an ignored ``.klt/``
    keeps its handle in an ordinary checkout. A caller that names no
    artifacts directory keeps the nearest-``.git`` root.
    """
    nearest = find_repo_root(request_dir)
    artifacts = None if output_dir is None else os.path.realpath(output_dir)
    checkout = None if artifacts is None else find_checkout_root(request_dir)
    out_root = output_root(checkout)

    def root_of(value: str) -> Any:
        if artifacts is None:
            return nearest
        return out_root if _under(value, artifacts) else checkout

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: item if key in _NAME_ONLY_KEYS else walk(item)
                for key, item in node.items()
            }
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str) and os.path.isabs(node):
            return _portable_value(node, root_of=root_of, pdk_root=pdk_root)
        if isinstance(node, str) and "/" in node:
            return _portable_text(node, root_of=root_of, pdk_root=pdk_root)
        return node

    return walk(response)


def finish_response(
    response: dict[str, Any],
    *,
    portable: bool,
    request_dir: str,
    pdk_root: str | None = None,
    output_dir: str | None = None,
) -> dict[str, Any]:
    """Apply the opt-in ``portable_paths`` rewrite; a no-op when not requested.

    The one exit every ``klt place-and-route`` report shape goes through --
    the single run, the ``pdk.rebuild_corners`` aggregate, the
    ``utilization_search`` report and ``--rerun`` -- so ``portable_response``
    is called under the same arguments everywhere. Moved here from
    ``place_and_route.py`` (issue #11291, that file's size ratchet) and still
    importable as ``klayout_tools.place_and_route._finish_response``.
    """
    if portable:
        return portable_response(
            response, request_dir=request_dir, pdk_root=pdk_root, output_dir=output_dir
        )
    return response
