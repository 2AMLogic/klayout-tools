"""Tests for the independent Magic and Netgen checkers of layout protocol
2.0.0 (issue #10783): ``scripts/design_agent_benchmark_external.py``, and the
frozen corpus under them.

The log and netlist parsing tests are synthetic. The corpus tests need Magic,
Netgen and the sky130A PDK and skip without them; none needs an agent or a
credential.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import design_agent_benchmark_external as ext  # noqa: E402
import design_agent_benchmark_layout as layout  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent
FIXTURES = REPO_ROOT / "benchmarks" / "design-agent" / "layout-corpus"
WAIVES = ("LU.2", "LU.3", "nwell.4", "diff/tap.8")


@pytest.fixture(scope="module")
def protocol() -> dict[str, Any]:
    return layout.load_protocol(layout.DEFAULT_V2_PROTOCOL_PATH)


# --------------------------------------------------------------------------
# The independent checkers, without running them
# --------------------------------------------------------------------------


MAGIC_LOG = """Magic 8.3 revision 683 - Compiled on Sun Nov 22 07:12:28 UTC 2026.
Error area #1:
N-diff distance to P-tap must be < 15.0um (LU.2)
Error area #2:
Metal1 width < 0.14um (met1.1)
There aren't that many errors
"""


def test_magic_log_is_counted_per_rule() -> None:
    parsed = ext.parse_magic_drc(MAGIC_LOG)
    assert parsed == {
        "error_count": 2,
        "by_rule": {"LU.2": 1, "met1.1": 1},
        "truncated": False,
    }
    assert ext.parse_magic_drc("Magic 8.3\n")["error_count"] == 0
    capped = ext.parse_magic_drc(MAGIC_LOG, cap=2)
    assert capped["truncated"] is False
    assert ext.parse_magic_drc(MAGIC_LOG.replace(_NO_MORE_LINE, ""), cap=2)["truncated"]


_NO_MORE_LINE = "There aren't that many errors\n"
_STYLE_LINES = 'Loading x.tcl\nDRC style is now "drc(full)"\n'


def test_drc_verdict_waives_only_the_declared_rules() -> None:
    log = _STYLE_LINES + MAGIC_LOG
    clean = ext._drc_verdict(log, 0, WAIVES, 10)
    assert clean["status"] == "violations" and clean["violations"] == {"met1.1": 1}
    assert clean["waived"] == {"LU.2": 1}
    waived = ext._drc_verdict(
        log.replace("Metal1 width < 0.14um (met1.1)", "Metal1 width (met1.1)"),
        0,
        (*WAIVES, "met1.1"),
        10,
    )
    assert waived["status"] == "clean"
    assert (
        ext._drc_verdict("gds read x\nCell y couldn't be read", 0, WAIVES, 10)["status"]
        == "error"
    )
    assert ext._drc_verdict(log, 1, WAIVES, 10)["status"] == "error"


def test_a_reason_without_a_rule_fails_the_check() -> None:
    log = _STYLE_LINES + "Error area #1:\nsomething odd happened\n" + _NO_MORE_LINE
    verdict = ext._drc_verdict(log, 0, ("LU.2",), 10)
    assert verdict["status"] == "violations" and verdict["violations"] == {
        "unparsed": 1
    }


def test_extracted_netlist_is_translated_not_rewritten() -> None:
    spice = """* NGSPICE file created from nfet_unit__flat.ext
.subckt nfet_unit__flat
X0 a_92_0# a_42_n15# a_0_0# SUB sky130_fd_pr__nfet_01v8 ad=0.84 w=2 l=0.5
X1 d g s b sky130_fd_pr__pfet_01v8 w=1.5e-01 l=0.15
Xmos_array_0 SUB mos_array
R0 n1 n2 50
.ends
"""
    out = ext.translate_extracted(spice, "nfet_unit")
    assert out.splitlines() == [
        "* NGSPICE file created from nfet_unit__flat.ext",
        ".subckt nfet_unit",
        "M0 a_92_0# a_42_n15# a_0_0# SUB nfet w=2U l=0.5U",
        "M1 d g s b pfet w=1.5e-01U l=0.15U",
        "Xmos_array_0 SUB mos_array",
        "R0 n1 n2 50",
        ".ends",
    ]
    wrapped = ext.translate_extracted(
        "* Top level circuit pfet_unit\nX0 a b\n.end\n", "pfet_unit"
    )
    assert wrapped.splitlines()[0] == ".subckt pfet_unit"
    with pytest.raises(ext.ExternalCheckError):
        ext.translate_extracted("R0 a b 1\n", "top")


@pytest.mark.parametrize(
    ("console", "status"),
    [
        ("Result: Circuits match uniquely.\nLVS Done.\n", "match"),
        (
            "Netlists match with 1 symmetry.\nResult: Circuits match uniquely.\n",
            "match",
        ),
        ("Result: Circuits match uniquely.\nProperty errors were found.\n", "mismatch"),
        ("Result: Netlists do not match.\n", "mismatch"),
        ("Reading netlist file x\n-1\n", "error"),
    ],
)
def test_netgen_verdict_needs_a_match_without_property_errors(
    console: str, status: str
) -> None:
    assert ext.netgen_verdict(console)["status"] == status


def test_pdk_tool_paths_come_from_the_klt_resolver() -> None:
    with pytest.raises(ext.ExternalCheckError):
        ext.pdk_tool_paths({"variant": "sky130A", "assets": {}})


# --------------------------------------------------------------------------
# The frozen corpus under the independent checkers
# --------------------------------------------------------------------------


def _tools_available() -> bool:
    from klayout_tools import pdk

    try:
        pdk.find_pdk("sky130A")
    except pdk.PdkNotFoundError:
        return False
    return all(shutil.which(tool) for tool in ("magic", "netgen"))


needs_tools = pytest.mark.skipif(
    not _tools_available(), reason="magic, netgen or the sky130A PDK is not installed"
)
CORPUS_TASK_IDS = ("nfet-unit", "pfet-unit", "diff-pair", "five-transistor-ota")


@needs_tools
def test_extract_script_flattens_before_extraction() -> None:
    script = ext.extract_script(Path("in.gds"), "nfet_unit", Path("out.spice"))
    assert script.index("flatten nfet_unit__flat") < script.index("extract all")


@needs_tools
@pytest.mark.parametrize("task_id", CORPUS_TASK_IDS)
def test_references_pass_and_negative_controls_fail_the_independent_checks(
    task_id: str, tmp_path: Path, protocol: dict[str, Any]
) -> None:
    task = json.loads((FIXTURES / task_id / "task.json").read_text())
    gate = layout.check_external_gate(task, REPO_ROOT, tmp_path, protocol)
    assert gate["valid"], gate["errors"]
    assert gate["reference"] == {"drc": "clean", "lvs": "match"}
    verdicts = {c["id"]: (c["drc"], c["lvs"]) for c in gate["negative_controls"]}
    assert verdicts == {"met1-width": (False, True), "resized-device": (True, False)}


@needs_tools
def test_drc_report_binds_itself_to_the_copy_it_checked(tmp_path: Path) -> None:
    from klayout_tools.pdk import find_pdk_for_deck

    report = ext.run_magic_drc(
        FIXTURES / "nfet-unit" / "neg-drc.gds",
        "nfet_unit",
        tmp_path,
        tech=ext.pdk_tool_paths(find_pdk_for_deck("sky130"))["tech"],
        waives=WAIVES,
    )
    assert report["status"] == "violations"
    assert report["violations"] == {"met1.1": 1} and report["waived"] == {"LU.2": 2}
    assert report["gds_sha256"] == ext.file_sha256(
        FIXTURES / "nfet-unit" / "neg-drc.gds"
    )
    assert report["version"] and report["tool"] == "magic"


@needs_tools
def test_v2_corpus_gate_passes(tmp_path: Path, protocol: dict[str, Any]) -> None:
    result = layout.check_corpus(FIXTURES, REPO_ROOT, protocol=protocol)
    assert result["valid"], result["errors"]
    assert all(t["independent"]["valid"] for t in result["tasks"])
