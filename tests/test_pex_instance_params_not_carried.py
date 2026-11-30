"""``klt pex``'s ``instance_params_not_carried`` disclosure (issue #8196).

``model_mismatch`` names a device *model* the two legs disagree on. When both
legs instantiate the same models, it is ``null`` -- yet the reference
(schematic) cards may still set call-site parameters the extractor never
measures and so never writes (a sky130 symbol's ``nrd``/``nrs``, against the
PDK subcircuit's own default), and part of ``delta[]`` is then a parameter
default rather than parasitics. This field names those parameters, per
shared leaf model, by name only.

A new module because ``tests/test_pex.py`` sits at its file-size ceiling;
the layout fixtures and harness helpers still come from there.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.pex import _instance_params_not_carried, run_pex
from test_extract import _make_inverter_layout
from test_extract_runset import fake_klayout as fake_klayout
from test_pex import _measurement, _write_gds, _write_harness, _write_request
from test_pex_runset import CURATED_EXTRACTION_KEYS, W_L
from test_pex_runset import _extract_only as _runset_extract_only

NFET = "sky130_fd_pr__nfet_01v8"
PFET = "sky130_fd_pr__pfet_01v8"

#: The two bound-MOS cards `klt extract --deck sky130 --pdk` writes for
#: `test_extract._make_inverter_layout` (pinned from a real run): exactly the
#: six measured call-site parameters, nothing a symbol derives.
EXTRACTED_CARDS = (
    f"X$1 Y A VGND vsubs {NFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
    f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
)
EXTRACTED = f".SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n{EXTRACTED_CARDS}.ENDS TOP\n"

#: What the sky130 symbol computes from `W` and the subcircuit defaults
#: differently: written on the NFET alone, the PFET the unaffected control.
SYMBOL_PARAMS = "NRD=0.29 NRS=0.29"


def _compare(tmp_path, reference: str, extracted: str = EXTRACTED, top="TOP"):
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    extracted_path = tmp_path / "extracted.spice"
    extracted_path.write_text(extracted)
    return _instance_params_not_carried(
        reference_netlist=str(reference_path),
        extracted_netlist=str(extracted_path),
        extracted_top=top,
    )


# --------------------------------------------------------------------------- #
# Unit: the parameter-name diff
# --------------------------------------------------------------------------- #


def test_symbol_derived_parameters_are_named_with_the_pfet_as_control(tmp_path):
    """The motivating case: same models the same number of times on both
    sides (`model_mismatch: null`), yet the reference NFET alone carries a
    series-resistance override nothing measured."""
    reference = (
        ".SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n"
        f"X$1 Y A VGND vsubs {NFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6 "
        f"{SYMBOL_PARAMS}\n"
        f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
        ".ENDS TOP\n"
    )

    assert _compare(tmp_path, reference) == {NFET: ["nrd", "nrs"]}


def test_every_unmeasured_parameter_name_is_listed_sorted(tmp_path):
    reference = "XM1 d g s b nfet w=1 l=0.15 sa=0 sb=0 sd=0 nrs=0.5 nrd=0.5\n"

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1 l=0.15\n") == {
        "nfet": ["nrd", "nrs", "sa", "sb", "sd"]
    }


def test_parameter_names_match_case_insensitively(tmp_path):
    """A hand-written reference's lower-case ``ad``/``as`` is the extracted
    card's ``AD``/``AS``; no PDK- or BSIM-specific list is hardcoded."""
    reference = (
        f"X$1 Y A VGND vsubs {NFET} l=0.4 w=1 ad=0.8 as=0.8 pd=3.6 ps=3.6\n"
        f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1 AS=0.8 AD=0.8 PS=3.6 PD=3.6\n"
    )

    assert _compare(tmp_path, reference) == {}


@pytest.mark.parametrize(
    "params",
    [
        "PARAMS: w=1 nrd=0.5",
        "PARAMS: {w=1 nrd=0.5}",
        "w = 1 nrd = 0.5",
        "w=1 nrd='int((nf+1)/2) * W/nf * 0.18u'",
        "w=1 nrd=(2 * 0.25)",
    ],
)
def test_every_parameter_spelling_is_read(tmp_path, params):
    reference = f"XM1 d g s b nfet {params}\n"

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1\n") == {"nfet": ["nrd"]}


def test_parameterless_extracted_cards_record_an_empty_parameter_set(tmp_path):
    """A `klayout-runset` extraction without `--device-param`, and a bound
    bipolar, write `X` cards with no parameter tail at all: the model is the
    card's last token, and every reference parameter is left out."""
    reference = (
        "XM1 d g s b nmos w=1 l=1 nrd=0.5\nXQ1 c b e 0 npn area=2\nD1 a c dmodel\n"
    )
    extracted = "XM1 d g s b NMOS\nXQ1 c b e 0 NPN\nD1 a c dmodel\n"

    assert _compare(tmp_path, reference, extracted) == {
        "nmos": ["l", "nrd", "w"],
        "npn": ["area"],
    }


def test_raw_mos_and_diode_cards_are_read_too(tmp_path):
    reference = "M1 d g s b nfet L=0.15 W=1 NRD=1 NRS=1\nD1 a c dmod jp=1\n"
    extracted = "M1 d g s b nfet L=0.15 W=1\nD1 a c dmod\n"

    assert _compare(tmp_path, reference, extracted) == {
        "nfet": ["nrd", "nrs"],
        "dmod": ["jp"],
    }


def test_reference_spelling_keys_the_result(tmp_path):
    """Matched case-insensitively, reported as the reference writes it."""
    reference = f"XM1 d g s b {NFET.upper()} w=1 l=0.15 nrd=0.5\n"
    extracted = f"XM1 d g s b {NFET} w=1 l=0.15\n"

    assert _compare(tmp_path, reference, extracted) == {NFET.upper(): ["nrd"]}


def test_result_is_sorted_by_model_and_by_parameter(tmp_path):
    reference = "XZ d g s b zmodel w=1 z2=1 z1=1\nXA d g s b amodel w=1 a1=1 a0=1\n"
    extracted = "XZ d g s b zmodel w=1\nXA d g s b amodel w=1\n"

    assert _compare(tmp_path, reference, extracted) == {
        "amodel": ["a0", "a1"],
        "zmodel": ["z1", "z2"],
    }
    assert list(_compare(tmp_path, reference, extracted)) == ["amodel", "zmodel"]


def test_reference_includes_are_read_through(tmp_path):
    (tmp_path / "devices.spice").write_text(
        "XM1 d g s b nfet w=1 l=0.15 nrd=0.5 nrs=0.5\n"
    )
    reference = '.include "devices.spice"\n'

    assert _compare(tmp_path, reference, "XM1 d g s b nfet w=1 l=0.15\n") == {
        "nfet": ["nrd", "nrs"]
    }


def test_local_subckt_calls_are_not_leaf_models_on_the_reference_side(tmp_path):
    """A hierarchical reference: the `X` call into the local leaf is a
    hierarchy edge, so the leaf's *name* never appears, while the device
    inside it is compared as usual."""
    reference = (
        ".subckt leaf d g s b\n"
        "XM1 d g s b nfet w=1 l=0.15 nrd=0.5\n"
        ".ends\n"
        ".SUBCKT TOP a y\n"
        "XN a a y 0 leaf\n"
        ".ENDS TOP\n"
    )
    extracted = "XM1 a a y 0 nfet w=1 l=0.15\n"

    assert _compare(tmp_path, reference, extracted) == {"nfet": ["nrd"]}


def test_local_subckt_calls_are_not_leaf_models_on_the_extracted_side(tmp_path):
    """The `klayout-runset` shape: devices written inside a local cell the
    top calls. Without a top every definition is read once, local calls
    dropped -- the cell name is never a key and never a false omission."""
    extracted = (
        ".SUBCKT cell d g s b\n"
        "XM1 d g s b nfet l=0.15 w=1\n"
        ".ENDS cell\n"
        ".SUBCKT TOP a y vss vdd\n"
        "XN a a y vss cell\n"
        ".ENDS TOP\n"
    )
    reference = "XM1 d g s b nfet l=0.15 w=1 nrd=0.5\nXN a a y vss cell\n"

    assert _compare(tmp_path, reference, extracted, top=None) == {"nfet": ["nrd"]}


def test_extracted_hierarchy_is_expanded_from_the_extracted_top(tmp_path):
    """Two local cells; the top named by ``extracted_top`` instantiates one
    of them, and only that one's devices are the extracted side."""
    extracted = (
        ".SUBCKT used d g s b\n"
        "XM1 d g s b nfet l=0.15 w=1\n"
        ".ENDS used\n"
        ".SUBCKT spare d g s b\n"
        "XM2 d g s b sparefet l=0.15 w=1 nrd=0.5\n"
        ".ENDS spare\n"
        ".SUBCKT TOP a y\n"
        "XN a a y 0 used\n"
        ".ENDS TOP\n"
    )
    reference = "XM1 d g s b nfet l=0.15 w=1 nrd=0.5\n"

    assert _compare(tmp_path, reference, extracted, top="TOP") == {"nfet": ["nrd"]}


def test_a_model_only_the_reference_instantiates_is_not_reported(tmp_path):
    """`reference_only` stays `model_mismatch`'s to report (issue #5477);
    there is no extracted card of that model to leave a parameter out of."""
    reference = f"{EXTRACTED_CARDS}XQ1 c b e 0 pnp_missing area=2\n"

    assert _compare(tmp_path, reference) == {}


def test_none_without_a_reference(tmp_path):
    extracted = tmp_path / "extracted.spice"
    extracted.write_text(EXTRACTED)

    assert (
        _instance_params_not_carried(
            reference_netlist=None, extracted_netlist=str(extracted)
        )
        is None
    )
    assert (
        _instance_params_not_carried(
            reference_netlist="", extracted_netlist=str(extracted)
        )
        is None
    )


# --------------------------------------------------------------------------- #
# `run_pex`, curated engine: a real bound-MOS extraction
# --------------------------------------------------------------------------- #


def _pdk_root(tmp_path) -> str:
    """A PDK install directory with no model files: binding the devices to
    the PDK subcircuit names needs only the variant's directory layout."""
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True, exist_ok=True)
    return str(root)


def _inverter_layout(path: Path) -> str:
    return _write_gds(_make_inverter_layout(), path)


def _schematic_dut(
    path: Path, nfet_params: str = "", *, hierarchical: bool = False
) -> str:
    """The schematic DUT of the inverter layout, declaring the seven pins the
    extraction promotes; ``nfet_params`` is what its symbol writes on the
    NFET alone. ``hierarchical`` nests the NFET in a local leaf cell."""
    nfet_card = f"X$1 Y A VGND vsubs {NFET} L=0.4 W=1 {nfet_params}".rstrip()
    if hierarchical:
        nfet_card = "XN Y A VGND vsubs leaf"
        leaf = (
            f".subckt leaf d g s b\nXM1 d g s b {NFET} L=0.4 W=1 {nfet_params}".rstrip()
            + "\n.ends\n"
        )
    else:
        leaf = ""
    path.write_text(
        f"{leaf}.SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n"
        f"{nfet_card}\n"
        f"X$2 Y$1 A VPWR VPB {PFET} L=0.4 W=1\n"
        ".ENDS TOP\n"
    )
    return str(path)


def _extract_only(tmp_path, reference: str | None = None):
    return run_pex(
        _inverter_layout(tmp_path / "inv.gds"),
        [],
        "sky130",
        output=str(tmp_path / "out.spice"),
        artifacts_dir=str(tmp_path / "art"),
        extract_only=True,
        reference_netlist=reference,
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )


def test_run_pex_extract_only_without_a_reference_reports_null(tmp_path):
    report = _extract_only(tmp_path)

    assert report["instance_params_not_carried"] is None
    assert report["status"] == "not_checked"
    assert set(report["extraction"]) == CURATED_EXTRACTION_KEYS


def test_run_pex_extract_only_with_a_reference_names_the_left_out_parameters(
    tmp_path,
):
    """The motivating case end to end on a real extraction: the same two
    bound MOS cards on both sides, `model_mismatch: null`, and the NFET's
    symbol-computed series resistances named -- disclosure only."""
    with_params = _extract_only(
        tmp_path, _schematic_dut(tmp_path / "ref.spice", SYMBOL_PARAMS)
    )
    plain = _extract_only(tmp_path, _schematic_dut(tmp_path / "plain.spice"))

    assert with_params["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert plain["instance_params_not_carried"] == {}
    # Nothing else about the envelope moves with it.
    assert with_params["model_mismatch"] is None
    assert with_params["status"] == plain["status"] == "not_checked"
    assert with_params["delta"] == plain["delta"] == []
    assert with_params["coverage"] == plain["coverage"]
    assert with_params["extraction"] == plain["extraction"]
    assert set(with_params["extraction"]) == CURATED_EXTRACTION_KEYS
    assert with_params["pin_count_mismatch"] is None


def test_run_pex_extract_only_with_the_extraction_as_reference_reports_empty(
    tmp_path,
):
    """Same device multiset by construction: every parameter is carried."""
    netlist = tmp_path / "res.spice"
    run_pex(
        _inverter_layout(tmp_path / "inv.gds"),
        [],
        "sky130",
        output=str(netlist),
        artifacts_dir=str(tmp_path / "art0"),
        extract_only=True,
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )
    report = _extract_only(tmp_path, str(netlist))

    assert report["instance_params_not_carried"] == {}
    assert report["model_mismatch"] is None


def test_run_pex_extract_only_reference_models_spelling_is_the_key(tmp_path):
    reference = _schematic_dut(tmp_path / "ref.spice", SYMBOL_PARAMS)
    Path(reference).write_text(Path(reference).read_text().replace(NFET, NFET.upper()))

    assert _extract_only(tmp_path, reference)["instance_params_not_carried"] == {
        NFET.upper(): ["nrd", "nrs"]
    }


def test_run_pex_measure_command_mode_reports_it_and_keeps_the_verdict(
    tmp_path,
):
    """`--measure-command` reads the two netlists' text, so it computes the
    field like `--extract-only` does, whatever the command measured."""
    reference = _schematic_dut(tmp_path / "ref.spice", SYMBOL_PARAMS)

    report = run_pex(
        _inverter_layout(tmp_path / "inv.gds"),
        [],
        "sky130",
        output=str(tmp_path / "out.spice"),
        artifacts_dir=str(tmp_path / "art"),
        measure_command=_write_harness(tmp_path),
        reference_netlist=reference,
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )

    assert report["measurement"]["mode"] == "command"
    assert report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert report["model_mismatch"] is None
    assert report["status"] == "pass"
    assert report["delta"]


def _fake_run_sim(monkeypatch):
    """Both legs ``pass`` with the same single corner, so ``status`` is a
    property of the harness alone and the disclosure can be shown to leave
    it alone."""
    import klayout_tools.pex as pex_module

    report = {
        "corners": [
            {"corner_id": "tt/1.800V/27C", "measurements": [_measurement(1.4)]},
        ],
        "corner_count": 1,
        "measurements": [{"name": "vout"}],
    }
    monkeypatch.setattr(pex_module, "run_sim", lambda *_a, **_k: report)


def _testbench(tmp_path, dut: str) -> str:
    testbench = tmp_path / "tb.spice"
    testbench.write_text(
        f'.include "{dut}"\n'
        "Vdd VPWR 0 DC 1.8\n"
        "Vg A 0 PULSE(0 1.8)\n"
        "X1 A VGND VPB VPWR Y Y$1 vsubs TOP\n"
    )
    return str(_write_request(tmp_path / "request.json", testbench, node="Y"))


def _testbench_run(tmp_path, request: str, **kwargs):
    return run_pex(
        _inverter_layout(tmp_path / "inv.gds"),
        [request],
        "sky130",
        output=str(tmp_path / "out.spice"),
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
        **kwargs,
    )


def test_run_pex_testbench_mode_reports_it_without_changing_status(
    tmp_path, monkeypatch
):
    _fake_run_sim(monkeypatch)
    with_params = _testbench_run(
        tmp_path,
        _testbench(tmp_path, _schematic_dut(tmp_path / "a.spice", SYMBOL_PARAMS)),
    )
    plain = _testbench_run(
        tmp_path, _testbench(tmp_path, _schematic_dut(tmp_path / "b.spice"))
    )

    assert with_params["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert plain["instance_params_not_carried"] == {}
    assert with_params["status"] == plain["status"] == "pass"
    assert with_params["delta"] == plain["delta"]
    assert with_params["coverage"] == plain["coverage"]
    assert with_params["model_mismatch"] is None
    assert with_params["pin_count_mismatch"] is None


def test_run_pex_flatten_schematic_reads_the_flattened_dut(tmp_path, monkeypatch):
    """A hierarchical schematic: `model_mismatch` fires on hierarchy alone
    (its documented false-positive shape) while this field, which never
    mistakes a local cell for a device, names the parameter already. With
    `--flatten-schematic` both read the flattened DUT and agree."""
    _fake_run_sim(monkeypatch)
    hierarchical = _schematic_dut(
        tmp_path / "hier.spice", SYMBOL_PARAMS, hierarchical=True
    )

    flat_report = _testbench_run(
        tmp_path, _testbench(tmp_path, hierarchical), flatten_schematic=True
    )
    assert flat_report["flatten_schematic"] is True
    assert flat_report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert flat_report["model_mismatch"] is None

    raw_report = _testbench_run(tmp_path, _testbench(tmp_path, hierarchical))
    assert raw_report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert raw_report["model_mismatch"]["kind"] == "model_set"
    assert raw_report["model_mismatch"]["reference_only"] == ["leaf"]


def test_run_pex_multi_top_reports_it_beside_tops(tmp_path, monkeypatch):
    """Two drawn inverter cells in one run: the field describes the combined
    netlist against the one reference, like `model_mismatch` does."""
    _fake_run_sim(monkeypatch)
    layout = _two_inverter_layout()
    dut = tmp_path / "two.spice"
    dut.write_text(
        "".join(
            Path(_schematic_dut(tmp_path / f"{name}.spice", SYMBOL_PARAMS))
            .read_text()
            .replace("TOP", name)
            for name in ("INVA", "INVB")
        )
    )
    request = _testbench(tmp_path, str(dut))
    Path(request).with_name("tb.spice").write_text(
        f'.include "{dut}"\n'
        "Vdd VPWR 0 DC 1.8\n"
        "X1 A VGND VPB VPWR Y Y$1 vsubs INVA\n"
        "X2 A VGND VPB VPWR Y2 Y$2 vsubs INVB\n"
    )

    report = run_pex(
        _write_gds(layout, tmp_path / "two.gds"),
        [request],
        "sky130",
        output=str(tmp_path / "out.spice"),
        top=["INVA", "INVB"],
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )

    assert [entry["top"] for entry in report["tops"]] == ["INVA", "INVB"]
    assert report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert report["model_mismatch"] is None
    assert report["status"] == "pass"


def _two_inverter_layout():
    import klayout.db as kdb

    merged = kdb.Layout()
    for name in ("INVA", "INVB"):
        source = _make_inverter_layout(name)
        source_top = source.top_cell()
        target = merged.create_cell(name)
        for index in source.layer_indexes():
            target.shapes(merged.layer(source.get_info(index))).insert(
                source_top.shapes(index)
            )
    return merged


# --------------------------------------------------------------------------- #
# `klt pex --engine klayout-runset`
# --------------------------------------------------------------------------- #


def _runset_reference(tmp_path, params: str) -> str:
    path = tmp_path / "reference.spice"
    path.write_text(f".SUBCKT TOP A B C D\nX1 A B C D NMOS {params}\n.ENDS TOP\n")
    return str(path)


def test_runset_parameterless_cards_leave_every_reference_parameter_out(
    tmp_path, fake_klayout
):
    """Without `--device-param` the runset writes `X1 A B C D NMOS`."""
    report = _runset_extract_only(
        tmp_path, reference_netlist=_runset_reference(tmp_path, "W=1 L=1 NRD=0.5")
    )

    assert report["extraction"]["engine"] == "klayout-runset"
    assert report["model_mismatch"] is None
    assert report["instance_params_not_carried"] == {"NMOS": ["l", "nrd", "w"]}


def test_runset_declared_device_params_are_carried(tmp_path, fake_klayout):
    from klayout_tools.pex_runset import PexRunset
    from test_extract_runset import _inputs

    report = _runset_extract_only(
        tmp_path,
        runset=PexRunset(deck_file=_inputs(tmp_path)[1], device_params={"NMOS": W_L}),
        reference_netlist=_runset_reference(tmp_path, "W=1 L=1 NRD=0.5"),
    )

    assert report["instance_params_not_carried"] == {"NMOS": ["nrd"]}
    assert report["status"] == "not_checked"


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def _cli(tmp_path, *extra: str) -> int:
    return main(
        [
            "pex",
            _inverter_layout(tmp_path / "inv.gds"),
            "--deck",
            "sky130",
            "--pdk",
            "sky130A",
            "--pdk-root",
            _pdk_root(tmp_path),
            "-o",
            str(tmp_path / "out.spice"),
            "--outdir",
            str(tmp_path / "art"),
            "--format",
            "json",
            *extra,
        ]
    )


def test_cli_extract_only_reference_netlist_json_carries_the_field(tmp_path, capsys):
    reference = _schematic_dut(tmp_path / "ref.spice", SYMBOL_PARAMS)

    exit_code = _cli(tmp_path, "--extract-only", "--reference-netlist", reference)

    assert exit_code == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "not_checked"
    assert report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert report["model_mismatch"] is None


def test_cli_bare_extract_only_json_reports_null(tmp_path, capsys):
    _cli(tmp_path, "--extract-only")

    report = json.loads(capsys.readouterr().out)
    assert report["instance_params_not_carried"] is None


def test_cli_text_prints_one_line_only_when_non_empty(tmp_path, capsys):
    reference = _schematic_dut(tmp_path / "ref.spice", SYMBOL_PARAMS)
    _cli(
        tmp_path, "--extract-only", "--reference-netlist", reference, "--format", "text"
    )
    lines = capsys.readouterr().out.splitlines()

    assert f"instance_params_not_carried: {NFET}(nrd, nrs)" in lines
    assert sum(line.startswith("instance_params_not_carried:") for line in lines) == 1


def test_cli_text_omits_the_line_when_empty_or_null(tmp_path, capsys):
    plain = _schematic_dut(tmp_path / "plain.spice")
    _cli(tmp_path, "--extract-only", "--reference-netlist", plain, "--format", "text")
    _cli(tmp_path, "--extract-only", "--format", "text")
    out = capsys.readouterr().out

    assert "instance_params_not_carried" not in out
    assert out.count("status: not_checked") == 2


def test_help_snapshot_and_docs_name_the_field():
    """`klt pex --help` and `docs/cli/pex.md` both document it: the field is
    only useful to a `delta[]` reader who can find it."""
    root = Path(__file__).resolve().parents[1]
    help_text = (root / "tests" / "data" / "cli_help" / "pex.txt").read_text()
    assert help_text.count("instance_params_not_carried") >= 2
    docs = (root / "docs" / "cli" / "pex.md").read_text()
    assert "| `instance_params_not_carried` |" in docs
