"""``klt eval``: score a candidate against a per-block descriptor, in one call.

Pure orchestration -- this module never re-implements DRC/LVS/sim/metrics/
synthesis/place-and-route logic. It imports and calls the existing library
entry points (:func:`~klayout_tools.drc.run_drc`, :func:`~klayout_tools.lvs.run_lvs`,
:func:`~klayout_tools.sim.run_sim`,
:func:`~klayout_tools.layout_metrics.layout_metrics_report`,
:func:`~klayout_tools.functional_verification.run_functional_verification`,
:func:`~klayout_tools.synthesize.run_synthesize`,
:func:`~klayout_tools.place_and_route.run_place_and_route`)
the same way ``klt drc``/``klt lvs``/``klt sim``/``klt layout-metrics``/
``klt functional-verification``/``klt synthesize``/``klt place-and-route``
themselves do, and reconciles their separate exit-code vocabularies into one
envelope:

    {
        "schema_version": 1,
        "valid": false,
        "gates": [{"check": "drc", "name": "drc", "status": "fail",
                    "exit_code": 3, "count": 3}],
        "objective": {"name": "area_um2", "value": 1240.5,
                      "polarity": "minimize"},
        "metrics": {}
    }

This is the "scorer" an agent needs to hill-climb blindly across hundreds of
turns (issue #387): a hard ``valid`` gate that can't be argued with, plus one
scalar ``objective`` with a declared polarity so two candidates can be
compared without domain knowledge.

The pure grading half -- per-check status derivation, dotted-metric extraction
and the gates/objective/metrics section evaluation -- lives in
:mod:`klayout_tools.eval_status`, a leaf this module imports (issue #8265).
Everything that touches the filesystem, substitutes ``${name}`` candidate
values or invokes another verb's runner stays here.

Descriptor-driven, never hardcoded
-----------------------------------

Which checks constitute the gate, and what the objective is, come from a
*descriptor* document -- never a fixed check list baked into this module.
That is what lets this verb generalise beyond its original four analog
checks (``drc``/``lvs``/``sim``/``layout-metrics``) to digital-flow checks
without reshaping anything: ``functional-verification`` (Epic #391 Phase 3)
joined the set as one new entry in :data:`_INVOKE_FNS` plus one in
:data:`klayout_tools.eval_status.DEFAULT_STATUS_FNS`, and its
``status: "pass"``/``"fail"`` collapses
into ``valid`` exactly the way ``drc``'s ``clean``/``violations`` already
does. ``synthesize`` and ``place-and-route`` (Epic #391 Phase 5) join the
same way, wiring the digital synth/P&R metric surfaces (cell count/area,
wirelength/slack/DRC) into the identical descriptor-driven gate/objective/
metrics contract an analog descriptor already uses: a digital descriptor is
not a different shape, just a different set of ``check`` names strung
together (``synthesize`` -> ``functional-verification`` -> ``place-and-route``
-> ``drc``/``layout-metrics``, the last two over the P&R-produced GDS), each
a new entry in :data:`_INVOKE_FNS` (and in
:data:`klayout_tools.eval_status.DEFAULT_STATUS_FNS` where the verb has a
verdict). ``op-sanity`` (issue #1718, :mod:`klayout_tools.op_sanity`)
joined on those terms too; it is the cheapest useful analog gate, so put it
*first* in a descriptor (``docs/cli/eval.md`` has the rationale).

Descriptor shape (see ``docs/cli/eval.md`` for the full field reference)::

    {
      "gates": [
        {"check": "drc", "args": {"file": "${layout}", "deck": "sky130"}},
        {"check": "lvs", "args": {"request": "lvs_request.json"}},
        {"check": "layout-metrics", "args": {"block": "${block}"},
         "threshold": {"metric": "cell_count", "max": 500}}
      ],
      "objective": {
        "check": "layout-metrics", "metric": "cell_count",
        "polarity": "minimize", "args": {"block": "${block}"}
      },
      "metrics": [
        {"name": "layout_metrics", "check": "layout-metrics",
         "args": {"block": "${block}"}}
      ]
    }

A *candidate* (the paths that change every hill-climbing turn, while the
descriptor's gate/objective composition stays fixed) is a separate, small
JSON object of ``${name}``-style substitution values -- ``${layout}``/
``${block}`` above -- applied to every ``args`` dict before invoking its
check. This is what lets one descriptor be reused, unmodified, across many
candidates in an optimizer loop, rather than being rewritten per turn.

``layout-metrics`` and ``synthesize`` have no gate semantics of their own --
``layout-metrics`` has no exit code above 2 (see ``docs/cli/layout-metrics.md``)
and ``synthesize`` always reports ``"status": "ok"`` (it produces a netlist or
raises :class:`~klayout_tools.synthesize.SynthesizeError`). A gate naming either
*must* declare a ``threshold`` (a ``metric`` path plus ``min``/``max``/
``equals``); both are excluded from
:data:`klayout_tools.eval_status.DEFAULT_STATUS_FNS`, so omitting it
raises :class:`EvalError` rather than silently always passing.
``place-and-route`` *does* have such an outcome (issue #6905: ``"status":
"failed"``, exit ``1``, on a confirmed routed open), so its gate defaults to
that verdict and needs no ``threshold``. Any ``threshold`` **replaces** a
check's default derivation, verdict included (``drc`` on a violation-count
ceiling, ``place-and-route`` on ``worst_slack_ns`` >= 0); to keep ``status``
*and* a ceiling, declare two gates with identical ``args`` (run once, cached).

Exit codes (mirrored in ``cli/eval_cmd.py`` -- see ``docs/cli/eval.md``):
    0 - ran, ``valid: true``
    1 - failed to run at all (bad descriptor/candidate, unresolvable
        candidate path, unknown check, an underlying `klt` subcommand's own
        "failed to run" error) -- raised here as :class:`EvalError`
    3 - ran successfully, ``valid: false`` (at least one gate failed)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.) An optimizer must never read exit 1 (crash) as exit 3 (a bad,
but real, score) -- see the acceptance criteria in issue #387.
"""

from __future__ import annotations

import json
import os
import string
import sys
from collections.abc import Callable
from functools import partial
from typing import Any

from ._paths import load_request_json
from ._text import inline_excerpt
from .drc import DrcError, run_drc
from .eval_status import EvalError as EvalError
from .eval_status import (
    evaluate_gates,
    evaluate_metrics,
    evaluate_objective,
    parse_eval_sections,
)
from .functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)
from .layout_metrics import LayoutMetricsError, layout_metrics_report
from .lvs import LvsError, run_lvs
from .op_sanity import OpSanityError, run_op_sanity
from .place_and_route import PlaceAndRouteError, run_place_and_route
from .sim import SimError, run_sim
from .synthesize import SynthesizeError, run_synthesize

SCHEMA_VERSION = 1

_UNDERLYING_ERRORS = (
    DrcError,
    LvsError,
    SimError,
    OpSanityError,
    LayoutMetricsError,
    FunctionalVerificationError,
    SynthesizeError,
    PlaceAndRouteError,
)


# ---------------------------------------------------------------------------
# descriptor / candidate loading (same file / "-" / inline-JSON convention as
# `klt lvs`'s `load_request_arg`, whose file loader this calls -- see lvs.py)
# ---------------------------------------------------------------------------


def _load_json_arg(value: str, label: str) -> tuple[Any, str]:
    """Resolve a `klt eval` CLI argument (`descriptor` or `--candidate`) into
    a parsed JSON value plus the directory relative paths inside it should
    resolve against -- the same three forms `klt lvs`'s `request` argument
    accepts (see `docs/cli/eval.md`): a path to a JSON file, `"-"` to read
    from stdin, or an inline JSON value string. The file branch calls
    `_paths.load_request_json`, so an unreadable or non-UTF-8 file raises
    `EvalError` -- reaching the CLI's error envelope -- instead of escaping as
    a traceback; that loader owns its own file-read wording (issue #5485).

    The stdin and inline branches decode here, and catch what `json` raises
    beyond `JSONDecodeError`: a plain `ValueError` for an over-long integer
    literal and `RecursionError` for a too-deep document. The inline message
    quotes a bounded prefix of the value, not all of it (issue #10463)."""
    if value == "-":
        try:
            data = json.load(sys.stdin)
        except (ValueError, RecursionError) as exc:
            raise EvalError(f"stdin {label} is not valid JSON: {exc}") from exc
        return data, os.getcwd()

    if os.path.isfile(value):
        data = load_request_json(value, EvalError)
        return data, os.path.dirname(os.path.abspath(value))

    if os.path.isdir(value):
        raise EvalError(f"{label} '{value}' is a directory, not a file")

    try:
        data = json.loads(value)
    except (ValueError, RecursionError) as exc:
        raise EvalError(
            f"{label} '{inline_excerpt(value)}' is neither an existing file "
            f"(file not found) nor valid inline JSON: {exc}"
        ) from exc
    return data, os.getcwd()


# ---------------------------------------------------------------------------
# candidate substitution
# ---------------------------------------------------------------------------


def _substitute(obj: Any, candidate: dict[str, Any]) -> Any:
    """Recursively replace ``${name}`` placeholders in every string leaf of
    ``obj`` using ``candidate`` (``string.Template``'s convention -- also
    accepts the bare ``$name`` form). Raises :class:`EvalError` naming the
    missing key when the descriptor references a candidate key that was not
    provided -- an unresolvable candidate path must fail loudly (exit 1),
    never resolve to a literal ``"${name}"`` string handed to a check."""
    if isinstance(obj, str):
        try:
            return string.Template(obj).substitute(candidate)
        except KeyError as exc:
            raise EvalError(
                f"descriptor references candidate key {exc} that 'klt eval' "
                "was not given -- unresolvable candidate path"
            ) from exc
    if isinstance(obj, dict):
        return {key: _substitute(val, candidate) for key, val in obj.items()}
    if isinstance(obj, list):
        return [_substitute(val, candidate) for val in obj]
    return obj


def _resolve_path(value: Any, base_dir: str, field: str) -> str:
    if not isinstance(value, str):
        raise EvalError(f"'{field}' must be a string, got {type(value).__name__}")
    return (
        value
        if os.path.isabs(value)
        else os.path.normpath(os.path.join(base_dir, value))
    )


def _resolve_request(value: Any, base_dir: str) -> str:
    """Resolve a `lvs`/`sim` check's `request` arg into the string form
    `run_lvs`/`run_sim` accept. An inline object is serialised to JSON
    (resolves its own relative paths against the current working directory,
    same as `klt lvs`/`klt sim`'s own inline-request convention); a string
    that is not `"-"` or inline JSON text is treated as a file path and
    resolved against the descriptor's own directory, mirroring `file`/
    `block` path resolution below."""
    if isinstance(value, dict):
        return json.dumps(value)
    if not isinstance(value, str):
        raise EvalError(
            f"'request' must be a string or object, got {type(value).__name__}"
        )
    if value == "-" or value.lstrip().startswith("{"):
        return value
    return _resolve_path(value, base_dir, "request")


# ---------------------------------------------------------------------------
# per-check invoke adapters -- the only place this module calls into another
# `klt` subcommand's library entry point (never re-implements one)
# ---------------------------------------------------------------------------


def _invoke_drc(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    if "file" not in args or "deck" not in args:
        raise EvalError("'drc' check args require 'file' and 'deck'")
    return run_drc(_resolve_path(args["file"], base_dir, "file"), args["deck"])


def _invoke_lvs(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    if "request" not in args:
        raise EvalError("'lvs' check args require 'request'")
    return run_lvs(_resolve_request(args["request"], base_dir))


def _invoke_sim(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    if "request" not in args:
        raise EvalError("'sim' check args require 'request'")
    return run_sim(
        _resolve_request(args["request"], base_dir),
        artifacts_dir=args.get("artifacts_dir"),
        backend=args.get("backend"),
        max_workers=args.get("max_workers"),
        hosts=args.get("hosts"),
    )


def _invoke_op_sanity(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    """The per-device operating-point sanity lint (issue #1718).

    Takes the *same* request document a ``sim`` gate takes (see
    ``op_sanity.py``'s "Request document"), plus an optional ``corner``
    naming which expanded corner point to bias at. Like ``synthesize``/
    ``place-and-route``, ``run_op_sanity``'s own ``load_request`` accepts
    only a file path -- no ``"-"``/inline-JSON form -- so ``request``
    resolves via :func:`_resolve_path`, not :func:`_resolve_request`.

    Pairing this gate *before* a ``sim`` gate in a descriptor is the
    intended composition: it is far cheaper than a corner sweep and names
    the offending device directly, so an optimizer turn that trips it can
    skip the sweep entirely.
    """
    if "request" not in args:
        raise EvalError("'op-sanity' check args require 'request'")
    return run_op_sanity(
        _resolve_path(args["request"], base_dir, "request"),
        corner=args.get("corner"),
    )


def _invoke_layout_metrics(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    if "block" not in args:
        raise EvalError("'layout-metrics' check args require 'block'")
    return layout_metrics_report(
        _resolve_path(args["block"], base_dir, "block"), deck=args.get("deck")
    )


def _invoke_functional_verification(
    args: dict[str, Any], base_dir: str
) -> dict[str, Any]:
    if "request" not in args:
        raise EvalError("'functional-verification' check args require 'request'")
    return run_functional_verification(_resolve_request(args["request"], base_dir))


def _invoke_synthesize(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    """Unlike ``lvs``/``sim``/``functional-verification``, ``run_synthesize``'s
    own ``load_request`` (see ``synthesize.py``) accepts only a file path --
    no ``"-"``/inline-JSON form -- so ``request`` resolves via
    :func:`_resolve_path` (the same convention as ``drc``'s ``file``/
    ``layout-metrics``'s ``block``), not :func:`_resolve_request`."""
    if "request" not in args:
        raise EvalError("'synthesize' check args require 'request'")
    return run_synthesize(_resolve_path(args["request"], base_dir, "request"))


def _invoke_place_and_route(args: dict[str, Any], base_dir: str) -> dict[str, Any]:
    """Same file-path-only ``request`` resolution as :func:`_invoke_synthesize`
    -- ``run_place_and_route``'s own ``load_request`` accepts only a file
    path (see ``place_and_route.py``)."""
    if "request" not in args:
        raise EvalError("'place-and-route' check args require 'request'")
    return run_place_and_route(_resolve_path(args["request"], base_dir, "request"))


_INVOKE_FNS: dict[str, Callable[[dict[str, Any], str], dict[str, Any]]] = {
    "drc": _invoke_drc,
    "lvs": _invoke_lvs,
    "sim": _invoke_sim,
    "op-sanity": _invoke_op_sanity,
    "layout-metrics": _invoke_layout_metrics,
    "functional-verification": _invoke_functional_verification,
    "synthesize": _invoke_synthesize,
    "place-and-route": _invoke_place_and_route,
}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def _run_cached_check(
    check: Any,
    raw_args: Any,
    label: str,
    *,
    candidate: dict[str, Any],
    descriptor_dir: str,
    cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Run one named check for :func:`run_eval` and return its report.

    ``label`` (``"gates[0]"``, ``"objective"``, ``"metrics[2]"``) names the
    descriptor entry in every error raised here. ``raw_args`` is that entry's
    ``args`` (``None``/omitted means ``{}``) before ``${name}`` substitution
    against ``candidate``; paths inside it resolve against ``descriptor_dir``.
    Reports are cached per run by ``(check, substituted args)``, so two gates
    with identical ``args`` -- one for the check's own verdict, one for a
    ``threshold`` ceiling -- run the underlying check once.
    """
    if not isinstance(check, str) or check not in _INVOKE_FNS:
        raise EvalError(
            f"{label}: unknown check {check!r} (supported: {sorted(_INVOKE_FNS)})"
        )
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, dict):
        raise EvalError(f"{label}: 'args' must be an object")
    substituted = _substitute(raw_args, candidate)
    cache_key = f"{check}:{json.dumps(substituted, sort_keys=True, default=str)}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        report = _INVOKE_FNS[check](substituted, descriptor_dir)
    except _UNDERLYING_ERRORS as exc:
        raise EvalError(f"{label} ('{check}') failed to run: {exc}") from exc
    cache[cache_key] = report
    return report


def run_eval(descriptor_arg: str, candidate_arg: str | None = None) -> dict[str, Any]:
    """Evaluate the candidate declared by ``candidate_arg`` against the gate/
    objective composition declared by ``descriptor_arg``.

    Both accept the same three forms as `klt lvs`'s ``request`` argument: a
    path to a JSON file, ``"-"`` to read from stdin, or an inline JSON value
    string (see `docs/cli/eval.md`). ``candidate_arg`` may be omitted when
    the descriptor's ``args`` need no ``${name}`` substitution.

    Returns a dict matching the documented JSON schema (see
    `docs/cli/eval.md`). Raises :class:`EvalError` for anything that
    prevents a trustworthy envelope from being produced at all -- a bad
    descriptor/candidate, an unknown check, an unresolvable candidate path,
    or an underlying `klt` subcommand's own "failed to run" error. A
    successful run that finds a real problem (a DRC violation, an LVS
    mismatch, a failed sim limit, a threshold miss) is never an error -- it
    is reported as ``valid: false`` with the failing gate cited by name.
    """
    descriptor, descriptor_dir = _load_json_arg(descriptor_arg, "descriptor")
    if not isinstance(descriptor, dict):
        raise EvalError("descriptor must be a JSON object")
    candidate_data: Any = None
    if candidate_arg is not None:
        candidate_data, _ = _load_json_arg(candidate_arg, "candidate")

    gates_spec, objective_spec, polarity, metrics_spec, candidate = parse_eval_sections(
        descriptor, candidate_data
    )
    cache: dict[str, dict[str, Any]] = {}
    run_check = partial(
        _run_cached_check,
        candidate=candidate,
        descriptor_dir=descriptor_dir,
        cache=cache,
    )
    gates, all_pass = evaluate_gates(gates_spec, run_check)
    objective = evaluate_objective(objective_spec, polarity, run_check)
    metrics = evaluate_metrics(metrics_spec, run_check)
    return {
        "schema_version": SCHEMA_VERSION,
        "valid": all_pass,
        "gates": gates,
        "objective": objective,
        "metrics": metrics,
    }
