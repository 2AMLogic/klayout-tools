"""``request.fsm_encoding`` in the register-transition check of the
``"yosys-sequential"`` engine (issue #12355).

A flat standard-cell netlist with a re-encoded state machine and generated
names cannot be paired by name, and ``request.register_map`` alone cannot
describe a state register that is wider than gold's. When a request gives
both fields, :class:`Recoder` rewrites the *gold* module of the check's
analysis export: each state register the map lists becomes a register holding
the map's gate code, one flip-flop per code bit, named ``<signal>[<bit>]``:

- gold's logic reads the old state bits *decoded* from the new flip-flops;
- a new flip-flop's next value is the code of gold's next state, and ``x``
  when the map does not list that state.

The new flip-flops are ordinary ones, paired with the gate's by their names
or as ``request.register_map`` states, and compared like any other pair. The
comparison circuit then needs two more conditions (:meth:`Recoder.restrict`):
the shared state is one that exactly one row of the map decodes (a zero-hot or
two-hot value stands for no gold state, so nothing is claimed about it), and no
next state is ``x``. Together they make the induction preserve "gate holds a
listed code, gold holds the state it decodes to": the gate's next code equals
the code of gold's next state, which every row has to itself.

The map stays a hint. A wrong one, or a wrong pair, gives a relation that the
induction does not preserve or that the start does not establish. The start is
the reset base case (:mod:`klayout_tools.equiv_fsm_reset`), which pairs by
name; after a proof :meth:`Recoder.finish` writes the analyzed design with
the proof's own correspondence spelled as names, so the start compares exactly
the pairs the induction assumed.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .equiv_errors import EquivError
from .equiv_fsm_design import proof_autoidx
from .equiv_fsm_encoding import FsmEncoding, FsmEncodingInput, yosys_signal_name
from .equiv_transition_map import _init_index
from .equiv_transition_miter import (
    FF_TYPE_RE,
    MODULE,
    Comparison,
    StateBit,
)
from .equiv_transition_outcome import TransitionOutcome
from .equiv_transition_recode import Logic, parse_rows, recode_signal
from .equiv_transition_startup import require_defined

if TYPE_CHECKING:
    from .equiv_seq_stage1 import _SequentialReportContext

#: The analysis export with gold's state registers re-encoded, and the one the
#: reset base case reads, both under the request's ``.klt/equiv/`` directory.
RECODED_JSON = "equiv_seq_transition_recoded.json"
NAMED_JSON = "equiv_seq_transition_named.json"

#: Name prefix of the one-bit wires that spell a proven register pair.
_PAIR = "klt_pair_"

#: A module header and a module-level wire of ``write_rtlil``'s output.
_MODULE_RE = re.compile(r"^module (\S+)$")
_WIRE_RE = re.compile(r"^  wire (?:.* )?(\S+)$")

_Pairs = list[tuple[StateBit, StateBit, str]]


def _load(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _dump(path: str, document: dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)


def _hide_names(module: dict[str, Any], bits: set[int]) -> None:
    """Make every internal net name on ``bits`` private, so ``equiv_make``
    pairs none of them: the flip-flops' own names give way to the proof's
    pairs. The nets keep their attributes (``init``)."""

    netnames: dict[str, Any] = {}
    for name, info in module["netnames"].items():
        if name not in module["ports"] and bits & set(info["bits"]):
            name, info = f"$klt_named${name}", {**info, "hide_name": 1}
        netnames[name] = info
    module["netnames"] = netnames


class Recoder:
    """One check's re-encoding of gold's state registers (see the module
    docstring): :meth:`apply` to the analysis export, :meth:`restrict` the
    comparison circuit, then :meth:`finish` the outcome."""

    def __init__(self, encoding: FsmEncoding, output_dir: str) -> None:
        self.encoding = encoding
        self.output_dir = output_dir
        #: ``{signal: [new flip-flop cell name per code bit]}``
        self.recoded: dict[str, list[str]] = {}
        #: The re-encoded export, once :meth:`apply` wrote one.
        self.recoded_path: str | None = None
        self._assume: Any = None
        self._design_path = ""
        self._autoidx = 0

    def apply(
        self, document: dict[str, Any], stdout: str, design_path: str
    ) -> str | None:
        """Re-encode gold in ``document``, the export at ``design_path``, in
        place; returns why the pair is unsupported, or ``None``. A signal that
        is no register of the flattened gold is left alone, as ``equiv_make``
        leaves it."""

        counter = proof_autoidx(stdout, document)
        if isinstance(counter, str):
            return counter
        self._design_path, self._autoidx = design_path, counter
        try:
            return self._recode(document)
        except (OSError, KeyError, TypeError, ValueError, IndexError) as exc:
            return f"request.fsm_encoding could not be applied ({exc!r})"

    def _recode(self, document: dict[str, Any]) -> str | None:
        module = document["modules"]["gold"]
        logic = Logic(module)
        listed = []
        for _, signal, entries in self.encoding.entries:
            net = module["netnames"].get(signal)
            outputs = {
                cell["connections"]["Q"][0]
                for cell in module["cells"].values()
                if FF_TYPE_RE.match(cell["type"])
            }
            if net is None or not outputs & set(net["bits"]):
                continue
            rows = parse_rows(entries)
            found = (
                rows if isinstance(rows, str) else recode_signal(logic, signal, rows)
            )
            if isinstance(found, str):
                return (
                    f"request.fsm_encoding cannot re-encode state register "
                    f"{signal!r}: {found}"
                )
            self.recoded[signal] = found[0]
            listed.append(found[1])
        if self.recoded:
            self._assume = logic.all_of(listed)
            path = os.path.join(self.output_dir, RECODED_JSON)
            _dump(path, document)
            self.recoded_path = path
        return None

    def restrict(
        self,
        miter: dict[str, Any],
        comparisons: list[Comparison],
        pairs: _Pairs,
    ) -> None:
        """Assert in the comparison circuit that no state bit's next value is
        ``x``, and make every assertion conditional on the shared state being
        one the map lists."""

        if not self.recoded:
            return
        state = {name for names in self.recoded.values() for name in names}
        labels = {
            f"reg.{label}.D"
            for left, _, label in pairs
            if left.representative.cell in state
        }
        defined = [c for c in comparisons if c.label in labels]
        before = len(defined)
        require_defined(miter, defined)
        comparisons += defined[before:]
        for cell in miter[MODULE]["cells"].values():
            if cell["type"] == "$assert":
                cell["connections"]["EN"] = [self._assume]

    def finish(self, outcome: TransitionOutcome, pairs: _Pairs) -> TransitionOutcome:
        """``outcome`` with the re-encoding recorded and, when it proved, the
        design the reset base case is to read."""

        if not self.recoded:
            return outcome
        outcome.block["recoded_registers"] = sorted(self.recoded)
        if outcome.status != "proven":
            return outcome
        message = (
            f"{outcome.diagnostic['message']}; request.fsm_encoding re-encoded "
            f"gold state register(s) {', '.join(sorted(self.recoded))}"
        )
        outcome = replace(
            outcome, diagnostic={**outcome.diagnostic, "message": message}
        )
        try:
            return replace(outcome, named_design=self._name(pairs))
        except (OSError, ValueError, KeyError):
            return outcome  # no names: the base case cannot prove a start

    def _name(self, pairs: _Pairs) -> tuple[str, int]:
        """``(path, autoidx)`` of the analyzed design with each proven pair
        spelled as a name both sides share: a re-encoded register's flip-flops
        under its signal, which ``equiv_make -encfile`` reads, and every other
        pair under a wire of its own."""

        document = _load(self._design_path)
        gold, gate = document["modules"]["gold"], document["modules"]["gate"]
        inits = _init_index(gate)
        _hide_names(gate, {m.q for _, right, _ in pairs for m in right.members})
        logic = Logic(gate)
        positions = {
            cell: (signal, position)
            for signal, names in self.recoded.items()
            for position, cell in enumerate(names)
        }
        state: dict[str, list[Any]] = {
            signal: ["x"] * len(names) for signal, names in self.recoded.items()
        }
        initial = {signal: list(bits) for signal, bits in state.items()}
        count = 0
        for left, right, _ in pairs:
            # A pair of two types is one bit stored inverted.
            inverted = left.type != right.type
            mates = [(member, right.representative) for member in left.members]
            mates += [(left.representative, member) for member in right.members[1:]]
            for before, after in mates:
                bit = logic.invert(after.q) if inverted else after.q
                if found := positions.get(before.cell):
                    signal, position = found
                    state[signal][position] = bit
                    if not inverted:
                        initial[signal][position] = min(inits.get(bit, {"x"}))
                    continue
                name, count = f"{_PAIR}{count}", count + 1
                gold["netnames"][name] = {"hide_name": 0, "bits": [before.q]}
                gate["netnames"][name] = {"hide_name": 0, "bits": [bit]}
        for signal, bits in state.items():
            init = "".join(reversed(initial[signal]))
            attributes = {"init": init} if {"0", "1"} & set(init) else {}
            gate["netnames"][signal] = {
                "hide_name": 0,
                "bits": bits,
                "attributes": attributes,
            }
        path = os.path.join(self.output_dir, NAMED_JSON)
        _dump(path, document)
        return path, self._autoidx


def recoder_for(
    fsm_encoding: FsmEncodingInput | None,
    register_map: dict[str, str] | None,
    output_dir: str,
) -> Recoder | None:
    """The check's :class:`Recoder`: only a request giving both
    ``fsm_encoding`` and ``register_map`` has one."""

    if fsm_encoding is None or register_map is None:
        return None
    return Recoder(fsm_encoding.encoding, output_dir)


def prepare_start(
    report_ctx: _SequentialReportContext,
    transition: TransitionOutcome | None,
    elapsed_s: float,
    diagnostics: list[dict[str, str]],
) -> tuple[
    _SequentialReportContext,
    TransitionOutcome | None,
    float,
    list[dict[str, str]],
]:
    """``(context, transition, elapsed_s, diagnostics)`` for the reset base
    case of a map-based ``"equivalent"`` verdict: the context names the
    design a re-encoded proof paired. When stage 1 proved the pair although a
    mapped register has no net of its name (:func:`fit_encoding_map`), the
    check still runs, because only it knows which flip-flop is which state
    bit."""

    if transition is None and report_ctx.unnamed_state:
        transition, elapsed_s = report_ctx.transition_result(elapsed_s)
        message = transition.block["reason"] or transition.diagnostic["message"]
        diagnostics = diagnostics + [
            {
                **transition.diagnostic,
                "message": f"Register-transition check: {message}",
            }
        ]
    named = transition and transition.named_design
    encoding = report_ctx.fsm_encoding
    if named and encoding is not None:
        # The names are there now, so the whole map applies.
        report_ctx = replace(
            report_ctx,
            named_design=named,
            encfile=encoding.stage(report_ctx.output_dir or "."),
        )
    return report_ctx, transition, elapsed_s, diagnostics


def _wire_names(design_path: str) -> dict[str, set[str]]:
    """``{module: {wire name}}`` of the elaborated RTLIL at ``design_path``."""

    modules: dict[str, set[str]] = {}
    wires: set[str] = set()
    with open(design_path, encoding="utf-8") as handle:
        for line in handle:
            if header := _MODULE_RE.match(line.rstrip("\n")):
                wires = modules.setdefault(yosys_signal_name(header[1]), set())
            elif wire := _WIRE_RE.match(line.rstrip("\n")):
                wires.add(yosys_signal_name(wire[1]))
    return modules


def fit_encoding_map(
    report_ctx: _SequentialReportContext,
) -> _SequentialReportContext:
    """``report_ctx`` with the map ``equiv_make`` can read for this pair, on a
    request that states a register map. A netlist with generated names has no
    wire under a re-encoded signal's name, and Yosys 0.67's ``equiv_make
    -encfile`` crashes on a signal only one side has, so such an entry is left
    out: the register-transition check pairs those flip-flops instead, and the
    reset base case then reads the whole map over the names it proved."""

    encoding, design = report_ctx.fsm_encoding, report_ctx.elaborated_path
    if encoding is None or report_ctx.register_map is None or design is None:
        return report_ctx
    try:
        wires = _wire_names(design)
        both = wires.get("gold", set()) & wires.get("gate", set())
        entries = encoding.encoding.entries
        kept = [entry for entry in entries if entry[1] in both]
        if len(kept) == len(entries):
            return report_ctx
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=report_ctx.output_dir or ".",
            prefix="equiv_seq_fsm_encoding_paired-",
            suffix=".enc",
            delete=False,
        ) as handle:
            handle.write("# the entries both sides have a wire for\n")
            for module, signal, rows in kept:
                handle.write(f".fsm {module} {signal}\n")
                handle.writelines(f".map {gold} {gate}\n" for gold, gate in rows)
    except OSError as exc:
        raise EquivError(
            f"could not fit request.fsm_encoding to the pair: {exc}"
        ) from exc
    return replace(report_ctx, encfile=handle.name, unnamed_state=True)
