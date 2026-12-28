"""SPICE-netlist *text* primitives shared by ``klt pex``'s diagnostics.

Factored out of ``pex.py`` (issue #5477) with no behaviour change: these are
the pure text readers/tallies every netlist diagnostic in that module builds
on -- logical-line folding, ``.subckt`` header parsing, the device-model
instance multiset, and the ``.include`` expansion the multiset reads through
-- plus, since issue #8196, the per-model call-site *parameter* sets the
``instance_params_not_carried`` disclosure is the difference of, and, since
issue #3298, the device-card parity of a ``--device-only-leg`` extraction.
They depend on nothing in ``pex.py``, so they live here rather than keeping
that module's line count climbing; ``pex`` re-imports every name below, so
``klayout_tools.pex._logical_lines`` & co. still resolve for callers (and for
tests that monkeypatch them) exactly as before.
"""

from __future__ import annotations

import collections
import os
import re
from collections.abc import Callable
from operator import add, or_
from typing import Any, Generic, TypeVar

from ._spice_text import fold_spice_continuations, strip_spice_inline_comment
from ._spice_tokens import spice_nodes, split_card_assignments, split_spice_tokens
from ._text import read_text as _read_text
from .op_sanity_includes import INCLUDE_CARD_RE, IncludeState, expand_includes
from .pex_asap7 import DEVICE_MODEL_CARD_PREFIXES

#: A ``.subckt`` header line -- ``group("body")`` is everything after the
#: directive (the subcircuit name, then its pins, then optional
#: ``name=value`` parameters). See :func:`_subckt_interfaces`.
_SUBCKT_RE = re.compile(r"^\s*\.subckt\s+(?P<body>\S.*?)\s*$", re.IGNORECASE)

#: A ``.ends`` line, closing the innermost open ``.subckt``.
_ENDS_RE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)


def _logical_lines(netlist_text: str) -> list[str]:
    """``netlist_text``'s lines with ``+`` continuations folded onto the line
    they continue and inline ``$``/``;`` comments stripped by the shared
    rule in ``_spice_text`` -- so :func:`_subckt_interfaces` sees each
    `.subckt` header whole, and a ``$PDK_ROOT``-style ``.include`` reaches
    :func:`_has_include_card`/:func:`_expand_reference_includes` unmangled."""
    lines = [strip_spice_inline_comment(raw) for raw in netlist_text.splitlines()]
    return fold_spice_continuations(lines)


def _logical_cards(text: str) -> list[str]:
    """``text``'s SPICE cards with ``+`` continuation lines joined and
    full-line ``*`` comments dropped (inline comments are *not* stripped
    here -- unlike :func:`_logical_lines`)."""
    return fold_spice_continuations(
        [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.startswith("*")
        ]
    )


def _subckt_interfaces(
    netlist_text: str, *, file_scope_only: bool = False
) -> dict[str, tuple[str, list[str]]]:
    """``{lowercased subckt name: (name as written, [pin names])}`` for every
    ``.subckt`` header in ``netlist_text``, in file order.

    With ``file_scope_only``, nested definitions are private to their parent.
    Pins stop at the first ``name=value`` token (or a ``params:`` keyword) --
    a `.subckt` header's trailing default-parameter assignments are not part
    of its terminal list. Lowercased keys because ngspice itself is
    case-insensitive about subcircuit names, and `klt extract` writes an
    upper-case ``.SUBCKT`` header where a hand-written schematic netlist
    often does not.
    """
    interfaces: dict[str, tuple[str, list[str]]] = {}
    depth = 0
    for line in _logical_lines(netlist_text):
        if _ENDS_RE.match(line):
            depth = max(0, depth - 1)
            continue
        match = _SUBCKT_RE.match(line)
        if not match:
            continue
        depth += 1
        if file_scope_only and depth > 1:
            continue
        tokens = split_spice_tokens(match.group("body"))
        name = tokens[0]
        pins: list[str] = []
        for token in tokens[1:]:
            if "=" in token or token.lower() in ("params:", "param:"):
                break
            pins.append(token)
        interfaces.setdefault(name.lower(), (name, spice_nodes(pins)))
    return interfaces


def _dut_declares_a_circuit(text: str) -> bool:
    """``True`` if ``text`` -- a ``.include``/``.inc`` target's own file
    contents -- declares at least one ``.subckt`` header or circuit element
    card of its own, i.e. plausibly *is* a DUT netlist rather than
    parameter/model/corner-file content with no circuit of its own (Gap 1,
    issue #1255: a testbench whose only `.include` happens to name a shared
    corner/parameter file used to be silently swapped in as if it were the
    DUT).

    Deliberately permissive about *how* the DUT is written: both a
    ``.SUBCKT``-wrapped file (any header at all, even an empty body --
    ``_subckt_interfaces`` only parses headers) and a flat file (bare device
    cards, no wrapper) pass this check; only a file with *no* circuit
    content at all -- pure ``.param``/``.model``/``.lib``/comment/`.` control
    cards -- fails it. A flat schematic DUT against a `.SUBCKT`-wrapped
    extraction is a *different*, separately-diagnosed condition -- see
    :func:`_flat_dut_mismatch`.

    Every non-blank line that survives comment-stripping and is not itself
    a `.`-prefixed control card is treated as a circuit element -- SPICE's
    own convention is that such a line names a device/subcircuit instance
    (``R``/``C``/``L``/``M``/``Q``/``D``/``X``/``V``/``I``/...), so no fixed
    prefix list is needed.
    """
    if _subckt_interfaces(text):
        return True
    for line in _logical_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith(("*", ".")):
            continue
        return True
    return False


def _model_and_assignments(
    tokens: list[str],
) -> tuple[str | None, list[tuple[str, str]]]:
    """Return the positional model and parameter assignments on a device card.

    An empty sentinel distinguishes a parameter tail that starts immediately
    after the card name from a card with no tail, whose last token is its model.
    """
    if len(tokens) < 2:
        return None, []
    assignments, preceding = split_card_assignments(["", *tokens[1:]])
    if preceding is None:
        return tokens[-1], assignments
    return preceding or None, assignments


def _device_model_counts(netlist_text: str) -> dict[str, tuple[str, int]]:
    """``{lowercased model/subcircuit name: (name as written, instance
    count)}`` for every `M` (raw MOSFET)/`X` (subcircuit call, `klt
    extract`'s own convention for a bound MOS/bipolar device -- see
    ``pdk_spice_writer.py``'s ``_ModelBindingSpiceWriterDelegate.write_device``)/
    `Q` (raw BJT)/`D` (raw diode) device-instance card in ``netlist_text``,
    in file order.

    The model/subcircuit name is the token before the card's parameter tail,
    or the last token of a card that has none (:func:`_model_and_assignments`) --
    SPICE's own convention is that a device card's trailing tokens, after
    its nodes, are either exactly one model/subcircuit name or a run of
    ``name=value`` parameters (e.g. ``L=``/``W=``/``AS=``/``AD=``), optionally
    opened by a ``PARAMS:`` separator, never both interleaved. This holds
    identically for a raw ``M<name> d g s b <model> [L=... W=...]`` card and
    for an ``X<name> <nodes...> <subckt> [PARAMS:] [param=value ...]``
    subcircuit call, so one rule covers both without needing to know each
    card's exact node count up front.

    Lowercased keys, original-case values -- the same case-insensitive-key
    convention :func:`_subckt_interfaces` uses, since ngspice is
    case-insensitive about model/subcircuit names the same way it is about
    `.subckt` names.
    """
    counts: _Counts = {}
    for line in _logical_lines(netlist_text):
        card = _device_card(line)
        if card is None:
            continue
        _, model, _ = card
        key = model.lower()
        existing_name, existing_count = counts.get(key, (model, 0))
        counts[key] = (existing_name, existing_count + 1)
    return counts


_Counts = dict[str, tuple[str, int]]
_ParamSets = dict[str, tuple[str, frozenset[str]]]
_Assignments = list[tuple[str, str]]
_Value = TypeVar("_Value")
_DeviceCard = tuple[str, str, _Value]


def _device_card(line: str) -> _DeviceCard[_Assignments] | None:
    """Return the prefix, original model spelling and parameter assignments."""
    stripped = line.strip()
    if not stripped or stripped[0].upper() not in DEVICE_MODEL_CARD_PREFIXES:
        return None
    model, assignments = _model_and_assignments(split_spice_tokens(stripped))
    if model is None:
        return None
    return stripped[0].upper(), model, assignments


def _subckt_cards(
    netlist_text: str, leaf_value: Callable[[_Assignments], _Value]
) -> dict[str, list[_DeviceCard[_Value]]]:
    """Group device cards by case-insensitive subcircuit name, or "" for file scope."""
    scopes: dict[str, list[_DeviceCard[_Value]]] = {"": []}
    stack: list[str] = []
    for line in _logical_lines(netlist_text):
        header = _SUBCKT_RE.match(line)
        if header:
            stack.append(header.group("body").split()[0].lower())
            scopes.setdefault(stack[-1], [])
        elif _ENDS_RE.match(line):
            if stack:
                stack.pop()
        else:
            card = _device_card(line)
            if card:
                prefix, model, assignments = card
                scopes[stack[-1] if stack else ""].append(
                    (prefix, model, leaf_value(assignments))
                )
    return scopes


def _hierarchy_root(local: set[str], called: set[str], top: str | None) -> str | None:
    """``top`` when it names a local definition (case-insensitively), else the
    sole definition nothing calls, else ``None``."""
    wanted = (top or "").lower()
    if wanted in local:
        return wanted
    roots = local - called
    return next(iter(roots)) if len(roots) == 1 else None


class _DeviceHierarchy(Generic[_Value]):
    def __init__(
        self,
        netlist_text: str,
        top: str | None,
        leaf_value: Callable[[_Assignments], _Value],
    ) -> None:
        self.cards = _subckt_cards(netlist_text, leaf_value)
        self.local = set(self.cards) - {""}
        called = {
            model.lower()
            for cards in self.cards.values()
            for prefix, model, _ in cards
            if prefix == "X" and model.lower() in self.local
        }
        self.has_local_calls = bool(called)
        self.root = _hierarchy_root(self.local, called, top)

    def collect(
        self,
        combine: Callable[[_Value, _Value], _Value],
    ) -> dict[str, tuple[str, _Value]]:
        """Fold leaf values per model, reusing each expanded cell once per call."""
        memo: dict[str, dict[str, tuple[str, _Value]]] = {}

        def merge(
            into: dict[str, tuple[str, _Value]], found: dict[str, tuple[str, _Value]]
        ) -> None:
            for key, (shown, value) in found.items():
                if key in into:
                    shown, prior = into[key]
                    value = combine(prior, value)
                into[key] = (shown, value)

        def expand(scope: str, trail: tuple[str, ...]) -> dict[str, tuple[str, _Value]]:
            if scope in memo:
                return memo[scope]
            out: dict[str, tuple[str, _Value]] = {}
            for prefix, model, value in self.cards[scope]:
                key = model.lower()
                if prefix != "X" or key not in self.local:
                    merge(out, {key: (model, value)})
                elif self.root is not None and key not in trail:
                    merge(out, expand(key, (*trail, key)))
            memo[scope] = out
            return out

        merged: dict[str, tuple[str, _Value]] = {}
        for scope in [
            "",
            *([self.root] if self.root is not None else sorted(self.local)),
        ]:
            merge(merged, expand(scope, (scope,)))
        return merged


def _instantiated_model_counts(netlist_text: str, top: str | None) -> _Counts:
    """:func:`_device_model_counts` for the devices *instantiated from* ``top``
    when ``netlist_text`` calls its own ``.subckt`` definitions (issue #6559),
    and exactly that card scan otherwise.

    ``klt extract --engine klayout-runset`` writes every circuit the runset
    produced, so a hierarchical runset leaves ``X`` calls into locally defined
    ``.subckt``\\ s. A plain card scan is wrong twice over there: each call is
    tallied as a device *named after the local cell*, and a device inside a
    definition counts once per definition rather than once per instance. Here
    an ``X`` card whose target is defined in the same text is a hierarchy edge,
    not a device: it contributes what its target instantiates, once per call.
    The cell name is never a key, and a leaf called twice counts twice.

    A netlist with no such call -- every flat netlist, and every ``klt extract``
    curated-deck output -- is returned by the plain card scan, unchanged.
    ``top`` names the root case-insensitively; failing that, the sole
    definition nothing else calls. When neither identifies one (not reachable
    from ``klt extract``, which refuses a netlist without a single top circuit)
    every definition is counted once with its local calls dropped, so a cell
    name is still never reported as a device family.
    """
    hierarchy = _DeviceHierarchy(netlist_text, top, lambda _: 1)
    if not hierarchy.has_local_calls:
        return _device_model_counts(netlist_text)
    return hierarchy.collect(add)


def _called_local_subckts(netlist_text: str) -> list[str]:
    """The ``.subckt``\\ s ``netlist_text`` both defines and instantiates with
    an ``X`` card, as their headers spell them, in definition order."""
    local = _subckt_interfaces(netlist_text)
    called: set[str] = set()
    for line in _logical_lines(netlist_text) if local else ():
        stripped = line.strip()
        if not stripped or stripped[0].upper() != "X":
            continue
        model, _ = _model_and_assignments(split_spice_tokens(stripped))
        if model is not None:
            called.add(model.lower())
    return [name for key, (name, _pins) in local.items() if key in called]


def _reference_is_hierarchical(netlist_text: str) -> bool:
    """``True`` if ``netlist_text`` contains an `X` device-instance card
    whose target names a `.subckt` **defined elsewhere in the same file**
    -- i.e. the netlist is hierarchical (a leaf `.subckt` plus one or more
    instance calls of it) rather than flat.

    `klt extract`'s curated-engine output is flat, by design
    (``docs/cli/extract.md``: "Extraction is flat, not hierarchical"; a
    ``--engine klayout-runset`` extraction may instead be hierarchical,
    whose devices are counted by instantiation), so a hierarchical
    *reference* netlist compared against a flat extraction is exactly the
    shape issue #1085 already documents for `klt lvs` (a leaf `.subckt`
    called N times on the reference side has no counterpart circuit on the
    flat extracted side to pair against). The same mismatch shows up here:
    a device nested inside a locally-defined `.subckt` appears once per
    *definition* in `_device_model_counts`'s card scan, not once per
    physical *instance*, while a flat extracted side counts once per
    instance -- so a purely hierarchy-representation difference can
    produce the same divergent multiset a genuine device-flavour swap
    would, without being one. See :func:`_model_mismatch`.
    """
    return bool(_called_local_subckts(netlist_text))


def _has_include_card(netlist_text: str) -> bool:
    return any(
        INCLUDE_CARD_RE.match(line.strip()) for line in _logical_lines(netlist_text)
    )


def _expand_reference_includes(
    netlist_text: str, netlist_path: str, included: dict[str, str] | None = None
) -> str:
    """``netlist_text`` with each resolvable ``.include``/``.inc`` card
    replaced by the included file's lines (issue #4630), so a thin
    ``.subckt`` wrapper around an included device file is tallied by its
    real devices. Unresolvable includes are dropped, never raised.
    ``included`` collects the files read, ``{real path: path as included}``."""
    base_dir = os.path.dirname(os.path.abspath(netlist_path))
    state = IncludeState(base_dir)
    lines = expand_includes(_logical_lines(netlist_text), base_dir, state)
    if included is not None:
        included.update(state.seen)
    return "\n".join(lines)


def _leaf_params_of(netlist_text: str, top: str | None) -> _ParamSets:
    """Collect the union of parameter names on leaf models reached from the root."""

    def names(assignments: _Assignments) -> frozenset[str]:
        return frozenset(name.lower() for name, _ in assignments)

    return _DeviceHierarchy(netlist_text, top, names).collect(or_)


def _instance_params_not_carried(
    *,
    reference_netlist: str | None,
    extracted_netlist: str,
    extracted_top: str | None = None,
) -> dict[str, list[str]] | None:
    """The ``instance_params_not_carried`` disclosure (issue #8196), or
    ``None`` when no reference netlist was supplied.

    For every leaf device model *both* netlists instantiate -- ``M``/``X``/
    ``Q``/``D``/``N`` cards matched case-insensitively, the reference's
    ``.include``\\ s read through, a ``klayout-runset`` hierarchy expanded
    from ``extracted_top``, or with no single top (a multi-top run's combined
    file, issue #9422) every root's cards, one root per ``--top`` -- the
    lowercased call-site parameter names the reference cards set that the
    extracted cards of that model do not, keyed by the reference's spelling
    of the model and sorted. A model with nothing left out is omitted, so
    ``{}`` means every reference parameter on a shared model is carried. No
    value is compared and no expression is evaluated: the names are the
    disclosure, there so a ``delta[]`` reader can tell a parameter-default
    shift (a schematic symbol's ``nrd``/``nrs`` against the PDK subcircuit's
    own default) from parasitics. Models only one side instantiates are
    :func:`klayout_tools.pex._model_mismatch`'s to report, not this field's.
    """
    if not reference_netlist:
        return None
    reference = _leaf_params_of(
        _expand_reference_includes(
            _read_text(reference_netlist) or "", reference_netlist
        ),
        None,
    )
    extracted = _leaf_params_of(_read_text(extracted_netlist) or "", extracted_top)
    omitted = {
        shown: sorted(names - extracted[key][1])
        for key, (shown, names) in reference.items()
        if key in extracted and names - extracted[key][1]
    }
    return dict(sorted(omitted.items()))


_STAR_NODE_SUFFIX = re.compile(r"__t\d+(?=\s|$)")


def _device_only_parity(
    parasitic_netlist: str, device_only_netlist: str
) -> dict[str, Any]:
    """Whether the parasitic-free extraction (issue #3298) carries the same
    devices as the parasitic one, with the parasitic extraction's
    per-terminal ``<net>__tN`` star nodes mapped back to ``<net>``: every
    non-``R``/``C`` card must match as a multiset, and every ``R``/``C`` card
    the device-only netlist has (a real resistor/capacitor device) must
    also be in the parasitic one -- the parasitic ``R``/``C`` cards cannot be
    told from real ones by name, so they are the only cards allowed to be
    extra on that side. The leg is only a *device-only* leg if this holds, so
    a divergence is reported rather than assumed away
    (``device_cards_match: false``)."""

    def cards(path: str, *, strip_star: bool) -> list[str]:
        found = [
            card
            for card in _logical_cards(_read_text(path) or "")
            if not card.startswith(".")
        ]
        if strip_star:
            found = [_STAR_NODE_SUFFIX.sub("", card) for card in found]
        return found

    def active(found: list[str]) -> collections.Counter[str]:
        return collections.Counter(c for c in found if c[0].upper() not in "RC")

    parasitic_cards = cards(parasitic_netlist, strip_star=True)
    device_only_cards = cards(device_only_netlist, strip_star=False)
    passive_extra = collections.Counter(
        c for c in device_only_cards if c[0].upper() in "RC"
    ) - collections.Counter(c for c in parasitic_cards if c[0].upper() in "RC")
    return {
        "device_card_count": len(device_only_cards),
        "device_cards_match": (
            active(parasitic_cards) == active(device_only_cards) and not passive_extra
        ),
    }
