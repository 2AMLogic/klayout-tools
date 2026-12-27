"""The pre-flight check of a netlist's device models against the resolved PDK
variant's LVS option selection (issue #10314).

An open PDK's SPICE library defines every model the process family ships,
while a variant's physical design kit is written for one set of mutually
exclusive process options. A netlist that instantiates a model the resolved
variant's options exclude simulates cleanly and cannot be built in that
variant, so the simulator accepting it is no evidence the build has it. This
module answers the question before anything runs: it reads what the variant
builds (:mod:`klayout_tools.pdk_option_devices` -- the variant's own LVS
runner bindings and option-controlled extraction declarations, never a table
in this package), scans the design's instance cards, and emits one
``model_option_excluded`` report-level warning per excluded model.

* A **warning by default**: it rides the request's resolved form into the
  ``--dry-run`` report and the real report's top-level ``diagnostics[]`` on
  every backend, since the check runs where the request is prepared.
* **Promotable**: naming the code in ``options.fail_on_diagnostic`` /
  ``--fail-on-diagnostic`` turns an emitted warning into a :class:`SimError`
  raised before any engine or batch dispatch. Other codes keep grading
  corners; a selected code with no finding is a no-op.
* **Silent when it cannot know**: an unresolvable variant, an unreadable
  netlist or a runset without readable option evidence emits nothing and
  asserts nothing -- the netlist-only entry point (:func:`check_netlist`)
  reports that case as ``not_checked`` instead of ``clean``.

The scan is lexical, over the request's own ``netlist`` file as it is
simulated (a ``.subckt`` that ``netlist_overrides`` replaces is left out):
``+`` continuations folded, comments dropped by ngspice's element-card rule
(``;``, ``//``, `` $``), ``.control`` blocks and every
dot-card (a ``.subckt`` or ``.model`` *declaration* is not an instantiation)
skipped, and every card read with the shared tokenizer. Only the token at a
card's model position is judged -- the last positional token of an ``X``
call, the fixed slot after the nodes of an ``M``/``D``/``Q``/``J``/``Z``
card, and a bare passive's first non-value token after its two nodes. A
passive's identifier that names a parameter in scope is a value; one that may
be either (a visible ``.model`` shares the parameter's name, or no value
precedes it beside an unfollowed ``.include``, or every corner's parameter
file or model-library sections declare it as a ``.param``) is not judged. A card
inside ``.if`` is not established as active (conditions are not evaluated), so
it is never called excluded. Not followed: the
netlist's ``.include``/``.lib`` closure (a model library is never the design), a model
name given as a parameter or expression, and whether a ``.subckt`` body in
the file is ever instantiated.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection, Sequence
from typing import Any

from ._provenance import INPUT_ROLE_NETLIST, build_provenance
from .env_provenance import find_checkout_root, repo_relative_path
from .pdk_option_devices import STATUS_KNOWN, option_device_families
from .sim_errors import SimError
from .sim_mismatch_declarations import library_sections, scan_library_declared_params
from .sim_pdk_option_netlist import Scan, declared_names, scan_instances
from .sim_subckt_override import find_blocks

#: The report-level warning: the netlist instantiates a model the resolved
#: variant's LVS option selection does not build. Selectable in
#: ``options.fail_on_diagnostic``, where an emitted warning fails preflight.
MODEL_OPTION_EXCLUDED_CODE = "model_option_excluded"

#: ``mode`` of the netlist-only payload :func:`check_netlist` returns.
CHECK_MODELS_MODE = "check_models"


def composed_params(points: Sequence[Any], models_lib: str | None) -> set[str]:
    """The lower-cased top-level parameters that *every* deck of ``points``
    declares around the netlist: ``models.param_file`` and the ``.lib``
    sections, with what they include. A name one corner's deck leaves
    undeclared names a model there, so it is not a parameter of the request.
    A ``.csparam`` is a control-language constant, which no card reads, and a
    subcircuit's own parameters are not visible to the netlist."""
    contexts = {
        (point.param_file, tuple(library_sections([point], models_lib, lambda r: r))): 0
        for point in points
    }
    declared: dict[tuple[str, str | None], set[str]] = {}
    common: set[str] | None = None
    for param_file, sections in contexts:
        sources: list[tuple[str, str | None]] = [*sections]
        if param_file:
            sources.append((param_file, None))
        names: set[str] = set()
        for source in sources:
            if source not in declared:
                declared[source] = _top_level_params(*source)
            names |= declared[source]
        common = names if common is None else common & names
    return common or set()


def _top_level_params(path: str, section: str | None) -> set[str]:
    """The ``.param`` names ``path`` (its ``section``) declares outside any
    ``.subckt``, with what it includes."""
    names: set[str] = set()
    depth = 0

    def visit(_path: str, raw: Any, first: int, last: int, joined: str) -> None:
        nonlocal depth
        card = joined.strip()
        head = card.split(None, 1)[0].lower() if card else ""
        if head in (".subckt", ".ends"):
            depth += 1 if head == ".subckt" else -1
        elif head == ".param" and depth == 0:
            names.update(declared_names(card))

    scan_library_declared_params(path, section, {}, visit)
    return names


def _load_instances(
    netlist_path: str,
    replaced: Sequence[str] = (),
    outer: Collection[str] = (),
) -> Scan:
    """The instance cards of the netlist, without the ``.subckt`` blocks named
    in ``replaced``; raises naming a missing, unreadable or non-UTF-8 file."""
    if not os.path.isfile(netlist_path):
        raise SimError(f"netlist not found: {netlist_path}", carried=[netlist_path])
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise SimError(
            f"netlist is not UTF-8 text: {netlist_path}", carried=[netlist_path]
        ) from exc
    except OSError as exc:
        raise SimError(
            f"netlist cannot be read: {netlist_path}: {exc.strerror}",
            carried=[netlist_path],
        ) from exc
    for name in replaced:
        lines = text.splitlines()
        for first, last in reversed(find_blocks(text, name)):
            del lines[first : last + 1]
        text = "\n".join(lines)
    return scan_instances(text, outer)


def exclusion_diagnostics(
    netlist_path: str,
    pdk: dict[str, Any] | None,
    overrides: dict[str, Any] | None = None,
    outer: Callable[[], Collection[str]] = frozenset,
) -> list[dict[str, Any]]:
    """The ``model_option_excluded`` warnings for ``netlist_path`` against a
    resolved variant (a :func:`klayout_tools.pdk.find_pdk` payload), one per
    excluded model the netlist instantiates, in netlist order. ``overrides``
    is the run's ``netlist_overrides`` report, naming the ``.subckt`` blocks
    removed before simulation; ``outer`` yields :func:`composed_params`.
    A netlist that names no model costs no read of the variant's runset, no
    variant at all costs no read of the netlist, and ``outer`` is called only
    to confirm a finding.

    Advisory: ``[]`` when the variant's capability is unknown, when no
    variant resolved (``None``) or when the netlist cannot be read -- an
    unreadable input never becomes a claim, and never a failure.
    """
    if not pdk:
        return []
    replaced = [entry["name"] for entry in (overrides or {}).get("subckt", ())]
    try:
        scan = _load_instances(netlist_path, replaced)
        if not scan.active:
            return []
        families = option_device_families(pdk)
        if families["status"] != STATUS_KNOWN:
            return []
        found = diagnostics_for(scan.active, families)
        if found and (names := outer()):
            scan = _load_instances(netlist_path, replaced, names)
            found = diagnostics_for(scan.active, families)
    except SimError:
        return []
    return found


def diagnostics_for(
    instances: Sequence[tuple[str, str]], families: dict[str, Any]
) -> list[dict[str, Any]]:
    """The warnings for ``instances`` (:func:`instance_models` order) against
    an :func:`~klayout_tools.pdk_option_devices.option_device_families`
    payload: one per excluded model, at the position of its first instance.
    """
    excluded = {
        model.lower(): (model, required, option)
        for option in families["options"]
        for model, required in option["excluded"].items()
    }
    found: dict[str, dict[str, Any]] = {}
    for name, model in instances:
        hit = excluded.get(model.lower())
        if hit is not None:
            entry = found.setdefault(hit[0], _finding(*hit))
            entry["instances"].append(name)
    return [_diagnostic(families, entry) for entry in found.values()]


def unjudged_for(
    active: Sequence[tuple[str, str]],
    conditional: Sequence[tuple[str, str]],
    families: dict[str, Any],
    ambiguous: Sequence[tuple[str, list[str]]] = (),
) -> list[dict[str, Any]]:
    """The referenced models nothing can be asserted about: controlled by an
    option that is unknown (``option_unknown``), declared by a known one only
    where it may not run (``conditional_declaration``), or excluded or unknown but
    instantiated only inside ``.if`` (``conditional_instance``) or named by an
    identifier that may instead be a value (``value_or_model``)."""
    undecided = {
        model.lower(): option["option"]
        for option in families["options"]
        for model in option["undecided"]
    }
    excluded = {
        model.lower(): option["option"]
        for option in families["options"]
        for model in option["excluded"]
    }
    guarded = {
        model.lower()
        for option in families["options"]
        if option["status"] == STATUS_KNOWN
        for model in option["undecided"]
    }
    referenced = [
        (
            name,
            model,
            "conditional_declaration" if model.lower() in guarded else "option_unknown",
            undecided,
        )
        for name, model in active
        if model.lower() not in excluded
    ]
    referenced += [
        (name, model, "conditional_instance", {**undecided, **excluded})
        for name, model in conditional
    ]
    referenced += [
        (name, model, "value_or_model", {**undecided, **excluded})
        for name, models in ambiguous
        for model in models
    ]
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for name, model, reason, index in referenced:
        option = index.get(model.lower())
        if option is not None:
            entry = found.setdefault(
                (model.lower(), reason),
                {"model": model, "option": option, "reason": reason, "instances": []},
            )
            entry["instances"].append(name)
    return list(found.values())


def _finding(model: str, required: list[str], option: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": model,
        "required": required,
        "option": option["option"],
        "selected": option["selected"],
        "selected_from": option["selected_from"],
        "default_decks": option["default_decks"],
        "rule_decks": option["rule_decks"],
        "instances": [],
    }


def _diagnostic(families: dict[str, Any], finding: dict[str, Any]) -> dict[str, Any]:
    from_runner = finding["selected_from"] == "runner"
    selected_by = "LVS runner" if from_runner else "LVS deck default"
    if from_runner:
        selection = [families["sources"]["runner"]]
    else:
        selection = [families["sources"]["deck"], *finding["default_decks"]]
    evidence = list(dict.fromkeys([*selection, *finding["rule_decks"]]))
    model = finding["model"]
    instances = finding["instances"]
    names = ", ".join(f"'{name}'" for name in instances)
    noun = "instance" if len(instances) == 1 else "instances"
    verb = "instantiates" if len(instances) == 1 else "instantiate"
    values = " or ".join(
        f"{finding['option']}={value}" for value in finding["required"]
    )
    return {
        "severity": "warning",
        "code": MODEL_OPTION_EXCLUDED_CODE,
        "variant": families["variant"],
        "model": model,
        "instances": list(instances),
        "option": finding["option"],
        "selected": finding["selected"],
        "required": list(finding["required"]),
        "evidence": evidence,
        "source": "pdk_lvs_runset",
        "message": (
            f"netlist {noun} {names} {verb} {model!r}, which PDK variant "
            f"{families['variant']} does not build: its {selected_by} selects "
            f"{finding['option']}={finding['selected']}, and the variant's rule "
            f"decks extract {model!r} only under {values}. The simulator "
            "accepts the model, but a layout of this circuit cannot match this "
            "netlist in LVS for this variant "
            f"(evidence: {'; '.join(evidence)}). Use a model the selected "
            f"option builds, or simulate against a variant that selects {values}."
        ),
    }


def preflight(
    netlist_path: str,
    pdk: dict[str, Any] | None,
    fail_on_diagnostic: Sequence[str] = (),
    overrides: dict[str, Any] | None = None,
    points: Sequence[Any] = (),
    models_lib: str | None = None,
) -> list[dict[str, Any]]:
    """The request-preparation form of the check: the warnings
    :func:`exclusion_diagnostics` finds, after applying the caller's
    ``fail_on_diagnostic`` selection.

    A selected code the check emitted raises :class:`SimError` carrying the
    records as ``details["diagnostics"]`` -- the caller asked for exactly
    that finding to be fatal, so it is refused before any engine runs or any
    batch job is submitted. A selected code with no finding is a no-op.
    ``points`` and ``models_lib`` describe the corner decks around the netlist.
    """
    diagnostics = exclusion_diagnostics(
        netlist_path, pdk, overrides, lambda: composed_params(points, models_lib)
    )
    _promote(diagnostics, fail_on_diagnostic)
    return diagnostics


def check_netlist(
    netlist_path: str,
    *,
    pdk: dict[str, Any] | None,
    fail_on_diagnostic: Sequence[str] = (),
) -> dict[str, Any]:
    """The netlist-only entry point behind ``klt sim --check-models``: the
    same check as :func:`preflight` without a request or an engine.

    ``status`` is ``findings`` when a warning is emitted, ``clean`` when every
    referenced model could be judged and none is excluded, and ``not_checked``
    when the variant's capability is unknown or a referenced model is listed in
    ``unjudged`` (:func:`unjudged_for`) -- never ``clean`` on what cannot be
    read. A selected, emitted code raises like
    :func:`preflight`; a missing, unreadable or non-UTF-8 netlist raises
    naming it.
    """
    families = option_device_families(pdk)
    active, conditional, ambiguous = _load_instances(netlist_path)
    diagnostics = diagnostics_for(active, families)
    _promote(diagnostics, fail_on_diagnostic)
    unjudged = unjudged_for(active, conditional, families, ambiguous)
    status = _status(families, diagnostics, unjudged)
    repo_root = find_checkout_root(os.path.dirname(os.path.abspath(netlist_path)))
    return {
        "schema_version": 1,
        "mode": CHECK_MODELS_MODE,
        "status": status,
        "netlist": repo_relative_path(netlist_path, repo_root=repo_root),
        "capability": families,
        "instance_count": len(active) + len(conditional) + len(ambiguous),
        "diagnostics": diagnostics,
        "unjudged": unjudged,
        "provenance": build_provenance(
            pdk=pdk, input_path=netlist_path, input_role=INPUT_ROLE_NETLIST
        ),
    }


def _status(
    families: dict[str, Any],
    diagnostics: Sequence[dict[str, Any]],
    unjudged: Sequence[dict[str, Any]],
) -> str:
    if families["status"] != STATUS_KNOWN:
        return "not_checked"
    if diagnostics:
        return "findings"
    return "not_checked" if unjudged else "clean"


def _promote(
    diagnostics: Sequence[dict[str, Any]], fail_on_diagnostic: Sequence[str]
) -> None:
    """Raise for every emitted diagnostic whose code the caller selected."""
    selected = [d for d in diagnostics if d["code"] in fail_on_diagnostic]
    if selected:
        raise SimError(
            "options.fail_on_diagnostic selected "
            f"{MODEL_OPTION_EXCLUDED_CODE} and the pre-flight check emitted it: "
            + " | ".join(d["message"] for d in selected),
            code=MODEL_OPTION_EXCLUDED_CODE,
            details={"diagnostics": selected},
            carried=[d["message"] for d in selected],
        )
