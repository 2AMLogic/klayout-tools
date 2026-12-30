"""``klt extract --load-solve``: one load vector on one net (issue #12099).

Expected voltages are closed forms of a straight rail of 0.1 ohm/um (a 1 um
wide conductor of 0.1 ohm/sq, from a coefficient file), or the pair resistance
``--resistance-port`` reports for the same geometry. Every current is the
current *into the net*.
"""

from __future__ import annotations

import json
import time

import klayout.db as kdb
import pytest

from _extract_resistance_port_terminals_support import RAIL as ROW_PORT
from _extract_resistance_port_terminals_support import _row, _tie
from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from test_extract_resistance_ports import _graphs, _pairs, _write

M1, M1_LABEL, VIA1, M2, M2_LABEL = (34, 0), (34, 10), (35, 0), (36, 0), (36, 10)
OHM_PER_UM = 0.1


@pytest.fixture
def coefficients(tmp_path) -> str:
    """GF180's tables with a 0.1 ohm/sq Metal1."""
    document = curated_document("gf180mcu")
    metal = document["metals"][0]
    metal["sheet_res_ohm_sq"] = OHM_PER_UM
    metal.pop("sheet_res_high_ohm_sq", None)
    metal.pop("sheet_res_low_ohm_sq", None)
    return str(write_file(tmp_path, document))


@pytest.fixture
def rail(tmp_path) -> str:
    """A 100 x 1 um Metal1 rail labelled VSS."""
    labels = [(M1_LABEL, "VSS", 5, 0.5)]
    return _write(tmp_path / "rail.gds", [(M1, (0, 0, 100, 1))], labels)


def _end(name, edge, volts=0.0):
    return {"name": name, "layer": "metal0", "edge": edge, "voltage_v": volts}


def _at(name, box, amps):
    return {"name": name, "layer": "metal0", "box": box, "current_into_net_a": amps}


def _case(loads, ports=None, net="VSS", **extra):
    ports = [_end("pad", "left")] if ports is None else ports
    return {"net": net, "ports": ports, "loads": loads, **extra}


def _solve(path, case, **options) -> dict:
    options.setdefault("no_netlist", True)
    report = run_extract(path, "gf180mcu", parasitics=True, load_solve=case, **options)
    return report["load_solve"]


def _volts(block) -> dict[str, float | None]:
    return {entry["name"]: entry["voltage_v"] for entry in block["terminals"]}


def _statuses(block) -> dict[str, str]:
    return {entry["name"]: entry["status"] for entry in block["terminals"]}


def _codes(block) -> set[str]:
    return {diagnostic["code"] for diagnostic in block["diagnostics"]}


def test_load_partway_along_a_plain_rail(rail, coefficients):
    """1 mA at x = 40 um of a 100 um, 10 ohm rail held at its left end."""
    case = _case([_at("x40", [39.999, 0, 40.001, 1], 0.001)])
    block = _solve(rail, case, parasitics_file=coefficients)

    assert block["status"] == "ok"
    assert block["net"] == "VSS"
    assert _volts(block)["x40"] == pytest.approx(0.004, rel=1e-3)
    assert block["ports"] == [
        {
            "name": "pad",
            "voltage_v": 0.0,
            "current_into_net_a": pytest.approx(-0.001),
            "status": "ok",
        }
    ]
    totals = block["conservation"]
    assert totals["terminal_current_into_net_a"] == pytest.approx(0.001)
    assert totals["port_current_into_net_a"] == pytest.approx(-0.001)
    assert totals["residual_a"] == pytest.approx(0.0, abs=1e-12)
    assert totals["unsolved_current_into_net_a"] == 0.0
    assert block["solver"] == {"method": "direct", "iterations": 0, "residual": None}
    assert block["diagnostics"] == []


def test_the_block_is_additive_and_opt_in(rail, coefficients):
    options = {"parasitics": True, "parasitics_file": coefficients, "no_netlist": True}
    plain = run_extract(rail, "gf180mcu", **options)
    case = _case([_at("x40", [39.999, 0, 40.001, 1], 0.001)])
    solved = run_extract(rail, "gf180mcu", load_solve=case, **options)

    assert "load_solve" not in plain
    assert solved["parasitics"] == plain["parasitics"]
    assert all("resistance_graph" not in net for net in solved["parasitics"]["nets"])


_LOADS = ((10.0, 2e-3), (40.0, 5e-4), (70.0, 1e-3))  # (um, A), 0.02 um wide


@pytest.mark.parametrize(
    ("sign", "left_v", "right_v"),
    [
        pytest.param(+1, 0.0, 0.0, id="ground-rail"),
        pytest.param(-1, 1.8, 1.8, id="supply-rail"),
        pytest.param(-1, 1.8, 1.79, id="unequal-supply-ports"),
    ],
)
def test_two_ports_match_the_closed_form(rail, coefficients, sign, left_v, right_v):
    """Each load box holds its metal at one potential, so the rail is the
    conductor outside the boxes: ``s`` is the distance along that metal."""
    half = 0.01
    case = _case(
        [
            _at(f"l{i}", [x - half, 0, x + half, 1], sign * amps)
            for i, (x, amps) in enumerate(_LOADS)
        ],
        [_end("west", "left", left_v), _end("east", "right", right_v)],
    )
    block = _solve(rail, case, parasitics_file=coefficients)

    at = [x - half - i * 2 * half for i, (x, _amps) in enumerate(_LOADS)]
    length = 100 - len(_LOADS) * 2 * half
    amps = [sign * a for _x, a in _LOADS]

    def volts(s):
        held = left_v + (right_v - left_v) * s / length
        return held + sum(
            i * OHM_PER_UM * min(s, a) * (length - max(s, a)) / length
            for a, i in zip(at, amps, strict=True)
        )

    assert block["status"] == "ok"
    for i, s in enumerate(at):
        assert _volts(block)[f"l{i}"] == pytest.approx(volts(s), rel=1e-9)
    through = (left_v - right_v) / (OHM_PER_UM * length)
    west = through - sum(
        i * (length - a) / length for a, i in zip(at, amps, strict=True)
    )
    east = -through - sum(i * a / length for a, i in zip(at, amps, strict=True))
    ports = {p["name"]: p["current_into_net_a"] for p in block["ports"]}
    assert ports == {"west": pytest.approx(west), "east": pytest.approx(east)}
    assert block["conservation"]["residual_a"] == pytest.approx(0.0, abs=1e-12)


def _ladder(tmp_path, rows=4, columns=4) -> str:
    """Metal1 rows strapped by Metal2 columns through a Via1 at each crossing."""
    shapes = [(M1, (0, 5 * r, 40, 5 * r + 1)) for r in range(rows)]
    for c in range(columns):
        x = 3 + 10 * c
        shapes.append((M2, (x, 0, x + 1, 5 * (rows - 1) + 1)))
        shapes += [
            (VIA1, (x + 0.3, 5 * r + 0.3, x + 0.6, 5 * r + 0.6)) for r in range(rows)
        ]
    return _write(tmp_path / "ladder.gds", shapes, [(M1_LABEL, "VSS", 1, 0.5)])


_FAR = [30, 15, 30.2, 16]


def _ladder_case(**extra):
    return _case([_at("far", _FAR, 1.0)], **extra)


def test_meshed_rail_matches_the_port_pair_resistance(tmp_path):
    """1 A between two places reads the resistance ``--resistance-port``
    reports between them: the two share the geometry, vias included."""
    path = _ladder(tmp_path)
    ports = [
        "name=pad,net=VSS,layer=metal0,edge=left",
        f"name=far,net=VSS,layer=metal0,box={':'.join(map(str, _FAR))}",
    ]
    pair = _pairs(_graphs(path, ports)["VSS"])[("pad", "far")]
    block = _solve(path, _ladder_case())

    assert block["status"] == "ok"
    assert _volts(block)["far"] == pytest.approx(pair, rel=1e-9)
    assert block["ports"][0]["current_into_net_a"] == pytest.approx(-1.0)


@pytest.mark.parametrize("work", [0, 1], ids=["disabled", "over-budget"])
def test_iterative_solver_gives_the_same_answer(tmp_path, work):
    path = _ladder(tmp_path)
    direct = _solve(path, _ladder_case())
    iterative = _solve(path, _ladder_case(limits={"max_direct_work": work}))

    assert iterative["status"] == "ok"
    assert iterative["solver"]["method"] == "iterative"
    assert iterative["solver"]["iterations"] > 0
    assert iterative["solver"]["residual"] <= 1e-6
    assert _volts(iterative)["far"] == pytest.approx(_volts(direct)["far"], rel=1e-9)


def test_unconverged_solve_is_reported(tmp_path):
    limits = {"max_direct_work": 0, "max_iterations": 1}
    block = _solve(_ladder(tmp_path), _ladder_case(limits=limits))

    assert block["status"] == "not_converged"
    assert _statuses(block) == {"far": "not_converged"}
    assert _volts(block) == {"far": None}
    assert block["ports"][0]["status"] == "not_converged"
    assert block["ports"][0]["current_into_net_a"] is None
    assert block["conservation"]["unsolved_current_into_net_a"] == 1.0
    assert "not_converged" in _codes(block)


def test_capped_network_is_reported(tmp_path):
    block = _solve(_ladder(tmp_path), _ladder_case(limits={"max_nodes": 10}))

    assert block["status"] == "unsupported"
    assert _statuses(block) == {"far": "not_solved"}
    assert _volts(block) == {"far": None}
    assert block["conservation"] is None and block["solver"] is None
    assert "graph_too_large" in _codes(block)


def test_terminals_without_a_voltage_are_named(tmp_path):
    """A load on an island of the net with no port, and one touching no metal."""
    shapes = [(M1, (0, 0, 10, 1)), (M1, (20, 0, 30, 1))]
    labels = [(M1_LABEL, "VSS", 1, 0.5), (M1_LABEL, "VSS", 21, 0.5)]
    path = _write(tmp_path / "islands.gds", shapes, labels)
    case = _case(
        [
            _at("near", [5, 0, 5.2, 1], 1e-3),
            _at("island", [25, 0, 25.2, 1], 2e-3),
            _at("nowhere", [15, 0, 15.2, 1], 4e-3),
        ]
    )
    block = _solve(path, case)

    assert block["status"] == "incomplete"
    assert _statuses(block) == {
        "near": "ok",
        "island": "no_path_to_port",
        "nowhere": "unattached",
    }
    assert _volts(block)["near"] == pytest.approx(1e-3 * 5 * 0.09)
    assert _volts(block)["island"] is None and _volts(block)["nowhere"] is None
    totals = block["conservation"]
    assert totals["terminal_current_into_net_a"] == pytest.approx(1e-3)
    assert totals["unsolved_current_into_net_a"] == pytest.approx(6e-3)
    assert totals["residual_a"] == pytest.approx(0.0, abs=1e-12)
    assert {"unattached_port", "no_path_to_port"} <= _codes(block)


def test_unattached_reference_port_solves_nothing(rail):
    ports = [_end("pad", "left"), {**_end("gone", "left"), "layer": "metal1"}]
    block = _solve(rail, _case([_at("x40", [40, 0, 40.2, 1], 1e-3)], ports))

    assert block["status"] == "unsupported"
    assert _statuses(block) == {"x40": "not_solved"}
    assert [p["status"] for p in block["ports"]] == ["not_solved", "unattached"]
    assert "reference_port_unattached" in _codes(block)


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(_end("b", "left", 1.0), id="same-metal"),
        pytest.param(
            {"name": "b", "layer": "metal0", "box": [0, 0, 100, 1], "voltage_v": 1.0},
            id="shorted-metal",
        ),
    ],
)
def test_ports_at_two_voltages_on_one_conductor_are_refused(rail, second):
    case = _case([_at("x40", [40, 0, 40.2, 1], 1e-3)], [_end("a", "left"), second])
    block = _solve(rail, case)

    assert block["status"] == "unsupported"
    assert _volts(block) == {"x40": None}
    assert _statuses(block) == {"x40": "conflicting_port_voltage"}


def test_ports_sharing_an_electrode_have_no_share_of_its_current(rail):
    case = _case(
        [_at("x40", [40, 0, 40.2, 1], 1e-3)],
        [_end("a", "left"), _end("b", "left")],
    )
    block = _solve(rail, case)

    assert block["status"] == "ok"
    assert [p["current_into_net_a"] for p in block["ports"]] == [None, None]
    assert block["conservation"]["port_current_into_net_a"] == pytest.approx(-1e-3)


@pytest.fixture
def row(tmp_path) -> str:
    """Three NMOS whose sources reach one Metal2 rail."""
    return _row(tmp_path)


def _rail_case(loads):
    pad = {"name": "pad", "layer": "metal1", "edge": "left"}
    return _case(loads, [pad], net="RAIL")


@pytest.mark.parametrize("terminals", ["$2.S", "$1.S+$2.S"])
def test_device_terminal_matches_the_declared_port(row, terminals):
    members = terminals.split("+")
    pair = _pairs(_graphs(row, [ROW_PORT, _tie("row", *members)])["RAIL"])
    block = _solve(
        row, _rail_case([{"terminals": terminals, "current_into_net_a": 1.0}])
    )

    assert block["status"] == "ok"
    assert _volts(block)[terminals] == pytest.approx(pair[("rail", "row")], rel=1e-9)


def test_every_device_terminal_has_its_own_voltage(row):
    loads = [
        {"name": f"m{i}", "terminals": f"${i}.S", "current_into_net_a": 1e-4}
        for i in (1, 2, 3)
    ]
    block = _solve(row, _rail_case(loads))

    assert block["status"] == "ok"
    volts = _volts(block)
    assert 0 < volts["m1"] < volts["m2"] < volts["m3"]
    assert block["conservation"]["port_current_into_net_a"] == pytest.approx(-3e-4)


@pytest.mark.parametrize(
    ("terminals", "match"),
    [
        ("$9.S", "device '\\$9' is not in the extracted netlist"),
        ("$1.D", "is on net 'D1', not 'RAIL'"),
    ],
)
def test_unknown_device_terminal_is_refused_by_name(row, terminals, match):
    case = _rail_case([{"terminals": terminals, "current_into_net_a": 1.0}])
    with pytest.raises(ExtractError, match=match) as caught:
        _solve(row, case)
    assert "--load-solve" in str(caught.value)
    assert "--resistance-port" not in str(caught.value)


_GOOD_LOAD = _at("x40", [40, 0, 40.2, 1], 1e-3)


@pytest.mark.parametrize(
    ("case", "match"),
    [
        ({"ports": [], "loads": []}, "'net' must be a non-empty string"),
        (_case([]), "'loads' must be a non-empty array"),
        (_case([_GOOD_LOAD], []), "'ports' must be a non-empty array"),
        (_case([_GOOD_LOAD], extra=1), "unknown key"),
        (_case(["x40"]), "loads\\[0\\] must be an object"),
        (_case([{**_GOOD_LOAD, "voltage_v": 1}]), "unknown key"),
        (_case([{**_GOOD_LOAD, "current_into_net_a": None}]), "finite number"),
        (_case([{**_GOOD_LOAD, "current_into_net_a": float("nan")}]), "finite"),
        (_case([{**_GOOD_LOAD, "box": [1, 2]}]), "loads\\[0\\].*box must be"),
        (_case([_GOOD_LOAD, _GOOD_LOAD]), "given more than once"),
        (_case([{**_GOOD_LOAD, "layer": "metal9"}]), "unsupported layer"),
        (_case([_GOOD_LOAD], limits=[1]), "'limits' must be an object"),
        (_case([_GOOD_LOAD], limits={"seconds": 1}), "unknown key"),
        (_case([_GOOD_LOAD], limits={"max_nodes": 0}), "integer >= 1"),
        (_case([_GOOD_LOAD], limits={"max_direct_work": -1}), "integer >= 0"),
        (_case([_GOOD_LOAD], net="VDD"), "has no net 'VDD'.*VSS"),
    ],
)
def test_bad_case_is_refused(rail, case, match):
    with pytest.raises(ExtractError, match=match):
        _solve(rail, case)


@pytest.mark.parametrize("content", [None, "{", "[1]"], ids=["missing", "bad", "array"])
def test_unreadable_case_file_is_refused(rail, tmp_path, content):
    path = tmp_path / "case.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(ExtractError, match="--load-solve"):
        _solve(rail, str(path))


def test_requires_parasitics(rail):
    with pytest.raises(ExtractError, match="--load-solve requires --parasitics"):
        run_extract(rail, "gf180mcu", load_solve=_case([_GOOD_LOAD]), no_netlist=True)


def _argv(rail, *rest):
    head = ["extract", rail, "--deck", "gf180mcu", "--parasitics", "--no-netlist"]
    return [*head, *rest]


def test_cli_json_and_text(rail, tmp_path, capsys):
    case = tmp_path / "case.json"
    case.write_text(json.dumps(_case([_GOOD_LOAD])))

    assert main(_argv(rail, "--load-solve", str(case), "--format", "json")) == 0
    block = json.loads(capsys.readouterr().out)["load_solve"]
    assert block["status"] == "ok"
    assert _volts(block)["x40"] == pytest.approx(1e-3 * 40 * 0.09)

    assert main(_argv(rail, "--load-solve", str(case), "--format", "text")) == 0
    text = capsys.readouterr().out
    assert "Load solve: ok, net VSS, 1 of 1 terminal(s) solved" in text
    assert "max 0.0036 V (x40)" in text
    assert "terminals 0.001 A, ports -0.001 A" in text


def test_text_of_an_unsolved_case(rail, tmp_path, capsys):
    case = tmp_path / "case.json"
    case.write_text(json.dumps(_case([_GOOD_LOAD], limits={"max_nodes": 1})))

    assert main(_argv(rail, "--load-solve", str(case), "--format", "text")) == 0
    text = capsys.readouterr().out
    assert "Load solve: unsupported, net VSS, 0 of 1" in text
    assert "diagnostics: graph_too_large" in text
    assert "voltage: min" not in text


def test_request_document_resolves_the_case_beside_itself(rail, tmp_path, capsys):
    (tmp_path / "case.json").write_text(json.dumps(_case([_GOOD_LOAD])))
    request = {
        "schema": "klt.extract.request/1",
        "file": rail,
        "deck": "gf180mcu",
        "parasitics": True,
        "no_netlist": True,
        "load_solve": "case.json",
    }
    (tmp_path / "request.json").write_text(json.dumps(request))

    assert main(["extract", str(tmp_path / "request.json"), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["load_solve"]["status"] == "ok"


def _meshed_rail(tmp_path, rows, per_row, columns):
    """``rows`` Metal1 rails strapped by ``columns`` Metal2 columns, with a
    load every 2 um along each rail."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("MESH")
    m1, via, m2 = (layout.layer(*layer) for layer in (M1, VIA1, M2))
    length = per_row * 2.0 + 2.0
    for r in range(rows):
        top.shapes(m1).insert(kdb.DBox(0, 5.0 * r, length, 5.0 * r + 1))
    for c in range(columns):
        x = 0.5 + c * (length - 2.0) / (columns - 1)
        top.shapes(m2).insert(kdb.DBox(x, 0, x + 1, 5.0 * (rows - 1) + 1))
        for r in range(rows):
            cut = kdb.DBox(x + 0.3, 5 * r + 0.3, x + 0.6, 5 * r + 0.6)
            top.shapes(via).insert(cut)
    top.shapes(layout.layer(*M1_LABEL)).insert(kdb.DText("VSS", 0.2, 0.5))
    path = str(tmp_path / "mesh.gds")
    layout.write(path)
    loads = [
        _at(f"t{r}_{i}", [1 + 2 * i, 5 * r + 0.4, 1.2 + 2 * i, 5 * r + 0.6], 1e-6)
        for r in range(rows)
        for i in range(per_row)
    ]
    return path, _case(loads)


def test_thousands_of_terminals_on_a_meshed_rail(tmp_path, record_property):
    """7000 terminals: past the pair matrix's 64-terminal and 5000-node
    defaults, which do not apply here, with no case-file limits."""
    path, case = _meshed_rail(tmp_path, rows=14, per_row=500, columns=4)
    started = time.monotonic()
    block = _solve(path, case)
    record_property("wall_seconds", round(time.monotonic() - started, 1))
    record_property("nodes", block["nodes"])

    assert block["status"] == "ok"
    assert block["solver"]["method"] == "direct"
    assert len(block["terminals"]) == 7000 < block["nodes"]
    assert all(entry["voltage_v"] > 0 for entry in block["terminals"])
    totals = block["conservation"]
    assert totals["terminal_current_into_net_a"] == pytest.approx(7e-3)
    assert totals["residual_a"] == pytest.approx(0.0, abs=1e-9)
    assert "graph_too_large" not in _codes(block)
