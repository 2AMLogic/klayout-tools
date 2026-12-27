"""Check search-order dependencies of PDK files that stay on the worker."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence

from .sim_include_env import engine_env
from .sim_netlist_includes import (
    _PDK_ROOT_VAR,
    IncludeRelocationError,
    _ClosureWalk,
    _read,
    _Reference,
    _Source,
)


class PdkClosureWalk(_ClosureWalk):
    """The closure as a corner reads it: ``$PDK_ROOT`` in the netlist body
    names ``pdk_root`` (``None``: such an include is left unread)."""

    def __init__(
        self,
        netlist_path: str,
        pdk_root: str | None,
        env: Mapping[str, str] | None = None,
        *,
        skip: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(netlist_path, skip=skip, env=env)
        self.pdk_root = pdk_root

    def _expand_target(self, source: _Source, target: str) -> str:
        root = self.pdk_root
        if root is not None and source.path == self.netlist_path:
            target = _PDK_ROOT_VAR.sub(lambda _: root, target)
        return super()._expand_target(source, target)


class _PdkSearchCheck(PdkClosureWalk):
    def __init__(
        self, netlist_path: str, roots: tuple[str, ...], pdk_root: str
    ) -> None:
        # A file below the netlist names a PDK file by ``$PDK_ROOT`` too
        # (issue #10629): followed with the corner's root, as the gate follows it.
        super().__init__(
            netlist_path, pdk_root, engine_env(pdk_root), skip=self._under_pdk
        )
        self.roots = roots

    def _under_pdk(self, path: str) -> bool:
        absolute = os.path.abspath(path)
        return any(os.path.commonpath((absolute, root)) == root for root in self.roots)

    def _leaves(self, source: _Source, ref: _Reference) -> bool:
        super()._leaves(source, ref)
        return False  # read the worker's files too: their includes are checked

    def _reference(
        self, source: _Source, index: int, card_index: int, span: tuple[int, int]
    ) -> _Reference | None:
        ref = super()._reference(source, index, card_index, span)
        if (
            ref is not None
            and ref.relative
            and source.path in self.search.left
            and self._under_pdk(source.path)
            and not self._under_pdk(ref.hit)
            and os.path.isfile(ref.hit)
        ):
            raise IncludeRelocationError(
                f"PDK file '{source.path}' line {card_index + 1}: relative target "
                f"{ref.target!r} resolves to design file '{ref.hit}' in ngspice's "
                "search order. Relocating the netlist would change this "
                "dependency in the worker-owned PDK file. Use an unambiguous "
                "PDK dependency or run locally without instance selection."
            )
        return ref


def check_pdk_include_search(
    netlist_path: str, roots: Sequence[str], client_root: str | None
) -> None:
    """Walk readable PDK files in engine order and refuse design dependencies.

    PDK files stay on the executing host, so their references cannot be
    rewritten. Without a readable local PDK, resolution remains the worker's.
    """
    owned = (*roots, *([client_root] if client_root else []))
    if not any(os.path.isdir(root) for root in owned):
        return
    walk = _PdkSearchCheck(netlist_path, owned, owned[0])
    try:
        text = _read(netlist_path)
    except OSError:
        return  # The caller reports an unreadable top-level netlist.
    walk.resolve_libs(walk.read(netlist_path, text, strict=False), strict=False)
