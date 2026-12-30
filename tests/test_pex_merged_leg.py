"""SPICE card placement and cluster identity in the merged runset leg, and
its ``body_bias`` (issue #11088).

The end-to-end merged-route fixtures live in ``tests/test_pex_net_correspondence.py``
and are imported from there; everything here else is a hand-built report.
"""

from klayout_tools.pex_body_bias import _body_bias_report
from klayout_tools.pex_merged_leg import _adopt_written_names, merge_parasitics
from klayout_tools.pex_merged_pins import _record_ports
from test_pex_net_correspondence import _merged
from test_pex_net_correspondence import fake_klayout as fake_klayout


def test_merge_writer_preserves_pin_order_and_untouched_nets(tmp_path):
    child = ".SUBCKT CHILD \\$1 A vsubs\nXsub \\$1 A vsubs nmos\n.ENDS CHILD\n"
    other = ".subckt OTHER \\$1\nXo \\$1 G nmos\n.ends\n"
    leg = tmp_path / "leg.spice"
    leg.write_text(
        "* extracted by klt extract --engine klayout-runset --deck-file p.lvs\n"
        "* no parasitics: this engine extracts devices and connectivity only\n"
        + child
        + "* cell TOP\n"
        ".SUBCKT TOP \\$1 \\$2 keepme\n"
        "X$1 \\$1 \\$2 keepme nmos\n"
        "Xsub \\$1\n+ keepme \\$1 p=1\n"
        ".ENDS TOP\n" + other
    )
    cards = merge_parasitics(
        str(leg),
        top="TOP",
        substrate="vsubs",
        curated_nets=[{"name": "A", "net_id": 1}],
        all_runset_nets=["\\$1", "\\$2", "keepme"],
        parasitics={
            "nets": [
                {
                    "net": "A",
                    "net_id": 1,
                    "resistance_ohm": 0.5,
                    "capacitance_ff": 2.0,
                    "coupled": [],
                },
                {  # unmatched curated net: its card is dropped, not guessed
                    "net": "B",
                    "net_id": 2,
                    "resistance_ohm": 9.0,
                    "capacitance_ff": 9.0,
                    "coupled": [],
                },
            ],
            "substrate_dc_tie": {
                "resistance_ohm": 1e12,
                "nets": [{"net": "vsubs", "device": "Rvsubs_dctie"}],
            },
        },
        deck_name="sg13cmos5l",
        report_block={
            "matched": [{"runset": "\\$1", "curated": "A", "cluster_id": 1}],
            "unmatched_runset_nets": ["\\$2"],
            "disagreements": [],
        },
    )
    text = leg.read_text()
    assert child in text and other in text
    assert text.index(child) < text.index("RA_plr") < text.index(".ENDS TOP")
    assert cards == 3  # R + C + the substrate tie; B contributed none
    assert ".SUBCKT TOP A \\$2 keepme\n" in text  # renamed in place, order kept
    assert "X$1 A \\$2 keepme nmos" in text
    assert "Xsub A\n+ keepme \\$1 p=1\n" in text
    assert "RA_plr A A__kltph 0.5" in text
    assert "CA_plc A__kltph vsubs_1 2e-15" in text
    assert "Rvsubs_1_dctie vsubs_1 0 1e+12" in text
    assert ".GLOBAL vsubs_1\n" in text
    assert not any(
        line.startswith(("R", "C")) and " 9" in line for line in text.splitlines()
    )


def test_writer_uses_cluster_rc_and_only_unambiguous_couplings(tmp_path):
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
    )
    text = leg.read_text()
    assert count == 10  # four R/C pairs, one coupling and one substrate tie
    assert "Rleft_plr left left__kltph 11\n" in text
    assert "Rright_plr right right__kltph 12\n" in text
    assert "Cleft_plc left__kltph body 1.1e-13\n" in text
    assert "Cright_plc right__kltph body 1.2e-13\n" in text
    assert "Ca_b_plcc a__kltph b__kltph 5e-15\n" in text
    assert corr["omitted_couplings"] == [
        {"curated_nets": ["B", "Y"], "reason": "ambiguous_label"}
    ]
    assert corr["substrate_return"]["runset"] == "body"
    assert "Rbody_dctie body 0 1e+12" in text
    assert ".GLOBAL" not in text


# --------------------------------------------------------------------------- #
# Device-body bias on the merged route (issue #11088)
# --------------------------------------------------------------------------- #

BIASED = {
    "status": "biased",
    "unbiased_device_count": 0,
    "unbiased_nets": [],
    "unbiased_pmos_body_nets": [],
}


def _runset_report(body="\\$4"):
    """One MOS over ``body`` in the shape ``merged_runset_extract`` receives
    from ``run_extract_klayout_runset``: every net anonymous."""
    nets = {"s": "\\$1", "g": "\\$2", "d": "\\$3", "b": body}
    return {
        "engine": "klayout-runset",
        "devices": [{"name": "$1", "class": "NMOS", "nets": nets, "params": {}}],
        "nets": [
            {
                "name": name,
                "pin": False,
                "device_count": 1,
                "structural_id": "$anon<$1." + terminal + ">",
                "net_id": index,
                "pin_index": None,
            }
            for index, (terminal, name) in enumerate(nets.items(), start=1)
        ],
        "device_class_kinds": {"NMOS": "mos4"},
        "extra_circuits": [],
        "netlist_normalized_sha256": None,
    }


def test_adopted_names_follow_the_written_netlist():
    report = _runset_report()

    _adopt_written_names(report, {"\\$1": "VDD"})

    assert report["devices"][0]["nets"] == {
        "s": "VDD",
        "g": "\\$2",
        "d": "\\$3",
        "b": "\\$4",
    }
    assert [net["name"] for net in report["nets"]] == sorted(
        ["\\$2", "\\$3", "\\$4", "VDD"]
    )
    # The well no match adopted stays anonymous, and is reported as written.
    assert _body_bias_report(report) == {
        "status": "unbiased",
        "unbiased_device_count": 1,
        "unbiased_nets": ["\\$4"],
        "unbiased_pmos_body_nets": [{"device": "$1", "net": "\\$4"}],
    }


def test_a_body_whose_well_adopted_a_curated_label_is_biased():
    """The curated deck labelled the well the runset left anonymous, and the
    merged netlist names the node after that label: the body sits on a named
    net, exactly as the curated engine would read the same layout."""
    report = _runset_report()

    _adopt_written_names(report, {"\\$4": "VDD"})

    assert report["devices"][0]["nets"]["b"] == "VDD"
    assert _body_bias_report(report) == BIASED


def test_a_body_net_bound_to_a_declared_port_is_biased():
    """The ``--pins`` route names the node through ``_record_ports`` instead;
    the verdict follows the written name the same way."""
    report = _runset_report()
    well = report["nets"][-1]
    port = {"runset": "\\$4", "runset_cluster_id": well["net_id"], "curated": "VDD"}

    _record_ports(report, [port], {"\\$4": "VDD"})

    assert well["pin"] is True and well["pin_index"] == 0
    assert report["devices"][0]["nets"]["b"] == "VDD"
    assert _body_bias_report(report) == BIASED


def test_merged_leg_reads_body_bias_off_its_own_devices(tmp_path, fake_klayout):
    """Issue #11088: the merged route is assessed from the runset's devices,
    never from the curated leg's floating-body array (which does not see
    them), and it names nets as the written netlist spells them."""
    # The stand-in puts both bodies on the gate poly. Left apart from its
    # contact, that cluster is one half of the gate net's merge and matches
    # nothing, so it keeps an anonymous name.
    fake_klayout["join_poly"] = False
    report = _merged(tmp_path, fake_klayout)

    body = _body_bias_report(report)
    assert body["status"] == "unbiased"
    assert body["unbiased_device_count"] == 2
    # Both bodies share the one anonymous net no curated cluster matched.
    assert body["unbiased_nets"] == ["\\$6"]
    assert body["unbiased_pmos_body_nets"] == [
        {"device": "$1", "net": "\\$6"},
        {"device": "$2", "net": "\\$6"},
    ]
    text = (tmp_path / "leg.spice").read_text()
    for device in report["devices"]:
        card = next(
            line for line in text.splitlines() if line.startswith("X" + device["name"])
        )
        # The report keeps each net's hub; a card may put it on a star leg.
        for net in device["nets"].values():
            assert net in (token.split("__kltt")[0] for token in card.split()[1:-1])


def test_only_this_subcircuits_instance_names_force_a_card_suffix(tmp_path):
    """A card is renamed for a clash with another card of the selected
    subcircuit, not for a node, a comment or another circuit's card."""
    leg = tmp_path / "leg.spice"
    leg.write_text(
        ".SUBCKT CHILD a b\nCa_plc a b 1e-15\n.ENDS CHILD\n"
        ".SUBCKT TOP a Rbody_dctie body\n"
        "* Ca_plc is only mentioned here\n"
        "ra_PLR a body 1\n"
        ".ENDS TOP\n"
    )
    merge_parasitics(
        str(leg),
        top="TOP",
        all_runset_nets=["a", "body"],
        curated_nets=[{"name": "A", "net_id": 1}, {"name": "vsubs", "net_id": 2}],
        substrate="vsubs",
        deck_name="fixture",
        report_block={
            "matched": [
                {"runset": "a", "curated": "A", "cluster_id": 1},
                {"runset": "body", "curated": "vsubs", "cluster_id": 2},
            ],
            "unmatched_runset_nets": [],
            "disagreements": [],
        },
        parasitics={
            "nets": [
                {"net": "A", "net_id": 1, "resistance_ohm": 2, "capacitance_ff": 3}
            ],
            "substrate_dc_tie": {"nets": [{"net": "vsubs"}], "resistance_ohm": 1e12},
        },
    )

    text = leg.read_text()
    assert "Ra_plr_1 a a__kltph 2\n" in text
    assert "Ca_plc a__kltph body 3e-15\n" in text
    assert "Rbody_dctie body 0 1e+12\n" in text
