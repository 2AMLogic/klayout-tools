"""The net *name set* a caller-supplied SPEF declares, for ``klt sta``'s
net-name correlation check (:mod:`klayout_tools._sta_request_diag`'s
``spef_net_check_lines``).

Split out of :mod:`klayout_tools.post_route_sta.py` (the per-file size
ratchet, issue #2766) when issue #11551 added the endpoint-selected timing
exceptions; the functions and the message ``could not read spef`` are
unchanged, and ``post_route_sta`` re-exports ``_spef_net_names`` and
``_unescape_spef_name``. Pure functions and the shared ``PostRouteStaError``
-- no verb-module import at load time.

Why the names need recovering at all: a SPEF-declared ``*D_NET`` name is
written *escaped* (backslash before every character outside
``[A-Za-z0-9_]``, as ``extract_spef.py``'s ``_spef_name`` emits it), a
name-mapped SPEF (OpenROAD's ``write_spef``) declares nets as ``*D_NET *12``
and a header ``*DIVIDER`` may not be ``/`` -- while OpenSTA matches a net by
its unescaped, ``/``-divided, design-side name. Each recovered name is
mapped, unescaped and re-divided before it keys the Tcl array behind the
correlation check (issue #1422: ~51% vs. a true ~99.5% structural agreement
on a real routed design when it did not, split exactly along "name contains
``[``/`]``/``/``"; issue #3742 for the name map).
"""

from __future__ import annotations

import re

from .post_route_sta_errors import PostRouteStaError

#: ``*D_NET <name> <total_cap>`` -- the SPEF net-declaration line every
#: writer (including this repo's own ``extract.py::_write_spef``) emits one
#: of per net. Used only to recover the *name set* a caller-supplied
#: ``spef`` file declares, for the net-name-correlation sanity check --
#: never to parse capacitance/resistance values.
_SPEF_D_NET_RE = re.compile(r"^\*D_NET\s+(\S+)", re.MULTILINE)
#: Reverses ``extract_spef.py``'s ``_spef_name()`` escaping (backslash
#: before every character outside ``[A-Za-z0-9_]``) -- see
#: :func:`_unescape_spef_name`.
_SPEF_ESCAPED_CHAR_RE = re.compile(r"\\(.)")
#: A ``*NAME_MAP`` entry (``*12 data\[0\]``) and a ``*<n>`` index reference.
_SPEF_NAME_MAP_ENTRY_RE = re.compile(r"^(\*\d+)\s+(\S+)", re.MULTILINE)
_SPEF_HEADER_DIVIDER_RE = re.compile(r"^\*DIVIDER\s+(\S)", re.MULTILINE)


def _unescape_spef_name(name: str) -> str:
    """The exact inverse of ``extract_spef.py``'s ``_spef_name()``: strips
    the backslash SPEF's own (IEEE 1481-1999) identifier grammar requires
    before every *special* character (anything outside ``[A-Za-z0-9_]``),
    e.g. ``a\\[10\\]`` -> ``a[10]``, ``u_sub\\/net`` -> ``u_sub/net``.

    A SPEF-declared ``*D_NET`` name is written *escaped*
    (:func:`extract_spef._spef_name`'s own docstring: "Reading tools strip
    the backslashes back off, so the name an STA session matches against its
    own netlist is the unescaped one"). :func:`_spef_net_names` must apply
    this before a recovered name keys the Tcl array behind
    :func:`_spef_net_check_lines`'s correlation check, or every name with a
    SPEF-reserved character (bus-index brackets, hierarchical-path slashes,
    ...) silently fails to correlate against the design's real, unescaped
    net names (issue #1422: ~51% vs. a true ~99.5% structural agreement on
    a real routed design, split exactly along "name contains `[`/`]`/`/`")."""
    return _SPEF_ESCAPED_CHAR_RE.sub(r"\1", name)


def _spef_net_names(spef_path: str) -> list[str]:
    """Recover the net *name set* a caller-supplied ``spef`` file declares,
    by scanning its own ``*D_NET <name> <total_cap>`` lines (the SPEF net-
    declaration line every writer -- including this repo's own
    ``extract.py::_write_spef`` -- emits one of per net), then un-escaping
    each recovered name (:func:`_unescape_spef_name`) back to its real,
    design-side spelling. Used only to feed :func:`_spef_net_check_lines`'s
    correlation check; never to parse capacitance/resistance values. Raises
    :class:`PostRouteStaError` if the file cannot be read."""
    try:
        with open(spef_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        raise PostRouteStaError(f"could not read spef '{spef_path}': {exc}") from exc
    name_map = _spef_name_map(text)
    divider_match = _SPEF_HEADER_DIVIDER_RE.search(text)
    divider = divider_match.group(1) if divider_match else "/"
    names: set[str] = set()
    for raw in _SPEF_D_NET_RE.findall(text):
        # A name-mapped SPEF (OpenROAD's ``write_spef``) declares nets as
        # ``*D_NET *12 <cap>``; resolve the index through ``*NAME_MAP``
        # (issue #3742). An unmapped ``*<n>`` is kept verbatim.
        name = _unescape_spef_name(name_map.get(raw, raw))
        if divider != "/":
            # OpenSTA addresses hierarchy with ``/``; translate a header
            # ``*DIVIDER`` of another character to it.
            name = name.replace(divider, "/")
        names.add(name)
    return sorted(names)


def _spef_name_map(text: str) -> dict[str, str]:
    """``{"*12": "data\\[0\\]", ...}`` from the ``*NAME_MAP`` section (the
    still-escaped spelling; the caller unescapes), ``{}`` when the SPEF has
    none. The section is the run of ``*<n> <name>`` lines after the
    ``*NAME_MAP`` header; it ends at the first other ``*`` section keyword."""
    names: dict[str, str] = {}
    in_map = False
    for line in text.splitlines():
        stripped = line.strip()
        if not in_map:
            in_map = stripped == "*NAME_MAP"
            continue
        match = _SPEF_NAME_MAP_ENTRY_RE.match(stripped)
        if match:
            names[match.group(1)] = match.group(2)
        elif stripped.startswith("*"):
            break
    return names
