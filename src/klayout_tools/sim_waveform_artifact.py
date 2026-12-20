"""The ``waveform.raw`` -> ``waveform.raw.json`` artifact step of ``klt sim``.

Moved out of :mod:`klayout_tools.sim` (issue #8317) so that module stays
inside its size ratchet; ``sim._persist_waveform_artifact`` is the same
function as :func:`persist_artifact`. Also owns the two corner diagnostics of
``options.waveform_vectors``: a selected write ngspice refused, whether or
not its log names the vector (:func:`missing_vector_diagnostics`, issue
#10026), and the hint of the ``waveform_too_large`` warning, which depends
on what the request may still change (:func:`too_large_hint`).
"""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any

from .sim_noise import noise_representation
from .sim_raw import persist_waveform_with_header

#: ``sim.WAVEFORM_TOO_LARGE_CODE``: the main rawfile was over
#: ``options.waveform_max_bytes``, so the JSON conversion was skipped.
TOO_LARGE_CODE = "waveform_too_large"

#: A selected ``options.waveform_vectors`` name ngspice could not resolve, so
#: its ``write`` produced no ``waveform.raw`` at all (issue #8317).
VECTORS_MISSING_CODE = "waveform_vectors_missing"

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
    """A ``waveform_vectors_missing`` warning when the selected ``write``
    left no rawfile because ngspice could not find a named vector.

    ngspice refuses the whole ``write`` on one unknown operand, so the corner
    has no waveform at all; its measurements (resident vectors, evaluated in
    the engine or from their own rawfiles) are unaffected, hence a warning.
    The warning names each selected vector the log reports as unavailable;
    when the write failed under a spelling the log does not echo back
    (issue #10026), it names the whole selection instead. Empty when nothing
    was selected, the rawfile exists, or the log carries neither an
    unavailable vector nor the write's own verdict (a run that never reached
    the ``write`` already carries its own diagnostic).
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
