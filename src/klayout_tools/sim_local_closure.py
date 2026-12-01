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

from . import sim_staging as _ss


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
