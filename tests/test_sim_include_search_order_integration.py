"""A nested relative ``.include`` resolves the way ngspice loads it, on every
``klt sim`` path (issue #10229).

Measured on ngspice 46 and 47: the engine keeps the directory of every file
it has read so far, in read order (the deck's first, each included file's as
its directive is met), and resolves a relative target by trying the working
directory, then those directories in order, loading the first file that
exists. The stager, the per-instance mismatch gated copy and the engine must
therefore agree on which file a name like ``deep/inner.cir`` inside
``sub/frag.cir`` names when a copy sits beside the netlist as well as beside
the fragment -- and on which one it names when a copy sits in a directory an
earlier sibling include brought.

Nothing here touches a network or a backend: the "staged off-host" path is
the stager's own output materialised into a job directory.
"""

from __future__ import annotations

import pytest

from helpers.sim_include_search_fixtures import (
    _loaded_closure,
    _op_current,
    _siblings,
    _stage_deck,
    _tree,
)
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_staging as staging


def _gated(body, exclude="xm1"):
    return sim._maybe_gate_instances(
        str(body),
        {"instances": {"exclude": [exclude]}},
        {"vary": "mismatch"},
        "sky130A",
        backend="local",
        explicit_points=False,
        gate_context=([], None, lambda ref: None),
    )[0]


def test_ungated_gated_and_staged_decks_load_the_same_files(tmp_path):
    body = _tree(tmp_path)

    ungated = _loaded_closure(str(body))
    gated = _loaded_closure(_gated(body))
    staged = _loaded_closure(_stage_deck(body, tmp_path / "job"))

    assert staged[1:] == ungated[1:]
    # The gate splices flat includes into the top design before selecting instances.
    assert all(
        line in gated[0] for text in ungated[1:] for line in text.splitlines() if line
    )
    assert any("RVAL=1k" in text for text in ungated[1:])
    assert not any("RVAL=2k" in text for text in ungated + gated + staged)
    assert "klt_mmoff_XM1" in gated[0] and "klt_mmoff_XM1" not in ungated[0]


def test_ungated_gated_and_staged_decks_agree_on_an_earlier_siblings_directory(
    tmp_path,
):
    netlist = _siblings(tmp_path, carrier_last=True)

    (tmp_path / "scratch").mkdir()
    relocated = ni.absolutize_closure(
        str(netlist),
        netlist.read_text(),
        str(tmp_path / "scratch"),
        top_name="gated.cir",
    )

    closures = [
        _loaded_closure(deck)
        for deck in (str(netlist), relocated, _stage_deck(netlist, tmp_path / "job"))
    ]

    assert closures[0][1:] == closures[1][1:] == closures[2][1:]
    assert any("through the sibling" in text for text in closures[0])
    assert not any("beside the carrier" in text for text in sum(closures, []))


def test_gated_copy_is_refused_when_the_closure_cannot_be_loaded(tmp_path):
    body = _tree(tmp_path, frag=".include vanished.cir\n")

    with pytest.raises(sim.SimError) as excinfo:
        _gated(body)

    message = str(excinfo.value)
    assert "request.monte_carlo.instances" in message
    assert "'vanished.cir'" in message and "sub/frag.cir" in message


@pytest.mark.parametrize(
    "carrier", ['"$PDK_ROOT/fake/frag.cir"', '"${PDK_ROOT}/fake/frag.cir"', "{path}"]
)
@pytest.mark.parametrize("shadow", [False, True])
def test_pdk_carrier_checks_the_design_search_path(
    tmp_path, monkeypatch, carrier, shadow
):
    pdk = tmp_path / "installed-pdk"
    frag = pdk / "fake" / "frag.cir"
    frag.parent.mkdir(parents=True)
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    frag.write_text(".include nested.cir; model dependency\n")
    frag.with_name("nested.cir").write_text(".param RVAL=2k\n")
    body = tmp_path / "body.cir"
    body.write_text(
        f"* PDK carrier\n.include {carrier.replace('{path}', str(frag))}\n"
        "VD d 0 1\nXM1 d 0 load\n.subckt load a b\nR1 a b {RVAL}\n.ends\n"
    )
    design_file = body.with_name("nested.cir")
    if not shadow:
        _gated(body)
        staged = staging.stage_netlist(str(body), netlist_staged_name="netlist.cir")
        assert staged.includes == ()
        return

    design_file.write_text(".param RVAL=1k\n")
    with pytest.raises(sim.SimError, match=r"request.monte_carlo.instances.*PDK file"):
        _gated(body)
    with pytest.raises(staging.IncludeStagingError, match="PDK file") as rejected:
        staging.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert str(frag) in str(rejected.value)
    assert str(design_file) in str(rejected.value)


@pytest.mark.parametrize("shadow", [False, True])
def test_a_pdk_file_named_from_below_the_netlist_is_checked_too(
    tmp_path, monkeypatch, shadow
):
    """Issue #10629: a fragment's ``$PDK_ROOT/fake/frag.cir`` reaches the PDK
    file the gate and the stager leave where it lies, so its own relative
    include is held to the design's search path as a body carrier's is."""
    pdk = tmp_path / "installed-pdk"
    frag = pdk / "fake" / "frag.cir"
    frag.parent.mkdir(parents=True)
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    frag.write_text(".include nested.cir; model dependency\n")
    frag.with_name("nested.cir").write_text(".param RVAL=2k\n")
    body = tmp_path / "body.cir"
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "frag.cir").write_text(".include $PDK_ROOT/fake/frag.cir\n")
    body.write_text(
        '* PDK carrier\n.include "sub/frag.cir"\n'
        "VD d 0 1\nXM1 d 0 load\n.subckt load a b\nR1 a b {RVAL}\n.ends\n"
    )
    design_file = body.with_name("nested.cir")
    if not shadow:
        _gated(body)
        staged = staging.stage_netlist(str(body), netlist_staged_name="netlist.cir")
        assert [item.source_path for item in staged.includes] == [
            str(tmp_path / "sub" / "frag.cir")
        ]
        return

    design_file.write_text(".param RVAL=1k\n")
    with pytest.raises(sim.SimError, match=r"request.monte_carlo.instances.*PDK file"):
        _gated(body)
    with pytest.raises(staging.IncludeStagingError, match="PDK file") as rejected:
        staging.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert str(frag) in str(rejected.value)
    assert str(design_file) in str(rejected.value)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("seed", [1, 2])
def test_ungated_gated_and_staged_runs_measure_the_same_sample(tmp_path, seed):
    """The engine itself, on the issue's layout: the deck-side 1k copy (not
    the carrier's 2k) and the body-only ``common.cir`` are what all three
    paths simulate, sample for sample."""
    body = _tree(tmp_path)
    decks = {
        "ungated": str(body),
        "gated": _gated(body),
        "staged": _stage_deck(body, tmp_path / "job"),
    }

    currents = {
        name: _op_current(deck, tmp_path / f"corner-{name}", seed)
        for name, deck in decks.items()
    }

    assert len(set(currents.values())) == 1, currents
    # 1 V across RVAL*(1 +- 0.1 agauss): the 1k deck-side copy, never the 2k one
    assert 0.75e-3 < abs(currents["ungated"]) < 1.35e-3
    (tmp_path / "deep" / "inner.cir").unlink()
    carrier_only = _op_current(str(body), tmp_path / "corner-carrier", seed)
    assert abs(carrier_only - currents["ungated"]) > 0.2e-3
    other_seed = _op_current(decks["staged"], tmp_path / "corner-seed", seed + 1)
    assert abs(other_seed - currents["ungated"]) > 1e-9


def _measurable_siblings(tmp_path, *, carrier_last: bool):
    """``_siblings`` with the two copies telling apart: the sibling's is 50k,
    the carrier's 20k, and an ``XR1`` the gate can wrap."""
    netlist = _siblings(tmp_path, carrier_last=carrier_last)
    netlist.write_text(
        netlist.read_text()
        + "V1 d 0 1\nXR1 d 0 rload\n.subckt rload a b\nR1 a b {RVAL}\n.ends\n"
    )
    (tmp_path / "x" / "inner.cir").write_text(".param RVAL=50k\n")
    (tmp_path / "a" / "inner.cir").write_text(".param RVAL=20k\n")
    return netlist


@requires_ngspice(min_major=46)
def test_the_engine_searches_an_earlier_siblings_directory_first(tmp_path):
    """The rule is the engine's, not klt's invention: with ``x/sibling.cir``
    read first, ngspice itself loads ``x/inner.cir`` (50k) for a directive
    carried by ``a/b.cir``, and the gated and staged paths agree; with the
    sibling read after, the carrier's own 20k copy is loaded."""
    first = _measurable_siblings(tmp_path / "first", carrier_last=True)
    decks = {
        "ungated": str(first),
        "gated": _gated(first, exclude="xr1"),
        "staged": _stage_deck(first, tmp_path / "job"),
    }
    currents = {
        name: _op_current(deck, tmp_path / f"corner-{name}", 1, source="v1")
        for name, deck in decks.items()
    }

    assert len(set(currents.values())) == 1, currents
    assert currents["ungated"] == pytest.approx(-1 / 50e3, rel=1e-6)
    later = _measurable_siblings(tmp_path / "later", carrier_last=False)
    assert _op_current(
        str(later), tmp_path / "corner-later", 1, source="v1"
    ) == pytest.approx(-1 / 20e3, rel=1e-6)
