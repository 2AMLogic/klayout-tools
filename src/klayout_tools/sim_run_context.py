"""``$KLT_SIM_RUN_CONTEXT``: the caller's label for the job enclosing a
``klt sim`` corner run, echoed on the report as ``environment.run_context``
(issue #12426).

A CI or batch job that runs ``klt sim`` on its own host gets a corner report
naming the backend and the engine host, but nothing naming *the job* -- so
once the report is copied out of the job's workspace, its reader needs a
separate mapping to find the scheduler's record. This module lets the job set
that label once in its environment:

    KLT_SIM_RUN_CONTEXT='{"job_id":"ci-12426","attempt":"002"}' klt sim ...

and every corner report the job produces carries it, verbatim, as
``environment.run_context``. The variable is read on every call, never cached
at import time, so a library caller or a test can set and clear it between
sweeps. Unset, or set to the empty or whitespace-only string a shell env file
produces, no field is written and the report is byte-identical to before.

The label is **unauthenticated**: it is the caller's own claim, checked
against nothing. It never touches the request, so ``request_identity``, the
corner ids, the measurements and the verdict are the same with any label or
with none; it is never merged into the ``environment`` block it sits in, so a
``job_id`` key cannot reach ``corners[].job_id`` (the batch fleet's own job
attribution, issue #11576) or ``environment.remote``, and a ``backend`` or
``engine_host`` key cannot override the fields that record what ran.

A value that is not a flat JSON object is an application error
(:class:`~klayout_tools.sim_errors.SimError`, exit 1) raised before any
corner is dispatched: a label that silently went missing would defeat the
point of setting it.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

from .sim_errors import SimError

RUN_CONTEXT_ENV = "KLT_SIM_RUN_CONTEXT"

#: Longest raw value accepted, in characters once stripped: a label to look a
#: job up by, not a payload. Keeps every report that carries one small.
MAX_RUN_CONTEXT_CHARS = 4096


def _refuse_constant(name: str) -> Any:
    """``NaN`` and ``Infinity``, which Python's decoder accepts but no JSON
    reader is promised: refused as the invalid JSON they are."""
    raise ValueError(f"{name} is not valid JSON")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate names before a later value can hide an earlier one."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _is_scalar(value: Any) -> bool:
    """A string, a finite number, a boolean or ``null`` -- the values a flat
    label is made of. Nesting is refused so the field stays one level deep,
    and an overflowing literal such as ``1e400`` (``inf`` to the decoder)
    never reaches a writer that would emit it as ``Infinity``."""
    if value is None or isinstance(value, (str, bool, int)):
        return True
    return isinstance(value, float) and math.isfinite(value)


def run_context_environment() -> dict[str, Any]:
    """``{"run_context": <object>}`` when ``$KLT_SIM_RUN_CONTEXT`` names a
    job, ``{}`` when it is unset or blank -- the fragment the corner report's
    ``environment`` block is updated with.

    The object is echoed as parsed: keys in the caller's order, every string
    exactly as written (``"002"`` stays ``"002"``). Raises
    :class:`~klayout_tools.sim_errors.SimError` naming the variable when the
    value is longer than :data:`MAX_RUN_CONTEXT_CHARS`, is not JSON, is JSON
    but not an object, repeats a key, or holds a nested or non-finite value.
    """
    raw = os.environ.get(RUN_CONTEXT_ENV)
    if raw is None or not raw.strip():
        return {}
    text = raw.strip()
    if len(text) > MAX_RUN_CONTEXT_CHARS:
        raise SimError(
            f"{RUN_CONTEXT_ENV} must be at most {MAX_RUN_CONTEXT_CHARS} "
            f"characters (got {len(text)})"
        )
    try:
        context = json.loads(
            text, parse_constant=_refuse_constant, object_pairs_hook=_unique_object
        )
    except (ValueError, RecursionError) as exc:
        raise SimError(f"{RUN_CONTEXT_ENV} must be a JSON object ({exc})") from exc
    if not isinstance(context, dict):
        raise SimError(
            f"{RUN_CONTEXT_ENV} must be a JSON object (got {type(context).__name__})"
        )
    nested = next(
        (key for key, value in context.items() if not _is_scalar(value)), None
    )
    if nested is not None:
        raise SimError(
            f"{RUN_CONTEXT_ENV} values must be strings, finite numbers, "
            f"booleans or null ({nested!r} is not)"
        )
    return {"run_context": context}
