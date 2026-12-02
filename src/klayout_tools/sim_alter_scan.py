"""One alter-validation call's reading of its netlist (issue #8618).

``analysis_steps[].alter`` and ``analysis.passes[].alter`` are checked before
dispatch against the same netlist for four things: a DC target declared with an
explicit transient waveform, a DC target that only names a ``.param``, an AC
target that names no element, and -- behind the last two -- the
``.include``/``.lib`` closure that decides whether an element is really absent.
Each check used to reopen the root file and re-walk the closure on its own.

:class:`AlterNetlistScan` reads the root once and computes each scan (and the
closure) at most once, lazily, so a call whose root already settles the question
never opens an include. It is built per validator call and never cached across
requests: an edited netlist is always read afresh. The shortcuts, the
unresolved-include deferral and the diagnostics are exactly the ones the
separate reads had.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim import _NetlistDeclarations


class AlterNetlistScan:
    """The root netlist text and what the alter checks derive from it.

    A root that cannot be read as UTF-8 gives no verdict from any check: no
    waveform is known, no ``.param`` is reported and no AC source is rejected.
    The scans live in :mod:`klayout_tools.sim`, which imports the validators
    that use this class at load time, so they are imported on first use."""

    def __init__(self, netlist_path: str) -> None:
        self.netlist_path = netlist_path
        try:
            with open(netlist_path, encoding="utf-8") as handle:
                self._text: str | None = handle.read()
        except (OSError, UnicodeDecodeError):
            self._text = None

    @functools.cached_property
    def waveforms(self) -> dict[str, str]:
        """Lower-cased top-level source name -> its explicit waveform keyword
        (``sim._top_level_waveform_sources``)."""
        from .sim import _top_level_waveform_sources

        return {} if self._text is None else _top_level_waveform_sources(self._text)

    @functools.cached_property
    def _declarations(self) -> _NetlistDeclarations | None:
        from .sim import _netlist_declarations

        return None if self._text is None else _netlist_declarations(self._text)

    @functools.cached_property
    def _included(self) -> set[str] | None:
        """Element names the include closure declares, or ``None`` when any
        reference cannot be resolved and read (an unresolved declaration is
        never assumed absent). Walked once per scan."""
        from .sim import _included_elements

        decl = self._declarations
        if decl is None:
            return None
        return _included_elements(self.netlist_path, decl.includes)

    def param_only_targets(self, targets: list[str]) -> dict[str, list[str]]:
        """The ``alter`` targets that name a top-level ``.param`` and no
        element (#2867), each mapped to the top-level voltage sources whose
        value references that parameter (a hint for the error message).

        ngspice evaluates ``.param`` expressions when it parses the deck, and
        ``alter <param>=<value>`` addresses no device: ngspice logs ``no such
        device or model name`` and simulates the nominal value, so a sweep over
        such a key reports N identical ``pass`` corners. A target is only
        reported when the lexical scan is conclusive: a name declared as an
        element anywhere the scan can see is not a ``.param``-only name, and
        when an ``.include``/``.lib`` reference cannot be resolved nothing is
        reported. Hierarchical names never match (a ``.param`` name has no
        dot). The include closure is only walked when a target names a
        ``.param`` the root does not also declare as an element."""
        from .sim import _classify_declared_targets

        decl = self._declarations
        if decl is None:
            return {}
        if (decl.params - decl.elements).isdisjoint(t.strip().lower() for t in targets):
            return {}
        return _classify_declared_targets(decl, self._included, targets)[0]

    def check_ac_targets_exist(self, targets: list[tuple[str, str]]) -> None:
        """Reject a missing AC source only when the whole include tree was
        readable. Each pair gives the source name and its request location for
        diagnostics."""
        if not targets:
            return
        decl = self._declarations
        included = self._included
        if decl is None or included is None:
            return
        known = decl.elements | included
        for source, location in targets:
            if source.strip().lower() not in known:
                raise SimError(
                    f"{location} names no element in "
                    "the netlist -- ngspice would ignore it and solve at the "
                    "nominal AC magnitude"
                )
