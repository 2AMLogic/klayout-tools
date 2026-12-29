"""The ``klt equiv`` request behind ``klt synthesize --verify-equivalence``,
and the declared modules it carries (issue #9652).

The synthesis script loads two kinds of declaration before ``hierarchy`` that
the equivalence gate used to omit, so a design needing either one synthesized
fine and then failed to *elaborate* in the gate (``Module ... is not part of
the design``) instead of getting a verdict:

- a **library cell instantiated by name** in the RTL (issue #4205), resolved
  there by ``read_liberty -lib``;
- a **hard macro** declared by ``macros[]`` (issues #2635/#5612), resolved by
  ``read_verilog -lib`` / ``read_liberty -lib`` of its blackbox declaration.

:func:`equiv_declarations` maps them onto the ``klt equiv`` side fields that
carry them (``liberty_fallback``, ``blackbox_verilog``, ``blackbox_liberty`` --
see :func:`klayout_tools.equiv_report._resolve_side`). Both return only the
fields a request actually needs, so a design with neither produces the same
equivalence request as before.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from .synthesize_abc import fsm_encoding_artifact
from .synthesize_driving_cell import liberty_cell_names

_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def rtl_mentions_library_cell(
    sources: Iterable[str], cell_names: frozenset[str]
) -> bool:
    """Whether any of the RTL ``sources`` names a cell of the library as an
    identifier (comments ignored).

    A text scan, not an elaboration: it is exactly right for the instantiation
    shape this exists for, and a false positive (the name in a string, say) is
    harmless -- the fallback liberty only supplies modules the RTL leaves
    undefined. A cell instantiated only from an ``include``d file is not seen;
    that design keeps the pre-#9652 behaviour. An unreadable source is skipped
    (the synthesis run read it already).
    """
    for source in sources:
        try:
            with open(source, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        identifiers = _IDENTIFIER_RE.findall(_COMMENT_RE.sub(" ", text))
        if not cell_names.isdisjoint(identifiers):
            return True
    return False


def equiv_declarations(
    *,
    sources: Sequence[str],
    liberty_path: str,
    macro_inputs: Iterable[dict[str, str]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The extra ``klt equiv`` side fields for ``(gold, gate)``.

    ``gold`` gets ``liberty_fallback`` (the request's resolved cell library)
    only when the RTL names one of its cells; with no stub for it the cell
    would otherwise be an undefined module. Every declared macro goes on
    **both** sides -- the RTL and the synthesized netlist each instantiate it,
    and the two must see the same opaque module -- as ``blackbox_liberty`` for
    a macro liberty and ``blackbox_verilog`` for a blackbox declaration
    (caller-supplied, or the stub generated from the macro's LEF). Empty dicts
    when neither applies. An empty ``liberty_path`` (the generic target, issue
    #12001) declares no library cells.
    """
    gold: dict[str, Any] = {}
    cell_names = liberty_cell_names(liberty_path) if liberty_path else None
    if cell_names and rtl_mentions_library_cell(sources, cell_names):
        gold["liberty_fallback"] = liberty_path
    declared: dict[str, list[str]] = {}
    for macro_input in macro_inputs:
        key = (
            "blackbox_liberty"
            if macro_input["source"] == "liberty"
            else "blackbox_verilog"
        )
        declared.setdefault(key, []).append(macro_input["path"])
    gold.update({key: list(paths) for key, paths in declared.items()})
    return gold, {key: list(paths) for key, paths in declared.items()}


def build_equiv_request(
    *,
    sources: Sequence[str],
    hdl_toplevel: str,
    netlist_path: str,
    liberty_path: str,
    engine: str | None,
    parameters: dict[str, int | str] | None,
    defines: dict[str, str | None] | None,
    macro_inputs: Iterable[dict[str, str]],
) -> dict[str, Any]:
    """The ``klt equiv`` request the gate runs: ``gold`` is the RTL ``sources``
    this synthesis run read, ``gate`` the netlist it produced with its
    ``liberty`` attached so the standard-cell instances resolve as real logic
    rather than an undefined blackbox (see
    :func:`klayout_tools.equiv_report._resolve_side`), plus whatever
    :func:`equiv_declarations` adds -- nothing, for a design with no library
    cell named in its RTL and no macro, so that request is unchanged.

    Under the ``"yosys-sequential"`` engine the request also names, as its
    own ``fsm_encoding`` field, the encoding map ``synth -encfile`` wrote
    beside ``netlist_path`` when it wrote one (issue #10176): the recoding of
    every state machine Yosys detected, which that engine needs to pair the
    netlist's state registers with the RTL's. Without a map -- no state
    machine was recoded -- or under the combinational engine, which rejects
    any design with a register anyway, the field is left out and the request
    is byte-identical to before this issue."""
    gold: dict[str, Any] = {"sources": list(sources), "top": hdl_toplevel}
    gate: dict[str, Any] = {"sources": [netlist_path], "top": hdl_toplevel}
    if liberty_path:
        # A generic netlist (issue #12001) is self-contained Verilog.
        gate["liberty"] = liberty_path
    request: dict[str, Any] = {"gold": gold, "gate": gate}
    if engine is not None:
        request["engine"] = engine
    if engine == "yosys-sequential":
        fsm_encoding = fsm_encoding_artifact(
            netlist_path, hdl_toplevel, repo_root=None
        )[1]
        if fsm_encoding is not None:
            request["fsm_encoding"] = fsm_encoding
    if parameters:
        # Issue #3466: the gold RTL must be elaborated like the synthesis was.
        gold["parameters"] = dict(parameters)
    if defines:
        # Issue #4196: ... and preprocessed with the same defines.
        gold["defines"] = dict(defines)
    gold_extra, gate_extra = equiv_declarations(
        sources=sources, liberty_path=liberty_path, macro_inputs=macro_inputs
    )
    gold.update(gold_extra)
    gate.update(gate_extra)
    return request
