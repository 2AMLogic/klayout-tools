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
card, and a bare passive's first non-value token after its two nodes. A card
inside ``.if`` is not established as active (conditions are not evaluated), so
it is never called excluded. Not followed: the
``.include``/``.lib`` closure (a model library is never the design), a model
name given as a parameter or expression, and whether a ``.subckt`` body in
the file is ever instantiated.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from typing import Any

from ._provenance import INPUT_ROLE_NETLIST, build_provenance
from ._spice_text import circuit_lines
from ._spice_tokens import split_card_assignments, split_spice_tokens
from .env_provenance import find_checkout_root, repo_relative_path
from .pdk_option_devices import STATUS_KNOWN, option_device_families
from .sim_errors import SimError
from .sim_mismatch_declarations import logical_lines_with_comments, split_eol_comment
from .sim_subckt_override import find_blocks

#: The report-level warning: the netlist instantiates a model the resolved
#: variant's LVS option selection does not build. Selectable in
#: ``options.fail_on_diagnostic``, where an emitted warning fails preflight.
MODEL_OPTION_EXCLUDED_CODE = "model_option_excluded"

#: ``mode`` of the netlist-only payload :func:`check_netlist` returns.
CHECK_MODELS_MODE = "check_models"

#: Where a primitive card names its model: an index into the card's
#: positional tokens (the card name is index 0), by the card's type letter.
#: ``M d g s b model``, ``D a c model``, ``J``/``Z d g s model``. ``Q`` takes
#: the slot after three or four nodes (``Q c b e [s] model``) and is read on
#: its own. A card of any other letter names no model position.
_PRIMITIVE_MODEL_INDEX = {"m": 5, "d": 3, "j": 4, "z": 4}

#: The passives whose card may carry a model: ``R a b model [value]`` or the
#: value-first ``R a b value model``.
_PASSIVE_KINDS = ("r", "c", "l")

# A numeric literal with its optional scale/unit suffix (`4k`, `1meg`, `2u`);
# `2N2222` is a name.
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?[a-z]*$", re.I)
_CONDITIONAL_RE = re.compile(r"\.(?P<directive>if|endif)\b", re.I)


def instance_models(text: str) -> list[tuple[str, str]]:
    """``(instance name, model)`` for every instance card of ``text`` that
    names a model, in file order.

    Lexical, through the shared SPICE handling: :func:`_element_cards` drops
    comments and folds ``+`` continuations, :func:`circuit_lines` skips
    ``.control`` blocks, and a card whose first token does not start with a
    letter (every dot-card: ``.subckt``, ``.model``, ``.param``, ...) is not
    an instance. Tokens come from :func:`split_spice_tokens`, and the
    parameter tail of an ``X`` call is found by :func:`split_card_assignments`
    -- so ``w = 1`` and a quoted expression are one token, and the model is
    the token before the tail (the last positional token of the card).
    """
    return scan_instances(text)[0]


def scan_instances(
    text: str,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """:func:`instance_models`, split into ``(active, conditional)``: the
    cards outside every ``.if``/``.endif`` block, and those inside one."""
    active: list[tuple[str, str]] = []
    conditional: list[tuple[str, str]] = []
    depth = 0
    for card in circuit_lines(_element_cards(text)):
        tokens = split_spice_tokens(card)
        name = tokens[0]
        directive = _CONDITIONAL_RE.match(name)
        if directive is not None:
            opens = directive["directive"].lower() == "if"
            depth = depth + 1 if opens else max(depth - 1, 0)
        if not name[0].isalpha():
            continue
        model = _card_model(name, tokens[1:])
        if model is not None:
            (conditional if depth else active).append((name, model))
    return active, conditional


def _element_cards(text: str) -> list[str]:
    """Folded, comment-free logical lines, as ngspice reads element cards."""
    raw = text.split("\n")
    return [
        code
        for first, _, code, *_ in logical_lines_with_comments(text)
        # A line that is only a `;` comment ends the element above it, and
        # ngspice discards the continuations that follow.
        if split_eol_comment(raw[first])[0].strip()
    ]


def _positional(tokens: Sequence[str]) -> list[str]:
    """``tokens`` up to the optional ``PARAMS:`` separator or first
    ``name=value`` -- the same boundary :func:`split_card_assignments` uses."""
    kept: list[str] = []
    for token in tokens:
        if token.lower() == "params:" or "=" in token:
            break
        kept.append(token)
    return kept


def _card_model(name: str, tokens: Sequence[str]) -> str | None:
    """The model-name token of one instance card (``tokens`` follow the card
    ``name``), or ``None`` when the card has no model at its model position."""
    kind = name[0].lower()
    if kind == "x":
        assignments, model = split_card_assignments(list(tokens))
        if assignments or model is not None:
            return model
        positional = _positional(tokens)
        return positional[-1] if positional else None
    positional = [name, *_positional(tokens)]
    if kind == "q":
        return _bjt_model(positional)
    if kind in _PASSIVE_KINDS:
        return next((token for token in positional[3:5] if not _is_value(token)), None)
    return _at(positional, _PRIMITIVE_MODEL_INDEX.get(kind, -1))


def _is_value(token: str) -> bool:
    """A number or an expression (or a card keyword), never a model name."""
    return (
        token[0] in "{'\"("
        or token.lower() in ("ac", "off")
        or _NUMBER_RE.match(token) is not None
    )


def _bjt_model(positional: list[str]) -> str | None:
    """``Q c b e [s] model [area ...] [off]``: the last token that is not a
    value, after at least three nodes."""
    end = len(positional)
    while end > 5 and _is_value(positional[end - 1]):
        end -= 1
    return positional[end - 1] if end >= 5 else None


def _at(positional: list[str], index: int) -> str | None:
    return positional[index] if 0 <= index < len(positional) else None


def _load_instances(
    netlist_path: str, replaced: Sequence[str] = ()
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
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
    return scan_instances(text)


def exclusion_diagnostics(
    netlist_path: str,
    pdk: dict[str, Any] | None,
    overrides: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """The ``model_option_excluded`` warnings for ``netlist_path`` against a
    resolved variant (a :func:`klayout_tools.pdk.find_pdk` payload), one per
    excluded model the netlist instantiates, in netlist order. ``overrides``
    is the run's ``netlist_overrides`` report, naming the ``.subckt`` blocks
    removed before simulation.

    Advisory: ``[]`` when the variant's capability is unknown, when no
    variant resolved (``None``) or when the netlist cannot be read -- an
    unreadable input never becomes a claim, and never a failure.
    """
    families = option_device_families(pdk)
    if families["status"] != STATUS_KNOWN:
        return []
    replaced = [entry["name"] for entry in (overrides or {}).get("subckt", ())]
    try:
        instances, _ = _load_instances(netlist_path, replaced)
    except SimError:
        return []
    return diagnostics_for(instances, families)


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
) -> list[dict[str, Any]]:
    """The referenced models nothing can be asserted about: controlled by an
    option that is unknown (``option_unknown``), or excluded or unknown but
    instantiated only inside ``.if`` (``conditional_instance``)."""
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
    referenced = [
        (name, model, "option_unknown", undecided)
        for name, model in active
        if model.lower() not in excluded
    ] + [
        (name, model, "conditional_instance", {**undecided, **excluded})
        for name, model in conditional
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
        "rule_decks": option["rule_decks"],
        "instances": [],
    }


def _diagnostic(families: dict[str, Any], finding: dict[str, Any]) -> dict[str, Any]:
    from_runner = finding["selected_from"] == "runner"
    selected_by = "LVS runner" if from_runner else "LVS deck default"
    selection_source = families["sources"]["runner" if from_runner else "deck"]
    evidence = list(dict.fromkeys([selection_source, *finding["rule_decks"]]))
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
) -> list[dict[str, Any]]:
    """The request-preparation form of the check: the warnings
    :func:`exclusion_diagnostics` finds, after applying the caller's
    ``fail_on_diagnostic`` selection.

    A selected code the check emitted raises :class:`SimError` carrying the
    records as ``details["diagnostics"]`` -- the caller asked for exactly
    that finding to be fatal, so it is refused before any engine runs or any
    batch job is submitted. A selected code with no finding is a no-op.
    """
    diagnostics = exclusion_diagnostics(netlist_path, pdk, overrides)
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
    active, conditional = _load_instances(netlist_path)
    diagnostics = diagnostics_for(active, families)
    _promote(diagnostics, fail_on_diagnostic)
    unjudged = unjudged_for(active, conditional, families)
    status = _status(families, diagnostics, unjudged)
    repo_root = find_checkout_root(os.path.dirname(os.path.abspath(netlist_path)))
    return {
        "schema_version": 1,
        "mode": CHECK_MODELS_MODE,
        "status": status,
        "netlist": repo_relative_path(netlist_path, repo_root=repo_root),
        "capability": families,
        "instance_count": len(active) + len(conditional),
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
