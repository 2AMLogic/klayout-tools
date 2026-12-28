"""Pattern / all-nets / probe selectors for ``klt extract``'s
``--critical-net`` and ``--parasitics-net`` scoping (issues #2974, #10207).

Both flags take exact net names, which is awkward for a regular generated
array (``bl_0 .. bl_N``) where the caller would otherwise have to expand one
flag per net. The selectors here are resolved *against the extracted net
set* -- a glob cannot be expanded at flag-parse time because the nets do not
exist yet -- and the result is merged with any exact names, so everything
downstream (the coupling pass, ground-pass scoping, warnings) keeps working
on the same concrete, escaped-spelling ``frozenset[str]`` it always did.

Matching is shell-style (:func:`fnmatch.fnmatchcase`) against the escaped
spelling ``spice_safe_net_name(_net_identity_name(net))`` -- the spelling
``parasitics.nets[].net`` reports and the exact-name flags compare against.
Anonymous (``\\$<n>``) nets are never swept in implicitly: a glob matches one
only when the glob itself starts with ``\\$``, and ``--critical-net-all``
skips them entirely.

The exact-name lists accept two prefixes (issue #10207, parsed by
:func:`split_exact_net_selectors`). ``probe:<name>`` selects the net a
``--probe`` of that name found, on the same extraction -- the one way to name
an unlabelled net, whose ``\\$N`` placeholder is unknown until the run has
finished. ``literal:<name>`` is the escape for a net that is itself spelled
like a selector (a net labelled ``probe:clk`` is ``literal:probe:clk``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any

from .extract_base import ExtractError
from .extract_parasitics import _net_identity_name, spice_safe_net_name

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


#: Selects the net a ``--probe`` of this name found (issue #10207).
PROBE_SELECTOR_PREFIX = "probe:"
#: Escape for a net whose own name starts with :data:`PROBE_SELECTOR_PREFIX`
#: (or with this prefix).
LITERAL_SELECTOR_PREFIX = "literal:"


class SelectorWarning(str):
    """A warning about a net selection itself, marked where it is raised.

    A consumer that carries only these (``klt pex``'s merged runset leg,
    issue #11075) cannot go by the wording: other diagnostics quote layout
    labels, which may spell a flag. Serializes as a plain string."""


@dataclass(frozen=True)
class ExactNetSelectors:
    """An exact-name list (``--critical-net`` / ``--parasitics-net``) with
    its selector syntax resolved (issue #10207)."""

    #: Plain names, plus each ``literal:`` escape with its prefix removed.
    names: tuple[str, ...] = ()
    #: The ``<name>`` of every ``probe:<name>`` selector, in request order.
    probes: tuple[str, ...] = ()
    #: ``True`` when the list used selector syntax at all. Such a list is
    #: echoed as the concrete names it resolved to, like a pattern-resolved
    #: one, instead of verbatim.
    resolved: bool = False

    def __bool__(self) -> bool:
        return self.resolved


def split_exact_net_selectors(names: Sequence[str] | None) -> ExactNetSelectors:
    """Split an exact net-name list by its selector prefixes.

    ``probe:<name>`` becomes a probe selector (``<name>`` may be empty --
    that simply names no probe); ``literal:<name>`` loses the prefix and is
    otherwise taken verbatim; anything else is itself.
    """
    names = tuple(names or ())
    return ExactNetSelectors(
        names=tuple(
            name[len(LITERAL_SELECTOR_PREFIX) :]
            if name.startswith(LITERAL_SELECTOR_PREFIX)
            else name
            for name in names
            if not name.startswith(PROBE_SELECTOR_PREFIX)
        ),
        probes=tuple(
            name[len(PROBE_SELECTOR_PREFIX) :]
            for name in names
            if name.startswith(PROBE_SELECTOR_PREFIX)
        ),
        resolved=any(
            name.startswith((PROBE_SELECTOR_PREFIX, LITERAL_SELECTOR_PREFIX))
            for name in names
        ),
    )


def _validate_probe_selectors(
    probes: Sequence[str],
    flag: str,
    given: Sequence[Mapping[str, Any]],
    parasitics: bool,
) -> None:
    """Refuse ``flag``'s ``probe:`` selectors that cannot resolve, before any
    extraction work: without ``--parasitics`` (the passes they scope), or
    naming no ``--probe`` of this request."""
    if not probes:
        return
    if not parasitics:
        raise ExtractError(f"{flag} probe:{probes[0]!r} requires --parasitics")
    known = [probe["name"] for probe in given]
    for name in probes:
        if name not in known:
            offered = (
                f"--probe names given: {', '.join(repr(k) for k in known)}"
                if known
                else "no --probe was given"
            )
            raise ExtractError(
                f"{flag} probe:{name!r} names no --probe in this request ({offered}) "
                f"-- add --probe 'name={name},layer=<role>,x=<um>,y=<um>' or drop "
                "the selector. See docs/cli/extract.md's 'Selecting a net by "
                "probe' section."
            )


@dataclass
class NetSelectors:
    """Requested pattern selectors plus (after :meth:`resolve`) their result."""

    critical_patterns: tuple[str, ...] = ()
    critical_all: bool = False
    critical_excludes: tuple[str, ...] = ()
    parasitics_patterns: tuple[str, ...] = ()
    strict: bool = False
    error: Callable[[str], Exception] = ValueError
    #: The exact-name lists' ``probe:`` / ``literal:`` selectors (issue
    #: #10207); the default is a list that used no selector syntax.
    critical_exact: ExactNetSelectors = ExactNetSelectors()
    parasitics_exact: ExactNetSelectors = ExactNetSelectors()
    # Filled by `resolve`.
    critical_nets: frozenset[str] | None = None
    parasitics_nets: frozenset[str] | None = None
    #: ``{net_id: escaped name}`` of every net a ``--parasitics-net-pattern``
    #: matched, keyed by the ``net_id`` its ``parasitics.nets[]`` row carries.
    #: Unlike ``parasitics_nets`` it holds no exact ``--parasitics-net`` name
    #: and no name absent from the layout, and it keeps each same-labelled
    #: island apart (``set_statistics`` counts nets, not spellings).
    parasitics_pattern_nets: dict[int, str] = field(default_factory=dict)
    #: ``{probe name: {"net", "net_id"}}`` per ``probe:`` selector, once
    #: resolved: the net each probe selected, in the identity spelling the
    #: selector lists carry and keyed by the probe's own ``cluster_id``.
    critical_probe_nets: dict[str, dict[str, Any]] = field(default_factory=dict)
    parasitics_probe_nets: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_critical(self) -> bool:
        return (
            bool(self.critical_patterns)
            or self.critical_all
            or bool(self.critical_exact)
        )

    @property
    def resolves_parasitics(self) -> bool:
        """``--parasitics-net`` was given a selector, so its echo carries
        the resolved names rather than the request verbatim."""
        return bool(self.parasitics_patterns) or bool(self.parasitics_exact)

    def _requested_selectors(self) -> list[str]:
        """The selectors that are matched against the extracted nets, each
        spelled as the flag that gave it. A ``literal:`` escape is not among
        them: it names its net verbatim, so there is nothing to resolve."""
        requested: list[str] = []
        if self.critical_all:
            requested.append("--critical-net-all")
        requested.extend(
            f"--critical-net-pattern {pattern!r}" for pattern in self.critical_patterns
        )
        requested.extend(
            f"--parasitics-net-pattern {pattern!r}"
            for pattern in self.parasitics_patterns
        )
        requested.extend(
            f"--critical-net probe:{name!r}" for name in self.critical_exact.probes
        )
        requested.extend(
            f"--parasitics-net probe:{name!r}" for name in self.parasitics_exact.probes
        )
        return requested

    def resolve(
        self,
        circuit: kdb.Circuit | None,
        deck: ExtractionDeck,
        critical_nets: frozenset[str] | None,
        parasitics_nets: frozenset[str] | None,
        *,
        probe_results: Sequence[Mapping[str, Any]] = (),
    ) -> tuple[frozenset[str] | None, frozenset[str] | None]:
        """Merge the exact names with the selector matches for ``circuit``.

        ``probe_results`` are this run's ``--probe`` rows (as ``probes[]``
        reports them); only a ``probe:`` selector reads them.

        ``circuit`` is ``None`` when the top cell extracted to no circuit
        (issue #11095). A selector is matched against the extracted nets, so
        it then has nothing to resolve against and raises :attr:`error`
        naming the flags that gave it -- never a crash, and never a silently
        empty selection. A list of only ``literal:`` escapes needs no nets
        and passes through unchanged, exactly as the plain names do."""
        requested = self._requested_selectors()
        if circuit is None and requested:
            who = "the selectors have" if len(requested) > 1 else "the selector has"
            raise self.error(
                f"{', '.join(requested)}: the top cell extracted to no circuit "
                "(this deck recognized no device, named net or subcircuit in "
                f"it), so {who} nothing to resolve against. Check the layout, "
                "--deck and --top, or drop the selector."
            )
        named: list[str] = []
        anonymous: list[str] = []
        identities: dict[int, str] = {}
        nets = circuit.each_net() if circuit is not None else ()
        for net in nets:
            name = net.expanded_name()
            if name == deck.substrate_net or name.startswith(
                f"{deck.substrate_net}_iso"
            ):
                continue
            if net.cluster_id == 0:
                continue
            escaped = spice_safe_net_name(_net_identity_name(net))
            identities[net.cluster_id] = escaped
            (anonymous if name.startswith("$") else named).append(escaped)

        if self.has_critical:
            matched = self._select(
                "--critical-net-pattern",
                self.critical_patterns,
                named,
                anonymous,
                select_all=self.critical_all,
                excludes=self.critical_excludes,
            )
            critical_nets = frozenset(critical_nets or ()) | matched
        if self.parasitics_patterns:
            matched = self._select(
                "--parasitics-net-pattern",
                self.parasitics_patterns,
                named,
                anonymous,
            )
            parasitics_nets = frozenset(parasitics_nets or ()) | matched
            self.parasitics_pattern_nets = {
                net_id: name for net_id, name in identities.items() if name in matched
            }
        # Issue #10207: a probe names one net object, so it resolves through
        # its `cluster_id` to the same identity spelling every other
        # selector compares against -- never through the probe's displayed
        # `net`, which is `expanded_name()` and may differ from it.
        if self.critical_exact.probes:
            self.critical_probe_nets = self._resolve_probes(
                "--critical-net", self.critical_exact.probes, probe_results, identities
            )
            critical_nets = frozenset(critical_nets or ()) | {
                entry["net"] for entry in self.critical_probe_nets.values()
            }
        if self.parasitics_exact.probes:
            self.parasitics_probe_nets = self._resolve_probes(
                "--parasitics-net",
                self.parasitics_exact.probes,
                probe_results,
                identities,
            )
            parasitics_nets = frozenset(parasitics_nets or ()) | {
                entry["net"] for entry in self.parasitics_probe_nets.values()
            }
        self.critical_nets = critical_nets
        self.parasitics_nets = parasitics_nets
        return critical_nets, parasitics_nets

    def _resolve_probes(
        self,
        flag: str,
        probes: Sequence[str],
        probe_results: Sequence[Mapping[str, Any]],
        identities: dict[int, str],
    ) -> dict[str, dict[str, Any]]:
        """``{probe name: {"net", "net_id"}}`` for each ``probe:`` selector.

        Raises :attr:`error` for a probe that is absent from
        ``probe_results``, found no net, or found one the parasitics passes
        never select -- a selector must never silently scope nothing, scope
        a different net, or fall back to a literal name.
        """
        by_name = {entry["name"]: entry for entry in probe_results}
        resolved: dict[str, dict[str, Any]] = {}
        for name in probes:
            entry = by_name.get(name)
            if entry is None:
                raise self.error(
                    f"{flag} probe:{name!r} names no --probe in this request -- add "
                    f"--probe 'name={name},layer=<role>,x=<um>,y=<um>' or drop the "
                    "selector. See docs/cli/extract.md's 'Selecting a net by "
                    "probe' section."
                )
            if not entry["found"]:
                raise self.error(
                    f"{flag} probe:{name!r} found no net at x={entry['x_um']} um, "
                    f"y={entry['y_um']} um on {entry['layer']} -- nothing to select. "
                    "Move the probe onto the net, or drop the selector."
                )
            escaped = identities.get(entry["cluster_id"])
            if escaped is None:
                raise self.error(
                    f"{flag} probe:{name!r} landed on net {entry['net']!r} (net_id "
                    f"{entry['cluster_id']}), which the parasitics passes never "
                    "select: it is the deck's substrate net, or has no layout "
                    "cluster. Move the probe, or drop the selector."
                )
            resolved[name] = {"net": escaped, "net_id": entry["cluster_id"]}
            islands = sum(1 for other in identities.values() if other == escaped)
            if islands > 1:
                self.warnings.append(
                    f"{flag} probe:{name!r} landed on net {escaped!r} (net_id "
                    f"{entry['cluster_id']}), but {islands} distinct nets share "
                    "that spelling -- every one of them is selected, exactly as "
                    f"naming {escaped!r} directly would. See docs/cli/extract.md's "
                    "'Selecting a net by probe' section."
                )
        return resolved

    def _select(
        self,
        flag: str,
        patterns: Sequence[str],
        named: Iterable[str],
        anonymous: Iterable[str],
        *,
        select_all: bool = False,
        excludes: Sequence[str] = (),
    ) -> frozenset[str]:
        named = list(named)
        anonymous = list(anonymous)
        selected: set[str] = set()
        if select_all:
            selected.update(named)
        unmatched: list[str] = []
        for pattern in patterns:
            candidates = anonymous + named if pattern.startswith("\\$") else named
            hits = {name for name in candidates if fnmatchcase(name, pattern)}
            if not hits:
                unmatched.append(pattern)
            selected |= hits
        selected = {
            name
            for name in selected
            if not any(fnmatchcase(name, ex) for ex in excludes)
        }
        problems: list[str] = []
        if unmatched:
            problems.append(
                f"{flag} pattern(s) "
                f"{', '.join(repr(p) for p in unmatched)} match no net in this "
                "layout"
            )
        if select_all and not selected:
            problems.append(
                "--critical-net-all selects no net in this layout "
                "(after --critical-net-exclude)"
            )
        for problem in problems:
            if self.strict:
                raise self.error(f"{problem} (--strict-net-patterns)")
            self.warnings.append(
                f"{problem} -- nothing was scoped for "
                "them. See docs/cli/extract.md's '--critical-net' section."
            )
        return frozenset(selected)

    def echo(self) -> dict[str, Any]:
        """Additive ``parasitics`` report fields for the requested selectors."""
        out: dict[str, Any] = {}
        if self.critical_patterns:
            out["critical_net_patterns"] = list(self.critical_patterns)
        if self.critical_all:
            out["critical_net_all"] = True
            out["critical_net_excludes"] = list(self.critical_excludes)
        if self.parasitics_patterns:
            out["parasitics_net_patterns"] = list(self.parasitics_patterns)
        # Issue #10207: which net each `probe:` selector resolved to.
        if self.critical_exact.probes:
            out["critical_net_probes"] = dict(self.critical_probe_nets)
        if self.parasitics_exact.probes:
            out["parasitics_net_probes"] = dict(self.parasitics_probe_nets)
        return out


def _build_net_selectors(
    critical_net_patterns: Sequence[str] | None,
    critical_net_all: bool,
    critical_net_excludes: Sequence[str] | None,
    parasitics_net_patterns: Sequence[str] | None,
    strict_net_patterns: bool,
    *,
    parasitics: bool,
    critical_exact: ExactNetSelectors = ExactNetSelectors(),
    parasitics_exact: ExactNetSelectors = ExactNetSelectors(),
) -> NetSelectors | None:
    """Validate the selector flags (issues #2974, #10207); ``None`` when none
    was given, so every report stays byte-identical to before.

    ``critical_exact``/``parasitics_exact`` are the exact-name lists after
    :func:`split_exact_net_selectors`; a ``probe:`` selector among them must
    already have passed :func:`_validate_probe_selectors`."""
    if critical_net_excludes and not critical_net_all:
        raise ExtractError("--critical-net-exclude requires --critical-net-all")
    patterns = any((critical_net_patterns, critical_net_all, parasitics_net_patterns))
    if not patterns and strict_net_patterns:
        raise ExtractError(
            "--strict-net-patterns requires --critical-net-pattern, "
            "--critical-net-all or --parasitics-net-pattern"
        )
    if not patterns and not critical_exact and not parasitics_exact:
        return None
    if not parasitics:
        raise ExtractError(
            "--critical-net-pattern/--critical-net-all/--parasitics-net-pattern "
            "require --parasitics"
        )
    return NetSelectors(
        critical_patterns=tuple(critical_net_patterns or ()),
        critical_all=critical_net_all,
        critical_excludes=tuple(critical_net_excludes or ()),
        parasitics_patterns=tuple(parasitics_net_patterns or ()),
        critical_exact=critical_exact,
        parasitics_exact=parasitics_exact,
        strict=strict_net_patterns,
        error=ExtractError,
    )


def _selects_critical(net_selectors: NetSelectors | None) -> bool:
    return net_selectors is not None and net_selectors.has_critical


def _report_net_selectors(
    net_selectors: NetSelectors | None,
    parasitics_report: dict[str, Any],
    warnings: list[str],
) -> None:
    if net_selectors is not None:
        parasitics_report.update(net_selectors.echo())
        warnings.extend(map(SelectorWarning, net_selectors.warnings))


def _adopt_resolved_net_selectors(
    net_selectors: NetSelectors | None,
    critical_nets_set: frozenset[str] | None,
    parasitics_nets_set: frozenset[str] | None,
    distributed_rc: bool,
) -> tuple[frozenset[str] | None, frozenset[str] | None]:
    """Take the net sets :class:`NetSelectors` resolved during extraction
    (issue #2974); ``--distributed-rc`` needs the resolved set non-empty."""
    if net_selectors is None:
        return critical_nets_set, parasitics_nets_set
    critical_nets_set = net_selectors.critical_nets or critical_nets_set
    parasitics_nets_set = net_selectors.parasitics_nets or parasitics_nets_set
    if distributed_rc and not critical_nets_set:
        raise ExtractError(
            "--distributed-rc requires --critical-net: the requested "
            "--critical-net-pattern/--critical-net-all resolved to no net"
        )
    return critical_nets_set, parasitics_nets_set
