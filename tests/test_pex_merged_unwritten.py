"""The merged runset leg's ``unwritten`` form for a net nothing mapped
(issue #12071): ``--unmapped-net-resistance unwritten`` leaves the net's R
out and hangs its capacitors on its own node, the report says so, and every
net kept in the screening ``shielding`` form is warned about."""

from __future__ import annotations

import json

import pytest

from helpers.merged_runset_fake import install_fake_runset
from klayout_tools.pex import run_pex
from klayout_tools.pex_asap7 import with_fidelity_warnings
from klayout_tools.pex_boundary_paths import _MERGED_RESISTANCE_SCOPE
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_merged_cards import MERGED_MODEL_RESISTANCE
from klayout_tools.pex_merged_flags import (
    SHIELDING_RESISTANCE_WARNINGS,
    carry_shielding_resistance_warning,
    shielding_resistance_warnings,
)
from klayout_tools.pex_merged_leg import merge_parasitics
from klayout_tools.pex_merged_terminals import SHIELDING, UNWRITTEN, NetResistance
from klayout_tools.pex_runset import PexExtractOptions, PexRunset
from test_extract_runset import fake_klayout as fake_klayout
from test_pex_merged_cards import DRIVER, LEG, RECEIVER, _runset_devices, _write
from test_pex_merged_critical_nets import _inputs
from test_pex_merged_critical_nets import wire_runset as wire_runset
from test_pex_net_correspondence import _merged


@pytest.fixture
def corr_klayout(monkeypatch, tmp_path):
    """The fake runset with the gate metal apart from the poly, and the poly
    shaved so the correspondence cannot identify or probe it (issue #11841):
    ``A`` matches through its metal alone and no terminal join maps a device."""
    state = {"isolate_metals": False, "bridge_terminals": False, "shaved_poly": True}
    install_fake_runset(monkeypatch, tmp_path, state)
    return state


NOTHING_MAPPED = dict(
    runset=_runset_devices(
        ("$1", {**RECEIVER["nets"], "b": "$7"}), ("$2", {**DRIVER["nets"], "b": "$7"})
    ),
    leg=LEG.replace("VGND NMOS", "$7 NMOS"),
)
_NO_DEVICES = {
    "runset_devices": None,
    "runset_nets": None,
    "curated_devices": None,
}


# --------------------------------------------------------------------------- #
# Writer layer: the cards and the report rows
# --------------------------------------------------------------------------- #


def test_a_net_with_nothing_mapped_keeps_its_capacitor_and_writes_no_r(tmp_path):
    """Issue #12071's acceptance case at the writer: the ground capacitor
    hangs on the net's own node, no series R or ``__kltph`` hub is written,
    and the row reports the whole R as not written."""
    text, corr, count = _write(
        tmp_path, **NOTHING_MAPPED, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    lines = text.splitlines()
    assert "X$2 VGND M N $7 NMOS" in lines  # every terminal stays on the net
    assert "CN_plc N vsubs 1e-15" in lines
    assert not any("_plr" in card or "__kltph" in card for card in lines)
    net = corr["series_resistance"][0]
    assert net["topology"] == "unwritten" and net["hub"] == "N"
    assert net["written_resistance_ohm"] == 0.0
    assert net["unwritten_resistance_ohm"] == net["resistance_ohm"] == 1.0
    assert net["legs"] == []
    # The unmapped terminals are still accounted for, with their reasons.
    assert [row["reason"] for row in net["unmapped_terminals"]] == [
        "device_mismatch",
        "device_mismatch",
        "device_mismatch",
        "device_mismatch",
        "child_circuit_pin",
    ]
    assert corr["shielding_resistance_nets"] == []
    # One R fewer than the shielding form: 3 other R/C pairs' capacitors and
    # this net's, plus the tie.
    assert count == 5  # 4 ground capacitors + the substrate tie


def test_the_default_form_names_the_screened_nets_and_the_unwritten_form_does_not(
    tmp_path,
):
    """``shielding_resistance_nets`` is the writer's own list of the nets it
    left in the screening form: the net under the default, nobody under
    ``unwritten``."""
    _, default, _ = _write(tmp_path, **NOTHING_MAPPED)
    _, unwritten, _ = _write(
        tmp_path, **NOTHING_MAPPED, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    assert default["shielding_resistance_nets"] == ["N"]
    assert default["series_resistance"][0]["topology"] == SHIELDING
    assert unwritten["shielding_resistance_nets"] == []
    assert unwritten["series_resistance"][0]["topology"] == UNWRITTEN


@pytest.mark.parametrize("form", [SHIELDING, UNWRITTEN])
def test_ambiguous_terminals_keep_their_explanation_under_either_form(tmp_path, form):
    """Two runset drivers fit the single curated driver on N."""
    _, corr, _ = _write(
        tmp_path,
        runset=_runset_devices(("$1", DRIVER["nets"]), ("$2", DRIVER["nets"])),
        leg=LEG.replace("X$1 VGND N P", "X$1 VGND M N"),
        overrides={"unmapped_net_resistance": form},
    )
    (net,) = [row for row in corr["series_resistance"] if row["runset"] == "N"]
    assert net["topology"] == form
    ambiguous = [
        row for row in net["unmapped_terminals"] if row["reason"] == "ambiguous_device"
    ]
    assert {(row["side"], row["device"]) for row in ambiguous} == {
        ("curated", "DRV"),
        ("runset", "$1"),
        ("runset", "$2"),
    }
    for row in ambiguous:
        assert row["ambiguity"]["cause"] == "group_size_mismatch"
        assert row["ambiguity"]["curated_groups"] == [["DRV"]]
        assert row["ambiguity"]["runset_groups"] == [["$1", "$2"]]


def test_mapped_terminals_are_written_as_a_star_either_way(tmp_path):
    """A net with mapped terminals is a star under both forms, byte for
    byte, and the ports keep their names and order."""
    star, corr, count = _write(tmp_path)
    text, same, same_count = _write(
        tmp_path, overrides={"unmapped_net_resistance": UNWRITTEN}
    )
    assert text == star and same["series_resistance"] == corr["series_resistance"]
    assert same_count == count
    net = same["series_resistance"][0]
    assert net["topology"] == "star" and net["hub"] == "N"
    assert net["written_resistance_ohm"] == 1.0
    assert "RN_plt0 N__kltt0 N 0.5" in text and "RN_plt1 N__kltt1 N 0.5" in text
    assert "CN_plc N vsubs 1e-15" in text
    assert ".SUBCKT TOP N M\n" in text
    assert same["shielding_resistance_nets"] == []


def test_without_the_device_lists_nothing_is_mapped_and_nothing_is_written(tmp_path):
    """The pre-#11528 call shape (no ``devices[]``) maps nothing: under
    ``unwritten`` every net keeps only its capacitor, on its own node."""
    text, corr, count = _write(
        tmp_path, overrides={**_NO_DEVICES, "unmapped_net_resistance": UNWRITTEN}
    )
    assert "X$1 VGND N P VGND NMOS" in text
    assert "X$2 VGND M N VGND NMOS" in text
    assert not any("_plr" in card or "__kltph" in card for card in text.splitlines())
    plc = sorted(card.split()[:3] for card in text.splitlines() if "_plc " in card)
    assert plc == [
        ["CM_plc", "M", "vsubs"],
        ["CN_plc", "N", "vsubs"],
        ["CP_plc", "P", "vsubs"],
        ["CVGND_plc", "VGND", "vsubs"],
    ]
    assert corr["series_resistance"] == []
    assert corr["shielding_resistance_nets"] == []
    assert count == 5  # 4 ground capacitors + the substrate tie


def _merge_coupled(tmp_path, **overrides):
    """``tests/test_pex_merged_leg.py``'s coupling fixture -- two islands of
    ``Y`` and three single nets, one gate-sidewall coupling -- merged onto a
    bare circuit."""
    leg = tmp_path / "leg.spice"
    leg.write_text(".subckt TOP body left right a b\n.ends\n")
    matches = [
        ("right", "Y", 12),
        ("left", "Y", 11),
        ("body", "vsubs", 13),
        ("a", "A", 14),
        ("b", "B", 15),
    ]
    corr = {
        "matched": [
            {"runset": node, "curated": label, "cluster_id": i}
            for node, label, i in matches
        ],
        "unmatched_runset_nets": [],
        "disagreements": [],
    }
    nets = [
        {
            "net": label,
            "net_id": i,
            "resistance_ohm": i,
            "capacitance_ff": 10 * i,
            "coupled": [{"net": "B", "net_id": 15, "capacitance_ff": 5}]
            if label in ("A", "Y")
            else [],
        }
        for _, label, i in reversed(matches)
        if label != "vsubs"
    ]
    count = merge_parasitics(
        str(leg),
        top="TOP",
        all_runset_nets=[m[0] for m in matches],
        curated_nets=[{"name": label, "net_id": i} for _, label, i in matches],
        substrate="vsubs",
        deck_name="fixture",
        report_block=corr,
        parasitics={
            "nets": nets,
            "substrate_dc_tie": {"nets": [{"net": "vsubs"}], "resistance_ohm": 1e12},
        },
        **overrides,
    )
    return leg.read_text(), corr, count


def test_couplings_hang_on_the_nets_own_nodes_each_once(tmp_path):
    """A coupling capacitor that involves an unwritten net attaches to that
    net's own node, exactly once, including one between two such nets."""
    text, corr, count = _merge_coupled(tmp_path, unmapped_net_resistance=UNWRITTEN)
    lines = text.splitlines()
    assert "Ca_b_plcc a b 5e-15\n" in text
    assert not any("__kltph" in card or "_plr" in card for card in lines)
    # Each capacitor exactly once, each on the node its net spells: the
    # ground capacitors of the two ``Y`` islands too, which the shielding
    # form put behind their own R.
    plc = sorted(card.split()[:3] for card in lines if "_plc" in card)
    assert plc == [
        ["Ca_b_plcc", "a", "b"],
        ["Ca_plc", "a", "body"],
        ["Cb_plc", "b", "body"],
        ["Cleft_plc", "left", "body"],
        ["Cright_plc", "right", "body"],
    ]
    assert "Cleft_plc left body 1.1e-13\n" in text
    assert "Cright_plc right body 1.2e-13\n" in text
    assert corr["shielding_resistance_nets"] == []
    assert corr["omitted_couplings"] == [
        {"curated_nets": ["B", "Y"], "reason": "ambiguous_label"}
    ]
    # Four R fewer than the shielding form's 10: 4 ground C + 1 coupling + the tie.
    assert count == 6
    assert "Rbody_dctie body 0 1e+12" in text


def test_only_a_hub_with_a_capacitor_is_named_and_coupling_alone_counts(tmp_path):
    """With no ground C, a hub that holds a coupling capacitor still screens
    it; an empty hub -- or one behind a zero coupling -- screens nothing."""

    def _named(coupling_ff):
        work = tmp_path / str(coupling_ff)
        work.mkdir()
        nets = [
            {
                "net": name,
                "net_id": i,
                "resistance_ohm": 4.0,
                "capacitance_ff": 0.0,
                "coupled": [{"net": "B", "net_id": 2, "capacitance_ff": coupling_ff}]
                if name == "A"
                else [],
            }
            for i, name in enumerate(("A", "B", "Q"), start=1)
        ]
        leg = work / "leg.spice"
        leg.write_text(".subckt TOP a b q\n.ends\n")
        corr = {
            "matched": [
                {"runset": n.lower(), "curated": n, "cluster_id": i}
                for i, n in enumerate(("A", "B", "Q"), start=1)
            ],
            "unmatched_runset_nets": [],
            "disagreements": [],
        }
        attached = merge_parasitics(
            str(leg),
            top="TOP",
            all_runset_nets=["a", "b", "q"],
            curated_nets=[{"name": e["net"], "net_id": e["net_id"]} for e in nets],
            substrate="vsubs",
            deck_name="fixture",
            report_block=corr,
            parasitics={"nets": nets},
        )
        assert leg.read_text().count("_plr ") == 3  # every net keeps its R
        # The coupling card is written even at zero, and then not counted.
        assert leg.read_text().count("_plcc ") == 1
        assert attached == (4 if coupling_ff else 3)
        return corr["shielding_resistance_nets"]

    assert _named(5.0) == ["a", "b"]
    assert _named(0.0) == []


def test_an_unknown_form_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unmapped_net_resistance"):
        _write(tmp_path, overrides={"unmapped_net_resistance": "dropped"})


def test_the_row_reports_the_whole_r_as_unwritten():
    net = NetResistance(
        runset="A", runset_cluster_id=1, curated="A", cluster_id=1, resistance_ohm=30e3
    )
    net.topology = UNWRITTEN
    assert net.written_resistance_ohm == 0.0
    assert net.unwritten_resistance_ohm == 30e3
    json.dumps(net.report())


# --------------------------------------------------------------------------- #
# The warning
# --------------------------------------------------------------------------- #


def test_the_warning_names_the_screened_nets_and_says_what_the_form_does():
    report = {"warnings": [], "net_correspondence": {"shielding_resistance_nets": []}}
    carry_shielding_resistance_warning(report)
    assert report["warnings"] == [] and SHIELDING_RESISTANCE_WARNINGS not in report
    assert shielding_resistance_warnings(report) == []

    report["net_correspondence"]["shielding_resistance_nets"] = ["IN", "OUT"]
    carry_shielding_resistance_warning(report)
    (warning,) = report["warnings"]
    assert warning == shielding_resistance_warnings(report)[0]
    assert "IN, OUT" in warning and "shielding form" in warning
    assert "AC and transient" in warning
    assert "For a capacitance to AC ground" in warning
    assert "screens the net's own capacitance" in warning
    assert "depends on the net at its other end" in warning
    assert "--unmapped-net-resistance unwritten" in warning
    assert report[SHIELDING_RESISTANCE_WARNINGS] == [warning]
    # `klt pex` carries it into its own warnings, and nothing when absent.
    assert with_fidelity_warnings({}, None, (), report)["warnings"] == [warning]
    assert "warnings" not in with_fidelity_warnings({}, None, (), {"warnings": []})


# --------------------------------------------------------------------------- #
# The whole route, over the faked runset
# --------------------------------------------------------------------------- #


def test_every_net_of_the_gate_apart_fake_is_unwritten_under_the_option(
    tmp_path, corr_klayout
):
    """This fake keeps every device's gate apart, so no terminal of any net
    maps: under the option every net keeps only its capacitors on its own
    node, the report says so, and nothing is warned about."""
    report = _merged(tmp_path, corr_klayout, unmapped_net_resistance=UNWRITTEN)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    rows = corr["series_resistance"]
    assert rows and {row["topology"] for row in rows} == {UNWRITTEN}
    for row in rows:
        assert row["hub"] == row["runset"] or row["hub"] == row["curated"]
        assert row["written_resistance_ohm"] == 0.0
        assert row["unwritten_resistance_ohm"] == row["resistance_ohm"] > 0.0
        assert f"C{row['hub']}_plc {row['hub']} vsubs" in text
    assert not any("__kltph" in line or "_plr " in line for line in text.splitlines())
    assert corr["shielding_resistance_nets"] == []
    assert SHIELDING_RESISTANCE_WARNINGS not in report
    assert all("shielding" not in w for w in report.get("warnings", []))
    # Capacitors alone still count as attached parasitics.
    assert corr["attached_card_count"] == len(rows) + 1  # one C per net + the tie


def test_the_gate_apart_fake_warns_about_every_net_it_leaves_in_shielding_form(
    tmp_path, corr_klayout
):
    report = _merged(tmp_path, corr_klayout)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    rows = corr["series_resistance"]
    assert {row["topology"] for row in rows} == {SHIELDING}
    screened = corr["shielding_resistance_nets"]
    # One screening R per listed net, from that net's node to its hub, and
    # the list names exactly the nets the netlist wrote that way.
    plr = [card.split()[1:3] for card in text.splitlines() if "_plr " in card]
    assert sorted(node for node, _ in plr) == sorted(screened)
    assert all(hub == f"{node}__kltph" for node, hub in plr)
    assert len(screened) == len(rows)
    (warning,) = shielding_resistance_warnings(report)
    assert all(node in warning for node in screened)
    assert report["warnings"][-1] == warning


# --------------------------------------------------------------------------- #
# The option is the merged route's alone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["", "distributed", False])
def test_run_pex_refuses_an_unknown_form_before_extracting(
    tmp_path, wire_runset, value
):
    """An empty string is not the default, and no unknown value reaches the
    runset: only ``None`` is the option not given."""
    gds, deck_file = _inputs(tmp_path, "leg")
    with pytest.raises(PexError, match="must be 'shielding' or 'unwritten'"):
        run_pex(
            gds,
            [],
            "sg13g2",
            runset=PexRunset(deck_file=deck_file),
            extract_only=True,
            artifacts_dir=str(tmp_path / "artifacts"),
            unmapped_net_resistance=value,
        )
    assert wire_runset["runs"] == 0
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("runset, deck", [(False, "sg13cmos5l"), (True, None)])
def test_run_pex_refuses_the_option_off_the_merged_route_before_reading(
    tmp_path, runset, deck
):
    """The curated engine and a plain runset leg never write a net's R behind
    a capacitor hub. None of the named inputs exists, so a read would fail
    first."""
    route = PexRunset(deck_file=str(tmp_path / "none.lvs")) if runset else None
    with pytest.raises(PexError, match="--unmapped-net-resistance is only used"):
        run_pex(
            str(tmp_path / "none.gds"),
            [str(tmp_path / "none.json")],
            deck,
            runset=route,
            unmapped_net_resistance=UNWRITTEN,
        )


def test_the_option_does_not_reach_run_extract():
    """It is a route option, not a ``run_extract`` parameter: the all-defaults
    bundle still maps onto ``run_extract``'s own keyword set."""
    assert "unmapped_net_resistance" not in PexExtractOptions().run_extract_kwargs()
    assert PexExtractOptions().unmapped_net_resistance is None


# --------------------------------------------------------------------------- #
# Docs the writer must match
# --------------------------------------------------------------------------- #


def test_the_scope_texts_describe_both_forms_and_the_ac_effect():
    for text in (MERGED_MODEL_RESISTANCE, _MERGED_RESISTANCE_SCOPE):
        assert "shielding" not in text.lower() or "screens" in text
        assert "AC and transient" in text or "AC" in text
        assert "unmapped-net-resistance unwritten" in text
    assert "no signal crosses" in _MERGED_RESISTANCE_SCOPE
