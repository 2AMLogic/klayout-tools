"""Shared exception and SDF settings for functional verification."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

#: Only Icarus has an SDF back-annotation path through this flow: Verilator
#: has no ``$sdf_annotate`` at all (spike §4.1). ``options.sdf`` on any other
#: engine is a request error, mirroring ``options.coverage`` + ``icarus``.
SDF_ENGINES = ("icarus",)

#: The extra elaboration root that carries the ``$sdf_annotate`` call. A
#: cocotb regression's ``hdl_toplevel`` *is* the DUT (driven from Python),
#: so there is no Verilog testbench module to host an ``initial`` block --
#: elaborating a second, otherwise-empty root alongside the DUT supplies one
#: without touching the netlist, the testbench, or the DUT's own hierarchy.
#: cocotb's own Icarus runner already uses this exact shape for its
#: ``cocotb_iverilog_dump`` waveform module.
SDF_ANNOTATE_MODULE = "klt_sdf_annotate"

#: The generated transparent pass-through wrapper module (issue #1056's
#: fix -- see :func:`_write_sdf_dut_wrapper`), and the name it instantiates
#: the real DUT under. Both are elaborated in place of ``hdl_toplevel``
#: *only* for an ``options.sdf`` build; every other build path (baseline
#: gate-level, RTL, coverage) still passes the real ``hdl_toplevel`` straight
#: through, unaffected.
SDF_WRAPPER_MODULE = "klt_sdf_dut_wrapper"

SDF_WRAPPER_DUT_INSTANCE = "klt_sdf_dut"

#: ``iverilog`` flags an SDF-annotated build requires, all three verified
#: live (spike §3.1/§3.2/§2.1): ``-gspecify`` enables paths for ``IOPATH``
#: annotation. ``-ginterconnect`` keeps ``$sdf_annotate`` active even when the
#: caller disables specify paths. Without it every ``INTERCONNECT``
#: entry -- which is exactly what a post-route SDF carries -- fails at run
#: time; and ``-s <module>`` is what makes the generated shim a second
#: elaboration root rather than dead code.
SDF_BUILD_ARGS = ("-gspecify", "-ginterconnect", "-s", SDF_ANNOTATE_MODULE)


def _with_root_before_annotator(build_args: list[str], module: str) -> list[str]:
    """``build_args`` with ``-s module`` placed ahead of the annotation shim's.

    Icarus 13.0 reads every annotated ``INTERCONNECT`` delay in the time unit of
    the *last* elaboration root, rounded to that root's precision, so a monitor
    root elaborated after the shim can silently change or zero every net delay
    (issue #11859). A monitor must not alter the run it watches.
    """
    at = next(
        (
            index
            for index in range(len(build_args) - 1)
            if build_args[index : index + 2] == ["-s", SDF_ANNOTATE_MODULE]
        ),
        len(build_args),
    )
    return [*build_args[:at], "-s", module, *build_args[at:]]


# Icarus 13.0 getopt: "B:c:D:d:Ef:g:hl:I:iL:M:m:N:o:P:p:RSs:T:t:uvVW:y:Y:".
_OPERAND_OPTIONS = frozenset("BcDdfgIlLMmNoPpsTtWyY")


def _icarus_options(args: list[str]) -> Iterator[tuple[str, str, str]]:
    """Yield the original entry, option letter and operand for each option
    that takes an argument. Flags can be clustered, but an operand consumes
    the rest of its entry or the next entry even if it starts with a dash."""
    entries = iter(args)
    for entry in entries:
        if entry == "--":
            break
        if not entry.startswith("-"):
            continue  # GNU getopt keeps scanning past source files.
        for end, letter in enumerate(entry[1:], 2):
            if letter in _OPERAND_OPTIONS:
                yield entry, letter, entry[end:] or next(entries, "")
                break


def _specify_paths_disabled(build_args: list[str]) -> bool:
    """Whether ``build_args`` leave ``iverilog`` compiling ``specify`` path
    delays out: the last ``-g[no-]specify`` wins."""
    disabled = False
    for _, letter, operand in _icarus_options(build_args):
        if letter == "g" and operand in ("specify", "no-specify"):
            disabled = operand == "no-specify"
    return disabled


def model_path_delays_in_force(
    sdf: dict[str, Any], build_args: list[str]
) -> bool | None:
    """``environment.sdf.model_path_delays_in_force`` (issue #11383): whether
    the cell models' own ``specify`` path delays apply to the arcs that
    ``entries: "interconnect"`` leaves unannotated; ``None`` in any other
    mode.

    They do unless :func:`_specify_paths_disabled` says the caller's
    ``build_args`` turn them off. ``klt`` does not add that flag itself:
    ``iverilog`` applies it to the whole compile, which would also change the
    timing of logic outside the annotation scope, such as a testbench's.
    """
    if sdf["entries"] != "interconnect":
        return None
    return not _specify_paths_disabled(build_args)


#: ``options.sdf.corner`` values, mapping 1:1 onto ``iverilog -T``. Corner
#: selection is a *compile-time* flag for Icarus, not an ``$sdf_annotate``
#: argument: Icarus ignores every argument past the second ("$sdf_annotate
#: currently only uses the first two argument", its own wording), so a
#: request that named a corner there would be silently ignored (spike §3.5).
SDF_CORNERS = ("min", "typ", "max")

#: Icarus's own default when ``-T`` is not passed; named explicitly so the
#: response's echo is never ambiguous about which corner was simulated.
DEFAULT_SDF_CORNER = "typ"

#: ``options.sdf.entries`` values (issue #2364). ``"all"`` (the default, and
#: the only behavior before this field existed) annotates every delay entry
#: the SDF carries -- ``IOPATH`` module-path delays and ``INTERCONNECT`` net
#: delays alike. ``"interconnect"`` drops every non-``INTERCONNECT`` delay
#: entry from the SDF text before annotation, counted as its own
#: :data:`SDF_IOPATH_DROPPED_CLASS` ``environment.sdf.dropped`` class:
#: net-delay back-annotation only. #2364 added it for a design that failed
#: under any ``IOPATH``-bearing SDF at every clock period; #11859 traced that
#: shape to the bench driving inputs on the edge the annotated clock tree has
#: not yet delivered (``environment.sdf.input_race``), so it is not a way to
#: get correct values *with* cell delays. With no ``IOPATH`` to override them,
#: the cell models' own ``specify`` path delays stay in force, which the report
#: discloses (:func:`model_path_delays_in_force`, issue #11383).
SDF_ENTRIES_MODES = ("all", "interconnect")

#: See :data:`SDF_ENTRIES_MODES`; the explicit default keeps the response's
#: echo unambiguous about which entry population was annotated.
DEFAULT_SDF_ENTRIES = "all"

#: The ``environment.sdf.dropped`` class counting ``COND``- or ``CONDELSE``-
#: wrapped ``IOPATH`` entries that carry delay operands and whose condition
#: Icarus's SDF *parser* accepts -- a bare signal (``COND D``) or a simple
#: equality (``COND D==1'b1``) -- yet applies no delay for: Icarus 13.0's
#: grammar frees the entry without calling the annotator and prints
#: ``COND not supported.`` / ``CONDELSE not supported.`` only under ``vvp
#: -sdf-warn`` (issue #9917; the issue #9513 record had assumed a textual
#: match with the specify ``if`` binds these, which does not hold). Unlike
#: its sibling ``iopath_cond_expression`` these entries are left in the SDF
#: for the simulator to discard, so the class is counted from Icarus's own
#: warning and carries an ``arcs`` list; the pre-build refusal
#: (``functional_verification_sdf_cond_twin``) guarantees a bare ``IOPATH``
#: supplies each listed arc's delay. Lives here, not beside its sibling in
#: ``functional_verification_sdf_steps``, because :data:`SDF_BENIGN_DIAGNOSTIC_CLASSES`
#: names it.
SDF_COND_UNSUPPORTED_DROPPED_CLASS = "iopath_cond_unsupported"

#: Every SDF problem Icarus hits -- an unopenable file, an instance it cannot
#: find, an ``IOPATH`` the cell's ``specify`` block does not declare, an
#: ``INTERCONNECT`` without ``-ginterconnect`` -- is reported with one of
#: these prefixes and then **survived**: the annotation is dropped, `vvp`
#: exits ``0``, and cocotb duly reports the zero-delay verdict as a pass.
#: Scanning for them is the only thing standing between "re-verified with
#: real post-route delays" and "re-ran at zero delay and nobody noticed"
#: (spike §3.3, where a 50-flop netlist annotated 0 flops and still reported
#: the expected verdicts).
SDF_DIAGNOSTIC_MARKERS = ("SDF WARNING", "SDF ERROR")

#: ...with the deliberate exemptions, each mapped to the
#: ``environment.sdf.dropped`` class that counts it:
#:
#: - ``TIMINGCHECK not supported`` -- Icarus implements SDF delays but not
#:   SDF timing checks (spike §3.4), and a real ``write_sdf`` emits
#:   ``TIMINGCHECK`` sections alongside ``IOPATH``/``INTERCONNECT``. Failing
#:   on this would reject every real post-route SDF; the delays it *does*
#:   apply are unaffected. The consequence worth knowing (no setup/hold
#:   violation reporting on this path -- that is OpenSTA's job) is documented
#:   in ``docs/cli/functional-verification.md``. The scan's count of these
#:   lines is only a floor: the reported ``timingcheck`` count is the SDF's
#:   own section count (issue #10257), which a spliced transcript line
#:   cannot lower.
#: - ``COND not supported`` / ``CONDELSE not supported`` (issue #9917) --
#:   Icarus 13.0 frees a conditional ``IOPATH`` whose condition its parser
#:   accepts (``COND D``, ``COND D==1'b1``, ``CONDELSE``) without annotating
#:   it, and prints this only under ``vvp -sdf-warn``. The pre-build refusal
#:   guarantees each such entry sits on an arc the same ``CELL`` also covers
#:   with a bare ``IOPATH``, so the warning is a counted omission of
#:   state-dependent delay, never a lost arc.
#: - ``NEGATIVE_CONSTRAINT``/``PATHPULSE`` &c. are **not** exempted: only the
#:   timing-check family and the accounted ``COND`` family are, because only
#:   they are both benign and unavoidable.
SDF_BENIGN_DIAGNOSTIC_CLASSES: dict[str, str] = {
    "TIMINGCHECK": "timingcheck",
    "COND not supported.": SDF_COND_UNSUPPORTED_DROPPED_CLASS,
    "CONDELSE not supported.": SDF_COND_UNSUPPORTED_DROPPED_CLASS,
}

#: The options ``klt`` gives ``vvp`` itself, ahead of the compiled design, on
#: every Icarus run: ``-i``, unbuffered stdout (issue #11810). The simulator's
#: stdout and stderr share one transcript file. Redirected, stdout is
#: block-buffered and stderr is not, so a stderr record such as ``VPI error:
#: Could not insert intermodpath!`` landed inside whichever stdout line
#: straddled a buffer boundary -- and a split head line is one the SDF gate
#: does not read. Unbuffered, each ``vvp`` print reaches the file as it is
#: made, in program order. The flag is ``vvp``'s own, so no external tool
#: (``stdbuf``) is involved.
_VVP_UNBUFFERED_OPTIONS = ("-i",)


def _unbuffered_test_kwargs(
    engine: str, extra_env: dict[str, str] | None
) -> dict[str, Any]:
    """The ``test_args``/``extra_env`` keywords of cocotb's ``Runner.test()``
    that keep an Icarus transcript's lines whole (issue #11810).

    :data:`_VVP_UNBUFFERED_OPTIONS` covers the simulator's own stdout. cocotb
    runs Python inside that process, writing to the same file through Python's
    separate buffer: a test's unflushed ``print`` output written out mid-line
    leaves the next ``vvp`` line glued to the partial one. So Python is
    unbuffered too; a ``PYTHONUNBUFFERED`` in ``extra_env`` (``request.env``)
    replaces that default (cocotb then applies the caller's own environment
    over ``extra_env``). Other engines get ``extra_env`` as given and no
    ``test_args``.

    A line a writer leaves open (``print(end="")``) is now in the file at
    once, so the SDF scan reads ``klt``'s own diagnostics behind it
    (``functional_verification_sdf_diagnostics._own_diagnostic_head_re``).
    """
    env = dict(extra_env or {})
    if engine != "icarus":
        return {"test_args": [], "extra_env": env}
    return {
        "test_args": list(_VVP_UNBUFFERED_OPTIONS),
        "extra_env": {"PYTHONUNBUFFERED": "1", **env},
    }


#: The shape Icarus gives *every* SDF diagnostic it emits: the marker, then
#: a ``<file>:<line-number>:`` locator, then the message -- true of all four
#: failure modes the spike captured live (§3.3) and of the ``$sdf_annotate``
#: argument warning (§3.6). A marker-bearing transcript line that does *not*
#: have this shape is not a diagnostic Icarus wrote; it is a corrupted one
#: (issue #1136 -- see :func:`_scan_sdf_diagnostics`), so the classification
#: below is applied only to lines that match.
SDF_DIAGNOSTIC_LINE_RE = re.compile(r"^SDF (?:WARNING|ERROR): .+?:\d+: .+$")

#: cocotb's log-line header (``<sim-time><unit> <LEVEL> <logger>``), e.g.
#: ``590.00ns INFO     cocotb.klt_sdf_dut_wrapper``. A marker-bearing line that
#: *contains* one is a stdout splice even when it still matches
#: :data:`SDF_DIAGNOSTIC_LINE_RE` (issue #2996, extending #1136's rule past
#: the locator): the cut landed inside the message, or inside the path with
#: the spliced-in line's own ``<file>:<line>:`` satisfying the locator. Keying
#: on the interleaved writer's signature rather than on a second locator
#: makes the result independent of path length and of which log line lands.
#:
#: Only the time's last digit is matched, with nothing required before it
#: (issue #11817): cocotb right-aligns ``<sim-time><unit>`` in 11 columns, so
#: from 100000.00 ns there is no leading space and the time is glued onto
#: whatever precedes the cut, which may itself end in a digit or ``.``.
SDF_SPLICED_LOG_HEADER_RE = re.compile(
    r"\d\s?(?:fs|ps|ns|us|ms|s)\s+(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+\S+"
)

#: The ``environment.sdf.dropped`` class counting the zero-delay
#: ``INTERCONNECT`` entries removed before annotation because their
#: destination is a top-level port bit the netlist drives through an
#: ``assign`` alias -- issue #2285's counted exemption, the second member of
#: this shape after #1102's ``timingcheck``. Unlike ``timingcheck`` this
#: class is *not* derived from a diagnostic substring: the entries are
#: dropped from the SDF text up front
#: (:func:`_drop_sdf_zero_delay_alias_port_interconnects`), so Icarus never
#: emits a diagnostic for them at all.
SDF_ALIAS_PORT_DROPPED_CLASS = "zero_delay_alias_port_interconnect"

#: The ``environment.sdf.dropped`` class counting the zero-delay
#: ``INTERCONNECT`` entries removed before annotation because they run from
#: a bit-selected top-level input port onto a pin of a *physical-only*
#: instance -- a router-inserted antenna diode (or any filler/tapcell whose
#: model is timing-empty), whose Verilog has no ``specify`` block or output
#: pin. Icarus can annotate only the last-declared load on the port bit's net
#: (#5705). Zero delay at every corner makes the drop timing-neutral even
#: when the physical-only load is the survivor. Issue #2363's exemption
#: counts the entries removed from the SDF text up front
#: (:func:`_drop_sdf_zero_delay_physical_only_interconnects`) separately from
#: :data:`SDF_ALIAS_PORT_DROPPED_CLASS`.
SDF_PHYSICAL_ONLY_DROPPED_CLASS = "zero_delay_physical_only_interconnect"

#: The ``environment.sdf.dropped`` class counting the non-``INTERCONNECT``
#: delay entries -- on a real ``write_sdf`` output, the ``IOPATH`` population
#: -- removed before annotation because the request selected
#: ``options.sdf.entries: "interconnect"`` (issue #2364's supported, counted
#: exemption). Unlike the two zero-delay classes above this drop is
#: *requested* rather than derived from an Icarus limitation: the caller
#: asked for net-delay back-annotation only, so the count tells a consumer
#: how many module-path delay entries that choice set aside. Like them it is
#: not derived from a diagnostic substring -- the entries are dropped from
#: the SDF text up front
#: (:func:`_drop_sdf_non_interconnect_entries`), so Icarus never emits a
#: diagnostic for them at all. Only present on a run that selected the mode
#: *and* whose SDF carried at least one non-``INTERCONNECT`` delay entry.
SDF_IOPATH_DROPPED_CLASS = "iopath_interconnect_only"

#: The ``environment.sdf.dropped`` class counting the ``IOPATH`` entries
#: removed before annotation because their arc's only module paths in the
#: cell's own Verilog model are ``ifnone`` + edge-sensitive -- the gf180mcu
#: models' XOR/XNOR/MUX-select shape, ``ifnone (posedge A1 => (Z:A1))``.
#: Icarus discards every such path at elaboration (``sorry: ifnone with an
#: edge-sensitive path is not supported``), so the arc has no modpath an
#: ``IOPATH`` could match and each entry would otherwise fail with ``Unable
#: to match ModPath`` (issue #2885). Like the zero-delay classes it is decided
#: from the SDF text and the run's own sources up front
#: (:func:`_drop_sdf_unsupported_edge_modpath_iopaths`), so Icarus never
#: emits a diagnostic for these entries. Unlike them, the caller does lose
#: real timing -- the arc simulates with no module-path delay -- so this
#: class alone also carries an ``arcs`` list naming every dropped
#: ``{celltype, from, to}`` arc.
SDF_IFNONE_EDGE_MODPATH_DROPPED_CLASS = "iopath_ifnone_edge_modpath"

#: The ``environment.sdf.dropped`` class counting the bit-selected ``IOPATH``
#: entries removed before annotation because the cell's Verilog model reaches
#: that bus output only through a whole-vector module path (a hard macro's
#: ``(A_CLK *> A_DOUT)``), which registers no per-bit modpath for OpenSTA's
#: per-bit ``IOPATH A_CLK A_DOUT[0]`` entries to match (issue #2958). Like
#: :data:`SDF_IFNONE_EDGE_MODPATH_DROPPED_CLASS` it carries an ``arcs`` list
#: naming every dropped ``{celltype, from, to}`` arc, since those arcs simulate
#: without the SDF's delay.
SDF_BUS_BIT_MODPATH_DROPPED_CLASS = "iopath_bus_bit_modpath"

#: Not an ``SDF``-prefixed diagnostic at all, but the single most dangerous
#: line on this path (spike §3.1): with ``-gspecify`` missing, Icarus drops
#: the annotation call as an ordinary compile-time ``warning:`` among
#: hundreds of others and the run is otherwise indistinguishable from a
#: successful annotation. This module always passes ``-gspecify``, so it must
#: never appear -- and if it ever does (a cocotb backend that reorders or
#: drops build args, say), that is a silent zero-delay run, caught here.
SDF_OMITTED_ANNOTATION_MARKER = "Omitting $sdf_annotate"

#: Minimum Icarus *major* version that has ``-ginterconnect`` at all (issue
#: #1004's live finding on Icarus 12.0, folded in here rather than deferred).
#: The spike's GO verdict was captured on Icarus 13.0 -- this repo's own
#: pinned build -- and on 12.0 (Ubuntu noble's distro package) ``iverilog``
#: rejects the flag outright: ``Unknown/Unsupported Language generation
#: interconnect``, exit 255. Since ``-ginterconnect`` is *mandatory* for a
#: post-route SDF (every ``INTERCONNECT`` entry fails without it), an older
#: Icarus cannot serve this request at all; probing the resolved version and
#: saying so is strictly better than letting a raw compiler error surface
#: from four layers down.
SDF_MIN_ICARUS_MAJOR = 13


class FunctionalVerificationError(Exception):
    """Raised when a regression cannot be *trusted to have run*: a missing/
    malformed request, an unresolvable RTL source or testbench module, an
    unsupported engine, ``options.coverage`` requested on an engine that has
    no coverage path, a missing cocotb/simulator install, a build or
    elaboration error, a simulator crash, or a run that produced no
    ``results.xml``.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback. A run that *did* complete and reported failing tests is not
    an error -- it is ``status: "fail"`` + exit code 3 (see this module's
    docstring and ``docs/cli/functional-verification.md``).

    ``code`` is an optional stable machine-readable classification the CLI
    passes through as ``error.code`` (``None`` for every error without one).
    ``carried`` names the strings a message interpolates verbatim that were
    read from the request or from a file it names -- an engine, a testbench
    module, an RTL source, a netlist's instance names -- for the ``--format
    text`` error line to show each of their control characters as an escape
    (issue #10824). The JSON envelope is handed the message as composed.
    """

    code: str | None = None
    details: dict[str, Any] | None = None
    carried: tuple[str, ...] = ()

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        carried: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.carried = tuple(carried)


class _CarriedMessageError(FunctionalVerificationError):
    """A diagnostic whose message may hold a string read from the request or
    from a file it names -- a request path entry, an ``options.includes``
    directory, an ``options.sdf`` file path, a ``request.pdk`` value: it
    carries its message whole, for the ``--format text`` error line to show
    each of its control characters as an escape (issue #11086). ``klt``'s
    own wording in it has none, so only what was read changes on that line;
    the JSON envelope is handed the message as composed."""

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message, code=code, carried=(message,))


class _InitialStateError(_CarriedMessageError):
    """An ``options.initial_state`` diagnostic whose message may hold a path
    or a name read from the request or from the netlist and cell-model files
    it names (issue #10926)."""
