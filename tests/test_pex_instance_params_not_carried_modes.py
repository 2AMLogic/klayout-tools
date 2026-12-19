"""Integration and CLI coverage for the PEX call-site parameter disclosure."""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from test_extract import _make_inverter_layout
from test_extract_runset import fake_klayout as fake_klayout
from test_pex import _measurement, _write_gds, _write_harness, _write_request
from test_pex_instance_params_not_carried import NFET, PFET, SYMBOL_PARAMS
from test_pex_runset import CURATED_EXTRACTION_KEYS, W_L
from test_pex_runset import _extract_only as _runset_extract_only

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


def _two_top_run(tmp_path) -> dict:
    """Two drawn inverter cells in one multi-top run, both schematic DUTs
    writing ``SYMBOL_PARAMS`` on their NFET, against the combined extraction."""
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
    return run_pex(
        _write_gds(_two_inverter_layout(), tmp_path / "two.gds"),
        [request],
        "sky130",
        output=str(tmp_path / "out.spice"),
        top=["INVA", "INVB"],
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )


def test_run_pex_multi_top_reports_it_beside_tops(tmp_path, monkeypatch):
    """Two drawn inverter cells in one run: the field describes the combined
    netlist against the one reference, like `model_mismatch` does."""
    _fake_run_sim(monkeypatch)
    report = _two_top_run(tmp_path)

    assert [entry["top"] for entry in report["tops"]] == ["INVA", "INVB"]
    assert report["instance_params_not_carried"] == {NFET: ["nrd", "nrs"]}
    assert report["model_mismatch"] is None
    assert report["status"] == "pass"


def _carry_symbol_params_on_the_second_top(monkeypatch) -> None:
    """Give ``INVB``'s staged NFET card ``SYMBOL_PARAMS``: a top whose cards
    carry a parameter the first top's do not, which the curated engine --
    the same parameters on every top's cards -- cannot write by itself."""
    from klayout_tools import pex_runset

    run_leg = pex_runset.run_extract_leg

    def carrying_leg(*args, **kwargs):
        report = run_leg(*args, **kwargs)
        if kwargs["options"].top == "INVB":
            staged = Path(report["netlist_path"])
            staged.write_text(
                "".join(
                    f"{line} {SYMBOL_PARAMS}\n"
                    if line.startswith("X") and NFET in line
                    else f"{line}\n"
                    for line in staged.read_text().splitlines()
                )
            )
        return report

    monkeypatch.setattr(pex_runset, "run_extract_leg", carrying_leg)


def test_run_pex_multi_top_reads_a_parameter_only_the_second_top_carries(
    tmp_path, monkeypatch
):
    """The combined file's cards, not the first `--top`'s (issue #9422): the
    reference's `nrd`/`nrs` are carried by ``INVB``'s NFET alone, so none is
    named -- and `model_mismatch` still sees the same device multiset."""
    _fake_run_sim(monkeypatch)
    _carry_symbol_params_on_the_second_top(monkeypatch)

    report = _two_top_run(tmp_path)

    assert [entry["top"] for entry in report["tops"]] == ["INVA", "INVB"]
    assert report["instance_params_not_carried"] == {}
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
