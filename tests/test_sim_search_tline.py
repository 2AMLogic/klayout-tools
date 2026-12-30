"""``measurements[].search`` on a circuit with a lossless line (issue #12136).

ngspice-47 reads, and can write, past a ``T`` element's delay table on every
``tran`` after the first of one loaded circuit. ``klt sim`` rebuilds the circuit
before each ``tran`` probe. The ``real_ngspice`` tests need no PDK: the line is matched
into its load, and its output is scaled by a divider holding one random
resistance, so the boundary is known from the corner's own reading of it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_search, sim_search_tline
from klayout_tools.sim_corner_point import CornerPoint

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LINE = "T1 a 0 b 0 Z0=50 TD=15n\n"
_PREFIX = ["save all", "alter vdd=1.2"]


def _spec(kind: str = "tran", **target) -> list[dict]:
    search = {
        **(target or {"source": "V1"}),
        "lo": 0.0,
        "hi": 2.0,
        "tol": 0.01,
        "max_iter": 10,
        "analysis": {"kind": kind, "args": "1p 20n"},
        "predicate": {"expr": "v(out) > 0.15", "at": "end"},
    }
    return [{"name": "trip", "search": search}]


def _netlist(tmp_path: Path, text: str) -> str:
    path = tmp_path / "body.spice"
    path.write_text(text)
    return str(path)


@pytest.mark.parametrize(
    "text",
    [
        _LINE,
        "tdel a 0 b 0 zo={z} td=1n\n",
        "T1 a 0 b 0\n+ Z0 = 50 F=1g\n",
        ".subckt delay a b\n" + _LINE + ".ends\n",
    ],
)
def test_lossless_line_is_found(tmp_path, text):
    assert sim_search_tline.has_lossless_line(_netlist(tmp_path, text))


def test_lossless_line_is_found_in_an_included_file(tmp_path):
    (tmp_path / "line.inc").write_text(_LINE)
    netlist = _netlist(tmp_path, ".include line.inc\n")
    assert sim_search_tline.has_lossless_line(netlist)


@pytest.mark.parametrize(
    "text",
    [
        "R1 a 0 50\n.temp 27\n.tran 1p 1n\n",
        "* T1 a 0 b 0 Z0=50 TD=1n\nR1 a 0 50\n",
        ".control\ntran 1p 1n\n.endc\nR1 a 0 50\n",
        "O1 a 0 b 0 lossy\n.model lossy ltra r=1 l=250n g=0 c=100p len=1\n",
        "R1 t z0 50\n",
    ],
)
def test_other_cards_are_not_a_lossless_line(tmp_path, text):
    assert not sim_search_tline.has_lossless_line(_netlist(tmp_path, text))


@pytest.mark.parametrize(
    "measurements",
    [_spec("op"), _spec("dc"), _spec(param="td"), [{"name": "v", "expr": "v(b)"}]],
)
def test_no_rebuild_without_a_transient_on_one_circuit(tmp_path, measurements):
    deck: list[str] = []
    netlist = _netlist(tmp_path, _LINE)
    assert sim_search_tline.plan(deck, netlist, measurements, None) is None
    assert deck == []


def test_no_rebuild_without_a_line(tmp_path):
    deck: list[str] = []
    netlist = _netlist(tmp_path, "R1 a 0 50\n")
    assert sim_search_tline.plan(deck, netlist, _spec(), 7) is None
    assert deck == []
    assert sim_search.control_lines(_spec(), _PREFIX, None) == (
        sim_search.control_lines(_spec(), _PREFIX)
    )


def test_every_probe_rebuilds_the_circuit_and_reapplies_the_prefix(tmp_path):
    deck: list[str] = []
    rebuild = sim_search_tline.plan(deck, _netlist(tmp_path, _LINE), _spec(), 7)

    assert deck == [sim_search_tline.FALLBACK_SEED_CARD]
    lines = [
        line.strip() for line in sim_search.control_lines(_spec(), _PREFIX, rebuild)
    ]
    alters = [i for i, line in enumerate(lines) if line.startswith("alter V1 ")]
    assert len(alters) == 3  # lo, hi and the loop body
    for i in alters:
        # Rebuild first, so the probe's own `const` set-up follows `reset`.
        start = i - 1 - lines[i - 1 :: -1].index("reset")
        probe = lines[start : i + 2]
        assert probe[:5] == ["reset", *_PREFIX, "setseed 7", "setplot const"]
        assert probe[-1] == "tran 1p 20n"
        assert not any(line.startswith("tran") for line in probe[:-1])


@pytest.mark.parametrize("has_line", [True, False])
def test_corner_deck_carries_the_rebuild_only_with_a_line(tmp_path, has_line):
    netlist = _netlist(tmp_path, _LINE if has_line else "R1 a b 50\n")
    deck_path = tmp_path / "corner.cir"

    sim._write_corner_deck(
        deck_path=str(deck_path),
        netlist_path=netlist,
        models_lib=None,
        point=CornerPoint(None, {}, 27.0),
        analysis={"kind": "tran", "args": "1p 20n"},
        measurements_spec=_spec(),
        raw_path=None,
    )

    deck = deck_path.read_text().splitlines()
    assert ("reset" in [line.strip() for line in deck]) is has_line
    assert (sim_search_tline.FALLBACK_SEED_CARD in deck) is has_line
    if has_line:
        card = deck.index(sim_search_tline.FALLBACK_SEED_CARD)
        assert deck.index(f".include {netlist}") < card < deck.index(".control")


# --------------------------------------------------------------------------- #
# Real ngspice
# --------------------------------------------------------------------------- #

# R4 is random and used once (ngspice-47 draws a `.param` again at each use).
# V(c) reads it; the line delivers V1/2, so V(out) > 0.15 from V1 = 0.3 / V(c).
_DRAWN = (
    ".param r=agauss(50, 15, 3)\nV2 ref 0 1\nR3 ref c 50\nR4 c 0 {r}\n"
    "V1 in 0 0\nR1 in a 50\n" + _LINE + "R2 b 0 50\nB1 out 0 v=v(b)*v(c)\n"
)
_RATIO = {"name": "ratio", "expr": "v(c)[length(v(c))-1]"}


def _run(tmp_path: Path, measurements: list[dict], **extra) -> list[dict]:
    _netlist(tmp_path, _DRAWN)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "backend": "local",
                "analysis": {"kind": "tran", "args": "1p 20n"},
                "measurements": measurements,
                "options": {"keep_artifacts": False},
                **extra,
            }
        )
    )
    report = sim.run_sim(str(request))
    assert report["status"] == "pass", [c["diagnostics"] for c in report["corners"]]
    return [
        {m["name"]: m["value"] for m in corner["measurements"]}
        for corner in report["corners"]
    ]


@_SKIP_NO_NGSPICE
def test_real_ngspice_search_survives_a_long_line_and_keeps_the_draw(tmp_path):
    # Without the rebuild, ngspice-47 dies by SIGSEGV on the second transient:
    # the 15 ns window leaves a count far past the reallocated table.
    mc = {"monte_carlo": {"n": 2, "seed": 3, "vary": "mismatch"}}
    searched = _run(tmp_path, [_RATIO, *_spec()], **mc)
    plain = _run(tmp_path, [_RATIO], **mc)

    for corner, alone in zip(searched, plain, strict=True):
        assert corner["ratio"] == alone["ratio"]  # same seed, same draw
        assert corner["trip"] == pytest.approx(0.3 / corner["ratio"], abs=0.01)
    assert searched[0]["ratio"] != searched[1]["ratio"]


@_SKIP_NO_NGSPICE
def test_real_ngspice_unseeded_draw_is_the_same_in_every_probe(tmp_path):
    # No monte_carlo, so no seed card of klt's or the netlist's: a bare `reset`
    # would draw `r2` again for every probe.
    (corner,) = _run(tmp_path, [_RATIO, *_spec()])

    assert corner["trip"] == pytest.approx(0.3 / corner["ratio"], abs=0.01)
