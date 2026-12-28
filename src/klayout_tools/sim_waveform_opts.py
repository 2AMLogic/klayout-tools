"""Waveform-artifact options for ``klt sim`` (issues #3211, #5112).

``options.waveform_max_bytes`` caps the rawfile size converted to the
``waveform.raw.json`` artifact; ``options.waveform_decimate`` thins the points
written to that artifact; ``options.waveform_vectors`` (issue #8317) selects
which vectors it carries, a saved device current included (issue #10026).
Kept out of :mod:`klayout_tools.sim` so the size ratchet on that module
does not grow.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import IO, Any

from ._jsonnum import is_int
from .sim_errors import SimError

#: Default for ``options.waveform_max_bytes`` (issue #3211): the largest
#: ``waveform.raw`` klt will convert to the ``waveform.raw.json`` artifact.
#: The conversion materializes the whole ASCII rawfile in memory, so an
#: unbounded transient can be OOM-killed with no diagnostic; above this size
#: the corner keeps its measurements and gets a ``waveform_too_large`` warning.
DEFAULT_WAVEFORM_MAX_BYTES = 1024**3


def validate_max_bytes(options: dict[str, Any]) -> int | None:
    """Validate ``options.waveform_max_bytes`` (issue #3211).

    Returns the cap in bytes (:data:`DEFAULT_WAVEFORM_MAX_BYTES` when the key
    is omitted); an explicit ``null`` disables the guard and returns ``None``.
    """
    if "waveform_max_bytes" not in options:
        return DEFAULT_WAVEFORM_MAX_BYTES
    value = options["waveform_max_bytes"]
    if value is None:
        return None
    if not is_int(value) or value < 1:
        raise SimError(
            "options.waveform_max_bytes must be a positive integer byte count "
            f"or null to disable the guard (got {json.dumps(value, default=repr)})"
        )
    return value


def validate_decimate(options: dict[str, Any]) -> int | None:
    """Validate ``options.waveform_decimate`` (issue #5112).

    Returns the stride ``k`` (keep every k-th point of ``waveform.raw.json``,
    always including the first and last), or ``None`` when the key is absent.
    """
    if "waveform_decimate" not in options:
        return None
    value = options["waveform_decimate"]
    if not is_int(value) or value < 1:
        raise SimError(
            "options.waveform_decimate must be a positive integer stride "
            f"(got {json.dumps(value, default=repr)})"
        )
    return value


def validate_vectors(
    options: dict[str, Any], *, want_waveforms: bool, engine: str
) -> tuple[str, ...]:
    """Validate ``options.waveform_vectors`` (issue #8317).

    Returns the de-duplicated, lower-cased vector names (ngspice folds names
    to lower case), or ``()`` when the key is absent. A saved device current
    is accepted in either spelling -- the artifact's ``i(@dev[param])`` or
    ngspice's own ``@dev[param]`` -- and is echoed as listed; the deck
    writes the operand ngspice takes (:func:`write_operand`, issue #10026).
    The list selects what the ngspice ``write`` puts in ``waveform.raw`` --
    and so what ``waveform.raw.json`` carries and what
    ``waveform_max_bytes`` judges -- without touching the resident (saved)
    set that measurements read, so it composes with every ``save_mode`` and
    with ``save_vectors``.
    """
    if "waveform_vectors" not in options:
        return ()
    value = options["waveform_vectors"]
    if not isinstance(value, list) or not value:
        raise SimError(
            "options.waveform_vectors must be a non-empty array of ngspice "
            'vector names (e.g. ["v(out)", "i(vdd)"])'
        )
    vectors: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip() or len(entry.split()) != 1:
            raise SimError(
                "options.waveform_vectors entries must be non-empty vector-name "
                "strings without whitespace"
            )
        name = entry.strip().lower()
        if name not in vectors:
            vectors.append(name)
    if not want_waveforms:
        raise SimError(
            "options.waveform_vectors selects the vectors of the waveform "
            "artifact, so it requires options.waveforms: true (or --plot)"
        )
    if engine != "ngspice":
        raise SimError(
            f'options.waveform_vectors is not supported for engine "{engine}": '
            "Xyce writes its rawfile itself (-r), with no selectable vector list"
        )
    return tuple(vectors)


#: The waveform artifact's name for a device current the netlist saved as
#: ``.save @dev[param]`` (``i(@m.xdut.m1[id])``). ngspice's ``write`` refuses
#: that spelling ("no such function as i") and takes the bare ``@dev[param]``
#: (verified on ngspice 47; issue #10026).
_WRAPPED_DEVICE_RE = re.compile(r"i\((@[^()\s]+)\)")


def write_operand(vector: str) -> str:
    """The operand ngspice's ``write`` takes for a listed ``vector``: itself,
    except that the artifact's spelling of a device current (``i(@dev[param])``)
    becomes the native ``@dev[param]``, hierarchy, brackets and leading ``@``
    intact (issue #10026)."""
    match = _WRAPPED_DEVICE_RE.fullmatch(vector)
    return match.group(1) if match else vector


def write_command(raw_path: str, vectors: tuple[str, ...]) -> str:
    """The ngspice ``write`` line for the main rawfile: every vector of the
    current plot, or only ``vectors`` (plus the scale, which ngspice always
    writes) when ``options.waveform_vectors`` selected some (issue #8317).
    Each name is written as its :func:`write_operand`, once."""
    operands = dict.fromkeys(write_operand(vector) for vector in vectors)
    return " ".join(("write", raw_path, *operands))


def write_points(handle: IO[str], points: Iterable[Any], decimate: int | None) -> None:
    """Stream ``points`` into ``handle`` as JSON array items.

    With ``decimate`` = k only every k-th point is written, plus the final
    point; ``None`` (or 1) writes every point unchanged.
    """
    stride = decimate or 1
    written = 0
    last = None
    for index, point in enumerate(points):
        if index % stride:
            last = point
            continue
        last = None
        handle.write((", " if written else "") + json.dumps(point))
        written += 1
    if last is not None:
        handle.write(", " + json.dumps(last))


def report_field(
    decimate: int | None, artifacts: dict[str, Any], vectors: tuple[str, ...] = ()
) -> dict[str, Any]:
    """The applied stride, present only when the waveform was actually
    decimated, and the applied ``waveform_vectors`` selection (issue #8317),
    present whenever the corner's deck applied one -- the echo an off-host
    client checks to tell a supporting worker from one that ignored it."""
    fields: dict[str, Any] = {}
    if decimate is not None and "waveform" in artifacts:
        fields["waveform_decimate"] = decimate
    if vectors:
        fields["waveform_vectors"] = list(vectors)
    return fields
