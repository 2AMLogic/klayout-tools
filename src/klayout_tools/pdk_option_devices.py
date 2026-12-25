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
  ``-rd`` switch bindings select the option values (``switches["poly_res"] =
  "1k"`` under ``if arguments["--variant"] == "D":``);
* the **LVS deck closure** (the ``<variant>.lvs`` runset and the files it
  includes): the option constants with their defaults (``POLY_RES =
  $poly_res || '1k'``) and the option-controlled extraction declarations
  (``case POLY_RES`` / ``when '2k'`` / ``extract_devices(...('ppolyf_u_2k',
  ...))``) map each option value to the device classes it builds.

A model is **excluded** when the deck extracts it under some value of an
option but not under the selected one. Everything else is left alone: a class
the deck extracts unconditionally, a name the deck never declares, or an
option whose selection cannot be read all stay unjudged -- the caller is told
the capability is *unknown*, never that the netlist is compatible.

Reading is best-effort, and what cannot be read is never guessed. A ``when``
clause that is not a literal list, or a selection the deck does not list,
makes that option unknown. So does a runner that is present and may bind the
option without a literal binding having been read for the variant: the runner
overrides the deck's defaults, so a default is no evidence then. It stands
only for a variant with no runner, or a runner that never names the option. A
deck that cannot be read is treated as absent.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

from .drc_deck_includes import _deck_script_files
from .pdk import _klayout_lvs_dir, lvs_deck_file, variant_dir_of

#: The runner a variant ships beside its LVS runset (gf180mcuD and sky130A
#: both name it so); the only file whose switch bindings are read.
LVS_RUNNER_NAMES = ("run_lvs.py",)

#: The ``status`` of :func:`option_device_families`: ``known`` when at least
#: one option's selection resolves against the deck, ``unknown`` otherwise.
STATUS_KNOWN = "known"
STATUS_UNKNOWN = "unknown"

# `if <cond>:` / `elif <cond>:` -- a Python branch header of the runner.
_RUNNER_BRANCH_RE = re.compile(r"^\s*(?:el)?if\s+(?P<cond>[^#]+?)\s*:\s*(?:#.*)?$")
# The literal a runner condition compares against (`== "D"`).
_RUNNER_LITERAL_RE = re.compile(r"""==\s*(['"])(?P<value>[^'"]*)\1""")
# `switches["poly_res"] = "1k"` -- one `-rd` switch binding.
_RUNNER_BINDING_RE = re.compile(
    r"""^\s*[\w.\[\]'"]*?\[\s*(?P<key_quote>['"])(?P<key>[\w.-]+)(?P=key_quote)\s*\]"""
    r"""\s*=\s*(?P<value_quote>['"])(?P<value>[^'"]*)(?P=value_quote)\s*(?:#.*)?$"""
)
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
                 "status": "known" | "unknown", "reason": None | <why unknown>,
                 "values": {"1k": [<model>, ...], ...},
                 "excluded": {<model>: [<value that builds it>, ...], ...},
                 "rule_decks": [<variant-relative path>, ...]},
                ...  -- one per option whose deck branches build devices
            ],
        }

    ``selected`` is the runner's binding for this variant, else the deck's
    own default -- ``None`` with reason ``runner_binding_unreadable`` when the
    runner may bind the option in a form not read (see :meth:`_Runner.hides`).
    ``excluded`` is filled only for a ``known`` option, whose selected value
    the deck lists. Paths are relative to the variant directory, so the
    payload never carries a host path.
    """
    pdk = pdk or {}
    variant = pdk.get("variant")
    root = pdk.get("root")
    if not variant or not root:
        return _unknown("no_pdk", variant)
    klayout_dir = (pdk.get("assets") or {}).get("klayout")
    variant_dir = variant_dir_of(pdk) if klayout_dir else None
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

    runner = _read_runner(runner_file, variant)
    families = _deck_families(_deck_script_files(deck_file), variant_dir)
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


def _variant_keys(variant: str) -> set[str]:
    """The spellings a runner's ``--variant`` selector may use for ``variant``:
    the name itself, and a trailing suite letter (``gf180mcuD`` -> ``d``)."""
    keys = {variant.lower()}
    if variant[-1].isalnum():
        keys.add(variant[-1].lower())
    return keys


@dataclass
class _Runner:
    """What was read of the variant's LVS runner (empty when it ships none)."""

    #: ``{switch key: literal value}`` bound where the variant is selected.
    bindings: dict[str, str] = field(default_factory=dict)
    #: The runner's text without its comment lines.
    code: str = ""
    #: The runner is not readable text, or it has a branch selecting the
    #: variant from which not one literal binding was read.
    opaque: bool = False

    def hides(self, key: str) -> bool:
        """Whether the runner may bind ``key`` in a form not read here, so
        the deck's default is no evidence of what the variant selects."""
        if key in self.bindings:
            return False
        return self.opaque or re.search(rf"\b{re.escape(key)}\b", self.code) is not None


def _read_runner(runner_file: str | None, variant: str) -> _Runner:
    """Read the ``-rd`` switch bindings the runner makes inside a branch whose
    condition selects ``variant``; a later binding of the same key wins, as
    the runner's own dict assignment would."""
    if runner_file is None:
        return _Runner()
    text = _read(runner_file)
    if text is None:
        return _Runner(opaque=True)
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    keys = _variant_keys(variant)
    bindings: dict[str, str] = {}
    selected = False
    for index, line in enumerate(lines):
        branch = _RUNNER_BRANCH_RE.match(line)
        if branch is None or not _selects_variant(branch["cond"], keys):
            continue
        selected = True
        depth = _indent(line)
        for body_line in lines[index + 1 :]:
            if not body_line.strip():
                continue
            if _indent(body_line) <= depth:
                break
            binding = _RUNNER_BINDING_RE.match(body_line)
            if binding is not None:
                bindings[binding["key"]] = binding["value"]
    return _Runner(bindings, "\n".join(lines), opaque=selected and not bindings)


def _selects_variant(condition: str, keys: set[str]) -> bool:
    """Whether a runner branch condition compares a ``variant``-named
    expression against a literal that names this variant."""
    if not re.search(r"variant", condition, re.IGNORECASE):
        return False
    literal = _RUNNER_LITERAL_RE.search(condition)
    return literal is not None and literal["value"].lower() in keys


@dataclass
class _Family:
    """One deck option: the device classes its ``case`` branches build."""

    constant: str | None = None
    default: str | None = None
    #: ``when`` value -> {model -> {rule deck that declares it}}.
    values: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    #: The ``else`` branch's models, provided under every selection.
    else_models: dict[str, set[str]] = field(default_factory=dict)
    files: set[str] = field(default_factory=set)
    ambiguous: bool = False


def _deck_families(deck_files: list[str], variant_dir: str) -> dict[str, _Family]:
    """``{option key: family}`` over the deck closure, keeping the options
    whose branches build at least one device class."""
    families: dict[str, _Family] = {}
    decks = [
        (_read(path) or "", _relative(path, variant_dir) or "") for path in deck_files
    ]
    # A constant is bound where the driver declares it and switched on in a
    # `%include`d rule deck, so the bindings are closure-wide.
    constants: dict[str, str] = {}
    for text, _ in decks:
        constants.update(_bind_constants(text, families))
    for text, deck_file in decks:
        _scan_cases(text, deck_file, families, constants)
    return {
        key: family
        for key, family in families.items()
        if family.values or family.else_models
    }


def _bind_constants(text: str, families: dict[str, _Family]) -> dict[str, str]:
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
            family.default = option["default"]
    return constants


def _scan_cases(
    text: str, deck_file: str, families: dict[str, _Family], constants: dict[str, str]
) -> None:
    case: _Case | None = None
    for line in text.splitlines():
        header = _CASE_RE.match(line)
        if header is not None:
            key = _case_option(header["subject"], constants)
            case = (
                _Case(key, families.setdefault(key, _Family()))
                if key is not None
                else None
            )
            continue
        if case is None:
            continue
        if not case.header(line):
            if case.values is not None:
                for match in _EXTRACT_MODEL_RE.finditer(line):
                    case.record(match["model"], deck_file)
            elif case.closed:
                case = None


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
        if self.values == [_ELSE]:
            self.family.else_models.setdefault(model, set()).add(deck_file)
            return
        for value in self.values or ():
            self.family.values.setdefault(value, {}).setdefault(model, set()).add(
                deck_file
            )


def _option_entry(key: str, family: _Family, runner: _Runner) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "option": key,
        "constant": family.constant,
        "selected": None,
        "selected_from": None,
        "deck_default": family.default,
        "status": STATUS_UNKNOWN,
        "reason": None,
        "values": {
            value: sorted(models, key=str.lower)
            for value, models in sorted(family.values.items())
        },
        "excluded": {},
        "rule_decks": sorted(family.files),
    }
    if key in runner.bindings:
        entry["selected"], entry["selected_from"] = runner.bindings[key], "runner"
    elif runner.hides(key):
        entry["reason"] = "runner_binding_unreadable"
        return entry
    elif family.default is not None:
        entry["selected"], entry["selected_from"] = family.default, "deck_default"
    reason = _unknown_reason(family, entry["selected"])
    if reason is not None:
        entry["reason"] = reason
        return entry
    provided = set(family.values[entry["selected"]]) | set(family.else_models)
    every = {model for models in family.values.values() for model in models}
    entry["excluded"] = {
        model: sorted(
            value for value, models in family.values.items() if model in models
        )
        for model in sorted(every - provided, key=str.lower)
    }
    entry["status"] = STATUS_KNOWN
    return entry


def _unknown_reason(family: _Family, selected: str | None) -> str | None:
    if selected is None:
        return "no_selection"
    if family.ambiguous:
        return "branch_values_not_literal"
    if selected not in family.values:
        return "selection_not_in_deck"
    return None
