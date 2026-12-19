"""Opt-in name-binding overlay for `klayout-runset` abstract cells (#8560).

Shares the equal-load die fixture of `test_lvs_runset_abstract`: a GF180 IO
pad abstracted to one NMOS anchor per CDL port, under independent die-side
loads, compared either by a synthetic deck whose tail is the stock compare
sequence or by the installed GF180 runset with the real IO library.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import lvs
from klayout_tools.lvs import LvsError, run_lvs
from test_lvs_runset_abstract import CELL, PINS, _request

OPTION = "abstract_cell_name_binding"

#: ``[(case, stock, overlay)]``: the Phase 0 controls with equal loads. The
#: stock compare cannot tell the labelled equivalent-net swap from the intact
#: die; the overlay binds the labels and does.
CONTROLS = [
    ("intact", "match", "match"),
    ("swap", "match", "mismatch"),
    ("open", "mismatch", "mismatch"),
]

STOCK_VERIFICATION = {
    "interiors_verified": False,
    "equivalent_parent_net_swaps_detected": False,
}
OVERLAY_VERIFICATION = {
    **STOCK_VERIFICATION,
    "labelled_parent_net_swaps_detected": True,
    "unlabelled_equivalent_net_swaps_detected": False,
}


def _bound(report):
    return report["provenance"]["runset"]["abstract_cell_name_binding"]


def _expected_binding(case):
    """The five `N0_*` labels of the single pad, minus the open control's
    cut wire: the pad side of that wire carries no label, so `N0_VDD` is
    no longer connected to a selected port."""
    return {
        "bound_parent_nets": [
            {"circuit": "DIE", "net": f"N0_{pin}"}
            for pin in PINS
            if not (case == "open" and pin == "VDD")
        ],
        "unbound_parent_nets": [],
    }


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _mkdirs(tmp_path, *names):
    for name in names:
        (tmp_path / name).mkdir()


@pytest.mark.parametrize(("case", "stock", "overlay"), CONTROLS)
def test_name_binding_overlay(tmp_path, case, stock, overlay):
    """#8560: with the opt-in, the labelled equivalent-net swap fails and the
    intact and open controls keep their verdicts. The stock report is
    unchanged, both modes hash the same, untouched runset, and both modes'
    new blocks conform to the shipped schema."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    _mkdirs(tmp_path, "stock", "overlay")
    plain = run_lvs(json.dumps(_request(tmp_path / "stock", case, equal=True)))
    bound = run_lvs(
        json.dumps(_request(tmp_path / "overlay", case, equal=True, binding=True))
    )
    assert (plain["status"], bound["status"]) == (stock, overlay)
    assert plain["options"] == {}
    assert plain["abstract_cell_verification"] == STOCK_VERIFICATION
    plain_runset = plain["provenance"]["runset"]
    assert plain_runset["comparison_mode"] == "foundry_runset"
    assert "abstract_cell_name_binding" not in plain_runset
    assert bound["options"] == {"abstract_cell_name_binding": True}
    assert bound["abstract_cell_verification"] == OVERLAY_VERIFICATION
    runset = bound["provenance"]["runset"]
    assert runset["comparison_mode"] == "foundry_runset_plus_overlay"
    assert _bound(bound) == _expected_binding(case)
    decks = [tmp_path / sub / "gf180mcu.lvs" for sub in ("stock", "overlay")]
    digest = f"sha256:{_sha256(decks[0])}"
    assert _sha256(decks[1]) == _sha256(decks[0])
    assert plain_runset["content_hash"] == runset["content_hash"] == digest
    import jsonschema

    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "docs"
            / "schemas"
            / "lvs-response.schema.json"
        ).read_text()
    )
    for block, definition in (
        (plain["abstract_cell_verification"], "abstract_cell_verification"),
        (bound["abstract_cell_verification"], "abstract_cell_verification"),
        (plain_runset, "runset_provenance"),
        (runset, "runset_provenance"),
    ):
        jsonschema.validate(
            block, {"$ref": f"#/$defs/{definition}", "$defs": schema["$defs"]}
        )


@pytest.mark.parametrize(("case", "stock", "overlay"), CONTROLS)
def test_name_binding_overlay_stock_foundry_pad(tmp_path, case, stock, overlay):
    """#8560: the same controls on the pinned GF180 deck with the real IO
    library. Both evidence modes identify the installed deck by hash, and the
    wrapper leaves the deck and every rule file it includes byte-identical."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    _mkdirs(tmp_path, "stock", "overlay")
    plain_request = _request(tmp_path / "stock", case, equal=True, foundry=True)
    deck = Path(plain_request["deck_file"])
    files = [deck, *sorted((deck.parent / "rule_decks").glob("*.lvs"))]
    before = {path: _sha256(path) for path in files}
    plain = run_lvs(json.dumps(plain_request))
    bound_request = _request(
        tmp_path / "overlay", case, equal=True, foundry=True, binding=True
    )
    assert Path(bound_request["deck_file"]) == deck
    bound = run_lvs(json.dumps(bound_request))
    assert {path: _sha256(path) for path in files} == before
    assert (plain["status"], bound["status"]) == (stock, overlay)
    for report in (plain, bound):
        assert report["provenance"]["runset"]["content_hash"] == (
            f"sha256:{before[deck]}"
        )
        assert report["provenance"]["deck"]["content_hash"] == f"sha256:{before[deck]}"
    assert _bound(bound) == _expected_binding(case)


def test_name_binding_binds_only_selected_labelled_parent_nets(tmp_path):
    """#8560: repeated and transformed instances each contribute their own
    parent labels, which need not match the child ports. An unrelated named
    net and the substrate are never bound. The same equal-load swap with its
    two nets left unlabelled still matches: that is the overlay's blind spot,
    and the report says so. With no label at all, nothing is bound."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    _mkdirs(tmp_path, "multi", "unlabelled", "bare")
    report = run_lvs(
        json.dumps(
            _request(
                tmp_path / "multi",
                "intact",
                equal=True,
                binding=True,
                multi=True,
                unrelated=True,
            )
        )
    )
    assert report["status"] == "match"
    assert _bound(report) == {
        "bound_parent_nets": [
            {"circuit": "DIE", "net": f"N{j}_{pin}"} for j in range(3) for pin in PINS
        ],
        "unbound_parent_nets": [],
    }
    report = run_lvs(
        json.dumps(
            _request(
                tmp_path / "unlabelled",
                "swap",
                equal=True,
                binding=True,
                unlabelled=(3, 4),
            )
        )
    )
    assert report["status"] == "match"
    assert [row["net"] for row in _bound(report)["bound_parent_nets"]] == [
        "N0_ASIG5V",
        "N0_DVDD",
        "N0_DVSS",
    ]
    assert report["abstract_cell_verification"] == OVERLAY_VERIFICATION
    report = run_lvs(
        json.dumps(
            _request(
                tmp_path / "bare",
                "swap",
                equal=True,
                binding=True,
                unlabelled=range(len(PINS)),
            )
        )
    )
    assert report["status"] == "match"
    assert _bound(report) == {"bound_parent_nets": [], "unbound_parent_nets": []}
    assert report["abstract_cell_verification"] == {
        **STOCK_VERIFICATION,
        "labelled_parent_net_swaps_detected": False,
        "unlabelled_equivalent_net_swaps_detected": False,
    }


@pytest.mark.parametrize("omitted", [3, 4])
def test_one_bound_label_detects_the_equivalent_net_swap(tmp_path, omitted):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    request = _request(
        tmp_path, "swap", equal=True, binding=True, unlabelled=(omitted,)
    )

    report = run_lvs(json.dumps(request))

    assert report["status"] == "mismatch"
    assert len(_bound(report)["bound_parent_nets"]) == 4
    assert _bound(report)["unbound_parent_nets"] == []


@pytest.mark.parametrize(
    ("case", "expected"), [("intact", "match"), ("swap", "mismatch")]
)
def test_literal_bus_labels_bind_across_layout_and_cdl_case(tmp_path, case, expected):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    request = _request(tmp_path, case, equal=True, binding=True)
    names = {"N0_VDD": "PAD[0]", "N0_VSS": "PAD[1]"}
    layout = kdb.Layout()
    layout.read(request["layout"]["file"])
    top = layout.top_cell()
    top.name = request["layout"]["top"] = "die"
    for layer in layout.layer_indexes():
        for shape in top.shapes(layer).each(kdb.Shapes.STexts):
            if shape.text_string in names:
                shape.text_string = names[shape.text_string].lower()
    layout.write(request["layout"]["file"])
    reference = Path(request["reference"]["netlist"])
    cdl = reference.read_text()
    for original, indexed in names.items():
        cdl = cdl.replace(original, indexed)
    reference.write_text(cdl)

    report = run_lvs(json.dumps(request))

    assert report["status"] == expected
    assert _bound(report)["unbound_parent_nets"] == []
    bound = [
        (row["circuit"], row["net"]) for row in _bound(report)["bound_parent_nets"]
    ]
    assert ("die", "pad[0]") in bound
    assert ("die", "pad[1]") in bound


def test_name_binding_reports_a_parent_net_the_reference_does_not_name(tmp_path):
    """#8560: the runset silently ignores a `same_nets!` it cannot resolve.
    A layout label with no same-named reference net becomes an error finding
    instead, and the record names it."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    request = _request(tmp_path, "intact", equal=True, binding=True)
    path = Path(request["reference"]["netlist"])
    path.write_text(path.read_text().replace("N0_DVSS", "N0_DVSSX"))
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch"
    binding = _bound(report)
    assert binding["unbound_parent_nets"] == [
        {"circuit": "DIE", "net": "N0_DVSS", "reason": "net"}
    ]
    assert len(binding["bound_parent_nets"]) == 4
    (finding,) = [
        m
        for m in report["mismatches"]
        if m["category"] == "abstract_cell.parent_net_unbound"
    ]
    assert finding["severity"] == "error"
    assert finding["side"] == "reference"
    assert finding["details"] == {"circuit": "DIE", "net": "N0_DVSS"}
    assert "DIE.N0_DVSS" in finding["description"]


@pytest.mark.parametrize("binding", [False, True], ids=["stock", "overlay"])
def test_name_binding_replays_through_rerun(tmp_path, binding):
    """#8560: `--check` verifies either mode's committed report, and
    `--check --rerun` rebuilds it from the report's own `options` echo, with
    no drift on the new fields. A `.git` marker makes `tmp_path` the repo
    root, so the echoed `{path, scope}` inputs resolve from the committed
    report's own location."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    (tmp_path / ".git").mkdir()
    request = _request(tmp_path, "swap", equal=True)
    request["options"] = {OPTION: binding}
    report = run_lvs(json.dumps(request))
    assert report["status"] == ("mismatch" if binding else "match")
    assert report["options"] == {OPTION: binding}
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    checked = lvs.check_lvs_report(str(path))
    assert checked["status"] == "match", [
        check for check in checked["checks"] if not check["match"]
    ]
    reconstructed = lvs._reconstruct_runset_request(report)
    assert reconstructed["options"] == {OPTION: binding}
    assert reconstructed["layout"]["abstract_cells"] == [CELL]
    result = lvs.rerun_lvs_report(str(path))
    assert result["drift"] == []
    assert result["fresh"]["provenance"]["runset"] == report["provenance"]["runset"]


def test_legacy_stock_replay_and_mode_change(tmp_path):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    (tmp_path / ".git").mkdir()
    report = run_lvs(json.dumps(_request(tmp_path, "intact", equal=True)))
    assert report["provenance"]["runset"].pop("comparison_mode") == "foundry_runset"
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(report))
    stock = lvs.rerun_lvs_report(str(path))
    assert stock["drift"] == []
    assert stock["fresh"]["provenance"]["runset"]["comparison_mode"] == "foundry_runset"

    report["options"][OPTION] = True
    path.write_text(json.dumps(report))
    overlay = lvs.rerun_lvs_report(str(path))
    mode = next(
        d for d in overlay["drift"] if d["field"] == "provenance.runset.comparison_mode"
    )
    assert mode["fresh"] == "foundry_runset_plus_overlay"


def test_name_binding_opens_unicode_foundry_deck(tmp_path):
    request = _request(tmp_path, "intact", equal=True, foundry=True)
    deck = Path(request["deck_file"])
    link = tmp_path / "café foundry"
    link.symlink_to(deck.parent, target_is_directory=True)
    request["deck_file"] = str(link / deck.name)
    stock = run_lvs(json.dumps(request))
    request["options"] = {OPTION: True}
    overlay = run_lvs(json.dumps(request))
    assert (stock["status"], overlay["status"]) == ("match", "match")
    assert (
        overlay["provenance"]["runset"]["content_hash"]
        == (stock["provenance"]["runset"]["content_hash"])
    )


def test_name_binding_request_is_validated(tmp_path):
    """#8560: the opt-in must be `true` or `false`, never coerced, and it
    binds the labelled parent nets of abstracted cells, so without
    `layout.abstract_cells` there is nothing for it to do."""
    from klayout_tools.lvs_runset_name_binding import name_binding_script

    deck = str(tmp_path / "gf180mcu.lvs")
    assert name_binding_script(str(tmp_path), deck, {}, {}) == deck
    assert name_binding_script(str(tmp_path), deck, {}, {OPTION: False}) == deck
    echo = {"abstract_cells": ["unknown*"], "abstracted_cells": []}
    assert name_binding_script(str(tmp_path), deck, echo, {OPTION: True}) == deck
    with pytest.raises(LvsError, match="requires layout.abstract_cells"):
        name_binding_script(str(tmp_path), deck, {}, {OPTION: True})
    request = _request(tmp_path, binding=True)
    del request["layout"]["abstract_cells"]
    request["options"]["klayout_binary"] = str(tmp_path / "missing-klayout")
    with pytest.raises(LvsError, match="requires layout.abstract_cells"):
        run_lvs(json.dumps(request))
    for value in ("yes", 1, None, [True]):
        with pytest.raises(LvsError, match="must be true or false"):
            name_binding_script(str(tmp_path), deck, echo, {OPTION: value})
        request = _request(tmp_path)
        request["options"] = {OPTION: value}
        with pytest.raises(LvsError, match="must be true or false"):
            run_lvs(json.dumps(request))


def test_name_binding_glob_matching_no_instance_keeps_stock_path(tmp_path):
    """#8560: with the opt-in on but nothing abstracted, the deck itself runs
    and the report keeps the stock shape."""
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    request = _request(tmp_path)
    request["layout"]["abstract_cells"] = ["unknown*"]
    request["options"] = {OPTION: True}
    report = run_lvs(json.dumps(request))
    assert report["options"] == {OPTION: True}
    assert report["abstract_cells"] == ["unknown*"]
    assert report["abstracted_cells"] == []
    assert report["provenance"]["runset"]["comparison_mode"] == "foundry_runset"
    assert "abstract_cell_name_binding" not in report["provenance"]["runset"]
    assert "abstract_cell_verification" not in report


def test_name_binding_wrapper_includes_the_runset_unmodified(tmp_path):
    """#8560: the wrapper is a pure include-and-extend. It carries the
    selected cell types and their CDL ports as data, without the substrate
    port, and includes the foundry deck by absolute path. A name with
    Ruby-significant characters reaches it intact, and an overlay that left
    no record is an error rather than a silent "nothing bound"."""
    from klayout_tools.lvs_runset_name_binding import (
        NAME_BINDING_INPUT,
        NAME_BINDING_RECORD,
        name_binding_script,
        read_name_binding,
    )

    deck = tmp_path / "pdk dir" / "gf180mcu.lvs"
    deck.parent.mkdir()
    deck.write_text("compare\n")
    echo = {
        "abstract_cells": [CELL],
        "abstracted_cells": [{"cell": CELL, "ports": [*PINS, "SUB"]}],
    }
    script = name_binding_script(str(tmp_path), str(deck), echo, {OPTION: True})
    assert script == str(tmp_path / "abstract_name_binding.lvs")
    text = Path(script).read_text()
    assert text.startswith('require "json"\n\ndef compare(*args)\n')
    assert (
        text.rstrip("\n").splitlines()[-1]
        == f"# %include {json.dumps(str(deck.resolve()))}"
    )
    selected = tmp_path / NAME_BINDING_INPUT
    assert json.loads(selected.read_text()) == {CELL.upper(): list(PINS)}
    assert json.dumps(NAME_BINDING_RECORD) in text
    assert read_name_binding(str(deck), str(deck)) is None
    with pytest.raises(LvsError, match="no usable record"):
        read_name_binding(script, "other.lvs")
    port = r"""a'b"c\d#@pad"""
    echo["abstracted_cells"][0]["ports"] = [port, "SUB"]
    assert name_binding_script(str(tmp_path), str(deck), echo, {OPTION: True}) == script
    assert Path(script).read_text() == text
    assert json.loads(selected.read_text()) == {CELL.upper(): [port.upper()]}
    (tmp_path / NAME_BINDING_RECORD).write_text(
        json.dumps(
            {
                "bound": [["DIE", "N0_VSS"], ["DIE", "N0_VDD"]],
                "unbound": [["DIE", "N0_X", "circuit"], ["DIE", "N0_A", "net"]],
            }
        )
    )
    assert read_name_binding(script, str(deck)) == {
        "bound": [
            {"circuit": "DIE", "net": "N0_VDD"},
            {"circuit": "DIE", "net": "N0_VSS"},
        ],
        "unbound": [
            {"circuit": "DIE", "net": "N0_A", "reason": "net"},
            {"circuit": "DIE", "net": "N0_X", "reason": "circuit"},
        ],
    }


def test_unbound_parent_net_findings_from_overlay_record(tmp_path):
    from klayout_tools.lvs_runset_name_binding import (
        NAME_BINDING_RECORD,
        name_binding_findings,
        read_name_binding,
    )

    (tmp_path / NAME_BINDING_RECORD).write_text(
        json.dumps(
            {
                "bound": [["DIE", "VDD"]],
                "unbound": [
                    ["DIE", "PAD", "ambiguous_layout_net"],
                    ["DIE", "CLK", "net"],
                    ["BLOCK", "CLK", "circuit"],
                ],
            }
        )
    )
    record = read_name_binding(str(tmp_path / "overlay.lvs"), "foundry.lvs")
    expected = {
        ("DIE", "PAD"): (
            "layout",
            "multiple disconnected layout nets carry this label",
        ),
        ("DIE", "CLK"): (
            "reference",
            "the reference circuit 'DIE' has no net of that name",
        ),
        ("BLOCK", "CLK"): ("reference", "the reference circuit 'BLOCK' is absent"),
    }
    for finding in name_binding_findings(record):
        circuit = finding["details"]["circuit"]
        net = finding["details"]["net"]
        side, explanation = expected.pop((circuit, net))
        assert finding["category"] == "abstract_cell.parent_net_unbound"
        assert finding["severity"] == "error"
        assert finding["side"] == side
        assert f"{circuit}.{net}: {explanation}" in finding["description"]
    assert not expected
