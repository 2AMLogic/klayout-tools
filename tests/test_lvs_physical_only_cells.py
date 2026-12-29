"""Issue #11570: a ``gate-level-verilog`` reference on a FinFET deck that
instantiates physical-only cells (filler, tap) the library CDL does not
describe.

The routed Verilog and the vendor CDL are never edited: each master verified
to have no pins and no devices is declared as an explicitly empty ``.SUBCKT``
block in a supplemental ``reference.pin_order_files`` entry, and the compare
runs on the netlist the flow wrote. The synthetic ASAP7 fixture follows
``tests/test_asap7_finfet.py``'s gate-level tests, adding two device-free
masters to the GDS and connectionless instances of them to the Verilog.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_asap7_finfet import M1, M1_PIN, _draw_device, _write

#: The synthetic device-free masters a routed stream places beside the logic.
FILLER, TAP = "FILLER_ASAP7_75t_R", "TAPCELL_ASAP7_75t_R"
_PHYSICAL_ONLY_CELLS = (FILLER, TAP)

_LOGICAL_CDL = ".SUBCKT MYN G D S\nM0 D G S S nmos_rvt w=81n l=20n nfin={n}\n.ENDS\n"

#: The routed netlist as the flow wrote it: the modelled cell with named
#: connections, then one connectionless instance per placed physical master.
_CONNECTIONLESS = (f"{FILLER} fill0 ();", f"{TAP} tap0 ();")

_OPTIONS = {
    "flatten_layout": True,
    "supply_nets": ["S"],
    "finfet_bulk": {"nmos": "S"},
}

#: The recipe's whole disclosure: the bulk tie, the reference flatten and the
#: top-level pin anchoring -- no error, no finding about the empty masters.
_RECIPE_CATEGORY_COUNTS = {
    "device.finfet_bulk_tied": 1,
    "topology.flattened": 1,
    "topology.top_level_pins_anchored": 1,
}


@pytest.fixture(autouse=True)
def _static_build_identity(monkeypatch):
    """`klt lvs` provenance probes git; that is irrelevant to every assertion
    here."""
    from klayout_tools import build_identity

    monkeypatch.setattr(
        build_identity,
        "_checkout_identity",
        lambda *a, **k: {
            "git_commit": None,
            "git_tag": None,
            "dirty": None,
            "is_release": False,
        },
    )


def _verilog(*physical_instances: str) -> str:
    return (
        "module TOP (S, G, D);\n input S, G; output D;\n"
        " MYN u0 (.G(G), .D(D), .S(S));\n"
        + "".join(f" {line}\n" for line in physical_instances)
        + "endmodule\n"
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _layout(
    tmp_path: Path,
    *,
    placed: bool = True,
    filler_holds_device: bool = False,
    rail_text: bool = False,
    instances: int = 1,
) -> str:
    """The synthetic nFET beside both placed physical masters, or with none
    placed. With ``filler_holds_device`` the filler is a master that *does*
    draw a device: a copy of the nFET's own shapes. With ``rail_text`` each
    master also draws an M1 rail labelled ``VSS``, as the library cells do,
    so the extraction keeps a circuit for it that nothing instantiates.
    ``instances`` places each master that many times."""
    layout = _draw_device(polarity="n", fins=3)
    top = layout.top_cell()
    for index, name in enumerate(_PHYSICAL_ONLY_CELLS if placed else ()):
        cell = layout.create_cell(name)
        if name == FILLER and filler_holds_device:
            for layer in layout.layer_indexes():
                cell.shapes(layer).insert(top.shapes(layer))
        else:
            cell.shapes(layout.layer(100, 0)).insert(kdb.Box(0, 0, 648, 2720))
        if rail_text:
            cell.shapes(layout.layer(*M1)).insert(kdb.Box(0, 2000, 648, 2070))
            cell.shapes(layout.layer(*M1_PIN)).insert(
                kdb.Text("VSS", kdb.Trans(100, 2035))
            )
        for copy in range(instances):
            top.insert(
                kdb.CellInstArray(
                    cell.cell_index(),
                    kdb.Trans(3000 + 1000 * index, 4000 * copy),
                )
            )
    return _write(layout, tmp_path)


def _request(
    tmp_path: Path,
    verilog: str,
    *,
    declared: tuple[str, ...],
    cdl_fins: int = 3,
    library_extra: str = "",
    placed: bool = True,
    filler_holds_device: bool = False,
    flatten: bool = True,
    rail_text: bool = False,
    instances: int = 1,
) -> str:
    """A request against the synthetic nFET beside both placed physical
    masters. ``declared`` names the masters the supplemental
    ``reference.pin_order_files`` entry declares as explicitly empty; an
    empty tuple supplies no supplemental entry, as a caller hitting the
    refusal would."""
    library = tmp_path / "lib.cdl"
    library.write_text(_LOGICAL_CDL.format(n=cdl_fins) + library_extra)
    pin_order_files = [str(library)]
    if declared:
        empty_bodies = tmp_path / "physical_only.cdl"
        empty_bodies.write_text("".join(f".SUBCKT {c}\n.ENDS\n" for c in declared))
        pin_order_files.append(str(empty_bodies))
    reference = tmp_path / "ref.v"
    reference.write_text(verilog)
    return json.dumps(
        {
            "layout": {
                "file": _layout(
                    tmp_path,
                    placed=placed,
                    filler_holds_device=filler_holds_device,
                    rail_text=rail_text,
                    instances=instances,
                ),
                "deck": "asap7",
                "top": "TOP",
            },
            "reference": {
                "netlist": str(reference),
                "top": "TOP",
                "form": "gate-level-verilog",
                "pin_order_files": pin_order_files,
            },
            "options": {**_OPTIONS, "flatten_layout": flatten},
        }
    )


@pytest.mark.parametrize(
    "physical, first_undeclared",
    [
        ((_CONNECTIONLESS[0],), FILLER),
        ((_CONNECTIONLESS[1],), TAP),
        (_CONNECTIONLESS, FILLER),
    ],
    ids=["filler", "tap", "both"],
)
def test_undeclared_physical_only_cell_is_refused_naming_the_declaration(
    tmp_path, physical, first_undeclared
):
    """Without the declaration the conversion refuses before any compare, for
    the filler alone, the tap alone, or both: the diagnostic names the master
    no pin-order source declares and the explicit empty-body block that
    resolves it -- never the declared-cell wording."""
    with pytest.raises(LvsError) as excinfo:
        run_lvs(_request(tmp_path, _verilog(*physical), declared=()))
    message = str(excinfo.value)
    assert (
        f"library cell '{first_undeclared}' is instantiated only with empty "
        "connection lists and no pin-order source declares it"
    ) in message
    assert (
        f"'.SUBCKT {first_undeclared}' / '.ENDS {first_undeclared}' block in a "
        "'reference.pin_order_files' entry"
    ) in message
    assert "has a pin order but" not in message


@pytest.mark.parametrize("connection", [".A()", ".A(D)"], ids=["open", "wired"])
@pytest.mark.parametrize(
    "declared", [(), (TAP,)], ids=["nothing-declared", "tap-declared"]
)
def test_a_named_connection_to_an_undeclared_master_still_errors(
    tmp_path, connection, declared
):
    """An empty Verilog connection list alone declares nothing: a master no
    source declares still fails pin-order resolution when an instance names a
    pin, open or wired -- declaring the other master does not cover it."""
    verilog = _verilog(f"{FILLER} fill0 ({connection});", _CONNECTIONLESS[1])
    with pytest.raises(LvsError, match=f"'{FILLER}' has no resolvable pin order"):
        run_lvs(_request(tmp_path, verilog, declared=declared))


def test_a_declared_empty_master_rejects_a_connection(tmp_path):
    """The declaration is a real pin list: once a master is declared empty, a
    wired connection to it is the unknown-pin error, never silently
    dropped."""
    verilog = _verilog(f"{FILLER} fill0 (.A(D));", _CONNECTIONLESS[1])
    with pytest.raises(
        LvsError,
        match=r"pin\(s\) \['A'\] that are not in its resolved PDK pin list \[\]",
    ):
        run_lvs(_request(tmp_path, verilog, declared=_PHYSICAL_ONLY_CELLS))


def test_a_library_declaration_the_empty_declaration_contradicts_is_a_conflict(
    tmp_path,
):
    """Should the library CDL come to describe a master the supplemental file
    declares empty, the run names both sources and both pin lists rather than
    letting one win; an identical empty redeclaration is nothing to choose
    between."""
    verilog = _verilog(*_CONNECTIONLESS)
    with pytest.raises(
        LvsError,
        match=(
            rf"'{FILLER}' is declared with two different pin orders.*"
            r"lib\.cdl' declares \(VDD VSS\).*physical_only\.cdl' declares \(\)"
        ),
    ):
        run_lvs(
            _request(
                tmp_path,
                verilog,
                declared=_PHYSICAL_ONLY_CELLS,
                library_extra=f".SUBCKT {FILLER} VDD VSS\n.ENDS\n",
            )
        )
    report = run_lvs(
        _request(
            tmp_path,
            verilog,
            declared=_PHYSICAL_ONLY_CELLS,
            library_extra=f".SUBCKT {FILLER}\n.ENDS\n",
        )
    )
    assert report["status"] == "match"


def test_documented_recipe_matches_with_the_requested_supply_pairing(tmp_path):
    """The routed netlist as written, beside the supplemental declaration:
    the signal compare and the derived power verdict both match, and the
    report identifies the original Verilog and the additional empty-cell
    input."""
    report = run_lvs(
        _request(tmp_path, _verilog(*_CONNECTIONLESS), declared=_PHYSICAL_ONLY_CELLS)
    )
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["category_counts"] == _RECIPE_CATEGORY_COUNTS
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert "expanded-cell compare" in power["reason"]
    assert "(S)" in power["reason"]

    library, empty_bodies = tmp_path / "lib.cdl", tmp_path / "physical_only.cdl"
    assert report["environment"]["reference_sha256"] == _sha256(tmp_path / "ref.v")
    assert report["reference_conversion"]["pin_order_files"] == [
        str(library),
        str(empty_bodies),
    ]
    sources = report["provenance"]["pin_order_sources"]
    assert [(source["path"], source["cells"]) for source in sources] == [
        (str(library), 1),
        (str(empty_bodies), 2),
    ]
    assert [source["sha256"] for source in sources] == [
        _sha256(library),
        _sha256(empty_bodies),
    ]


def test_recipe_matches_when_the_masters_carry_rail_text(tmp_path):
    """A labelled rail leaves an uncalled circuit in the layout (#11937)."""
    report = run_lvs(
        _request(
            tmp_path,
            _verilog(*_CONNECTIONLESS, f"{FILLER} fill1 ();", f"{TAP} tap1 ();"),
            declared=_PHYSICAL_ONLY_CELLS,
            rail_text=True,
            instances=2,
        )
    )
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert report["category_counts"] == _RECIPE_CATEGORY_COUNTS
    assert report["power_connectivity"]["status"] == "match"
    (reference_flatten,) = [
        entry
        for entry in report["mismatches"]
        if entry["category"] == "topology.flattened"
    ]
    assert "kept un-flattened" not in reference_flatten["description"]


@pytest.mark.parametrize("normalize_stacks", [False, True])
@pytest.mark.parametrize("unused_module", [False, True])
def test_missing_nested_capacitor_is_reported(
    tmp_path, normalize_stacks, unused_module
):
    """A nested CDL call can leave a pinless placeholder when only the parent
    is named in Verilog. The rail-labelled layout master has no capacitor.
    Naming the child in an unrelated module must not change the verdict."""
    verilog = _verilog("RAILBANK m0 (.VDD(D), .VSS(S));")
    if unused_module:
        verilog += f"module UNUSED (); {FILLER} c0 (); endmodule\n"
    request = json.loads(
        _request(
            tmp_path,
            verilog,
            declared=(),
            library_extra=(
                ".GLOBAL D S\n"
                f".SUBCKT RAILBANK VDD VSS\nXc {FILLER}\n.ENDS\n"
                f".SUBCKT {FILLER}\nC1 D S 1p\n.ENDS\n"
            ),
            rail_text=True,
        )
    )
    request["options"].update(normalize_stacks=normalize_stacks, supply_nets=["D", "S"])
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch", report["mismatches"]
    assert report["error_count"] > 0
    assert report["power_connectivity"]["status"] == "unchecked"


@pytest.mark.parametrize(
    "rails, supply_nets",
    [(("VDD", "VSS"), None), (("VDDG", "VSSG"), ["S", "VDDG", "VSSG"])],
    ids=["rail-names", "supply-nets"],
)
def test_recipe_matches_a_tap_the_library_declares_with_rail_pins(
    tmp_path, rails, supply_nets
):
    """Issue #11937: the public ASAP7 CDL declares its tap cell with rail pins
    and no devices. Rail names and ``supply_nets`` entries are not signal
    pins, so that stub too is spared only for a tap the layout instantiates."""
    request = json.loads(
        _request(
            tmp_path,
            _verilog(*_CONNECTIONLESS),
            declared=(FILLER,),
            library_extra=f".SUBCKT {TAP} {' '.join(rails)}\n.ENDS\n",
            rail_text=True,
        )
    )
    if supply_nets is not None:
        request["options"]["supply_nets"] = supply_nets
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0


def test_an_explicit_keep_list_still_keeps_the_empty_masters(tmp_path):
    """A keep-list is honoured as given (issue #11937 changes only what a
    boolean ``flatten_reference`` spares): the named stubs survive and, having
    no layout instance to pair with, are reported."""
    request = json.loads(
        _request(
            tmp_path,
            _verilog(*_CONNECTIONLESS),
            declared=_PHYSICAL_ONLY_CELLS,
            rail_text=True,
        )
    )
    request["options"]["flatten_reference"] = [FILLER, TAP]
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch"
    (reference_flatten,) = [
        entry
        for entry in report["mismatches"]
        if entry["category"] == "topology.flattened"
    ]
    assert "kept un-flattened" in reference_flatten["description"]


def test_recipe_keeps_a_library_device_difference_a_mismatch(tmp_path):
    """The declaration empties only the two physical masters: a real logical
    difference in the modelled cell is still graded, here the ``nfin`` of its
    device."""
    report = run_lvs(
        _request(
            tmp_path,
            _verilog(*_CONNECTIONLESS),
            declared=_PHYSICAL_ONLY_CELLS,
            cdl_fins=2,
        )
    )
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    properties = [
        entry
        for entry in report["mismatches"]
        if entry["severity"] == "error" and entry["category"] == "device.property"
    ]
    assert properties
    assert properties[0]["property"]["name"].lower() == "nfin"
    assert report["power_connectivity"]["status"] == "unchecked"


@pytest.mark.parametrize("rail_text", [False, True], ids=["bare", "rail-text"])
@pytest.mark.parametrize("flatten", [True, False], ids=["flattened", "as-a-cell"])
def test_recipe_does_not_hide_devices_inside_a_declared_empty_master(
    tmp_path, flatten, rail_text
):
    """Declaring a master empty does not erase what the layout extracts in
    it: a filler that draws a device reports it -- flattened as an unmatched
    device, compared as a cell as a circuit/instance mismatch."""
    report = run_lvs(
        _request(
            tmp_path,
            _verilog(*_CONNECTIONLESS),
            declared=_PHYSICAL_ONLY_CELLS,
            filler_holds_device=True,
            flatten=flatten,
            rail_text=rail_text,
        )
    )
    assert report["status"] == "mismatch"
    categories = {
        entry["category"]
        for entry in report["mismatches"]
        if entry["severity"] == "error"
    }
    if flatten:
        assert "device.unmatched" in categories
        assert report["counts"]["devices"] == {
            "layout": 2,
            "reference": 1,
            "matched": 1,
        }
    else:
        assert categories == {"topology"}


@pytest.mark.parametrize(
    "verilog_names, layout_places",
    [(False, True), (True, False)],
    ids=["verilog-omits", "layout-omits"],
)
def test_recipe_verifies_neither_presence_nor_placement_of_an_empty_master(
    tmp_path, verilog_names, layout_places
):
    """The cost of the declaration: an emptied master contributes no net and
    no device, so the same ``match`` results whether or not the layout places
    the masters or the Verilog names them."""
    instances = _CONNECTIONLESS if verilog_names else ()
    report = run_lvs(
        _request(
            tmp_path,
            _verilog(*instances),
            declared=_PHYSICAL_ONLY_CELLS,
            placed=layout_places,
        )
    )
    assert report["status"] == "match"
    assert report["error_count"] == 0


def test_recipe_report_replays_through_rerun(tmp_path):
    """The report hashes both CDL files and the original Verilog, so
    `--check --rerun` reproduces the verdict. Inputs outside a checkout are
    echoed as external handles, so the rerun takes `--layout`/`--reference`
    like the issue's own check."""
    report = run_lvs(
        _request(tmp_path, _verilog(*_CONNECTIONLESS), declared=_PHYSICAL_ONLY_CELLS)
    )
    saved = tmp_path / "lvs.json"
    saved.write_text(json.dumps(report))
    result = rerun_lvs_report(
        str(saved),
        layout_path=str(tmp_path / "dev.gds"),
        reference_path=str(tmp_path / "ref.v"),
    )
    assert result["mode"] == "rerun"
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["power_connectivity"]["status"] == "match"
