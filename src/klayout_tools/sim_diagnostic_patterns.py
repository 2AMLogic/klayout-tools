"""Ordered ngspice diagnostic patterns shared by the runner and batch log reader."""

from __future__ import annotations

import re

from . import sim_bin_range

#: Ordered diagnostic classifiers: (code, compiled pattern). Order matters --
#: singular-matrix and nonconvergence text can co-occur in one log (ngspice
#: tries gmin/source stepping as a nonconvergence *recovery* strategy after a
#: singular matrix) even when the corner's requested measurements ultimately
#: come back correctly -- see ``_run_corner``'s post-hoc recovery check,
#: which downgrades both codes' severity together in that case (issue #205).
_DIAGNOSTIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "singular_matrix",
        re.compile(r"^\s*Warning:\s*singular matrix", re.IGNORECASE | re.MULTILINE),
    ),
    (
        # ngspice's own transient abort, e.g.
        # `doAnalyses: TRAN:  Timestep too small; time = 1.0001e-09,
        # timestep = 5e-23: trouble with node "v1#branch"` (issue #2918).
        # Spelled without a space -- the generic `nonconvergence` entry's
        # `time step too small` alternative (Xyce/older wording) never matched
        # it, so such a run surfaced only as one `measurement` diagnostic per
        # `.meas`. Its own code because it is a *terminal* solver abort with a
        # time and a culprit node, never stepping-recovery narration: it is
        # deliberately absent from the `_recovered_from_stepping` downgrade.
        # Structured fields come from `_TIMESTEP_TOO_SMALL_RE`.
        "timestep_too_small",
        re.compile(r"Timestep too small", re.IGNORECASE),
    ),
    (
        "nonconvergence",
        re.compile(
            r"iteration limit reached"
            r"|gmin stepping failed"
            r"|source stepping failed"
            r"|no convergence"
            r"|time step too small"
            r"|doAnalyses:\s*.*iteration",
            re.IGNORECASE,
        ),
    ),
    (
        # ngspice's own text when a `.include`/`.inc` target does not
        # resolve, e.g. `Error: Could not find include file 07-reference.spice`
        # (verified against ngspice 46). Its own line is the whole diagnosis,
        # but everything that follows it -- every device the missing file
        # would have defined, then every `.meas` that found no vector -- reads
        # like a broken circuit rather than a missing file, so without its own
        # code the corner surfaces only as `measurement`/`unavailable_
        # measurement` rows indistinguishable from a real regression (issue
        # #2485). Classified ahead of the generic `netlist` code below: this
        # is the more specific reading of the same class of failure.
        "missing_include",
        re.compile(
            # The second form is ngspice 42's wording for the same failure
            # (`.include filename missing`, issue #2926).
            r"^\s*Error:\s*Could not find include file"
            r"|^\s*(?:Error:\s*)?\.inc(?:lude)?\s+filename\s+missing",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        # ngspice's own text when a `.meas`/`.print` reference names a node
        # or branch ngspice's current plot has no vector for, e.g.
        # `Error: no such vector as v(mid).` (verified against ngspice 46,
        # issue #2521). This fires for *both* of two causes ngspice's log
        # gives no way to tell apart: the name is a genuine typo/dead node,
        # or the vector exists but fell outside the saved set -- e.g. a
        # restrictive `.save` card the netlist body carries, from before
        # `_write_corner_deck`'s own `save all` started restoring
        # the full set by default, or (under `options.save_mode: "netlist"`,
        # issue #2732) a node the body's own `.save` deliberately
        # excluded. Verified empirically: a vector genuinely absent from the
        # circuit and a vector merely unsaved both produce the identical
        # `no such vector as ...` line -- there is no ngspice-side signal
        # to distinguish them, so this code names the *symptom*
        # ("nothing came back for this name") rather than inventing an
        # unreliable heuristic about the cause. It is emitted *in addition
        # to* the per-measurement generic `measurement` diagnostic (see
        # `_run_corner`), not instead of it -- this is strictly more
        # specific information layered on top.
        "no_such_vector",
        re.compile(r"^Error:\s*no such vector as", re.IGNORECASE | re.MULTILINE),
    ),
    (
        # ngspice aborts the whole file at its 99th-plus `par()` call: `ERROR:
        # More than 99 function calls to par()` (verified against the ngspice
        # binary's own string table, issue #4084). Every `.meas` then reports
        # only the generic `produced no value`, so this names the cap and the
        # workaround. Ahead of the generic `netlist` entry, which would not
        # match it anyway; the per-measurement errors stay alongside.
        "par_call_cap",
        re.compile(
            r"^\s*(?:Error:\s*)?More than \d+ function calls to par\(\)",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "netlist",
        re.compile(
            r"^Error:\s*.*\b(syntax|unknown|undefined|parse|subckt)\b",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        # ngspice's own text when a `.model ... level = N` card names a MOS
        # level this binary was not built with, e.g. ASAP7's BSIM-CMG
        # `level = 72` on a stock ngspice (`Only MOS device levels
        # 1-6,8-10,14,49,54-58,60,68,73 are supported in this binary`,
        # issue #2814). It is a missing *capability*, not a netlist or bin
        # problem, so it gets its own code and (see `classify_diagnostics`)
        # suppresses the misleading `model_bin_range` follow-on error.
        "unsupported_model_level",
        re.compile(
            r"^.*Only MOS device levels .* supported in this binary",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        # ngspice rejecting a compiled `.osdi` whose OSDI ABI it cannot
        # load, e.g. `NGSPICE only supports OSDI v0.3 but "x.osdi" targets
        # v0.4!` (ngspice < 44 against an OpenVAF-Reloaded module).
        "osdi_abi_mismatch",
        re.compile(r"NGSPICE only supports OSDI v\d+\.\d+ but", re.IGNORECASE),
    ),
    (
        # `Error: Library <x>.osdi couldn't be loaded!` -- the module file is
        # unreadable or not a shared library this ngspice can dlopen (wrong
        # platform, or built against another OSDI runtime).
        "osdi_load_failed",
        re.compile(
            r"^Error:\s*Library\s+.*\.osdi\s+couldn't be loaded",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        # ngspice's own diagnostic when a BSIM model card's per-instance
        # width *bin range* is exceeded, e.g. gf180mcu's undocumented
        # ~100 um ceiling on `nfet_06v0`/`pfet_06v0` (issue #1214). The raw
        # message says nothing about width or even that a model was
        # matched by name at all -- on its own it reads as "wrong device
        # name" or "model library did not load", pointing away from the
        # actual cause. `_diagnose_modelname_error` inspects the netlist's
        # own device instances to name a likely culprit before falling
        # back to ngspice's raw line.
        "model_bin_range",
        sim_bin_range.MODELNAME_ABORT_RE,
    ),
    (
        # The generic shapes of an ngspice deck abort (issue #3879): `Error
        # on line N ...` followed by `Simulation interrupted due to error!`,
        # or `fatal error in ngspice`, or the library-parse form `Error in
        # netlist line no. N, new internal line no. M:` (issue #4603).
        # Last on purpose: every specific
        # pattern above names a cause, so this one is only the fallback cause
        # (`classify_diagnostics` drops it when a specific fatal code was
        # already classified). The message is the first matching log line.
        "ngspice_fatal",
        re.compile(
            r"^[ \t]*Error on line \d+"
            r"|^[ \t]*Error in netlist line no\. \d+"
            r"|Simulation interrupted due to error"
            r"|fatal error in ngspice",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
)

#: Causes that supersede the `model_bin_range` reading of the same abort: a
#: rejected MOS level (#2814) and a mis-parsed title line (#5433) both make
#: ngspice say "could not find a valid modelname" with no bin range involved.
#: `model_bin_range` is itself a specific code, so the "a specific fatal code
#: already matched" rule in `sim.classify_diagnostics` cannot drop it.
_BIN_RANGE_SUPERSEDERS = frozenset({"unsupported_model_level", "netlist_title_line"})
