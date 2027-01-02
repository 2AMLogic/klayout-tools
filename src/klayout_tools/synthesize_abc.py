"""``request.synthesis`` settings: ABC mapping effort and the ``synth`` flags
shared by synthesis, arithmetic trials and verification."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import env_provenance
from ._paths import reject_unknown_keys
from .synthesize_abc_timing import _probe_yosys
from .synthesize_state import StateOptions
from .synthesize_timeout import validate_budget

FastMode = Literal["native", "inline"] | None

# Yosys combinational primitives after techmap, including the LUT/SOP
# representations ABC can return. Sequential cells have separate grading.
_GENERIC_COMB_CELLS = frozenset(
    """$lut $sop $_BUF_ $_TBUF_ $_NOT_ $_AND_ $_NAND_ $_OR_ $_NOR_ $_XOR_ $_XNOR_
    $_ANDNOT_ $_ORNOT_ $_MUX_ $_NMUX_ $_MUX4_ $_MUX8_ $_MUX16_
    $_AOI3_ $_OAI3_ $_AOI4_ $_OAI4_""".split()
)


def unmapped_comb_cells(counts: dict[str, int]) -> list[str]:
    """Residual generic combinational cell types in the final leaf counts."""
    return sorted(cell for cell in _GENERIC_COMB_CELLS if counts.get(cell))


def check_custom_mapping(
    script_path: str | None, stats: dict[str, Any], error_cls: type[Exception]
) -> None:
    if script_path is None:
        return
    counts = stats.get("num_cells_by_type")
    if not isinstance(counts, dict):
        raise error_cls(
            "could not verify request.synthesis.abc_script: missing cell counts"
        )
    unmapped = unmapped_comb_cells(counts)
    if unmapped:
        raise error_cls(
            "request.synthesis.abc_script left unmapped combinational cells: "
            + ", ".join(unmapped)
        )


@dataclass(frozen=True)
class AbcMapping:
    fast: bool
    script_name: str | None
    script_bytes: bytes | None
    timeout_s: float | None = None
    memory_nordff: bool = False
    #: Issue #11667: map through a genlib generated from the Liberty
    #: (``abc -genlib``) instead of ``abc -liberty``.
    genlib: bool = False
    #: The written genlib's disclosure once staged (``synthesize_genlib``).
    genlib_report: dict[str, Any] | None = None
    #: Issue #12001: no liberty, so the mapping pass is the gate remap.
    generic: bool = False
    #: Issue #11986: flatten the elaborated design before mapping.
    flatten: bool = False
    #: Issue #12093: keep every flip-flop, latch and state encoding.
    preserve_state: bool = False
    #: Issue #12094: ``"zero"`` ties the written netlist's undriven bits
    #: (``synthesize_tie_undriven``).
    tie_undriven: str | None = None

    @property
    def state(self) -> StateOptions:
        return StateOptions(self.memory_nordff, self.preserve_state)

    def report(self) -> dict[str, Any]:
        script = None
        if self.script_bytes is not None:
            script = {
                "path": self.script_name,
                "sha256": hashlib.sha256(self.script_bytes).hexdigest(),
            }
        mapping_pass = "generic_gates" if self.generic else "liberty"
        reduced_passes = ["synth_internal", mapping_pass] if self.fast else []
        if script is not None:
            reduced_passes = ["liberty"]
        disclosure: dict[str, Any] = {
            "abc_fast": self.fast,
            "abc_script": script,
            "reduced_passes": reduced_passes,
        }
        # Issue #11130: present only when set, so other reports keep their shape.
        if self.memory_nordff:
            disclosure["memory_nordff"] = True
        # Issue #11986: the same rule.
        if self.flatten:
            disclosure["flatten"] = True
        if self.preserve_state:
            disclosure["preserve_state"] = True
        # Issue #11667: likewise -- a report that mapped through `-liberty`
        # is byte-identical to before the option existed.
        if self.genlib:
            disclosure["abc_genlib"] = self.genlib_report or {}
        if self.tie_undriven:
            disclosure["tie_undriven"] = self.tie_undriven
        return disclosure

    def fast_mode(self, supports_option: Callable[[str], bool]) -> FastMode:
        if not self.fast:
            return None
        return "native" if supports_option("-fast") else "inline"

    def flatten_command(self) -> str | None:
        """Suppress bookkeeping cells at creation. A type selection on
        ``$scopeinfo`` also matches instances of a user module with that name.
        Older flatten passes have neither the bookkeeping cells nor the flag.
        """
        if not self.flatten:
            return None
        help_text = _probe_yosys(["-p", "help flatten"])
        if help_text and "-noscopeinfo" not in help_text.split():
            return "flatten"
        return "flatten -noscopeinfo"

    def stage_script(self, output_dir: str, error_cls: type[Exception]) -> str | None:
        if self.script_bytes is None:
            return None
        # Yosys emits an unquoted ABC 'source' command even when its own -script
        # argument is quoted. Stage the exact bytes under a plain filename.
        target = Path(output_dir) / "abc_mapping.script"
        try:
            target.write_bytes(self.script_bytes)
        except OSError as exc:
            raise error_cls(
                f"could not stage request.synthesis.abc_script: {exc}"
            ) from exc
        return str(target)


DEFAULT_MAPPING = AbcMapping(False, None, None)


def record_mapping(
    mapping: AbcMapping | None, response: dict[str, Any], provenance: dict[str, Any]
) -> None:
    if mapping is None:
        return
    if mapping.timeout_s is not None:
        provenance["abc_timeout_s"] = mapping.timeout_s
    disclosure = mapping.report()
    response["synthesis"] = disclosure
    if disclosure["abc_script"] is not None:
        provenance["abc_script"] = disclosure["abc_script"]


def _flag(spec: dict[str, Any], key: str, error_cls: type[Exception]) -> bool:
    """One optional boolean ``request.synthesis`` field, ``False`` when omitted."""
    value = spec.get(key, False)
    if not isinstance(value, bool):
        raise error_cls(f"request.synthesis.{key} must be a boolean")
    return value


def resolve_mapping(
    request: dict[str, Any], request_path: str, error_cls: type[Exception]
) -> AbcMapping | None:
    if "synthesis" not in request:
        return None
    spec = request["synthesis"]
    if not isinstance(spec, dict):
        raise error_cls("request.synthesis must be an object")
    reject_unknown_keys(
        spec,
        (
            "abc_fast",
            "abc_script",
            "abc_timeout_s",
            "memory_nordff",
            "abc_genlib",
            "flatten",
            "preserve_state",
            "tie_undriven",
        ),
        request_path,
        "synthesis",
        error_cls,
    )
    timeout_s = (
        validate_budget(
            spec["abc_timeout_s"], "request.synthesis.abc_timeout_s", error_cls
        )
        if "abc_timeout_s" in spec
        else None
    )
    fast = _flag(spec, "abc_fast", error_cls)
    memory_nordff = _flag(spec, "memory_nordff", error_cls)
    genlib = _flag(spec, "abc_genlib", error_cls)
    flatten = _flag(spec, "flatten", error_cls)
    preserve_state = _flag(spec, "preserve_state", error_cls)
    tie = spec.get("tie_undriven")
    if "tie_undriven" in spec and tie != "zero":
        raise error_cls('request.synthesis.tie_undriven must be "zero"')
    if "abc_script" not in spec:
        return AbcMapping(
            fast,
            None,
            None,
            timeout_s,
            memory_nordff,
            genlib,
            flatten=flatten,
            preserve_state=preserve_state,
            tie_undriven=tie,
        )
    if "abc_fast" in spec:
        raise error_cls(
            "request.synthesis.abc_fast and request.synthesis.abc_script "
            "are mutually exclusive"
        )
    if genlib:
        raise error_cls(
            "request.synthesis.abc_genlib and request.synthesis.abc_script "
            "are mutually exclusive"
        )
    raw = spec["abc_script"]
    if not isinstance(raw, str) or not raw:
        raise error_cls(
            "request.synthesis.abc_script must be a non-empty script file path"
        )
    directory = Path(request_path).absolute().parent
    path = directory / raw
    try:
        if not path.is_file():
            raise error_cls(f"request.synthesis.abc_script is not a file: {raw!r}")
        data = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise error_cls(
            f"could not read request.synthesis.abc_script {raw!r}: {exc}"
        ) from exc
    name = os.path.relpath(path, directory)
    return AbcMapping(
        False,
        name,
        data,
        timeout_s,
        memory_nordff,
        flatten=flatten,
        preserve_state=preserve_state,
        tie_undriven=tie,
    )


def _stime_flags(stats_dump: bool) -> str:
    """The ``stime`` report flags for :func:`liberty_command`'s inline form:
    ``-p`` (critical-path summary) always, plus ``-d`` (statistics-file
    dump, issue #7010) when the run executes from its own directory so the
    dump is recoverable there."""
    return "-pd" if stats_dump else "-p"


def generic_abc(fast: FastMode) -> str:
    if fast is None:
        return "abc"
    return "abc -fast" if fast == "native" else "abc -script +strash;dretime;map"


#: Suffix of the FSM encoding map ``synth -encfile`` writes beside the netlist
#: (issue #10176): ``<top>_fsm.enc``, Yosys's own ``.fsm``/``.map`` text.
FSM_ENCODING_SUFFIX = "_fsm.enc"

#: Response keys naming artifacts of the FSM encoding map and of the
#: sequential equivalence gate's reset base case (issue #10176): both live
#: under the run directory, so ``klt synthesize --rerun`` drops them from
#: its diff like every other run-scoped path.
FSM_ENCODING_RERUN_KEYS: frozenset[str] = frozenset(
    {
        "fsm_encoding_path",
        "reset_design_path",
        "reset_script_path",
        "reset_log_path",
    }
)


def fsm_encoding_path(netlist_path: str, top: str) -> str:
    """Where the synthesis script tells ``synth`` to write its FSM encoding
    map: ``<top>_fsm.enc`` in the netlist's own directory (issue #10176).

    Yosys re-encodes every state machine ``synth`` detects (``fsm_recode``,
    ``auto`` to one-hot), so the netlist has a different state register than
    the RTL. ``synth -encfile`` records that recoding without changing the
    netlist; the file is empty when no state machine was recoded.
    """
    return os.path.join(os.path.dirname(netlist_path), f"{top}{FSM_ENCODING_SUFFIX}")


def fsm_encoding_artifact(
    netlist_path: str, top: str, *, repo_root: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    """The ``fsm_encoding_path`` response field and the absolute path a
    ``klt equiv`` request names as ``fsm_encoding`` (issue #10176):
    ``(field, path)`` when ``synth -encfile`` wrote a non-empty map beside
    ``netlist_path``, ``(None, None)`` when Yosys recoded no state machine
    (it then leaves an empty file behind).

    A map that cannot be read is reported as absent rather than failing a
    synthesis that succeeded: an equivalence gate then runs without one,
    exactly as before this issue.
    """
    path = fsm_encoding_path(netlist_path, top)
    try:
        with open(path, encoding="utf-8") as handle:
            if not handle.read().strip():
                return None, None
    except (OSError, UnicodeDecodeError):
        return None, None
    return env_provenance.repo_relative_path(path, repo_root=repo_root), path


def record_fsm_encoding(
    response: dict[str, Any], netlist_path: str, *, repo_root: str | None
) -> None:
    """Attach ``fsm_encoding_path`` to a synthesis response (issue #10176):
    the encoding map ``synth -encfile`` wrote beside ``netlist_path``, or
    ``None`` when no state machine was recoded. Synthesis output is
    unchanged by the map; a ``klt equiv`` request names the file to prove
    the RTL against this netlist or anything derived from it. In place, in
    the documented key order (after ``run_script_path``): the caller keeps
    adding to the same response object."""
    field, _ = fsm_encoding_artifact(
        netlist_path, response["hdl_toplevel"], repo_root=repo_root
    )
    items = list(response.items())
    keys = [key for key, _ in items]
    at = keys.index("run_script_path") + 1 if "run_script_path" in keys else len(keys)
    response.clear()
    response.update(items[:at] + [("fsm_encoding_path", field)] + items[at:])


def hierarchy_stats_path(directory: str, top: str) -> str:
    """Where a flattening script writes ``stat -json`` of the design as it
    stands *before* flattening -- the only record of which modules
    the design uses (``--order-sensitivity`` permutes each of them)."""
    return os.path.join(directory, f"{top}_hierarchy_stats.json")


def synth_lines(
    top: str,
    fast: FastMode,
    encfile: str | None = None,
    *,
    memory_nordff: bool = False,
    preserve_state: bool = False,
) -> list[str]:
    """The ``synth`` pass and, on the fast path, the two passes after it.
    :class:`~klayout_tools.synthesize_state.StateOptions` says what the two
    flags do; ``preserve_state`` also needs its hide and restore lines."""
    flags = StateOptions(memory_nordff, preserve_state).synth_flags
    if encfile:
        flags += f" -encfile {encfile}"
    if fast is None:
        return [f"synth -top {top}{flags}"]
    return [f"synth -noabc -top {top}{flags}", generic_abc(fast), "opt -fast"]


def liberty_command(
    liberty: str,
    fast: FastMode,
    script_text: str | None,
    *,
    constrained: bool,
    delay_ps: int | None,
    stats_dump: bool = False,
) -> str:
    if fast == "native" and not constrained:
        return f"abc -fast -liberty {liberty}"
    if fast is not None:
        # Inline the 0.67 fast script when -fast is unavailable or we need
        # to insert cleanup before buffer. Keep its delay-target substitution.
        target = f",-D,{delay_ps}" if delay_ps is not None else ""
        retime = f";retime,-o{target}" if target else ""
        commands = f"strash;dretime{retime};map{target}"
        if constrained:
            # map can leave dangling gates, which buffer rejects (#12647).
            commands += ";cleanup;buffer"
            # Issue #7010: `-pd` keeps the log report and additionally dumps
            # ABC's statistics file, recovered when the log line is lost.
            stime = _stime_flags(stats_dump)
            commands += f";upsize{target};dnsize{target};stime,{stime}"
        script_text = "+" + commands
    elif script_text and script_text.startswith("+"):
        # ABC reserves a leading '+' for inline commands, even in a file path.
        script_text = "./" + script_text
    command = f"abc -liberty {liberty}"
    if script_text is not None:
        command += f" -script {script_text}"
    return command


def genlib_command(genlib: str, fast: FastMode) -> str:
    """The ``abc`` line of the genlib path (issue #11667): the library flag
    swapped for ``-genlib`` and nothing else -- no ``-constr``, ``-D``,
    ``-dont_use`` or ``tee``, since a genlib carries no timing arcs and
    Yosys ignores ``-dont_use`` outside Liberty (``synthesize_genlib``).
    ``fast`` keeps the same two forms :func:`liberty_command` gives it,
    minus the delay-target substitution there is no delay model to apply
    it to."""
    if fast == "native":
        return f"abc -fast -genlib {genlib}"
    if fast == "inline":
        return f"abc -genlib {genlib} -script +strash;dretime;map"
    return f"abc -genlib {genlib}"


def _identity(report: Any) -> dict[str, Any] | None:
    match report:
        case {"abc_fast": bool() as fast, "abc_script": None, "reduced_passes": passes}:
            digest = None
        case {
            "abc_fast": False,
            "abc_script": {"path": str() as path, "sha256": str() as digest},
            "reduced_passes": passes,
        } if path and not os.path.isabs(path):
            fast = False
        case _:
            return None
    identity = {
        "abc_fast": fast,
        "abc_script_sha256": digest,
        "reduced_passes": passes,
    }
    # Added only when set: a run without an option compares as it always has.
    for key in ("memory_nordff", "preserve_state", "flatten"):
        value = report.get(key, False)
        if not isinstance(value, bool):
            return None
        if value:
            identity[key] = True
    # Issue #11667: the genlib path is part of the mapping's identity (its
    # text is re-derived from the Liberty the deck hash already covers).
    if isinstance(report.get("abc_genlib"), dict):
        identity["abc_genlib"] = True
    # Issue #12094: tie cells change the netlist, so they are identity too.
    if "tie_undriven" in report:
        if report["tie_undriven"] != "zero":
            return None
        identity["tie_undriven"] = report["tie_undriven"]
    return identity


def mapping_check(
    committed: dict[str, Any], mapping: AbcMapping | None
) -> dict[str, Any]:
    recorded = committed.get("synthesis", DEFAULT_MAPPING.report())
    expected = _identity(recorded)
    actual = _identity((mapping or DEFAULT_MAPPING).report())
    return {
        "field": "synthesis",
        "expected": recorded if expected is None else expected,
        "actual": actual,
        "match": expected is not None and expected == actual,
    }
