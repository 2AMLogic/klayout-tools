"""The ``.include`` closure a *local* run reads, for the resume key (issue #8395).

:func:`sim_staging.stage_netlist` resolves the closure for an off-host job,
so it also refuses what an off-host job cannot ship: more than
:data:`~klayout_tools.sim_staging.MAX_STAGED_INCLUDES` files or
:data:`~klayout_tools.sim_staging.MAX_STAGED_BYTES` bytes, an absolute
``.lib`` outside ``$PDK_ROOT``, a non-UTF-8 file whose directives would need
rewriting. A local run is unaffected by any of them, and letting one end the
walk would blank out the hashing of the whole ``.include`` chain (a nested
edit would then resume stale results). This walker follows the same
resolution order with those refusals removed. For local runs, it follows
body environment includes inline, in the original search context. Only a
target that is genuinely unreadable raises
:class:`~klayout_tools.sim_staging.IncludeStagingError`.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from . import sim_netlist_includes as _ni
from . import sim_staging as _ss


class _LocalIdentityStager(_ss._Stager):
    """:class:`~klayout_tools.sim_staging._Stager` minus the off-host-only
    refusals. Its staged ``content`` is never shipped."""

    resolve_host = False
    local_libraries = True
    netlist_path = ""
    pdk_root: str | None = None
    data_caps = False  # sim_staging_data: a local run uploads nothing

    def _client_pdk_root_form(self, target: str, *, origin: str) -> str | None:
        if self.resolve_host:
            return None
        return super()._client_pdk_root_form(target, origin=origin)

    def _resolve(self, target: str, *, origin: str) -> str | None:
        if not self.resolve_host:
            return super()._resolve(target, origin=origin)
        if "$" in target:
            if origin != self.netlist_path:
                raise _ss.IncludeStagingError(
                    f"nested host-resolved include {target!r} in '{origin}'"
                )
            target = _expand_host_target(target, self.pdk_root)
        return self.search.resolve(target, origin)

    def stage(
        self,
        local_path: str,
        *,
        mode: str = _ss._MODE_NETLIST,
        field: str = "netlist",
        where: str,
        depth: int = 0,
    ) -> str:
        key = (os.path.realpath(local_path), mode)
        existing = self.name_by_key.get(key)
        if existing is not None:
            return existing
        name = self._allocate_name(local_path)
        self.name_by_key[key] = name
        self.pending.append(_ss._Pending(local_path, name, mode, field, depth))
        return name

    @staticmethod
    def _require_decodable(*args: Any, **kwargs: Any) -> None:
        return None


def local_closure(
    netlist_path: str,
    *,
    roots: Sequence[str] = (),
    resolve_host: bool = False,
    pdk_root: str | None = None,
) -> _ss.StagedNetlist:
    """``netlist_path``'s closure with local semantics (see the module doc).
    Resolve body environment targets inline for a local execution; off-host
    identities retain the worker-resolved directives for the resume nonce.
    ``pdk_root`` is the run's PDK-root pin: the deck writer expands
    ``$PDK_ROOT`` with it and the engine inherits it as ``$PDK_ROOT``, so a
    local walk reads the same tree and not whichever one the environment
    names (issue #10556)."""
    stager = _LocalIdentityStager(reserved_names=("netlist.cir",), roots=tuple(roots))
    stager.netlist_path = netlist_path
    stager.resolve_host = resolve_host
    stager.pdk_root = pdk_root
    return _ss._stage_netlist_with(stager, netlist_path, "netlist.cir")


def _expand_host_target(target: str, pdk_root: str | None = None) -> str:
    """Path the local runner reads for a host-resolved ``target``:
    the deck writer's own expansion
    (:func:`sim_netlist_includes._expand_include_line`), with ``pdk_root`` as
    its pinned PDK root (``None`` reads ``$PDK_ROOT`` from the environment).
    The resume key and the report's ``runner_sha256`` both pass the run's
    pin, so each names the file the engine is handed. Raises
    :class:`~klayout_tools.sim_staging.IncludeStagingError` when a variable is unset."""
    rewritten, diagnostic = _ni._expand_include_line(
        f'.include "{target}"', 1, "", pdk_root
    )
    if diagnostic is not None:
        raise _ss.IncludeStagingError(diagnostic["message"])
    match = _ni._NETLIST_INCLUDE_RE.match(rewritten) if rewritten else None
    return _ni._split_include_target(match)[1] if match else target
