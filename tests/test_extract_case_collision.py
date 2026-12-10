"""`klt extract` / `klt lvs` case-fold net-name collisions (issue #4200)."""

from __future__ import annotations

import json

import pytest

from klayout_tools.extract_report import (
    _case_collision_warnings,
    detect_case_colliding_net_names,
)
from klayout_tools.lvs_net_merge_split import _annotate_case_collision_merges


def test_detects_case_only_difference():
    assert detect_case_colliding_net_names(["pb", "PB", "nz", "x"]) == [["PB", "pb"]]


def test_three_way_collision_is_one_group():
    assert detect_case_colliding_net_names(["nz", "NZ", "Nz"]) == [["NZ", "Nz", "nz"]]


def test_exact_duplicates_and_clean_names_not_flagged():
    assert detect_case_colliding_net_names(["pb", "pb", "a", "b"]) == []


def test_warning_names_labels_and_hierarchical_cells():
    nets = [{"name": "pb"}, {"name": "PB"}, {"name": "a"}]
    (warning,) = _case_collision_warnings(nets)
    assert "'PB'" in warning and "'pb'" in warning
    assert "--hierarchical-cells" in warning
    assert _case_collision_warnings([{"name": "a"}, {"name": "a"}]) == []


class _Net:
    def __init__(self, name):
        self._name = name

    def expanded_name(self):
        return self._name


class _Circuit:
    def __init__(self, *names):
        self._nets = [_Net(n) for n in names]

    def each_net(self):
        return iter(self._nets)


def _merged():
    return {"category": "net.merged", "severity": "error", "description": "d"}


def test_lvs_note_added_to_net_merged_only_on_inline_collision():
    entries = [_merged(), {"category": "device.unmatched", "description": "u"}]
    _annotate_case_collision_merges(entries, _Circuit("pb", "PB"), True)
    assert "differing only by case" in entries[0]["description"]
    assert entries[0]["severity"] == "error"
    assert entries[1]["description"] == "u"


def test_lvs_note_skipped_without_collision_or_inline():
    entries = [_merged()]
    _annotate_case_collision_merges(entries, _Circuit("a", "b"), True)
    _annotate_case_collision_merges(entries, _Circuit("pb", "PB"), False)
    assert entries[0]["description"] == "d"


def test_run_extract_warns_on_case_colliding_labels(tmp_path):
    from klayout_tools.extract import run_extract
    from test_extract import _make_inverter_layout, _write_gds
    from test_extract_split_labels import _strapped, _with_island

    layout = _with_island(
        _with_island(_strapped(_make_inverter_layout()), "pb", 6000), "PB", 7000
    )
    # Report-only: a persistent device-only deck with these names is refused
    # since issue #9279, but the census still carries the warning.
    path = _write_gds(layout, tmp_path / "c.gds")
    report = run_extract(path, "sky130", no_netlist=True)
    assert any("differ only by case" in w for w in report["warnings"])

    clean = _write_gds(_strapped(_make_inverter_layout()), tmp_path / "ok.gds")
    report = run_extract(clean, "sky130", no_netlist=True)
    assert not any("differ only by case" in w for w in report["warnings"])


# --- issue #7091: flat --parasitics SPICE refuses case-fold net names -------


def _relabel(layout, mapping):
    """Rename top-level 67/5 (li1 label) texts per ``mapping``, geometry fixed."""
    import klayout.db as kdb

    li = layout.layer(67, 5)
    top = layout.top_cell()
    for shape in list(top.shapes(li).each()):
        if shape.is_text() and shape.text_string in mapping:
            shape.text = kdb.Text(mapping[shape.text_string], shape.text_trans)
    return layout


def _colliding_gds(tmp_path):
    from test_extract import _make_inverter_layout, _write_gds

    layout = _relabel(_make_inverter_layout(), {"A": "N1", "VGND": "n1"})
    return _write_gds(layout, tmp_path / "two.gds")


def _assert_names_both(exc_info):
    message = str(exc_info.value)
    assert "'N1'" in message and "'n1'" in message
    assert "differ only by case" in message


_KNOWN = "* pre-existing netlist, must survive\n"


@pytest.mark.parametrize("scope", [None, ("VPWR",)], ids=["full-rc", "rc-vpwr"])
def test_parasitic_spice_refuses_case_colliding_clusters(tmp_path, scope):
    from klayout_tools.extract import ExtractError, run_extract

    gds = _colliding_gds(tmp_path)
    fresh = tmp_path / "fresh.spice"
    kwargs = {"parasitics": True}
    if scope is not None:
        kwargs["parasitics_nets"] = scope
    with pytest.raises(ExtractError) as exc_info:
        run_extract(gds, "sky130", output=str(fresh), **kwargs)
    _assert_names_both(exc_info)
    assert not fresh.exists()

    existing = tmp_path / "existing.spice"
    existing.write_text(_KNOWN)
    with pytest.raises(ExtractError):
        run_extract(gds, "sky130", output=str(existing), **kwargs)
    assert existing.read_text() == _KNOWN


def test_parasitic_default_output_is_protected(tmp_path):
    from klayout_tools.extract import ExtractError, run_extract

    gds = _colliding_gds(tmp_path)
    default = tmp_path / "two.spice"
    default.write_text(_KNOWN)
    with pytest.raises(ExtractError) as exc_info:
        run_extract(gds, "sky130", parasitics=True)
    _assert_names_both(exc_info)
    assert default.read_text() == _KNOWN


def test_parasitic_no_netlist_census_keeps_warning(tmp_path):
    from klayout_tools.extract import run_extract

    report = run_extract(
        _colliding_gds(tmp_path), "sky130", parasitics=True, no_netlist=True
    )
    assert any("differ only by case" in w for w in report["warnings"])
    assert report["netlist_path"] is None and report["netlist_sha256"] is None
    assert {"N1", "n1"} <= {n["name"] for n in report["nets"]}


# --- issue #9279: device-only flat SPICE refuses case-equivalent node names --


def _relabel_at(layout, text, x, y, new_text):
    """Rename the top-level 67/5 (li1 label) ``text`` drawn at ``(x, y)`` dbu,
    leaving every other spelling of ``text`` alone."""
    import klayout.db as kdb

    li = layout.layer(67, 5)
    for shape in list(layout.top_cell().shapes(li).each()):
        if (
            shape.is_text()
            and shape.text_string == text
            and (shape.text_trans.disp.x, shape.text_trans.disp.y) == (x, y)
        ):
            shape.text = kdb.Text(new_text, shape.text_trans)
            return layout
    raise AssertionError(f"no {text!r} label at ({x}, {y})")


def _case_variant_drain_gds(tmp_path):
    """The reported fixture: the inverter with ``A|B`` on its gate and only the
    PMOS-drain ``Y`` label (y = 2.5 um) respelled ``y``. The NMOS and PMOS
    drains are two distinct nets, so a case-folding reader shorts them."""
    from test_extract import _make_inverter_layout, _write_gds

    layout = _relabel_at(_make_inverter_layout(extra_a_label="B"), "Y", 1800, 2500, "y")
    return _write_gds(layout, tmp_path / "yy.gds")


def _relabel_everywhere(layout, mapping):
    """Like :func:`_relabel`, across every cell of the layout."""
    import klayout.db as kdb

    li = layout.layer(67, 5)
    for cell in layout.each_cell():
        for shape in list(cell.shapes(li).each()):
            if shape.is_text() and shape.text_string in mapping:
                shape.text = kdb.Text(mapping[shape.text_string], shape.text_trans)
    return layout


def _assert_node_short_diagnostic(exc_info):
    message = str(exc_info.value)
    assert "'Y'" in message and "'y'" in message
    assert "differ only by case" in message
    assert "case-insensitive SPICE reader" in message and "one node" in message
    assert "relabel one net" in message and "--no-netlist" in message
    assert "parasitic" not in message


@pytest.mark.parametrize("safe_spice_names", [False, True], ids=["default", "safe"])
def test_device_only_spice_refuses_case_equivalent_nodes(tmp_path, safe_spice_names):
    from klayout_tools.extract import ExtractError, run_extract

    gds = _case_variant_drain_gds(tmp_path)
    fresh = tmp_path / "fresh.spice"
    with pytest.raises(ExtractError) as exc_info:
        run_extract(gds, "sky130", output=str(fresh), safe_spice_names=safe_spice_names)
    _assert_node_short_diagnostic(exc_info)
    assert not fresh.exists()

    existing = tmp_path / "existing.spice"
    existing.write_text(_KNOWN)
    with pytest.raises(ExtractError) as exc_info:
        run_extract(
            gds, "sky130", output=str(existing), safe_spice_names=safe_spice_names
        )
    _assert_node_short_diagnostic(exc_info)
    assert existing.read_text() == _KNOWN


def test_device_only_default_output_is_protected(tmp_path):
    from klayout_tools.extract import ExtractError, run_extract

    gds = _case_variant_drain_gds(tmp_path)
    default = tmp_path / "yy.spice"
    with pytest.raises(ExtractError) as exc_info:
        run_extract(gds, "sky130")
    _assert_node_short_diagnostic(exc_info)
    assert not default.exists()

    default.write_text(_KNOWN)
    with pytest.raises(ExtractError):
        run_extract(gds, "sky130")
    assert default.read_text() == _KNOWN


@pytest.mark.parametrize(
    "name_args", [[], ["--safe-spice-names"]], ids=["default", "safe"]
)
def test_device_only_cli_exits_nonzero(tmp_path, capsys, name_args):
    from klayout_tools.cli import main

    gds = _case_variant_drain_gds(tmp_path)
    out = tmp_path / "cli.spice"
    argv = ["extract", gds, "--deck", "sky130", "--output", str(out), *name_args]

    capsys.readouterr()
    assert main([*argv, "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "'Y'" in message and "'y'" in message

    assert main(argv) == 1
    assert "klt extract: " in capsys.readouterr().err
    assert not out.exists()


def test_device_only_refuses_collision_created_by_safe_spice_names(tmp_path):
    from klayout_tools.extract import ExtractError, run_extract
    from test_extract import _make_inverter_layout, _write_gds

    layout = _relabel(_make_inverter_layout(extra_a_label="B"), {"VGND": "a_b"})
    gds = _write_gds(layout, tmp_path / "safe.gds")
    run_extract(gds, "sky130", output=str(tmp_path / "original.spice"))
    out = tmp_path / "safe.spice"
    with pytest.raises(ExtractError, match="'A_B', 'a_b'"):
        run_extract(gds, "sky130", output=str(out), safe_spice_names=True)
    assert not out.exists()


def test_device_only_no_netlist_keeps_both_nets_and_warning(tmp_path):
    from klayout_tools.extract import run_extract

    report = run_extract(_case_variant_drain_gds(tmp_path), "sky130", no_netlist=True)
    assert any("differ only by case" in w for w in report["warnings"])
    assert report["netlist_path"] is None and report["netlist_sha256"] is None
    ids = {n["name"]: n["net_id"] for n in report["nets"]}
    assert ids["Y"] != ids["y"]
    assert not (tmp_path / "yy.spice").exists()


def test_device_only_spice_written_when_port_alias_already_disambiguates(tmp_path):
    """A below-top ``vpwr`` island beside the ``VPWR`` port collides in the
    flat report (the warning stays), but serialization aliases the island to
    ``vpwr$1``, so the deck carries no case-equivalent nodes."""
    from klayout_tools.extract import run_extract
    from test_extract import _write_gds
    from test_extract_top_cell_pins import _make_island_layout, _subckt_header

    gds = _write_gds(_make_island_layout("vpwr", with_device=True), tmp_path / "al.gds")
    out = tmp_path / "alias.spice"
    report = run_extract(gds, "sky130", output=str(out), top_cell_pins_only=True)
    assert any("'VPWR', 'vpwr' differ only by case" in w for w in report["warnings"])
    ports = _subckt_header(out).split()[2:]
    assert "VPWR" in ports and "vpwr" not in ports
    assert out.read_text().count("vpwr$1") == 1


@pytest.mark.parametrize("extra_a_label", [None, "a"], ids=["clean", "A|a"])
def test_device_only_spice_written_without_cross_net_collision(tmp_path, extra_a_label):
    from klayout_tools.extract import run_extract
    from test_extract import _make_inverter_layout, _write_gds

    gds = _write_gds(
        _make_inverter_layout(extra_a_label=extra_a_label), tmp_path / "ok.gds"
    )
    out = tmp_path / "ok.spice"
    report = run_extract(gds, "sky130", output=str(out))
    assert out.exists() and report["netlist_path"] == str(out)
    assert not any("differ only by case" in w for w in report["warnings"])
    if extra_a_label:
        assert "A|a" in {n["name"] for n in report["nets"]}


def test_hierarchical_cells_keep_case_variants_in_separate_circuits_writable(tmp_path):
    """The documented workaround: two placed cells whose internal mid-node is
    labelled ``Y`` in one and ``y`` in the other. Flat, both are nets of the
    one top circuit and the deck is refused; with ``--hierarchical-cells``
    each lands in its own circuit and the deck is written."""
    from klayout_tools.extract import ExtractError, run_extract
    from test_extract import (
        _make_hier_two_children_layout,
        _spice_circuits,
        _write_gds,
    )

    layout = _relabel_everywhere(
        _make_hier_two_children_layout(), {"MID_A": "Y", "MID_B": "y"}
    )
    gds = _write_gds(layout, tmp_path / "hier.gds")
    flat = tmp_path / "flat.spice"
    with pytest.raises(ExtractError) as exc_info:
        run_extract(gds, "sky130", output=str(flat), top_cell_pins_only=True)
    _assert_node_short_diagnostic(exc_info)
    assert not flat.exists()

    hier = tmp_path / "hier.spice"
    report = run_extract(
        gds,
        "sky130",
        output=str(hier),
        top_cell_pins_only=True,
        hierarchical_cells=("STAGE_A", "STAGE_B"),
    )
    assert hier.exists()
    assert any("differ only by case" in w for w in report["warnings"])
    circuits = _spice_circuits(str(hier))
    assert "Y" in circuits["STAGE_A"]["cards"][0]
    assert "y" in circuits["STAGE_B"]["cards"][0]
    assert not any(
        token in ("Y", "y") for card in circuits["TOP"]["cards"] for token in card
    )


@pytest.mark.parametrize("extra_a_label", [None, "a"], ids=["clean", "A|a"])
def test_parasitic_spice_still_written_without_cross_net_collision(
    tmp_path, extra_a_label
):
    from klayout_tools.extract import run_extract
    from test_extract import _make_inverter_layout, _write_gds

    layout = _make_inverter_layout(extra_a_label=extra_a_label)
    gds = _write_gds(layout, tmp_path / "ok.gds")
    out = tmp_path / "ok.spice"
    report = run_extract(gds, "sky130", output=str(out), parasitics=True)
    assert out.exists() and report["netlist_path"] == str(out)
    assert not any("differ only by case" in w for w in report["warnings"])
    if extra_a_label:
        assert "A|a" in {n["name"] for n in report["nets"]}


def test_pex_surfaces_case_collision_before_simulation(tmp_path, monkeypatch):
    import klayout_tools.pex as pex_module
    from klayout_tools.pex import PexError, run_pex
    from test_pex import _write_request, _write_schematic_dut, _write_testbench

    def _unreachable(*_args, **_kwargs):
        raise AssertionError("run_sim must not run after a failed extraction")

    monkeypatch.setattr(pex_module, "run_sim", _unreachable)
    tb = _write_testbench(
        tmp_path / "tb.spice", _write_schematic_dut(tmp_path / "d.sp")
    )
    request = _write_request(tmp_path / "request.json", tb)
    with pytest.raises(PexError, match="extraction failed") as exc_info:
        run_pex(_colliding_gds(tmp_path), [str(request)], "sky130")
    _assert_names_both(exc_info)
