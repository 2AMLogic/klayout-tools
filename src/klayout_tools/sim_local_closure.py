"""The ``.include`` closure a *local* run reads, for the resume key (issue #8395).

:func:`sim_staging.stage_netlist` resolves the closure for an off-host job,
so it also refuses what an off-host job cannot ship: more than
:data:`~klayout_tools.sim_staging.MAX_STAGED_INCLUDES` files or
:data:`~klayout_tools.sim_staging.MAX_STAGED_BYTES` bytes, an absolute
``.lib`` outside ``$PDK_ROOT``, a non-UTF-8 file whose directives would need
rewriting. A local run is unaffected by any of them, and letting one end the
walk would blank out the hashing of the whole ``.include`` chain (a nested
edit would then resume stale results). This walker follows the same
resolution order and host-resolved rules with those refusals removed; only a
target that is genuinely unreadable raises
:class:`~klayout_tools.sim_staging.IncludeStagingError`.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from . import sim_netlist_includes as _ni
from . import sim_staging as _ss
from ._provenance import sha256_file_required


class _LocalIdentityStager(_ss._Stager):
    """:class:`~klayout_tools.sim_staging._Stager` minus the off-host-only
    refusals. Its staged ``content`` is never shipped."""

    def stage(
        self,
        local_path: str,
        *,
        mode: str = _ss._MODE_NETLIST,
        field: str = "netlist",
        where: str,
    ) -> str:
        key = (os.path.realpath(local_path), mode)
        existing = self.name_by_key.get(key)
        if existing is not None:
            return existing
        name = self._allocate_name(local_path)
        self.name_by_key[key] = name
        self.pending.append(_ss._Pending(local_path, name, mode, field))
        return name

    def _rewrite_netlist_lib(self, *args: Any, **kwargs: Any) -> str | None:
        return None  # `.lib` contents are out of scope for the resume key

    @staticmethod
    def _require_decodable(*args: Any, **kwargs: Any) -> None:
        return None


def local_closure(netlist_path: str, *, roots: Sequence[str] = ()) -> _ss.StagedNetlist:
    """``netlist_path``'s closure with local semantics (see the module doc)."""
    stager = _LocalIdentityStager(reserved_names=("netlist.cir",), roots=tuple(roots))
    return _ss._stage_netlist_with(stager, netlist_path, "netlist.cir")


def _expand_host_target(target: str, pdk_root: str | None = None) -> str:
    """Absolute path the local runner reads for a host-resolved ``target``:
    the deck writer's own expansion
    (:func:`sim_netlist_includes._expand_include_line`), with ``pdk_root`` as
    its pinned PDK root (``None`` reads ``$PDK_ROOT`` from the environment).
    The resume key and the report's ``runner_sha256`` both pass the run's
    pin, so each names the file the engine is handed. Raises
    :class:`~klayout_tools.sim_staging.IncludeStagingError` when a variable is
    unset or the result is not an absolute path."""
    rewritten, diagnostic = _ni._expand_include_line(
        f'.include "{target}"', 1, "", pdk_root
    )
    if diagnostic is not None:
        raise _ss.IncludeStagingError(diagnostic["message"])
    match = _ni._NETLIST_INCLUDE_RE.match(rewritten) if rewritten else None
    expanded = _ni._split_include_target(match)[1] if match else target
    if not os.path.isabs(expanded):
        raise _ss.IncludeStagingError(
            f"host-resolved include {target!r} does not expand to an absolute path"
        )
    return expanded


def _digest(path: str) -> str:
    """SHA-256 of ``path``; a file that vanished between the include walk and
    this read raises :class:`~klayout_tools.sim_staging.IncludeStagingError`
    so the closure is keyed unresolved, never ``{"sha256": null}``."""
    try:
        return sha256_file_required(path)
    except FileNotFoundError:
        raise _ss.IncludeStagingError(
            f"include '{path}' disappeared before it could be hashed"
        ) from None


def host_resolved_key(
    targets: Sequence[str], *, roots: Sequence[str] = (), pdk_root: str | None = None
) -> list[dict[str, str]]:
    """``{"sha256"}`` for every file a *local* run reads through the
    host-resolved ``targets`` (expanded as the deck writer does), each file's
    own include closure and any host-resolved targets that closure names,
    transitively. ``pdk_root`` is the run's PDK-root pin: the deck writer
    expands ``$PDK_ROOT`` with it and the engine inherits it as
    ``$PDK_ROOT``, so the key must read the same tree and not whichever one
    the environment names (issue #10556). A target that is missing,
    unreadable or does not expand raises
    :class:`~klayout_tools.sim_staging.IncludeStagingError`."""
    key: list[dict[str, str]] = []
    seen: set[str] = set()
    pending = list(targets)
    while pending:
        path = _expand_host_target(pending.pop(0), pdk_root)
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        if not os.path.isfile(path):
            raise _ss.IncludeStagingError(
                f"host-resolved include '{path}' is not a readable file on this host"
            )
        staged = local_closure(path, roots=roots)
        key.append({"sha256": _digest(path)})
        key += [
            {"sha256": _digest(item.source_path or item.local_path or "")}
            for item in staged.includes
        ]
        pending += [target for target, _ in staged.host_resolved_detail]
    return key
