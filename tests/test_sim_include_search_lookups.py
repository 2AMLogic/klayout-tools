"""Every reader of an include closure selects the file ngspice loads (issue #10657).

The layouts are shared (:mod:`helpers.sim_include_layouts`): the stagers were
held to them first, and here each remaining reader -- the structural lint, the
alter/supply scan, the XSPICE bridge scan, the mismatch gate's declaration scan
and its ``source`` pin, the sigma scan behind ``monte_carlo.mismatch_scale`` and
the bin diagnostic -- is run on the same tree and held to the engine's answer.
A reader that cannot follow a card treats it as unresolved (``None``) and never
fails the run; one that takes values from a file refuses.
"""

from __future__ import annotations

import re

import pytest

from helpers import sim_include_layouts as table
from helpers.tool_probes import requires_ngspice
from klayout_tools import (
    op_sanity,
    sim,
    sim_alter_scan,
    sim_mismatch_closure,
    sim_model_bins,
    sim_xspice_bridge,
)
from klayout_tools import (
    sim_mismatch_declarations as decl,
)
from klayout_tools.sim_include_reader import ClosureReader, deck_search
from klayout_tools.sim_mismatch_scan import _section_sigma_params

#: A probe's element card, as :func:`table.circuit` writes it (``R9`` is the
#: netlist's own resistor, whose value is a parameter).
_ELEMENT = re.compile(r"^R(\d+) d 0 \d+$", re.MULTILINE)


def _numbers(text: str) -> set[int] | None:
    """The probes a reader saw in ``text``; ``None`` when it saw none."""
    found = {int(number) for number in _ELEMENT.findall(text)}
    return found or None


def _visited(path: str, section: str | None, reader: ClosureReader) -> list[str]:
    """Every line the declaration scan reads in ``path``'s region, as the
    per-instance mismatch gate's ``gauss`` check reads them."""
    lines: list[str] = []
    decl.scan_library_declared_params(
        path,
        section,
        {},
        visit=lambda _path, _raw, _first, _last, code: lines.append(code),
        reader=reader,
    )
    return lines


# -- netlist shape --------------------------------------------------------- #


def _lint(root, _layout):
    parsed = op_sanity.parse_netlist((root / "body.cir").read_text(), {}, str(root))
    found = {int(node[1:]) for node in parsed.nodes if re.fullmatch(r"n\d+", node)}
    return found or None


def _alter(root, _layout):
    elements = sim_alter_scan._included_elements(str(root / "body.cir"))
    found = (
        None
        if elements is None
        else {int(e[1:]) for e in elements if re.fullmatch(r"r\d+", e)}
    )
    return found or None


def _bridge(root, _layout):
    texts = [
        text for _, text in sim_xspice_bridge.netlist_closure(str(root / "body.cir"))
    ]
    return _numbers("\n".join(texts))


def _declarations(root, _layout):
    lines = _visited(str(root / "body.cir"), None, ClosureReader(expand_variables=True))
    return _numbers("\n".join(lines))


def _source(root, _layout):
    text, _ = sim_mismatch_closure.flatten(str(root / "body.cir"))
    pinned = re.search(r"^source (.+)$", text, re.MULTILINE)
    return None if pinned is None else _numbers(open(pinned.group(1)).read())


# -- model shape ----------------------------------------------------------- #


def _leading(root, layout):
    return [str(root / layout.param_file)] if layout.param_file else []


def _sigmas(root, layout):
    search = deck_search(str(root / "body.cir"), leading=_leading(root, layout))
    found = _section_sigma_params("f", str(root / layout.library), "tt", search)
    assert found == {name: float(name[1:-3]) for name in found}
    return {int(name[1:-3]) for name in found}


def _scale(root, layout):
    """End to end: the ``.param`` cards ``monte_carlo.mismatch_scale`` emits
    for a scanned family, whose sections are named ``mos_*_mismatch``."""
    tree = root / "scaled"
    layout.write(tree, table.sigma)
    library = tree / layout.library
    library.write_text(library.read_text().replace(" tt", " mos_tt_mismatch"))
    models = {"lib": layout.library}
    if layout.param_file:
        models["param_file"] = layout.param_file
    resolved = sim._resolve_mismatch_scale(
        {"mismatch_scale": 2},
        "ihp-sg13g2",
        corner_points=sim.expand_corners({"process": ["mos_tt_mismatch"]}, []),
        models=models,
        request_dir=str(tree),
        netlist_path=str(tree / "body.cir"),
    )
    assert dict(resolved.cards) == {
        name: 2.0 * int(name[1:-3]) for name, _ in resolved.cards
    }
    return {int(name[1:-3]) for name, _ in resolved.cards}


def _binned(root, layout):
    found = sim_model_bins.parse_bins(
        str(root / layout.library),
        str(root / "body.cir"),
        param_file=next(iter(_leading(root, layout)), None),
    )
    return {int(name[1:]) for name in found} or None


def _library_declarations(root, layout):
    regions = decl.deck_regions(
        str(root / "body.cir"),
        next(iter(_leading(root, layout)), None),
        [(str(root / layout.library), "tt")],
    )
    return _numbers("\n".join(card.code for cards in regions for card in cards))


def _engine(layout, tmp_path_factory):
    """``(layout, the probe ngspice loads)``: the tree as the engine reads it,
    measured once."""
    root = tmp_path_factory.mktemp("engine") / "src"
    root.mkdir()
    return layout, layout.measured(root, root.parent / "corner")


@pytest.fixture(
    scope="module", params=table.NETLIST_LAYOUTS, ids=lambda layout: layout.name
)
def netlist_engine(request, tmp_path_factory):
    return _engine(request.param, tmp_path_factory)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize(
    "reader", [_lint, _alter, _bridge, _declarations, _source], ids=lambda f: f.__name__
)
def test_netlist_readers_select_the_file_ngspice_loads(
    netlist_engine, tmp_path, reader
):
    layout, want = netlist_engine
    layout.write(tmp_path, table.circuit)
    got = reader(tmp_path, layout)
    if reader is _source:
        # The card names the copy beside the netlist, not the carrier's; a
        # layout without one has nothing to pin.
        assert got == (
            {want} if layout.shape == "source" and want is not None else None
        )
    elif want is None or layout.variable:
        # The engine alone resolves a `$VAR` card; these readers leave it.
        assert got is None, "a card the engine alone resolves stays unresolved"
    elif layout.shape == "source":
        assert got in (None, {want})  # a `source`d file is no element of the deck
    else:
        assert got == {want}, layout.name


@pytest.fixture(
    scope="module", params=table.MODEL_LAYOUTS, ids=lambda layout: layout.name
)
def model_engine(request, tmp_path_factory):
    return _engine(request.param, tmp_path_factory)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("reader", [_sigmas, _scale], ids=lambda f: f.__name__)
def test_mismatch_sigma_readers_select_the_file_ngspice_loads(
    model_engine, tmp_path, reader
):
    """The scan behind ``monte_carlo.mismatch_scale`` takes a value from a
    file: it reads the one ngspice loads, given the netlist's search."""
    layout, want = model_engine
    assert want is not None, "the engine measured no file for this layout"
    if reader is _sigmas:
        layout.write(tmp_path, table.sigma)
    assert reader(tmp_path, layout) == {want}, layout.name


@requires_ngspice(min_major=46)
@pytest.mark.parametrize(
    "reader", [_binned, _library_declarations], ids=lambda f: f.__name__
)
def test_advisory_model_readers_select_the_file_ngspice_loads(
    model_engine, tmp_path, reader
):
    layout, want = model_engine
    assert want is not None
    layout.write(tmp_path, table.binned if reader is _binned else table.circuit)
    assert reader(tmp_path, layout) == {want}, layout.name


def test_sigma_scan_without_the_netlist_starts_at_the_library(tmp_path):
    """A caller with no netlist to hand reads the library's own copy."""
    layout = table.MODEL_LAYOUTS[0]
    layout.write(tmp_path, table.sigma)
    found = _section_sigma_params("f", str(tmp_path / layout.library), "tt")
    assert {int(name[1:-3]) for name in found} == {3000}


def test_advisory_readers_survive_what_they_cannot_read(tmp_path, monkeypatch):
    """The bin diagnostic never raises: an unreadable dependency is skipped,
    a file is read once, and a netlist whose search cannot be walked leaves
    the library's own directories in charge."""
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "top.lib").write_text(".include a.inc\n.include a.inc\n")
    (tmp_path / "m" / "a.inc").write_text(".model n.1 nmos lmin=0 lmax=1\n")
    unreadable = tmp_path / "m" / "secret.inc"
    (tmp_path / "m" / "top.lib").write_text(".include secret.inc\n")
    unreadable.write_text(".model n.1 nmos lmin=0 lmax=1\n")
    unreadable.chmod(0)
    try:
        assert "n" not in sim_model_bins.parse_bins(str(tmp_path / "m" / "top.lib"))
    finally:
        unreadable.chmod(0o644)
    (tmp_path / "m" / "top.lib").write_text(".include a.inc\n.include a.inc\n")

    def boom(*_args, **_kwargs):
        raise OSError("netlist gone")

    monkeypatch.setattr("klayout_tools.sim_model_bins.deck_search", boom)
    assert set(sim_model_bins.parse_bins(str(tmp_path / "m" / "top.lib"), "x")) == {"n"}
