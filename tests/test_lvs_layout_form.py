"""``request.layout.form`` for a pre-extracted layout netlist (issue #8306).

A Magic-extracted (simulation-form) layout netlist is refused by default
(#2972); ``layout.form: "subckt-call"`` opts in to the reference side's
converter. Unit tests use a tiny Magic-style inverter; the corpus-gated test
replays the pinned LibreLane ``netgen.lvs/001-success-top-level-pins`` AES case
and records what the public ``klt lvs`` reports for it (see
``docs/cli/lvs.md``, "Netlist form").
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from helpers.librelane_corpus import corpus_root, requires_corpus
from klayout_tools import lvs as lvs_module
from klayout_tools import lvs_layout_form, pdk
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_lvs_layout_form_netgen import netgen_info, validate_schema

PLAIN_REF = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""

# Magic's shape: bare micrometre geometry, `X` cards, junction parameters, and
# a high-Vt PMOS.
MAGIC_LAYOUT = """
.subckt inv A Y VPWR VGND VPB VNB
X0 Y A VGND VNB sky130_fd_pr__nfet_01v8 ad=0.1 pd=1 as=0.1 ps=1 w=0.65 l=0.15
X1 Y A VPWR VPB sky130_fd_pr__pfet_01v8_hvt ad=0.2 pd=2 as=0.2 ps=2 w=1.0 l=0.15
.ends
"""

REF_PINS = ".subckt inv A Y VPWR VGND VPB VNB\n"
REF_CELLS = """
.subckt inv A Y VPWR VGND VPB VNB
M1 Y A VGND VNB nfet W=0.65U L=0.15U
M2 Y A VPWR VPB pfet W=1.0U L=0.15U
.ends
"""


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    # A `.git` marker makes tmp_path its own repo root, so reports record a
    # locatable layout and `--check --rerun` can resolve it (as test_lvs.py).
    (tmp_path / ".git").mkdir()
    return tmp_path


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _request(tmp_path: Path, layout_text: str = MAGIC_LAYOUT, **layout) -> dict:
    return {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", layout_text),
            "top": "inv",
            **layout,
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.spice", REF_CELLS),
            "top": "inv",
        },
    }


def test_default_keeps_the_refusal(tmp_path):
    with pytest.raises(LvsError, match=r"simulation \(subcircuit-call\) form"):
        run_lvs(json.dumps(_request(tmp_path)))


def test_plain_element_form_is_the_default_behaviour(tmp_path):
    with pytest.raises(LvsError, match=r"simulation \(subcircuit-call\) form"):
        run_lvs(json.dumps(_request(tmp_path, form="plain-element")))


def test_subckt_call_form_matches(tmp_path):
    report = run_lvs(json.dumps(_request(tmp_path, form="subckt-call", deck="sky130")))
    assert report["status"] == "match", report["mismatches"]
    assert report["layout_conversion"] == {
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": None,
        "deck_options": None,
    }
    # Junction parameters are not compared; the report says so per class.
    coverage = {c["class"]: c for c in report["device_parameter_coverage"]}
    assert coverage["NFET"]["compared"] == ["L", "W"]
    assert {p["parameter"] for p in coverage["PFET"]["not_compared"]} >= {
        "AS",
        "AD",
        "PS",
        "PD",
    }


def test_no_form_means_no_echo(tmp_path):
    layout = _write(
        tmp_path / "plain.spice",
        ".subckt inv A Y VPWR VGND VPB VNB\n"
        "M1 Y A VGND VNB nfet W=0.65U L=0.15U\n"
        "M2 Y A VPWR VPB pfet W=1.0U L=0.15U\n.ends\n",
    )
    request = _request(tmp_path)
    request["layout"]["netlist"] = layout
    assert "layout_conversion" not in run_lvs(json.dumps(request))


def test_subckt_call_form_catches_a_wiring_fault(tmp_path):
    faulted = MAGIC_LAYOUT.replace("X0 Y A VGND", "X0 Y VGND VGND")
    report = run_lvs(
        json.dumps(_request(tmp_path, faulted, form="subckt-call", deck="sky130"))
    )
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0


@pytest.mark.parametrize(
    "target", ["tech/parts.spice", "'tech/parts.spice'", '"tech/parts.spice"']
)
def test_subckt_call_form_resolves_relative_includes(tmp_path, target):
    tech = tmp_path / "tech"
    tech.mkdir()
    (tech / "parts.spice").write_text(".include 'leaf.spice'\n")
    leaf = tech / "leaf.spice"
    leaf.write_text("Rload Y VGND 1.2k\n")
    layout = MAGIC_LAYOUT.replace(".ends", f".include {target}\n.ends")
    request = _request(tmp_path, layout, form="subckt-call", deck="sky130")
    Path(request["reference"]["netlist"]).write_text(
        REF_CELLS.replace(".ends", "Rload Y VGND 1.2k\n.ends")
    )

    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]

    leaf.write_text("Rload A VGND 1.2k\n")
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0


def test_a_width_difference_is_a_mismatch(tmp_path):
    wider = MAGIC_LAYOUT.replace("w=1.0", "w=2.0")
    report = run_lvs(
        json.dumps(_request(tmp_path, wider, form="subckt-call", deck="sky130"))
    )
    assert report["status"] == "mismatch"
    assert any(m["category"] == "device.property" for m in report["mismatches"])


def test_unknown_form_names_the_allowed_values(tmp_path):
    with pytest.raises(LvsError, match=r"'plain-element', 'subckt-call'.*'gds'"):
        run_lvs(json.dumps(_request(tmp_path, form="gds", deck="sky130")))


def test_form_with_inline_extraction_is_diagnosed(tmp_path):
    from klayout_tools.extract import run_extract

    gds = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"
    ref = str(tmp_path / "ref.spice")
    extracted = run_extract(str(gds), "sky130", output=ref)
    request = {
        "layout": {"file": str(gds), "deck": "sky130"},
        "reference": {"netlist": ref, "top": extracted["top"]},
    }
    assert run_lvs(json.dumps(request))["status"] == "match"
    request["layout"]["form"] = "subckt-call"
    with pytest.raises(
        LvsError, match=r"layout\.form applies only to .*layout\.netlist"
    ):
        run_lvs(json.dumps(request))


def test_form_without_deck_names_the_units_problem(tmp_path):
    # Bare micrometre literals have no unit convention without a deck.
    with pytest.raises(LvsError, match=r"could not convert subckt-call layout"):
        run_lvs(json.dumps(_request(tmp_path, form="subckt-call")))


def test_unresolvable_model_is_named(tmp_path):
    odd = MAGIC_LAYOUT.replace("pfet_01v8_hvt", "pfet_01v8_xyz")
    with pytest.raises(LvsError, match="pfet_01v8_xyz"):
        run_lvs(json.dumps(_request(tmp_path, odd, form="subckt-call", deck="sky130")))


def test_mixed_m_and_x_cards(tmp_path):
    mixed = MAGIC_LAYOUT.replace(
        "X0 Y A VGND VNB sky130_fd_pr__nfet_01v8 ad=0.1 pd=1 as=0.1 ps=1 w=0.65 l=0.15",
        "M0 Y A VGND VNB nfet W=0.65U L=0.15U",
    )
    report = run_lvs(
        json.dumps(_request(tmp_path, mixed, form="subckt-call", deck="sky130"))
    )
    assert report["status"] == "match", report["mismatches"]


def _record_converted_temp_files(monkeypatch) -> list[str]:
    """Record each temp netlist ``_convert_layout_netlist`` writes (asserting it
    exists on return, so a later "it is gone" check cannot pass vacuously)."""
    converted: list[str] = []
    real_convert = lvs_layout_form._convert_layout_netlist

    def recording_convert(*args, **kwargs):
        text, temp_path = real_convert(*args, **kwargs)
        assert os.path.exists(temp_path)
        converted.append(temp_path)
        return text, temp_path

    monkeypatch.setattr(lvs_layout_form, "_convert_layout_netlist", recording_convert)
    return converted


def test_subckt_call_temp_netlist_is_removed_when_a_later_check_raises(
    tmp_path, monkeypatch
):
    """Issue #8352: whatever raises between the ``subckt-call`` conversion
    and the SPICE read, the converted temp netlist is removed and the error
    surfaces unchanged."""
    converted = _record_converted_temp_files(monkeypatch)

    def refuse(*args, **kwargs):
        raise LvsError("forced failure after the subckt-call conversion")

    monkeypatch.setattr(lvs_module, "_reject_bare_deck_x_cards", refuse)

    with pytest.raises(LvsError, match="forced failure after the subckt-call"):
        run_lvs(json.dumps(_request(tmp_path, form="subckt-call", deck="sky130")))

    assert len(converted) == 1
    assert not os.path.exists(converted[0])


def test_subckt_call_temp_netlist_is_removed_after_a_clean_run(tmp_path, monkeypatch):
    """Issue #8352: the success path still removes the converted temp netlist
    (the cleanup moved into ``_prepared_layout_netlist``)."""
    converted = _record_converted_temp_files(monkeypatch)

    report = run_lvs(json.dumps(_request(tmp_path, form="subckt-call", deck="sky130")))

    assert report["status"] == "match", report["mismatches"]
    assert len(converted) == 1
    assert not os.path.exists(converted[0])


BARE_RESISTOR_LAYOUT = """\
.subckt top a b vsubs
X1 a b vsubs res_high_po r=3627.97760
.ends top
"""
BARE_RESISTOR_REFERENCE = """\
.SUBCKT top a b vsubs
R1 a b vsubs 3627.97760 res_high_po
.ENDS top
"""


def test_subckt_call_without_layout_deck_leaves_no_temp_file(tmp_path, monkeypatch):
    """Issue #8352, through the public request shape: ``layout.deck`` omitted,
    so the bare resistor ``X`` card is refused *after* a successful conversion.
    The diagnostic is unchanged and the private temp dir stays empty."""
    scratch = tmp_path / "tmpdir"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    request = {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", BARE_RESISTOR_LAYOUT),
            "top": "top",
            "form": "subckt-call",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.spice", BARE_RESISTOR_REFERENCE),
            "top": "top",
            "deck": "sky130",
        },
    }

    with pytest.raises(
        LvsError,
        match=r"^layout netlist '.*/layout\.spice' contains resistor X card\(s\) "
        r"X1 \(res_high_po\) that need `layout\.deck` to be read as resistor",
    ):
        run_lvs(json.dumps(request))

    assert list(scratch.iterdir()) == []


def test_form_is_replayed_by_rerun(tmp_path):
    report = run_lvs(json.dumps(_request(tmp_path, form="subckt-call", deck="sky130")))
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    result = rerun_lvs_report(str(report_path))
    assert result["status"] == "match", result
    assert result["drift"] == []
    assert result["fresh"]["layout_conversion"] == report["layout_conversion"]


def test_hvt_pfet_is_a_curated_model():
    from klayout_tools.pdk_models import known_mos_subckt_names

    assert known_mos_subckt_names()["sky130_fd_pr__pfet_01v8_hvt"] == (
        "sky130",
        "pfet",
    )


# The sky130 standard-cell library's own device wrappers (issue #9070): the
# PDK defines each as a one-device wrapper around the regular model on the same
# `d g s b` pins (`sky130_fd_pr__nfet_01v8__tt.pm3.spice`, "special" standard
# cell nFET ... is defined as a regular nFET), and `sky130_fd_sc_hd.spice`
# instantiates both alongside those regular models.
SPECIAL_WRAPPER_LAYOUT = MAGIC_LAYOUT.replace(
    "sky130_fd_pr__nfet_01v8", "sky130_fd_pr__special_nfet_01v8"
).replace("sky130_fd_pr__pfet_01v8_hvt", "sky130_fd_pr__special_pfet_01v8_hvt")


def _mos_cards(text: str) -> list[list[str]]:
    return [line.split() for line in text.splitlines() if line[:1] in ("M", "m")]


def test_special_standard_cell_wrappers_are_curated_models():
    from klayout_tools.pdk_models import (
        build_subckt_to_class_map,
        known_mos_subckt_names,
        mos_flavour_for_subckt,
    )

    class_map = build_subckt_to_class_map("sky130")
    assert class_map["sky130_fd_pr__special_nfet_01v8"] == "nfet"
    assert class_map["sky130_fd_pr__special_pfet_01v8_hvt"] == "pfet"
    known = known_mos_subckt_names()
    assert known["sky130_fd_pr__special_nfet_01v8"] == ("sky130", "nfet")
    assert known["sky130_fd_pr__special_pfet_01v8_hvt"] == ("sky130", "pfet")
    assert mos_flavour_for_subckt("sky130_fd_pr__special_pfet_01v8_hvt") == "hvt"
    assert mos_flavour_for_subckt("sky130_fd_pr__special_nfet_01v8") is None
    # Input spellings for sky130 only: no other deck gains them.
    for other_deck in ("gf180mcu", "sg13g2", "sg13cmos5l"):
        other_map = build_subckt_to_class_map(other_deck)
        assert "sky130_fd_pr__special_nfet_01v8" not in other_map
        assert "sky130_fd_pr__special_pfet_01v8_hvt" not in other_map


def test_special_standard_cell_wrappers_convert_without_device_map():
    from klayout_tools.netlist_normalize import convert_reference_netlist

    converted = convert_reference_netlist(SPECIAL_WRAPPER_LAYOUT, deck="sky130").text
    # The same plain-element cards the regular models' own calls convert to.
    assert converted == convert_reference_netlist(MAGIC_LAYOUT, deck="sky130").text
    assert [card[5] for card in _mos_cards(converted)] == ["nfet", "pfet"]
    assert [card[6:] for card in _mos_cards(converted)] == [
        ["L=0.15U", "W=0.65U"],
        ["L=0.15U", "W=1U"],
    ]
    # `options.compare_mos_flavour` tells the HVT wrapper from a regular pFET
    # exactly as it does `sky130_fd_pr__pfet_01v8_hvt`.
    flavoured = convert_reference_netlist(
        SPECIAL_WRAPPER_LAYOUT, deck="sky130", mos_flavour_classes=True
    ).text
    assert [card[5] for card in _mos_cards(flavoured)] == ["nfet", "pfet__hvt"]


def test_special_standard_cell_wrapper_explicit_device_map_wins():
    from klayout_tools.netlist_normalize import convert_reference_netlist

    # An explicit entry for a curated wrapper name still wins over the table.
    converted = convert_reference_netlist(
        SPECIAL_WRAPPER_LAYOUT,
        deck="sky130",
        device_map={"sky130_fd_pr__special_nfet_01v8": "my_custom_nfet"},
    ).text
    assert [card[5] for card in _mos_cards(converted)] == [
        "my_custom_nfet",
        "pfet",
    ]


def test_subckt_call_reference_with_special_wrappers_matches(tmp_path):
    # Only the reference side is in subckt-call form, so the wrappers' X cards
    # are the sole thing the conversion has to resolve -- with no device_map.
    request = _request(tmp_path, REF_CELLS)
    request["reference"] = {
        "netlist": _write(tmp_path / "ref.spice", SPECIAL_WRAPPER_LAYOUT),
        "top": "inv",
        "form": "subckt-call",
        "deck": "sky130",
    }
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    assert report["reference_conversion"] == {
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": None,
    }


# --------------------------------------------------------------------------- #
# Pinned corpus: LibreLane netgen.lvs/001-success-top-level-pins (AES core)
# --------------------------------------------------------------------------- #

CASE = "by_id/netgen.lvs/001-success-top-level-pins"
FAULT_FROM = "X_19987_ VGND VPWR _00773_ _05409_ VPWR VGND"
FAULT_TO = "X_19987_ VGND VPWR _00773_ VGND VPWR VGND"


def _aes_request(tmp_path: Path, name: str, layout_text: str) -> dict:
    case = corpus_root("step-unit-tests") / CASE
    reference = tmp_path / "ref.v"
    reference.write_text(
        (case / "aes_core.pnl.v").read_text()
        + (case / "aes_decipher_block.pnl.v").read_text()
    )
    layout = tmp_path / f"{name}.spice"
    layout.write_text(layout_text)
    libraries = [
        "sky130_ef_sc_hd__decap_12.spice",
        "sky130_ef_sc_hd__fill_12.spice",
        "sky130_ef_sc_hd__fill_4.spice",
        "sky130_ef_sc_hd__fill_8.spice",
        "sky130_fd_sc_hd.spice",
    ]
    return {
        "layout": {
            "netlist": str(layout),
            "top": "aes_core",
            "deck": "sky130",
            "form": "subckt-call",
        },
        "reference": {
            "netlist": str(reference),
            "top": "aes_core",
            "form": "gate-level-verilog",
            "pin_order_files": [str(case / lib) for lib in libraries],
        },
    }


@requires_corpus("step-unit-tests")
def test_aes_layout_converts_and_reaches_the_comparison(tmp_path):
    """The conversion works on the unmodified Magic netlist: every one of the
    997 NFET and 997 hvt PFET calls becomes a device and the compare runs.

    The *verdict* is not asserted as a match: the planar gate-level reference
    carries pin-only cell stubs while this layout carries the cells' real
    bodies, so the clean netlist reports the same kind of mismatch as the
    wire-fault copy (measurements in docs/cli/lvs.md, "Netlist form").
    """
    case = corpus_root("step-unit-tests") / CASE
    layout_text = (case / "aes_core.spice").read_text()
    assert FAULT_FROM in layout_text
    report = run_lvs(json.dumps(_aes_request(tmp_path, "clean", layout_text)))
    coverage = {c["class"]: c for c in report["device_parameter_coverage"]}
    assert coverage["NFET"]["layout_devices"] == 997
    assert coverage["PFET"]["layout_devices"] == 997
    assert coverage["NFET"]["compared"] == ["L", "W"]
    assert report["layout_conversion"]["form"] == "subckt-call"


LIBRELANE_EQUATE_TCL = """\
foreach cell $cells1 {
    set layout $cell
    while {[regexp {([A-Z][A-Z0-9]_)(.*)} $layout match prefix cellname]} {
        if {([lsearch $cells2 $cell] < 0) && ([lsearch $cells2 $cellname] >= 0)} {
            equate classes "-circuit2 $cellname" "-circuit1 $cell"
        }
        set layout $cellname
    }
}
"""


@requires_corpus("step-unit-tests")
def test_aes_netgen_matches_clean_and_catches_grounded_buffer_and_library_drift(
    tmp_path, capsys
):
    import shutil

    binary, version = netgen_info()
    if binary is None:
        pytest.skip("netgen is not installed on this machine")
    if version is None or version < (1, 5, 316):
        pytest.skip(
            f"Netgen {'.'.join(map(str, version)) if version else 'unknown'}: "
            "the 50,580-instance hierarchical AES compare requires >= 1.5.316"
        )
    try:
        pdk_setup = pdk.netgen_setup_file(variant="sky130A")
    except pdk.PdkNotFoundError as exc:
        pytest.skip(str(exc))
    if pdk_setup is None:
        pytest.skip("sky130A install ships no netgen setup file")

    case = corpus_root("step-unit-tests") / CASE
    lib_dir = tmp_path / "libs"
    lib_dir.mkdir()
    lib_names = [
        "sky130_ef_sc_hd__decap_12.spice",
        "sky130_ef_sc_hd__fill_12.spice",
        "sky130_ef_sc_hd__fill_4.spice",
        "sky130_ef_sc_hd__fill_8.spice",
        "sky130_fd_sc_hd.spice",
    ]
    copied_libs = []
    for lib_name in lib_names:
        dst = lib_dir / lib_name
        shutil.copyfile(case / lib_name, dst)
        copied_libs.append(str(dst))

    setup_path = tmp_path / "librelane_setup.tcl"
    setup_path.write_text(
        f"set ::env(MAGIC_EXT_USE_GDS) 1\nsource {pdk_setup}\n{LIBRELANE_EQUATE_TCL}",
        encoding="utf-8",
    )
    layout_text = (case / "aes_core.spice").read_text(encoding="utf-8")
    assert FAULT_FROM in layout_text

    def make_req(name: str, spice_text: str) -> Path:
        req = _aes_request(tmp_path, name, spice_text)
        req["engine"] = "netgen"
        req["reference"]["pin_order_files"] = copied_libs
        req["options"] = {"netgen_setup": str(setup_path)}
        req_file = tmp_path / f"{name}_req.json"
        req_file.write_text(json.dumps(req), encoding="utf-8")
        return req_file

    clean_req = make_req("aes_clean", layout_text)
    saved_report = tmp_path / "aes_clean_report.json"
    assert (
        main(["lvs", str(clean_req), "-o", str(saved_report), "--format", "json"]) == 0
    )
    clean = json.loads(capsys.readouterr().out)
    assert clean["status"] == "match" and clean["error_count"] == 0
    assert len(clean["provenance"]["pin_order_sources"]) == 5
    assert all("sha256" in s for s in clean["provenance"]["pin_order_sources"])
    validate_schema(clean)

    fault_req = make_req("aes_fault", layout_text.replace(FAULT_FROM, FAULT_TO, 1))
    assert main(["lvs", str(fault_req), "--format", "json"]) == 3
    fault = json.loads(capsys.readouterr().out)
    assert fault["status"] == "mismatch"
    assert fault["category_error_counts"] == {"net.unmatched": 1}
    validate_schema(fault)

    # Library-hash fast --check on the saved AES report: intact -> drifted -> missing.
    main_lib = lib_dir / "sky130_fd_sc_hd.spice"
    intact_bytes = main_lib.read_bytes()
    assert main(["lvs", "--check", str(saved_report), "--format", "json"]) == 0
    capsys.readouterr()

    lib_text = intact_bytes.decode("utf-8")
    buf_pos = lib_text.index(".subckt sky130_fd_sc_hd__buf_1 ")
    main_lib.write_text(
        lib_text[:buf_pos] + lib_text[buf_pos:].replace("w=520000u", "w=1040000u", 1),
        encoding="utf-8",
    )
    assert main(["lvs", "--check", str(saved_report), "--format", "json"]) == 3
    drift = json.loads(capsys.readouterr().out)
    assert any(
        c.get("file") == str(main_lib) and not c["match"] for c in drift["checks"]
    )

    main_lib.unlink()
    assert main(["lvs", "--check", str(saved_report), "--format", "json"]) == 4
    capsys.readouterr()

    main_lib.write_bytes(intact_bytes)
    assert main(["lvs", "--check", str(saved_report), "--format", "json"]) == 0
    capsys.readouterr()
