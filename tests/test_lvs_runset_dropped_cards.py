"""``reference.ideal_passives`` drop entries on the ``klayout-runset`` engine
(issue #11087): the scoped join of a ``"short"``, every refusal, and the
report's disclosure of a dropped card.

The issue's fixture: a schematic-derived reference models a drawn inductor
as an ideal ``L`` beside a series loss resistor that has no layout
counterpart. The resistor's card is dropped from the reference text -- the
caller's file is never edited, so the report keeps hashing it -- and its two
nets are joined in the circuit that owns it. This module pins that join as a
pure function of the reference text; the binding half of the same request
field is ``tests/test_lvs_runset_ideal_passives.py``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

import test_lvs_runset_cmos5l_cards as live
import test_lvs_runset_ideal_passives as ip
import test_lvs_runset_reference as ref
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, rerun_lvs_report
from klayout_tools.lvs_runset_ideal_passives import bind_ideal_passives
from klayout_tools.lvs_runset_reference import (
    convert_reference,
    tolerant_spice_reader,
)
from klayout_tools.lvs_source_cards import CATEGORY_REFERENCE_SOURCE_CARD_APPLIED
from test_lvs_runset_source_cards import _assert_conforms_to_shipped_schema

tmp_path = ref.tmp_path
fake_klayout = ref.fake_klayout

RESISTOR = {"model": "rppd", "w": "0.5u", "l": "1.675u", "substrate": "0"}
OPEN = {"drop": "open"}
SHORT = {"drop": "short"}
FORMS = pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
RUNSETS = pytest.mark.parametrize("runset", ["sg13g2.lvs", "sg13cmos5l.lvs"])
_DROPPED = "reference.ideal_passive_dropped"


def _settle(spice, entries, tmp_path, **selectors):
    """``bind_ideal_passives`` on ``spice``; ``entries`` are keyed by circuit
    as the file spells them (``None``: outside every ``.subckt``)."""
    deck = tmp_path / "sg13g2.lvs"
    deck.write_text("# IHP native runset\n")
    request = {
        "layout": {"top": selectors.get("layout_top")},
        "reference": {
            "netlist": "ref.sp",
            "top": selectors.get("ref_top"),
            "ideal_passives": {c or ".TOP": cards for c, cards in entries.items()},
        },
    }
    return bind_ideal_passives(spice, request, "ref.sp", str(deck))


def _refused(spice, entries, tmp_path, **selectors):
    with pytest.raises(LvsError) as info:
        _settle(spice, entries, tmp_path, **selectors)
    return str(info.value)


# --------------------------------------------------------------------------- #
# The join: what the runset reads
# --------------------------------------------------------------------------- #


def test_open_removes_the_card_and_leaves_the_rest_as_written(tmp_path):
    source = (
        ".lib unused\nR7 a b 7\n.endl\n.subckt TOP a b\n* Rs coil out\n"
        "Rs coil out 5 ; series loss\n+ m=1\nX1 a b LEAF\n.ends\n"
    )
    settled = _settle(source, {"TOP": {"Rs": OPEN}}, tmp_path)
    assert settled.text == source.replace("Rs coil out 5 ; series loss\n+ m=1", "\n")
    assert [d["details"] for d in settled.dropped] == [
        {
            "element": "R",
            "instance": "Rs",
            "nodes": ["coil", "out"],
            "circuit": "TOP",
            "line": 6,
            "action": "open",
            "joined": False,
        }
    ]
    assert "the two nets stay distinct" in settled.dropped[0]["description"]


def test_short_joins_the_nets_in_the_owning_circuit_only(tmp_path):
    """Every card of the owning circuit names the surviving node, in any
    case and across a continuation line; a nested circuit's own ``coil``,
    its header and its cards are not touched."""
    source = (
        ".subckt TOP a b\nRs coil OUT 5\nX1 out b LEAF\n+ PARAMS: w=1u\n"
        "M1 coil g 0 b sg13_lv_nmos w=1u l=0.13u\nQ1 c b Coil 0 npn13G2v le=1u\n"
        "D1 out 0 dantenna w=780n l=780n\nR1 coil x 0 rppd w=1u l=1u\n"
        "C1 out coil cap_cmim w=1u l=1u\n.subckt LEAF p q\nR9 coil q 1k\n.ends\n.ends\n"
    )
    settled = _settle(
        source, {"TOP": {"Rs": SHORT}, "LEAF": {"R9": RESISTOR}}, tmp_path
    )
    assert settled.text == (
        source.replace("Rs coil OUT 5\n", "\n")
        .replace("X1 out b LEAF", "X1 coil b LEAF")
        .replace("D1 out 0 dantenna", "D1 coil 0 dantenna")
        .replace("C1 out coil cap_cmim", "C1 coil coil cap_cmim")
        .replace("R9 coil q 1k", "R9 coil q 0 rppd w=0.5u l=1.675u m=1")
    )
    assert settled.dropped[0]["details"]["joined"] is True
    assert (
        "node 'OUT' is rewritten to 'coil' on every other card"
        in (settled.dropped[0]["description"])
    )


def test_only_node_positions_change(tmp_path):
    """Not an instance name, a model, a parameter value or a subcircuit call
    spelled like the net."""
    source = (
        ".subckt TOP\nRs out a 5\nXout b LEAF2\n"
        "R1 a b 0 out w=1u l=1u m=out\nC1 out b cap_cmim w=out l=1u\n.ends\n"
    )
    settled = _settle(source, {"TOP": {"Rs": SHORT}}, tmp_path)
    assert settled.text == source.replace("Rs out a 5\n", "\n").replace(
        "R1 a b 0 out", "R1 out b 0 out"
    )


def test_a_net_outside_every_subckt_is_joined_there_only(tmp_path):
    source = "Rs a b 5\nX1 b c LEAF\n.subckt LEAF p q\nR9 b q 1k\n.ends\n"
    settled = _settle(source, {None: {"Rs": SHORT}, "LEAF": {"R9": RESISTOR}}, tmp_path)
    assert settled.text == (
        "\nX1 a c LEAF\n.subckt LEAF p q\nR9 b q 0 rppd w=0.5u l=1.675u m=1\n.ends\n"
    )
    assert settled.dropped[0]["details"]["circuit"] is None
    assert "the reference's top level" in settled.dropped[0]["description"]


@pytest.mark.parametrize("card", ["Rs x a 5", "Rs a x 5"])
def test_a_port_name_survives_whichever_node_it_is_on(tmp_path, card):
    source = f".subckt TOP a b\n{card}\nX1 x b LEAF\n.ends\n"
    settled = _settle(source, {"TOP": {"Rs": SHORT}}, tmp_path)
    assert settled.text == source.replace(card + "\n", "\n").replace(
        "X1 x b LEAF", "X1 a b LEAF"
    )
    assert settled.dropped[0]["details"]["joined"] is True


def test_joining_two_ports_is_refused(tmp_path):
    error = _refused(
        ".subckt TOP a b\nRs a B 5\n.ends\n", {"TOP": {"Rs": SHORT}}, tmp_path
    )
    assert (
        'line 2, circuit TOP, Rs (R): drop "short" would join the interface nets'
        in error
    )
    assert "'a' and 'B'" in error and 'drop the card with "open"' in error


def test_a_global_survives_and_two_globals_are_refused(tmp_path):
    source = (
        ".global VDD gnd\n.subckt TOP\nRs x VDD 5\n"
        "M1 x g 0 vdd sg13_lv_nmos w=1u l=1u\n.ends\n"
    )
    settled = _settle(source, {"TOP": {"Rs": SHORT}}, tmp_path)
    assert settled.text == source.replace("Rs x VDD 5\n", "\n").replace(
        "M1 x g 0 vdd", "M1 VDD g 0 vdd"
    )
    error = _refused(
        ".global VDD gnd\n.subckt TOP\nRs VDD GND 5\n.ends\n",
        {"TOP": {"Rs": SHORT}},
        tmp_path,
    )
    assert "'VDD' and 'GND'" in error


@pytest.mark.parametrize(
    ("card", "outcome"),
    [
        ("Rs a nowhere 5", "node 'nowhere' has no other connection in that circuit"),
        ("Rs a A 5", "the two nodes are already one net"),
    ],
)
def test_an_unvisited_net_and_one_net_twice_join_nothing(tmp_path, card, outcome):
    settled = _settle(
        f".subckt TOP a\n{card}\n.ends\n", {"TOP": {"Rs": SHORT}}, tmp_path
    )
    assert settled.dropped[0]["details"]["joined"] is False
    assert outcome in settled.dropped[0]["description"]


def test_drops_apply_in_file_order_and_disclose_the_file_spelling(tmp_path):
    """A later card is read as an earlier join left it -- ``R2 b c`` becomes
    ``R2 a c`` -- while its disclosure names the nodes as the file spells
    them; a chain onto a second port is refused like a direct one."""
    source = (
        ".subckt TOP\nR1 a b 1\nR2 b c 2\nR3 a c 3\nM4 a c 0 0 nmos w=1u l=1u\n.ends\n"
    )
    settled = _settle(source, {"TOP": {"R1": SHORT, "R2": SHORT, "R3": OPEN}}, tmp_path)
    assert settled.text == source.replace(
        "R1 a b 1\nR2 b c 2\nR3 a c 3\n", "\n\n\n"
    ).replace("M4 a c 0 0 nmos", "M4 a a 0 0 nmos")
    assert [d["details"]["nodes"] for d in settled.dropped] == [
        ["a", "b"],
        ["b", "c"],
        ["a", "c"],
    ]
    assert "node 'c' is rewritten to 'a'" in settled.dropped[1]["description"]
    error = _refused(
        ".subckt TOP a c\nR1 a b 1\nR2 b c 2\n.ends\n",
        {"TOP": {"R1": SHORT, "R2": SHORT}},
        tmp_path,
    )
    assert 'line 3, circuit TOP, R2 (R): drop "short" would join' in error


def test_the_xschem_wrapper_port_counts_exactly_when_it_is_promoted(tmp_path):
    """Top handling promotes the commented ``**.subckt`` wrapper for some
    selectors; its port then survives a top-level drop like any port."""
    source = "**.subckt TB vdd\n*+ gnd\nRs x vdd 5\nX1 x gnd LEAF\n**.ends\n"
    assert _settle(source, {None: {"Rs": SHORT}}, tmp_path).text == source.replace(
        "X1 x gnd LEAF", "X1 vdd gnd LEAF"
    ).replace("Rs x vdd 5\n", "\n")
    # Not promoted for a selector naming another circuit: no interface net.
    assert _settle(
        source, {None: {"Rs": SHORT}}, tmp_path, ref_top="LEAF"
    ).text == source.replace("Rs x vdd 5\n", "\n")
    error = _refused(
        "**.subckt TB vdd\n*+ gnd\nRs vdd gnd 5\n**.ends\n",
        {None: {"Rs": SHORT}},
        tmp_path,
    )
    assert "'vdd' and 'gnd'" in error


def test_net_ties_apply_to_the_text_a_drop_left(tmp_path):
    """Staging order: ``source_cards``, the bindings and drops, then the net
    ties -- which see the surviving node names, not the dropped card."""
    source = ".subckt TOP\nRs a x 1k\nX1 x y LEAF\nX2 y z LEAF\n.ends\n"
    request = ref._sg13g2_request(
        tmp_path, source, ideal_passives={"top": {"Rs": SHORT}}
    )
    request["hints"] = {"short_nets": {"nets": [["z", "y"]]}}
    staged = Path(
        convert_reference(
            request["reference"]["netlist"],
            request,
            str(tmp_path),
            request["deck_file"],
        )
    ).read_text()
    assert "X1 a z LEAF" in staged and "X2 z z LEAF" in staged
    assert "1k" not in staged and "x" not in staged


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"drop": "tie"}, 'drop must be "open" or "short"'),
        ({"drop": True}, 'drop must be "open" or "short"'),
        ({"drop": "short", "model": "rppd"}, "a drop takes no other field: model"),
        ({"drop": "short", "substrate": "0"}, "a drop takes no other field: substrate"),
        ({"DROP": "short"}, "missing native PDK model"),
        ("rppd", "expected a binding object"),
    ],
)
def test_a_malformed_entry_names_the_card(tmp_path, entry, message):
    error = _refused(".subckt TOP\nRs a b 5\n.ends\n", {"TOP": {"Rs": entry}}, tmp_path)
    assert f"line 2, circuit TOP, Rs (R): {message}" in error


@pytest.mark.parametrize(
    "card", ["Rs a b 0 rppd w=1u l=1u", "Rs a b cap_cmim", "Rs a b rhigh"]
)
def test_a_modeled_card_cannot_be_dropped(tmp_path, card):
    error = _refused(f".subckt TOP\n{card}\n.ends\n", {"TOP": {"Rs": OPEN}}, tmp_path)
    assert (
        "line 2, circuit TOP, Rs (R): binding requires a two-node value-only card"
        in error
    )


def test_a_binding_competing_with_device_map_is_refused(tmp_path):
    deck = tmp_path / "sg13g2.lvs"
    deck.write_text(ip.INDUCTOR_DECK)
    for card, binding in (("R1 a b 1k", RESISTOR), ("L1 a b 1n", ip.COIL)):
        request = {
            "layout": {},
            "reference": {
                "ideal_passives": {".TOP": {card.split()[0]: binding}},
                "device_map": {binding["model"]: "nfet"},
            },
        }
        with pytest.raises(LvsError, match="also has a reference.device_map override"):
            bind_ideal_passives(card, request, "ref.sp", str(deck))


@pytest.mark.parametrize("entries", [{"": {"Rs": OPEN}}, {"TOP": {}}, {"TOP": []}])
def test_an_entry_map_that_is_not_circuit_to_instances_is_refused(tmp_path, entries):
    with pytest.raises(LvsError, match="must map instances to bindings"):
        bind_ideal_passives(
            "",
            {"layout": {}, "reference": {"ideal_passives": entries}},
            "ref.sp",
            str(tmp_path / "sg13g2.lvs"),
        )


def test_an_unmatched_drop_and_a_foreign_runset_are_refused(tmp_path):
    error = _refused(".subckt TOP\nRs a b 5\n.ends\n", {"top": {"R9": OPEN}}, tmp_path)
    assert "line 2, circuit TOP, Rs (R): missing PDK model" in error
    assert "no value-only passive for binding TOP.R9" in error
    with pytest.raises(
        LvsError, match="requires the sg13g2.lvs or sg13cmos5l.lvs runset"
    ):
        bind_ideal_passives(
            ".subckt TOP\nRs a b 5\n.ends\n",
            {"layout": {}, "reference": {"ideal_passives": {".TOP": {"Rs": OPEN}}}},
            "ref.sp",
            str(tmp_path / "other.lvs"),
        )


def test_cli_refuses_a_bad_drop_before_the_launch(tmp_path, fake_klayout, capsys):
    request = ref._mim_request(
        tmp_path, ideal_passives={"top": {"Rs": {"drop": "tie"}}}
    )
    (tmp_path / "ref.sp").write_text(".subckt TOP a b\nRs a b 5\n.ends\n")
    request["deck_file"] = str(tmp_path / "sg13g2.lvs")
    (tmp_path / "sg13g2.lvs").write_text("# IHP native runset\n")
    assert main(["lvs", "--format", "json", json.dumps(request)]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    message = json.loads(streams.err)["error"]["message"]
    assert message.startswith("sg13g2.lvs reference ")
    assert 'line 2, circuit TOP, Rs (R): drop must be "open" or "short"' in message
    assert "cmd" not in fake_klayout


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #


@RUNSETS
@FORMS
def test_dropped_cards_are_disclosed_and_replayed(tmp_path, fake_klayout, form, runset):
    """Both card-removal policies disclose warnings and replay a match."""
    source = (
        ".subckt TOP\nM1 c b a d NMOS L=0.2u W=0.4u\nRs a x 1k\nCp x d 1p\n"
        "Vbias b d DC 1\n.ends\n"
    )
    policy = {"top": {"Rs": SHORT, "Cp": OPEN}}
    fake_klayout["netlist_options"]["reference_reader"] = tolerant_spice_reader()
    request = ref._mim_request(tmp_path, form="subckt-call", ideal_passives=policy)
    (tmp_path / "ref.sp").write_text(source)
    request["deck_file"] = str(tmp_path / runset)
    (tmp_path / runset).write_text("# IHP native runset\n")
    request["reference"].update(form=form, source_cards={"v": "open"})
    if form == "subckt-call":
        request["reference"]["deck"] = runset.removesuffix(".lvs")
    report, seen = ref._capture_reference(request)

    assert "Rs a x 1k" not in seen["text"] and "Cp x d 1p" not in seen["text"]
    assert "Vbias" not in seen["text"]
    assert "M1 c b a d NMOS L=0.2u W=0.4u" in seen["text"]
    found = [m for m in report["mismatches"] if m["category"] == _DROPPED]
    assert [m["details"] for m in found] == [
        {
            "element": "R",
            "instance": "Rs",
            "nodes": ["a", "x"],
            "circuit": "TOP",
            "line": 3,
            "action": "short",
            "joined": True,
        },
        {
            "element": "C",
            "instance": "Cp",
            "nodes": ["x", "d"],
            "circuit": "TOP",
            "line": 4,
            "action": "open",
            "joined": False,
        },
    ]
    assert all(m["severity"] == "warning" and m["side"] == "reference" for m in found)
    assert report["status"] == "match", report["mismatches"]
    assert report["mismatch_count"] == 3 and report["error_count"] == 0
    assert report["category_counts"] == {
        CATEGORY_REFERENCE_SOURCE_CARD_APPLIED: 1,
        _DROPPED: 2,
    }
    assert report["reference_conversion"]["ideal_passives"] == policy
    assert report["reference_conversion"]["source_cards"] == {"V": "open"}
    assert Path(report["reference"]).read_text() == source
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256(source.encode()).hexdigest()
    )
    _assert_conforms_to_shipped_schema(report)

    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = rerun_lvs_report(str(committed))
    assert replay["status"] == "match", replay.get("drift")
    assert replay["fresh"]["mismatches"] == report["mismatches"]


# --------------------------------------------------------------------------- #
# The pinned runsets (skipped without the standalone klayout and the installs)
# --------------------------------------------------------------------------- #

_LIVE = pytest.mark.skipif(shutil.which("klayout") is None, reason="klayout absent")
_NATIVE_L = re.compile(
    r"^(L\S+)\s+(\S+)\s+(\S+)\s+(?:(\S+)\s+)?(\S+)\s+(inductor3?)\s+"
    r"w=(\S+)\s+s=(\S+)\s+d=(\S+)\s+nr_r=(\S+)\s*$"
)


def _as_ideal(cdl):
    """Every native inductor card of the control as a schematic flow writes
    it: an ideal ``L`` in series with a loss resistor that has no layout
    counterpart; and the entries that bind each ``L`` and drop each resistor."""
    lines, entries = [], {}
    for line in cdl.splitlines():
        card = _NATIVE_L.match(line)
        if card is None:
            lines.append(line)
            continue
        name, first, last, tap, sub, model, w, s, d, nr_r = card.groups()
        loss = f"x{name.lower()}"
        lines += [f"{name} {first} {loss} 1n", f"Rs{name[1:]} {loss} {last} 1"]
        entries[name] = {
            "model": model,
            "substrate": sub,
            "w": w,
            "s": s,
            "d": d,
            "nr_r": nr_r,
            **({"tap": tap} if tap else {}),
        }
        entries[f"Rs{name[1:]}"] = SHORT
    return "\n".join(lines) + "\n", entries


@_LIVE
@pytest.mark.parametrize("variant", ["ihp-sg13g2", "ihp-sg13cmos5l"])
@pytest.mark.parametrize("name", ["inductor", "inductor3"])
def test_pinned_runsets_pair_a_bound_inductor_behind_a_dropped_loss_resistor(
    tmp_path, variant, name
):
    """Issue #11087's live check: on the PDK's own ``ind_devices`` layouts an
    ideal ``L`` plus a dropped series resistor compares with the same device
    tallies and findings as the native cards, on both pinned runsets."""
    runset = live._pinned_runset(variant)
    gds, cdl = live._control(runset, tmp_path, "ind_devices", name)
    spice, entries = _as_ideal(cdl)
    inductors = [key for key in entries if not key.startswith("Rs")]
    native = live._lvs(runset, tmp_path, gds, cdl)
    report = live._lvs(runset, tmp_path, gds, spice, ideal_passives={"top": entries})

    assert report["status"] == native["status"]
    assert report["counts"] == native["counts"]
    assert report["device_census"] == native["device_census"]
    assert report["category_counts"] == {
        **native["category_counts"],
        _DROPPED: len(inductors),
    }
    assert not live._unresolved(report)
    assert report["reference_conversion"]["ideal_passives"] == {"top": entries}
