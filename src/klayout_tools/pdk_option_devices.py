"""Which device models a PDK variant's own LVS option selection builds.

Issue #10314. An open PDK's SPICE library ships every model the process
family defines, while a variant's physical design kit is written for one set
of mutually exclusive process options: gf180mcuD's ``sm141064.ngspice``
defines the 1k, 2k and 3k high-sheet-rho poly resistors side by side, but its
LVS runner binds ``poly_res=1k`` and its rule decks extract the 2k and 3k
classes only under the other values. A netlist that instantiates an
out-of-option model simulates and cannot be built in that variant.

The source of truth is the variant itself, never a table in this package.
Two variant-owned artifacts are read, both statically -- as text, never
imported, spawned or evaluated:

* the **LVS runner** (``run_lvs.py`` beside the runset): its per-variant
  ``-rd`` switch bindings select the option values
  (:mod:`klayout_tools.pdk_option_runner`);
* the **LVS deck closure** (the ``<variant>.lvs`` runset and the files it
  includes): the option constants with their defaults (``POLY_RES =
  $poly_res || '1k'``) and the option-controlled extraction declarations
  (``case POLY_RES`` / ``when '2k'`` / ``extract_devices(...('ppolyf_u_2k',
  ...))``, or a top-level ``unless METAL_LEVEL == '2LM' || METAL_LEVEL ==
  '3LM'`` block comparing a bound constant to literals, #10341) map each
  option value to the device classes it builds.

A model is **excluded** when the deck extracts it under some value of an
option but not under the selected one. Everything else is left alone: a class
the deck also extracts outside that option's branches (unconditionally, or
under another option), a name the deck never declares, or an option whose
selection cannot be read all stay unjudged -- the caller is told the
capability is *unknown*, never that the netlist is compatible. Commented-out
declarations declare nothing.

Reading is best-effort, and what cannot be read is never guessed. A ``when``
clause that is not a literal list, a selection the deck does not list, or an
``if``/``unless`` condition on an option constant that is not one shape of
literal comparisons (``C == 'a' || C == 'b'``, ``C != 'a' && C != 'b'``; an
``elsif`` is not read) makes that option unknown. So does a runner that is
present and may bind the option without a literal binding having been read
for the variant: the runner overrides the deck's defaults, so a default is no
evidence then. It stands only for a variant with no runner, or a runner whose
``-rd`` flags are traced and that never names the option. A
runset with an included file that is missing or unreadable is unknown as a
whole (:mod:`klayout_tools.pdk_option_closure`), as is one the runner is not
shown to launch by path (:mod:`klayout_tools.pdk_option_launch`): its switches
say nothing about another file's branches. A
variant nobody named -- :func:`~klayout_tools.pdk.find_pdk` picking the first of
several installed ones by sort order -- is evidence of nothing, so it is unknown
too.
"""

from __future__ import annotations

import os
from typing import Any

from .pdk import _klayout_lvs_dir, lvs_deck_file, variant_dir_of
from .pdk_option_closure import runset_closure
from .pdk_option_deck import deck_families, unread_declarations
from .pdk_option_family import Family
from .pdk_option_runner import Runner, read_runner

#: The runner a variant ships beside its LVS runset (gf180mcuD and sky130A
#: both name it so); the only file whose switch bindings are read.
LVS_RUNNER_NAMES = ("run_lvs.py",)

#: The ``status`` of :func:`option_device_families`: ``known`` when at least
#: one option's selection resolves against the deck, ``unknown`` otherwise.
STATUS_KNOWN = "known"
STATUS_UNKNOWN = "unknown"


def option_device_families(pdk: dict[str, Any] | None) -> dict[str, Any]:
    """The option-controlled device families of a resolved variant.

    ``pdk`` is a :func:`klayout_tools.pdk.find_pdk` payload. Returns::

        {
            "status": "known" | "unknown",
            "reason": None | <why unknown>,
            "variant": <variant name> | None,
            "sources": {"runner": <variant-relative path> | None,
                        "deck": <variant-relative path> | None},
            "options": [
                {"option": "poly_res", "constant": "POLY_RES",
                 "selected": "1k" | None,
                 "selected_from": "runner" | "deck_default" | None,
                 "deck_default": "1k" | None,
                 "default_decks": [<variant-relative path>, ...],
                 "status": "known" | "unknown", "reason": None | <why unknown>,
                 "runner_cause": None | <what kept the runner unread>,
                 "values": {"1k": [<model>, ...], ...},
                 "excluded": {<model>: [<value that builds it>, ...], ...},
                 "undecided": [<model>, ...],
                 "rule_decks": [<variant-relative path>, ...]},
                ...  -- one per option whose deck branches build devices
            ],
        }

    ``selected`` is the runner's binding for this variant, else the deck's
    own default -- ``None`` with reason ``runner_binding_unreadable`` when the
    runner may bind the option in a form not read (``runner_cause`` says why,
    see :meth:`~klayout_tools.pdk_option_runner.Runner.hidden_by`),
    or ``deck_defaults_conflict`` when the deck declares different defaults,
    or ``option_value_rewritten`` when the deck writes the option's global or
    constant itself.
    ``default_decks`` are the files declaring ``deck_default``.
    ``excluded`` is filled only for a ``known`` option, whose selected value
    the deck lists; ``undecided`` only for an ``unknown`` one -- the models it
    controls, which the variant may or may not build. Paths are relative to
    the variant directory (``$PDK_ROOT/...`` for a deck outside it), so the
    payload never carries a host path.
    """
    pdk = pdk or {}
    variant = pdk.get("variant")
    root = pdk.get("root")
    if not variant or not root:
        return _unknown("no_pdk", variant)
    klayout_dir = (pdk.get("assets") or {}).get("klayout")
    variant_dir = variant_dir_of(pdk) if klayout_dir else None
    # Only set when neither the caller nor `$PDK` chose among several.
    if pdk.get("alternative_variants"):
        return _unknown("variant_not_selected", variant)
    if not klayout_dir or variant_dir is None:
        return _unknown("no_klayout_asset", variant)

    runner_file = _runner_file(klayout_dir)
    deck_file = lvs_deck_file(variant=variant, root=root)
    sources = {
        "runner": _relative(runner_file, variant_dir, root),
        "deck": _relative(deck_file, variant_dir, root),
    }
    if deck_file is None:
        return _unknown("no_lvs_deck", variant, sources)

    runner = (
        Runner() if runner_file is None else read_runner(_read(runner_file), variant)
    )
    decks, complete = runset_closure(deck_file)
    # A file that was not read may declare any class anywhere, so neither
    # "excluded" nor "built" can be shown from the rest.
    if not complete:
        return _unknown("incomplete_lvs_deck", variant, sources)
    families = deck_families(
        [(code, _relative(path, variant_dir, root) or "") for path, code in decks]
    )
    if not families:
        return _unknown("no_option_families", variant, sources)
    # Likewise a declaration whose class cannot be read may be any class.
    if unread_declarations([code for _, code in decks]):
        return _unknown("unread_declaration", variant, sources)
    options = [_option_entry(key, families[key], runner) for key in sorted(families)]
    if all(entry["status"] == STATUS_UNKNOWN for entry in options):
        return _unknown("no_resolved_option", variant, sources, options)
    # The runner's switches are evidence only about the runset it launches.
    if runner_file is not None and not _launches(runner, runner_file, deck_file):
        return _unknown("runset_not_paired", variant, sources)
    return {
        "status": STATUS_KNOWN,
        "reason": None,
        "variant": variant,
        "sources": sources,
        "options": options,
    }


def excluded_models(pdk: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """``{lower-cased model: entry}`` for every model the variant's option
    selection does not build -- the index a netlist scan matches against.
    ``{}`` when the capability is unknown, so an unreadable variant can
    never flag a netlist."""
    index: dict[str, dict[str, Any]] = {}
    for entry in option_device_families(pdk)["options"]:
        for model, required in entry["excluded"].items():
            index.setdefault(
                model.lower(),
                {
                    "model": model,
                    "option": entry["option"],
                    "selected": entry["selected"],
                    "required": list(required),
                },
            )
    return index


def _unknown(
    reason: str,
    variant: str | None,
    sources: dict[str, str | None] | None = None,
    options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "status": STATUS_UNKNOWN,
        "reason": reason,
        "variant": variant,
        "sources": sources or {"runner": None, "deck": None},
        "options": options or [],
    }


def _runner_file(klayout_dir: str) -> str | None:
    lvs_dir = _klayout_lvs_dir(klayout_dir)
    if lvs_dir is None:
        return None
    for name in LVS_RUNNER_NAMES:
        candidate = os.path.join(lvs_dir, name)
        # A dangling link is a runner that is shipped and cannot be read, not
        # a variant without one.
        if os.path.lexists(candidate):
            return candidate
    return None


def _launches(runner: Runner, runner_file: str, deck_file: str) -> bool:
    """Whether every ``-r`` the runner is read to pass is ``deck_file``, by
    path: a runset of the same name in another directory is another runset."""
    deck = os.path.relpath(deck_file, os.path.dirname(runner_file))
    return runner.launches == {deck.replace(os.sep, "/")}


def _relative(path: str | None, variant_dir: str, root: str) -> str | None:
    """``path`` relative to the variant directory, POSIX separators. A file
    the variants share is named from ``$PDK_ROOT``; one outside the PDK root
    has no name a report may carry and is marked as such."""
    if path is None:
        return None
    for base, prefix in ((variant_dir, ""), (root, "$PDK_ROOT/")):
        relative = os.path.relpath(path, base)
        if relative.split(os.sep, 1)[0] != os.pardir:
            return prefix + relative.replace(os.sep, "/")
    return f"<outside $PDK_ROOT>/{os.path.basename(path)}"


def _read(path: str | None) -> str | None:
    """The file's text, or ``None`` when there is no path or it is unreadable."""
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None


def _option_entry(key: str, family: Family, runner: Runner) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "option": key,
        "constant": family.constant,
        "selected": None,
        "selected_from": None,
        "deck_default": family.default,
        "default_decks": sorted(set(family.defaults.get(family.default or "", ()))),
        "status": STATUS_UNKNOWN,
        "reason": None,
        "runner_cause": None,
        "values": {
            value: sorted(models, key=str.lower)
            for value, models in sorted(family.values.items())
        },
        "excluded": {},
        "undecided": [],
        "rule_decks": sorted(family.files),
    }
    if family.rewritten:
        entry["reason"] = "option_value_rewritten"
    elif key in runner.bindings:
        entry["selected"], entry["selected_from"] = runner.bindings[key], "runner"
    elif (cause := runner.hidden_by(key)) is not None:
        entry["reason"], entry["runner_cause"] = "runner_binding_unreadable", cause
    elif len(family.defaults) > 1:
        entry["reason"] = "deck_defaults_conflict"
    elif family.default is not None:
        entry["selected"], entry["selected_from"] = family.default, "deck_default"
    entry["reason"] = entry["reason"] or _unknown_reason(family, entry["selected"])
    if entry["reason"] is not None:
        entry["undecided"] = _undecided(family)
        return entry
    entry["excluded"] = _excluded(family, entry["selected"])
    entry["undecided"] = _unestablished(family, entry["selected"])
    entry["status"] = STATUS_KNOWN
    return entry


def _excluded(family: Family, selected: str) -> dict[str, list[str]]:
    """``{model: values that build it}`` for the models ``selected`` does not.
    A value builds what the arm each ``case`` takes for it declares, so an
    ``else`` counts only for the values no ``when`` lists, and what each gate
    holding for it declares: an ``unless`` body under every listed value it
    does not name. Model names are compared without case, as the simulator
    reads them, and keep the deck's spelling."""
    spelled: dict[str, str] = {}
    branches = [family.values[value] for value in sorted(family.values)]
    for branch in [*branches, family.else_models, *(g.models for g in family.gates)]:
        for model in sorted(branch):
            spelled.setdefault(model.lower(), model)
    built = {value: family.taken(value)[0] for value in sorted(family.values)}
    for value in sorted(family.universe()):
        built.setdefault(value, set()).update(
            model.lower() for g in family.gates if g.holds(value) for model in g.models
        )
    provided = family.taken(selected)[0] | family.elsewhere
    return {
        model: values
        for lower, model in sorted(spelled.items())
        if lower not in provided
        and (values := [value for value, models in built.items() if lower in models])
    }


def _unestablished(family: Family, selected: str) -> list[str]:
    """The models neither shown built under ``selected`` nor excluded: declared
    only where it may not run, or only by an ``else`` no listed value takes."""
    settled = family.anywhere | family.taken(selected)[1]
    settled |= {model.lower() for model in _excluded(family, selected)}
    return sorted(
        (model for model in family.models() if model.lower() not in settled),
        key=str.lower,
    )


def _undecided(family: Family) -> list[str]:
    """The models an unreadable option controls: all its branches declare,
    less those the deck also declares outside them."""
    return sorted(
        (m for m in family.models() if m.lower() not in family.elsewhere),
        key=str.lower,
    )


def _unknown_reason(family: Family, selected: str | None) -> str | None:
    if selected is None:
        return "no_selection"
    if family.ambiguous:
        return "branch_values_not_literal"
    # An option with `when` branches must list the selection in one of them;
    # one built only by gates needs any value the deck lists.
    if selected not in (family.values or family.universe()):
        return "selection_not_in_deck"
    return None
