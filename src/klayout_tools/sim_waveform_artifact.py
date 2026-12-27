"""The ``waveform.raw`` -> ``waveform.raw.json`` artifact step of ``klt sim``.

Moved out of :mod:`klayout_tools.sim` (issue #8317) so that module stays
inside its size ratchet; ``sim._persist_waveform_artifact`` is the same
function as :func:`persist_artifact`. Also owns the warning for recognized
selected write failures (:func:`missing_vector_diagnostics`, issue #10026),
the warning for explicit ``options.save_vectors`` entries ngspice resolved to
no usable samples (:func:`unresolved_save_vector_diagnostics`, issue #11331)
and the hint of the ``waveform_too_large`` warning, which depends on what the
request may still change (:func:`too_large_hint`).
"""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any

from .sim_errors import SimError
from .sim_noise import noise_representation
from .sim_raw import persist_waveform_with_header, read_rawfile_variable_table

#: ``sim.WAVEFORM_TOO_LARGE_CODE``: the main rawfile was over
#: ``options.waveform_max_bytes``, so the JSON conversion was skipped.
TOO_LARGE_CODE = "waveform_too_large"

#: A selected write produced no waveform and ngspice logged a recognized
#: failure (issues #8317 and #10026).
VECTORS_MISSING_CODE = "waveform_vectors_missing"

#: An explicit ``options.save_vectors`` entry ngspice resolved to no usable
#: samples: absent from the rawfile, a ``dims=0`` zero-filled placeholder, or
#: named by a ``write`` that then produced no rawfile (issue #11331).
SAVE_VECTOR_UNRESOLVED_CODE = "save_vector_unresolved"

#: ngspice's ``checkvalid`` warning for a ``write`` operand that is not a
#: vector of the current plot (verified against ngspice 42 and 47).
_UNAVAILABLE_RE = re.compile(r"vector (\S+) is not available", re.IGNORECASE)

#: ngspice's verdict on a ``write`` whose every operand failed
#: ``checkvalid``, whatever spelling it echoed for them (verified against
#: ngspice 47).
_NO_WRITABLE_RE = re.compile(r"no writable vector found", re.IGNORECASE)


def _log_names(vector: str) -> set[str]:
    """The spellings ngspice's log may use for ``vector``: ``v(x)`` is
    reported as ``x``, ``i(x)`` as ``x#branch``, and the artifact's
    ``i(@dev[param])`` as its write operand ``@dev[param]`` (issue #10026).
    For an indexed vector such as ``m.xdut.m1[id]``, ngspice can report the
    base name alone. On ngspice 42 this may be the only write diagnostic.
    """
    match = re.fullmatch(r"([vi])\((.+)\)", vector)
    if match is None:
        indexed = re.fullmatch(r"([^@\[\]()]+)(?:\[[^\[\]]+\])+", vector)
        return {vector, indexed.group(1)} if indexed else {vector}
    kind, name = match.groups()
    if name.startswith("@"):
        return {vector, name}
    return {vector, name if kind == "v" else f"{name}#branch"}


def clear_stale(raw_path: str | None) -> None:
    """Remove a ``waveform.raw`` left in the corner directory by an earlier
    run, before the engine starts. Otherwise a ``write`` that writes nothing
    (an unknown ``options.waveform_vectors`` name, issue #8317) would leave the
    previous run's waveform to be reported as this one's."""
    if raw_path is not None:
        with contextlib.suppress(FileNotFoundError):
            os.remove(raw_path)


def too_large_hint(save_mode: str, vectors: tuple[str, ...]) -> str:
    """The remedies the ``waveform_too_large`` warning names.

    Only ``options.waveform_vectors`` shrinks the artifact without changing
    the run, so it comes first. ``options.save_vectors`` is offered only
    under the default ``save_mode`` -- it is refused alongside ``"netlist"``.
    """
    if vectors:
        first = "list fewer options.waveform_vectors"
    else:
        first = (
            "set options.waveform_vectors to the signals you want as the "
            "waveform (measurements keep every saved vector)"
        )
    if save_mode == "all":
        first += ", or options.save_vectors to also shrink the saved set"
    return (
        f"To shrink it, {first}; changing the run itself, widen the tran "
        "step (tstep/tmax in analysis.args) or shorten tstop; or "
        "raise/disable options.waveform_max_bytes"
    )


def persist_artifact(
    raw_path: str,
    raw_size: int,
    waveform_max_bytes: int | None,
    analysis: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    noise_fields: dict[str, str],
    waveform_decimate: int | None = None,
    *,
    save_mode: str = "all",
    vectors: tuple[str, ...] = (),
) -> str | None:
    """Convert ``raw_path`` to its ``waveform.raw.json`` artifact and return
    that path, or ``None`` when ``raw_size`` is over ``waveform_max_bytes``
    (issue #3211). Past the cap, append a ``waveform_too_large`` warning.
    Otherwise stream the points and use the header to classify noise units.

    Under ``options.waveform_vectors`` the rawfile already holds only the
    selected vectors, so the cap is judged on the exported subset.
    """
    if waveform_max_bytes is not None and raw_size > waveform_max_bytes:
        # Keep the raw file and every measurement; only the JSON conversion
        # is skipped.
        diagnostics.append(
            {
                "severity": "warning",
                "code": TOO_LARGE_CODE,
                "message": (
                    f"waveform.raw is {raw_size} bytes, over "
                    f"options.waveform_max_bytes ({waveform_max_bytes}); "
                    "skipped the waveform.raw.json conversion (the raw "
                    "file is kept at artifacts.raw, measurements are "
                    "unaffected). " + too_large_hint(save_mode, vectors)
                ),
            }
        )
        return None
    waveform_path, header = persist_waveform_with_header(raw_path, waveform_decimate)
    if analysis.get("kind") == "noise":
        noise_fields["noise_representation"] = noise_representation(header)
    return waveform_path


_SAVED_SET_HINT = (
    "Check the spelling, and that the vector is saved: under "
    'save_mode "netlist" or options.save_vectors only the saved set exists'
)


def missing_vector_diagnostics(
    vectors: tuple[str, ...], raw_path: str | None, log_text: str
) -> list[dict[str, str]]:
    """Warn when a selected ``write`` leaves no rawfile and the log identifies
    a matching unavailable vector or reports ``no writable vector found``.

    The ``waveform_vectors_missing`` warning names the matching selectors
    when available and the whole selection otherwise (issue #10026).
    Measurements read the resident vectors or their own rawfiles, so grading
    is unaffected. When both log signals are absent, return an empty list and
    leave any simulation diagnostics in place.
    """
    if not vectors or raw_path is None or os.path.isfile(raw_path):
        return []
    named = {m.lower() for m in _UNAVAILABLE_RE.findall(log_text)}
    missing = [vector for vector in vectors if _log_names(vector) & named]
    if missing:
        return [
            {
                "severity": "warning",
                "code": VECTORS_MISSING_CODE,
                "message": (
                    "options.waveform_vectors names "
                    + ", ".join(missing)
                    + ", which ngspice could not find in the analysis plot, "
                    "so no waveform was written (measurements are "
                    "unaffected). " + _SAVED_SET_HINT
                ),
            }
        ]
    if not _NO_WRITABLE_RE.search(log_text):
        return []
    return [
        {
            "severity": "warning",
            "code": VECTORS_MISSING_CODE,
            "message": (
                "options.waveform_vectors selected "
                + ", ".join(vectors)
                + ", but ngspice wrote no waveform: its write reported "
                "'no writable vector found' without naming the selection it "
                "rejected (measurements are unaffected). " + _SAVED_SET_HINT
            ),
        }
    ]


#: The naming the unresolved-selector warning points at (verified against
#: ngspice 47). ngspice checks nothing on a ``save`` card: a name it cannot
#: resolve is dropped from the saved set without a log line.
_NATIVE_NAMES_HINT = (
    "Check the spelling against ngspice's native names: a voltage-source "
    "current is i(v.<instance>.<source>) inside a subcircuit and i(<source>) "
    "at the top level; a device parameter is "
    "@<type>.<instance>.<device>[<param>] inside a subcircuit and "
    "@<device>[<param>] at the top level; a node is v(<node>)"
)


def _plot_names(selector: str) -> set[str]:
    """The names a ``save`` selector may take in the plot: itself, and for a
    device parameter ``@dev[param]`` the type-prefixed spelling ngspice
    gives it -- ``i(...)`` for a current, ``v(...)`` for a voltage (verified
    against ngspice 47)."""
    names = {selector}
    if selector.startswith("@"):
        names.update((f"i({selector})", f"v({selector})"))
    return names


def _unresolved_warning(selectors: list[str], outcome: str) -> dict[str, str]:
    return {
        "severity": "warning",
        "code": SAVE_VECTOR_UNRESOLVED_CODE,
        "message": (
            "options.save_vectors names "
            + ", ".join(selectors)
            + ", which ngspice did not resolve to usable samples: "
            + outcome
            + " (measurements are unaffected). "
            + _NATIVE_NAMES_HINT
        ),
    }


#: The *empty* form's outcome (issue #11331): a ``dims=0`` placeholder column.
_EMPTY_OUTCOME = (
    "each was written only as a zero-filled empty placeholder "
    "(dims=0 in waveform.raw), not as a signal"
)


def _checked_save_vectors(
    save_vectors: tuple[str, ...],
    waveform_vectors: tuple[str, ...],
    raw_path: str,
) -> list[str]:
    """The explicit ``save_vectors`` entries whose presence the rawfile must
    show; empty when there is nothing to check.

    Under ``options.waveform_vectors`` the selected ``write`` puts only that
    list (plus the scale) in ``waveform.raw``, so a saved vector that is
    merely unexported is absent by design and only the entries the selection
    also exports remain. A selected write that produced no rawfile is
    :func:`missing_vector_diagnostics`' to report.
    """
    if not waveform_vectors:
        return list(save_vectors)
    exported: set[str] = set()
    for vector in waveform_vectors:
        exported |= _plot_names(vector)
    checked = [s for s in save_vectors if _plot_names(s) & exported]
    return checked if os.path.isfile(raw_path) else []


def _absent_and_empty(
    candidates: list[str], raw_path: str
) -> tuple[list[str], list[str]] | None:
    """``(absent, empty)`` read from the rawfile's ``Variables:`` table, or
    ``None`` when the file could not be read (which is no evidence)."""
    try:
        names, placeholders = read_rawfile_variable_table(raw_path)
    except SimError:
        return None
    absent: list[str] = []
    empty: list[str] = []
    for selector in candidates:
        listed = _plot_names(selector) & names
        if not listed:
            absent.append(selector)
        elif listed <= placeholders:
            empty.append(selector)
    return absent, empty


def _log_refused(candidates: list[str], log_text: str) -> list[str]:
    """The candidates ngspice's ``checkvalid`` named while refusing the
    whole-plot ``write``; one it did not name is left alone."""
    named = {m.lower() for m in _UNAVAILABLE_RE.findall(log_text)}
    return [s for s in candidates if _log_names(s) & named]


def unresolved_save_vector_diagnostics(
    save_vectors: tuple[str, ...],
    waveform_vectors: tuple[str, ...],
    raw_path: str | None,
    log_text: str,
) -> list[dict[str, str]]:
    """Warn for each explicit ``options.save_vectors`` entry that resolved to
    no usable samples (issue #11331).

    ngspice accepts a ``save`` card without checking it. A selector it
    cannot name is dropped from the saved set without a log line, or -- for
    a device parameter, when another one resolved -- kept as a ``dims=0``
    column of zeros; either way the corner passes with an ordinary-looking
    zero column or a silently absent signal. The rawfile's ``Variables:``
    table is the evidence: an entry is *absent* when none of its
    :func:`_plot_names` is listed, and *empty* when every listed name is a
    ``dims=0`` placeholder. A vector that is genuinely zero-valued carries
    no ``dims`` field, so it is never mistaken for one.

    With no rawfile, ngspice refused the whole plot and its log names the
    entry (:func:`_log_refused`). The result is at most two warnings, one
    per form, each naming its selectors. Measurements and grading are
    unaffected -- the caller attaches it after the corner is graded.
    """
    if not save_vectors or raw_path is None:
        return []
    candidates = _checked_save_vectors(save_vectors, waveform_vectors, raw_path)
    if not candidates:
        return []
    if not os.path.isfile(raw_path):
        refused = _log_refused(candidates, log_text)
        if not refused:
            return []
        return [
            _unresolved_warning(
                refused,
                "ngspice reported each 'not available or has zero length' and "
                "then wrote no waveform.raw",
            )
        ]
    found = _absent_and_empty(candidates, raw_path)
    if found is None:
        return []
    absent, empty = found
    diagnostics: list[dict[str, str]] = []
    if absent:
        diagnostics.append(
            _unresolved_warning(
                absent,
                "each is absent from waveform.raw, so nothing was captured for it",
            )
        )
    if empty:
        diagnostics.append(_unresolved_warning(empty, _EMPTY_OUTCOME))
    return diagnostics


#: Every code this module attaches after a corner is graded -- its whole
#: contribution to ``sim._GRADING_MARKER_CODES``.
POST_GRADING_CODES = (VECTORS_MISSING_CODE, SAVE_VECTOR_UNRESOLVED_CODE)


def post_grading_diagnostics(
    save_vectors: tuple[str, ...],
    waveform_vectors: tuple[str, ...],
    raw_path: str | None,
    log_text: str,
    engine: str,
) -> list[dict[str, str]]:
    """The waveform warnings ``sim._run_corner`` attaches once a corner is
    graded: :func:`missing_vector_diagnostics`, then -- for ngspice, the only
    engine ``options.save_vectors`` is accepted for --
    :func:`unresolved_save_vector_diagnostics`."""
    return [
        *missing_vector_diagnostics(waveform_vectors, raw_path, log_text),
        *(
            unresolved_save_vector_diagnostics(
                save_vectors, waveform_vectors, raw_path, log_text
            )
            if engine != "xyce"
            else ()
        ),
    ]
