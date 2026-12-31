"""Large ASAP7 nets keep the mesh in network mode, without split-label support."""

import json

import klayout.db as kdb
import pytest

from klayout_tools import _time_budget, extract_resistance_graph
from klayout_tools.cli import main
from test_asap7_finfet import M1, M1_PIN, _draw_device
from test_extract_mesh_network import _mesh_flags
from test_extract_pin_split import _label
from test_extract_resistance_graph_admission import _net
from test_extract_resistance_network_fingers import _cards


def _flat_finfets(count):
    """``count`` single-finger ASAP7 devices in one flat cell, their drain and
    source M1 pads joined into continuous rails, labelled only on the first."""
    cell = _draw_device(fins=2)
    layer_shapes = [
        (cell.get_info(index), list(cell.top_cell().shapes(index).each()))
        for index in cell.layer_indexes()
    ]
    layout = kdb.Layout()
    layout.dbu = cell.dbu
    top = layout.create_cell("TOP")
    pitch = 1200
    for info, shapes in layer_shapes:
        target = top.shapes(layout.layer(info))
        for shape in shapes:
            if shape.is_box():
                for i in range(count):
                    target.insert(shape.box.moved(i * pitch, 0))
            else:
                target.insert(shape.text)
    metal = top.shapes(layout.layer(*M1))
    span = (count - 1) * pitch
    metal.insert(kdb.Box(170, -160, 262 + span, -90))  # source pads
    metal.insert(kdb.Box(168, 654, 480 + span, 724))  # drain bars
    return layout


@pytest.mark.parametrize("labels", [1, 2])
def test_large_finfet_net_keeps_its_mesh(tmp_path, capsys, monkeypatch, labels):
    # ASAP7 has no split-label support, but network mode still selects meshes.
    matrix = extract_resistance_graph.terminal_resistance_matrix

    def small_matrices_only(graph, **options):
        assert len(graph.terminals) < 128
        return matrix(graph, **options)

    monkeypatch.setattr(
        extract_resistance_graph, "terminal_resistance_matrix", small_matrices_only
    )
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    layout = _flat_finfets(128)
    if labels == 2:  # A second drain name leaves no single external attachment.
        _label(layout.top_cell(), "D2", 100_000, 690, layer=M1_PIN)
    gds = tmp_path / "finfet.gds"
    layout.write(str(gds))
    argv = ["pex", str(gds), "--deck", "asap7", "--extract-only"]
    argv += ["--resistance-graph", "--resistance-graph-r-cut", "0", *_mesh_flags(256)]
    argv += ["-o", str(tmp_path / "pex.spice"), "--outdir", str(tmp_path / "art")]
    assert main([*argv, "--format", "json"]) == 4  # extract-only checks nothing
    report = json.loads(capsys.readouterr().out)
    cards = _cards(tmp_path / "pex.spice")
    mos = [c for c in cards if c[0].startswith("M$")]
    assert len(mos) == 128

    if labels == 2:
        (drain,) = (
            n
            for n in report["extraction"]["resistance_graph"]["nets"]
            if n["net"].startswith("D")
        )
        assert drain["network"]["written"] == "legacy"
        assert drain["network"]["fallback_reason"] == "terminal_mismatch"
        (refusal,) = (
            d for d in drain["diagnostics"] if d["code"] == "terminal_mismatch"
        )
        assert refusal["detail"]["stage"] == "graph_attachment"
        assert refusal["detail"]["check"] == "external_pin_count"
        return

    for name in ("D", "S"):
        net = _net(report, name)
        assert net["pair_matrix_status"] == "omitted_for_mesh"
        assert net["network"]["written"] == "mesh"
        assert len(net["terminals"]) == 129
        assert sum(t.startswith(f"pin:{name}@") for t in net["terminals"]) == 1
        edges = [c for c in cards if c[0].startswith(f"R{name}_g")]
        assert len(edges) == net["network"]["resistor_count"]
        assert any(name in card[1:3] for card in edges)
        # The pin is at its drawn end of the rail, so every other device
        # reaches it through the route. The source label is on the first
        # device's own contact; the drain label is on the bar above it.
        on_pin = [card[0] for card in mos if name in card[1:4]]
        assert on_pin == (["M$1"] if name == "S" else [])
