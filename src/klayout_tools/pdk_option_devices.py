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
  ...))``) map each option value to the device classes it builds.

A model is **excluded** when the deck extracts it under some value of an
option but not under the selected one. Everything else is left alone: a class
the deck also extracts outside that option's branches (unconditionally, or
under another option), a name the deck never declares, or an option whose
selection cannot be read all stay unjudged -- the caller is told the
capability is *unknown*, never that the netlist is compatible. Commented-out
declarations declare nothing.

Reading is best-effort, and what cannot be read is never guessed. A ``when``
clause that is not a literal list, or a selection the deck does not list,
makes that option unknown. So does a runner that is present and may bind the
option without a literal binding having been read for the variant: the runner
overrides the deck's defaults, so a default is no evidence then. It stands
only for a variant with no runner, or a runner that never names the option. A
runset with an included file that is missing or unreadable is unknown as a
whole (:mod:`klayout_tools.pdk_option_closure`). A variant nobody named --
:func:`~klayout_tools.pdk.find_pdk` picking the first of several installed
ones by sort order -- is evidence of nothing, so it is unknown too.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .pdk import _klayout_lvs_dir, lvs_deck_file, variant_dir_of
from .pdk_option_closure import runset_closure
from .pdk_option_runner import Runner, read_runner

#: The runner a variant ships beside its LVS runset (gf180mcuD and sky130A
#: both name it so); the only file whose switch bindings are read.
LVS_RUNNER_NAMES = ("run_lvs.py",)

#: The ``status`` of :func:`option_device_families`: ``known`` when at least
#: one option's selection resolves against the deck, ``unknown`` otherwise.
STATUS_KNOWN = "known"
STATUS_UNKNOWN = "unknown"

# `POLY_RES = $poly_res || '1k'` -- a deck option constant and its default.
_DECK_OPTION_RE = re.compile(
    r"""^\s*(?P<constant>[A-Z][A-Z0-9_]*)\s*=\s*\$(?P<key>\w+)"""
    r"""(?:\s*\|\|\s*(['"])(?P<default>[^'"]*)\3)?\s*(?:#.*)?$"""
)
_CASE_RE = re.compile(r"^\s*case\s+(?P<subject>\$?[A-Za-z_]\w*)\s*(?:#.*)?$")
# `when 'a', 'b'` -- a branch that is exactly a list of quoted literals.
_WHEN_LIST_RE = re.compile(
    r"""^\s*when\s+(?P<values>(?:'[^']*'|"[^"]*")(?:\s*,\s*(?:'[^']*'|"[^"]*"))*)"""
    r"""\s*(?:#.*)?$"""
)
_WHEN_ANY_RE = re.compile(r"^\s*when\b")
_ELSE_OR_END_RE = re.compile(r"^\s*(?P<keyword>else|end)\b")
# `extract_devices(resistor_with_bulk('ppolyf_u_1k', 1000, BResistor), ...)`:
# the device class name is the first string literal of the inner constructor.
_EXTRACT_MODEL_RE = re.compile(
    r"""\bextract_devices\s*\(\s*[\w.]+\s*\(\s*(['"])(?P<model>[^'"]+)\1"""
)
_QUOTED_RE = re.compile(r"""(['"])([^'"]*)\1""")

#: Branch key for the models a ``case`` extracts under ``else``: provided
#: under every selection, so never excluded.
_ELSE = "*"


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
                 "values": {"1k": [<model>, ...], ...},
                 "excluded": {<model>: [<value that builds it>, ...], ...},
                 "undecided": [<model>, ...],
                 "rule_decks": [<variant-relative path>, ...]},
                ...  -- one per option whose deck branches build devices
            ],
        }

    ``selected`` is the runner's binding for this variant, else the deck's
    own default -- ``None`` with reason ``runner_binding_unreadable`` when the
    runner may bind the option in a form not read (see :meth:`_Runner.hides`),
    or ``deck_defaults_conflict`` when the deck declares different defaults.
    ``default_decks`` are the files declaring ``deck_default``.
    ``excluded`` is filled only for a ``known`` option, whose selected value
    the deck lists; ``undecided`` only for an ``unknown`` one -- the models it
    controls, which the variant may or may not build. Paths are relative to
    the variant directory, so the payload never carries a host path.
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
        "runner": _relative(runner_file, variant_dir),
        "deck": _relative(deck_file, variant_dir),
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
    families = _deck_families(decks, variant_dir)
    if not families:
        return _unknown("no_option_families", variant, sources)
    options = [_option_entry(key, families[key], runner) for key in sorted(families)]
    if all(entry["status"] == STATUS_UNKNOWN for entry in options):
        return _unknown("no_resolved_option", variant, sources, options)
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
        if os.path.isfile(candidate):
            return candidate
    return None


def _relative(path: str | None, variant_dir: str) -> str | None:
    """``path`` relative to the variant directory, POSIX separators."""
    if path is None:
        return None
    relative = os.path.relpath(path, variant_dir)
    if relative.startswith(os.pardir):
        return os.path.basename(path)
    return relative.replace(os.sep, "/")


def _read(path: str | None) -> str | None:
    """The file's text, or ``None`` when there is no path or it is unreadable."""
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


@dataclass
class _Family:
    """One deck option: the device classes its ``case`` branches build."""

    constant: str | None = None
    #: ``{literal default: the files of the closure that declare it}``.
    defaults: dict[str, list[str]] = field(default_factory=dict)
    #: ``when`` value -> {model -> {rule deck: its declarations there}}.
    values: dict[str, dict[str, Counter[str]]] = field(default_factory=dict)
    #: The ``else`` branch's models, provided under every selection.
    else_models: dict[str, Counter[str]] = field(default_factory=dict)
    #: The models of a branch whose ``when`` values could not be read.
    unlisted: Counter[str] = field(default_factory=Counter)
    #: Lower-cased models the deck also declares outside this option's
    #: branches, so no value of it is shown to be exclusive.
    elsewhere: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    ambiguous: bool = False

    @property
    def default(self) -> str | None:
        """The deck's default, ``None`` when it declares none or several:
        which assignment runs last is not read."""
        return next(iter(self.defaults)) if len(self.defaults) == 1 else None


def _deck_families(
    closure: list[tuple[str, str]], variant_dir: str
) -> dict[str, _Family]:
    """``{option key: family}`` over the deck closure (``(path, code)`` per
    file), keeping the options whose branches build at least one device
    class."""
    families: dict[str, _Family] = {}
    decks = [(code, _relative(path, variant_dir) or "") for path, code in closure]
    # A constant is bound where the driver declares it and switched on in a
    # `%include`d rule deck, so the bindings are closure-wide.
    constants: dict[str, str] = {}
    for text, deck_file in decks:
        constants.update(_bind_constants(text, deck_file, families))
    for text, deck_file in decks:
        _scan_cases(text, deck_file, families, constants)
    families = {
        key: family
        for key, family in families.items()
        if family.values or family.else_models or family.unlisted
    }
    _mark_shared_models(families, [text for text, _ in decks])
    return families


def _mark_shared_models(families: dict[str, _Family], texts: list[str]) -> None:
    """Fill each family's ``elsewhere``: the models declared more often across
    the closure than in its branches -- unconditionally, under another option,
    or in a shape the branch reader does not attribute."""
    declared = Counter(
        match["model"].lower()
        for text in texts
        for match in _EXTRACT_MODEL_RE.finditer(text)
    )
    for family in families.values():
        attributed = Counter(model.lower() for model in family.unlisted.elements())
        for branch in [*family.values.values(), family.else_models]:
            for model, decks in branch.items():
                attributed[model.lower()] += sum(decks.values())
        family.elsewhere = set(declared - attributed)


def _bind_constants(
    text: str, deck_file: str, families: dict[str, _Family]
) -> dict[str, str]:
    """Record every ``CONST = $key [|| 'default']`` of ``text`` into
    ``families``; returns its ``{constant: option key}`` bindings."""
    constants: dict[str, str] = {}
    for line in text.splitlines():
        option = _DECK_OPTION_RE.match(line)
        if option is None:
            continue
        constants[option["constant"]] = option["key"]
        family = families.setdefault(option["key"], _Family())
        family.constant = option["constant"]
        if option["default"] is not None:
            family.defaults.setdefault(option["default"], []).append(deck_file)
    return constants


def _scan_cases(
    text: str, deck_file: str, families: dict[str, _Family], constants: dict[str, str]
) -> None:
    # Matched over the whole text, as `_mark_shared_models` counts them, so a
    # call wrapped across lines belongs to the branch it starts in.
    declared: dict[int, list[str]] = {}
    for match in _EXTRACT_MODEL_RE.finditer(text):
        start = text.count("\n", 0, match.start())
        declared.setdefault(start, []).append(match["model"])
    case: _Case | None = None
    for number, line in enumerate(text.split("\n")):
        header = _CASE_RE.match(line)
        if header is not None:
            key = _case_option(header["subject"], constants)
            case = (
                _Case(key, families.setdefault(key, _Family()))
                if key is not None
                else None
            )
        elif case is None:
            continue
        elif case.header(line):
            if case.closed:
                case = None
        else:
            for model in declared.get(number, ()):
                case.record(model, deck_file)


def _case_option(subject: str, constants: dict[str, str]) -> str | None:
    """The option a ``case`` subject selects: a ``$key`` global directly, or
    a constant the deck bound to one; ``None`` for any other subject."""
    if subject.startswith("$"):
        return subject[1:]
    return constants.get(subject)


@dataclass
class _Case:
    """One ``case <option>`` block being read."""

    key: str
    family: _Family
    when_indent: int | None = None
    #: The branch's literal values, ``[_ELSE]`` for ``else``, ``None`` while
    #: no ``when`` was met or when a clause's value could not be read.
    values: list[str] | None = None
    closed: bool = False

    def header(self, line: str) -> bool:
        """Consume a ``when``/``else``/``end`` that bounds a branch at the
        block's own indentation; ``False`` for branch content (or a deeper
        ``when``/``else``/``end`` of a nested construct)."""
        indent = _indent(line)
        if self.when_indent is None:
            if not _WHEN_ANY_RE.match(line):
                return False
            self.when_indent = indent
        elif indent > self.when_indent:
            return False
        listed = _WHEN_LIST_RE.match(line)
        if listed is not None:
            self.values = [value for _, value in _QUOTED_RE.findall(listed["values"])]
            return True
        if _WHEN_ANY_RE.match(line):
            self.values = None
            self.family.ambiguous = True
            return True
        keyword = _ELSE_OR_END_RE.match(line)
        if keyword is None:
            return False
        self.closed = keyword["keyword"] == "end"
        self.values = None if self.closed else [_ELSE]
        return True

    def record(self, model: str, deck_file: str) -> None:
        self.family.files.add(deck_file)
        if self.values is None:
            self.family.unlisted[model] += 1
            return
        values = self.values
        # One declaration under `when 'a', 'b'` is counted once, in `a`.
        for index, value in enumerate(values):
            branch = (
                self.family.else_models
                if values == [_ELSE]
                else self.family.values.setdefault(value, {})
            )
            branch.setdefault(model, Counter())[deck_file] += index == 0


def _option_entry(key: str, family: _Family, runner: Runner) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "option": key,
        "constant": family.constant,
        "selected": None,
        "selected_from": None,
        "deck_default": family.default,
        "default_decks": sorted(set(family.defaults.get(family.default or "", ()))),
        "status": STATUS_UNKNOWN,
        "reason": None,
        "values": {
            value: sorted(models, key=str.lower)
            for value, models in sorted(family.values.items())
        },
        "excluded": {},
        "undecided": [],
        "rule_decks": sorted(family.files),
    }
    if key in runner.bindings:
        entry["selected"], entry["selected_from"] = runner.bindings[key], "runner"
    elif runner.hides(key):
        entry["reason"] = "runner_binding_unreadable"
    elif len(family.defaults) > 1:
        entry["reason"] = "deck_defaults_conflict"
    elif family.default is not None:
        entry["selected"], entry["selected_from"] = family.default, "deck_default"
    entry["reason"] = entry["reason"] or _unknown_reason(family, entry["selected"])
    if entry["reason"] is not None:
        entry["undecided"] = _undecided(family)
        return entry
    entry["excluded"] = _excluded(family, entry["selected"])
    entry["status"] = STATUS_KNOWN
    return entry


def _excluded(family: _Family, selected: str) -> dict[str, list[str]]:
    """``{model: values that build it}`` for the models ``selected`` does not.
    Model names are compared without case, as the simulator reads them, and
    keep the deck's spelling."""
    provided = {
        model.lower() for model in [*family.values[selected], *family.else_models]
    }
    builds: dict[str, tuple[str, set[str]]] = {}
    for value, models in sorted(family.values.items()):
        for model in sorted(models):
            builds.setdefault(model.lower(), (model, set()))[1].add(value)
    return {
        model: sorted(values)
        for lower, (model, values) in sorted(builds.items())
        if lower not in provided and lower not in family.elsewhere
    }


def _undecided(family: _Family) -> list[str]:
    """The models an unreadable option controls: all its branches declare,
    less those the deck builds whatever it selects."""
    provided = {model.lower() for model in family.else_models} | family.elsewhere
    controlled = set(family.unlisted).union(*family.values.values())
    return sorted(
        (model for model in controlled if model.lower() not in provided),
        key=str.lower,
    )


def _unknown_reason(family: _Family, selected: str | None) -> str | None:
    if selected is None:
        return "no_selection"
    if family.ambiguous:
        return "branch_values_not_literal"
    if selected not in family.values:
        return "selection_not_in_deck"
    return None
