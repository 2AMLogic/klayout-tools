"""A kept corner's measured values, serialized independently of the log (#11324).

The bytes of ``ngspice.log`` / ``xyce.log`` depend on the runner's ``klt``
version, not only on the circuit and the engine: 0.10.0 frames every ``expr``
measurement with ``klt_expr_begin`` / ``klt_expr_end`` lines (#7794), so a
manifest that pins a log by sha256 stops reproducing -- and, once the original
object is gone, verifying -- as soon as the fleet's runner is upgraded, even
when every measured value is bit-identical.

With ``options.keep_artifacts`` a corner that has measurements therefore also
writes ``values.json`` beside the log and lists it under ``artifacts.values``:
one JSON document holding each measurement's name and ``value`` and nothing
else. It is derived from the graded results, never from the log, so the same
values give the same bytes whatever framed them. :func:`serialize` is the
whole serialization; :data:`FORMAT_VERSION` changes with it (docs/cli/sim.md,
"Values artifact").
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

from ._jsonnum import is_finite_number

#: The document's ``format`` and ``format_version``: the serialization is
#: versioned by these, never by the ``klt`` release that wrote it.
FORMAT = "klt_sim_values"
FORMAT_VERSION = 1

#: The file inside the corner's artifact directory, and the additive
#: ``corners[].artifacts`` key that names it.
FILENAME = "values.json"
KEY = "values"

#: Post-grading ``warning`` when the file could not be written.
WRITE_FAILED_CODE = "values_artifact_failed"


def _value(value: Any) -> Any:
    """The document's JSON value for one measurement's ``value``.

    A finite number is written as JSON writes it for the report (Python's
    shortest round-trip ``repr``), so no digit the report carries is lost.
    ``None`` is ``null``. A non-finite float becomes the report's own token
    as a string, since strict JSON has no literal for it.
    """
    if value is None or is_finite_number(value):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    raise TypeError(f"{value!r} is neither a number nor null")


def serialize(measurements: list[dict[str, Any]]) -> bytes:
    """The canonical ``values.json`` bytes of one corner's ``measurements[]``.

    Format 1 is a UTF-8 JSON object, indented two spaces, keys sorted by
    Unicode code point (so measurements are sorted by name), ASCII-only,
    ending in one newline::

        {"format": "klt_sim_values", "format_version": 1, "values": {<name>: <value>}}

    Nothing but the names and the values is written. Names must be unique:
    :func:`klayout_tools.sim_validate` refuses duplicates, and an object
    could not hold one without losing a measurement.
    """
    values: dict[str, Any] = {}
    for row in measurements:
        name = row["name"]
        if not isinstance(name, str):
            raise TypeError(f"measurement name {name!r} is not a string")
        if name in values:
            raise ValueError(f"measurement name {name!r} is declared more than once")
        values[name] = _value(row.get("value"))
    document = {"format": FORMAT, "format_version": FORMAT_VERSION, "values": values}
    text = json.dumps(
        document, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False
    )
    return (text + "\n").encode("utf-8")


def persist(
    corner_dir: str,
    measurements: list[dict[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> dict[str, Any]:
    """Write a kept corner's ``values.json`` and return its ``artifacts`` entry.

    Empty for a corner with no measurements: there is no table to pin. A
    write that fails leaves ``{KEY: None}`` plus one post-grading ``warning``,
    because the verdict is settled and only the evidence is missing.
    """
    if not measurements:
        return {}
    path = os.path.join(corner_dir, FILENAME)
    try:
        payload = serialize(measurements)
        with open(path, "wb") as handle:
            handle.write(payload)
    except (OSError, TypeError, ValueError) as exc:
        diagnostics.append(
            {
                "severity": "warning",
                "code": WRITE_FAILED_CODE,
                "message": f"could not write the values artifact {FILENAME}: {exc}",
            }
        )
        return {KEY: None}
    return {KEY: path}


def retain_available(
    corners: Iterable[dict[str, Any]], is_available: Callable[[str], bool]
) -> None:
    """Clear unavailable values paths while preserving an older runner's absent key."""
    for corner in corners:
        artifacts = corner.get("artifacts")
        if isinstance(artifacts, dict) and KEY in artifacts:
            path = artifacts[KEY]
            if not isinstance(path, str) or not is_available(path):
                artifacts[KEY] = None


def _holds_values_of(corner: dict[str, Any], path: str) -> bool:
    """Whether ``path`` holds, byte for byte, the document of ``corner``."""
    try:
        with open(path, "rb") as handle:
            return handle.read() == serialize(corner["measurements"])
    except (OSError, KeyError, TypeError, ValueError):
        return False


def retain_unchanged(corners: Iterable[dict[str, Any]]) -> None:
    """Keep a replayed corner's values path only while the file is still its own.

    A saved result can outlive its file: the file may be removed, or another
    run into the same output directory may overwrite it with other values.
    Either way the path is cleared, as for a file that was never retained.
    """
    for corner in corners:
        retain_available([corner], partial(_holds_values_of, corner))
