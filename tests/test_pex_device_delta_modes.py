"""Integration and CLI coverage for the PEX device-parameter *value*
disclosure (``device_delta``, issue #9409): every ``klt pex`` mode emits
it, it never moves the verdict, and ``--device-equivalence`` is a usage
error when its expression is not arithmetic.

The mode coverage follows ``tests/test_pex_instance_params_not_carried_modes.py``,
whose fixtures this module reuses: a real bound-MOS extraction of
``test_extract._make_inverter_layout`` writes ``L=0.4 W=1`` on the NFET, so
a schematic DUT writing the NFET at another width is the value mismatch,
and one writing it ``L=0.8 W=0.5`` is the geometry-vs-card convention
difference ``--device-equivalence`` exists for.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools._spice_number import parse as _parse_spice_number
from klayout_tools.cli import main
from klayout_tools.pex import run_pex
from test_extract_runset import fake_klayout as fake_klayout
from test_pex import _write_gds, _write_harness
from test_pex_instance_params_not_carried import NFET
from test_pex_instance_params_not_carried_modes import (
    _cli,
    _extract_only,
    _fake_run_sim,
    _inverter_layout,
    _pdk_root,
    _runset_reference,
    _testbench,
    _testbench_run,
    _two_inverter_layout,
)
from test_pex_runset import W_L
from test_pex_runset import _extract_only as _runset_extract_only

#: The extracted NFET is ``L=0.4 W=1``: the same device at another width.
WIDE = "L=0.4 W=1.5"
WIDE_ENTRY = {
    "model": NFET,
    "parameter": "w",
    "reference": ["1.5"],
    "extracted": ["1"],
    "status": "differs",
}


def _schematic_dut(path: Path, nfet: str = "L=0.4 W=1", *, nested: bool = False) -> str:
    """The inverter's schematic DUT with the NFET at ``nfet``'s parameters,
    the PFET as extracted; ``nested`` puts the NFET inside a local leaf cell."""
    if nested:
        head = f".subckt leaf d g s b\nXM1 d g s b {NFET} {nfet}\n.ends\n"
        nfet_card = "XN Y A VGND vsubs leaf"
    else:
        head = ""
        nfet_card = f"X$1 Y A VGND vsubs {NFET} {nfet}"
    path.write_text(
        f"{head}.SUBCKT TOP A VGND VPB VPWR Y Y$1 vsubs\n{nfet_card}\n"
        f"X$2 Y$1 A VPWR VPB sky130_fd_pr__pfet_01v8 L=0.4 W=1\n.ENDS TOP\n"
    )
    return str(path)


# --------------------------------------------------------------------------- #
# `run_pex`, curated engine
# --------------------------------------------------------------------------- #


def test_run_pex_extract_only_without_a_reference_reports_null(tmp_path):
    report = _extract_only(tmp_path)

    assert report["device_delta"] is None
    assert report["status"] == "not_checked"


def test_run_pex_extract_only_names_the_value_that_moved_and_nothing_else_moves(
    tmp_path,
):
    """The parameter is *carried* -- the name disclosure's non-event -- and
    only its value differs, which nothing else in the envelope says."""
    wide = _extract_only(tmp_path, _schematic_dut(tmp_path / "wide.spice", WIDE))
    plain = _extract_only(tmp_path, _schematic_dut(tmp_path / "plain.spice"))

    assert wide["device_delta"] == [WIDE_ENTRY]
    assert plain["device_delta"] == []
    assert wide["instance_params_not_carried"] == {}
    assert wide["model_mismatch"] is None
    assert wide["status"] == plain["status"] == "not_checked"
    assert wide["delta"] == plain["delta"] == []
    assert wide["coverage"] == plain["coverage"]
    assert wide["extraction"] == plain["extraction"]
    assert wide["pin_count_mismatch"] is None


def test_run_pex_extract_only_with_the_extraction_as_reference_reports_empty(
    tmp_path,
):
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

    assert report["device_delta"] == []
    assert report["model_mismatch"] is None


def test_run_pex_measure_command_mode_reports_it_and_keeps_the_verdict(tmp_path):
    report = run_pex(
        _inverter_layout(tmp_path / "inv.gds"),
        [],
        "sky130",
        output=str(tmp_path / "out.spice"),
        artifacts_dir=str(tmp_path / "art"),
        measure_command=_write_harness(tmp_path),
        reference_netlist=_schematic_dut(tmp_path / "ref.spice", WIDE),
        pdk_variant="sky130A",
        pdk_root=_pdk_root(tmp_path),
    )

    assert report["measurement"]["mode"] == "command"
    assert report["device_delta"] == [WIDE_ENTRY]
    assert report["model_mismatch"] is None
    assert report["status"] == "pass"
    assert report["delta"]


def test_run_pex_testbench_mode_reports_it_without_changing_status(
    tmp_path, monkeypatch
):
    _fake_run_sim(monkeypatch)
    wide = _testbench_run(
        tmp_path, _testbench(tmp_path, _schematic_dut(tmp_path / "wide.spice", WIDE))
    )
    plain = _testbench_run(
        tmp_path, _testbench(tmp_path, _schematic_dut(tmp_path / "plain.spice"))
    )

    assert wide["device_delta"] == [WIDE_ENTRY]
    assert plain["device_delta"] == []
    assert wide["status"] == plain["status"] == "pass"
    assert wide["delta"] == plain["delta"]
    assert wide["coverage"] == plain["coverage"]
    assert wide["model_mismatch"] is None


def test_run_pex_flatten_schematic_reads_the_flattened_dut(tmp_path, monkeypatch):
    """A width set on a device nested in a leaf cell is found from the
    flattened DUT; even unflattened the walk, which never mistakes a local
    cell for a device, already sees it -- while `model_mismatch` fires on
    the hierarchy alone."""
    _fake_run_sim(monkeypatch)
    nested = _schematic_dut(tmp_path / "nested.spice", WIDE, nested=True)

    flat_report = _testbench_run(
        tmp_path, _testbench(tmp_path, nested), flatten_schematic=True
    )
    assert flat_report["flatten_schematic"] is True
    assert flat_report["device_delta"] == [WIDE_ENTRY]
    assert flat_report["model_mismatch"] is None

    raw_report = _testbench_run(tmp_path, _testbench(tmp_path, nested))
    assert raw_report["device_delta"] == [WIDE_ENTRY]
    assert raw_report["model_mismatch"]["kind"] == "model_set"


def test_run_pex_multi_top_counts_every_tops_cards(tmp_path, monkeypatch):
    """Two drawn inverter cells in one run: the extracted side is both tops'
    NFET cards against the one reference file, so a value that appears only
    in the second top's schematic is still compared."""
    _fake_run_sim(monkeypatch)

    def request(second_w: str) -> str:
        dut = tmp_path / "two.spice"
        dut.write_text(
            "".join(
                Path(_schematic_dut(tmp_path / f"{name}.spice", f"L=0.4 W={w}"))
                .read_text()
                .replace("TOP", name)
                for name, w in (("INVA", "1"), ("INVB", second_w))
            )
        )
        testbench = _testbench(tmp_path, str(dut))
        Path(testbench).with_name("tb.spice").write_text(
            f'.include "{dut}"\nVdd VPWR 0 DC 1.8\n'
            "X1 A VGND VPB VPWR Y Y$1 vsubs INVA\n"
            "X2 A VGND VPB VPWR Y2 Y$2 vsubs INVB\n"
        )
        return testbench

    def run(reference: str):
        return run_pex(
            _write_gds(_two_inverter_layout(), tmp_path / "two.gds"),
            [reference],
            "sky130",
            output=str(tmp_path / "out.spice"),
            top=["INVA", "INVB"],
            pdk_variant="sky130A",
            pdk_root=_pdk_root(tmp_path),
        )

    same = run(request("1"))
    assert [entry["top"] for entry in same["tops"]] == ["INVA", "INVB"]
    assert same["device_delta"] == []
    assert same["model_mismatch"] is None
    assert same["status"] == "pass"

    wide = run(request("1.5"))
    assert wide["device_delta"] == [
        {
            "model": NFET,
            "parameter": "w",
            "reference": ["1", "1.5"],
            "extracted": ["1", "1"],
            "status": "differs",
        }
    ]
    assert wide["status"] == "pass"


# --------------------------------------------------------------------------- #
# `klt pex --engine klayout-runset`
# --------------------------------------------------------------------------- #


def test_runset_parameterless_cards_share_no_parameter_to_compare(
    tmp_path, fake_klayout
):
    """Without `--device-param` the runset writes `X1 A B C D NMOS`: every
    reference parameter is one-sided, which is the name disclosure's report."""
    report = _runset_extract_only(
        tmp_path, reference_netlist=_runset_reference(tmp_path, "W=1 L=1 NRD=0.5")
    )

    assert report["extraction"]["engine"] == "klayout-runset"
    assert report["device_delta"] == []
    assert report["instance_params_not_carried"] == {"NMOS": ["l", "nrd", "w"]}


def test_runset_declared_device_params_are_compared_by_value(tmp_path, fake_klayout):
    from klayout_tools.pex_runset import PexRunset
    from test_extract_runset import _inputs

    runset = PexRunset(deck_file=_inputs(tmp_path)[1], device_params={"NMOS": W_L})
    assert _runset_extract_only(tmp_path, runset=runset)["device_delta"] is None

    # The fake runset writes the drawn geometry, suffixed: `X$1 ... NMOS l=0.2u w=0.4u`.
    card = re.search(
        r"^X[$][0-9]+ .*?NMOS(.*)$",
        (tmp_path / "out.spice").read_text(),
        re.MULTILINE,
    )
    written = dict(re.findall(r"(\w+)=(\S+)", card.group(1)))
    assert set(written) == {"l", "w"}
    same = _runset_extract_only(
        tmp_path,
        runset=runset,
        reference_netlist=_runset_reference(
            tmp_path, f"W={written['w']} L={written['l']} NRD=0.5"
        ),
    )
    assert same["device_delta"] == []
    assert same["instance_params_not_carried"] == {"NMOS": ["nrd"]}

    doubled = f"{_parse_spice_number(written['l']) * 2:g}"
    other = _runset_extract_only(
        tmp_path,
        runset=runset,
        reference_netlist=_runset_reference(
            tmp_path, f"W={written['w']} L={doubled} NRD=0.5"
        ),
    )
    assert other["device_delta"] == [
        {
            "model": "NMOS",
            "parameter": "l",
            "reference": [doubled],
            "extracted": [written["l"]],
            "status": "differs",
        }
    ]
    assert other["status"] == "not_checked"


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def test_cli_extract_only_reference_netlist_json_carries_the_field(tmp_path, capsys):
    exit_code = _cli(
        tmp_path,
        "--extract-only",
        "--reference-netlist",
        _schematic_dut(tmp_path / "ref.spice", WIDE),
    )

    assert exit_code == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "not_checked"
    assert report["device_delta"] == [WIDE_ENTRY]
    assert report["model_mismatch"] is None


def test_cli_bare_extract_only_json_reports_null(tmp_path, capsys):
    _cli(tmp_path, "--extract-only")

    report = json.loads(capsys.readouterr().out)
    assert report["device_delta"] is None


def test_cli_text_prints_one_line_per_entry_and_nothing_when_empty_or_null(
    tmp_path, capsys
):
    _cli(
        tmp_path,
        "--extract-only",
        "--reference-netlist",
        _schematic_dut(tmp_path / "wide.spice", WIDE),
        "--format",
        "text",
    )
    _cli(
        tmp_path,
        "--extract-only",
        "--reference-netlist",
        _schematic_dut(tmp_path / "plain.spice"),
        "--format",
        "text",
    )
    _cli(tmp_path, "--extract-only", "--format", "text")
    lines = capsys.readouterr().out.splitlines()

    assert f"device_delta: {NFET}.w  [differs]  reference=[1.5]  extracted=[1]" in (
        lines
    )
    assert sum(line.startswith("device_delta:") for line in lines) == 1
    assert sum(line == "status: not_checked" for line in lines) == 3


def test_cli_device_equivalence_reads_two_conventions_as_one_device(tmp_path, capsys):
    """The motivating case end to end: a schematic NFET twice as wide and
    half as long as the layout's. Parameter by parameter that is two
    differences; through `w*l` it is the same device, through `w-l` not."""
    reference = _schematic_dut(tmp_path / "ref.spice", "L=0.8 W=0.5")
    common = ("--extract-only", "--reference-netlist", reference)

    _cli(tmp_path, *common, "--device-equivalence", f"{NFET}:w*l")
    report = json.loads(capsys.readouterr().out)
    assert report["device_delta"] == [
        {
            "model": NFET,
            "parameter": "w*l",
            "reference": [0.4],
            "extracted": [0.4],
            "status": "equal",
        }
    ]
    assert report["status"] == "not_checked"

    _cli(tmp_path, *common, "--device-equivalence", f"{NFET}:w-l")
    report = json.loads(capsys.readouterr().out)
    (entry,) = report["device_delta"]
    assert (entry["model"], entry["parameter"], entry["status"]) == (
        NFET,
        "w-l",
        "differs",
    )
    assert entry["reference"] == pytest.approx([-0.3])
    assert entry["extracted"] == pytest.approx([0.6])

    _cli(
        tmp_path,
        *common,
        "--device-equivalence",
        f"{NFET}:w*l",
        "--format",
        "text",
    )
    assert f"device_delta: {NFET}.w*l  [equal]  reference=[0.4]  extracted=[0.4]" in (
        capsys.readouterr().out.splitlines()
    )


@pytest.mark.parametrize("mode", ["--extract-only", "--dry-run --extract-only"])
@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_malformed_device_equivalence_is_a_usage_error_not_a_traceback(
    tmp_path, capsys, mode, fmt
):
    """Refused inside `run()` before any file is read: the documented error
    envelope and exit 2, never a traceback and never a partial run."""
    envelope = tmp_path / "envelope.json"
    exit_code = main(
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
            "--envelope-out",
            str(envelope),
            "--device-equivalence",
            "nfet:__import__('os').system('x')",
            *mode.split(),
            "--format",
            fmt,
        ]
    )

    assert exit_code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    assert "device-equivalence" in captured.err
    if fmt == "json":
        error = json.loads(captured.err)["error"]
        assert error["command"] == "pex"
        assert error["code"] == "pex_device_equivalence_invalid"
    assert (
        json.loads(envelope.read_text())["error"]["code"]
        == "pex_device_equivalence_invalid"
    )
    assert not (tmp_path / "out.spice").exists()
    assert not (tmp_path / "art").exists()


def test_help_snapshot_and_docs_name_the_field():
    """`klt pex --help` and `docs/cli/pex.md` both document it: the field is
    only useful to a `delta[]` reader who can find it."""
    root = Path(__file__).resolve().parents[1]
    help_text = (root / "tests" / "data" / "cli_help" / "pex.txt").read_text()
    assert "--device-equivalence MODEL:EXPR" in help_text
    assert help_text.count("device_delta") >= 2
    docs = (root / "docs" / "cli" / "pex.md").read_text()
    assert "| `device_delta` |" in docs
    assert "--device-equivalence" in docs
