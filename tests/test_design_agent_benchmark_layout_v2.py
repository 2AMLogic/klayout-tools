"""Tests for layout protocol 2.0.0 (issue #10783): the same agent with and
without klt, its independent Magic and Netgen checkers, and the run rules
that bind a score to both toolchains.

Protocol and run tests are synthetic and credential-free. The corpus and
checker tests need Magic, Netgen and the sky130A PDK and skip without them;
none needs an agent or a credential.
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import design_agent_benchmark as dab  # noqa: E402
import design_agent_benchmark_external as ext  # noqa: E402
import design_agent_benchmark_layout as layout  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent
FIXTURES = REPO_ROOT / "benchmarks" / "design-agent" / "layout-corpus"
SHA = "0" * 64
WAIVES = ("LU.2", "LU.3", "nwell.4", "diff/tap.8")


@pytest.fixture(scope="module")
def protocol() -> dict[str, Any]:
    return layout.load_protocol(layout.DEFAULT_V2_PROTOCOL_PATH)


@pytest.fixture(scope="module")
def task() -> dict[str, Any]:
    return json.loads((FIXTURES / "nfet-unit" / "task.json").read_text())


def _errors(result: dict[str, Any]) -> str:
    assert not result["valid"], "expected the document to be rejected"
    return "\n".join(result["errors"])


# --------------------------------------------------------------------------
# Protocol document
# --------------------------------------------------------------------------


def test_shipped_v2_protocol_is_valid_and_v1_is_unchanged() -> None:
    v2 = layout.load_protocol(layout.DEFAULT_V2_PROTOCOL_PATH)
    assert layout.validate_protocol(v2)["valid"]
    assert layout.protocol_major(v2) == 2 and layout.protocol_arms(v2) == (
        "klt",
        "bare",
    )
    v1 = layout.load_protocol()
    assert layout.protocol_major(v1) == 1 and layout.validate_protocol(v1)["valid"]


def test_v2_arms_differ_only_in_klt(protocol: dict[str, Any]) -> None:
    klt, bare = (layout._arm(protocol, arm) for arm in ("klt", "bare"))
    assert klt["seed"] is None and bare["seed"] is None
    assert set(klt["phases"][0]["allowed_classes"]) == set(protocol["tool_classes"])
    assert bare["phases"][0]["allowed_classes"] == []
    assert protocol["score"]["relative_to"] == "bare"
    assert protocol["budget"]["per_run"] == {
        "agent_timeout_s": 1800.0,
        "tool_call_budget": 80,
    }


def test_v2_tool_classes_cover_the_whole_cli(protocol: dict[str, Any]) -> None:
    """The klt arm promises every verb: a verb klt has but the protocol does
    not classify would be refused by the shim and invalidate an honest run."""
    from klayout_tools.cli.parser import create_parser

    subparsers = [
        action
        for action in create_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    verbs = set(subparsers[0].choices)
    declared = set(layout._class_of_verb(protocol))
    # ``klt`` itself is not a verb: it is how a bare arm records an attempt
    # whose subcommand it did not recognise.
    declared -= {"klt"}
    assert verbs <= declared, f"unclassified klt verbs: {sorted(verbs - declared)}"
    assert declared <= verbs, f"declared verbs klt lacks: {sorted(declared - verbs)}"


def test_v2_declares_the_model_record_and_the_isolation_model(
    protocol: dict[str, Any],
) -> None:
    assert protocol["model"]["passed_to_agent"] is True
    assert protocol["isolation"]["mechanism"] == "landlock"
    filesystem = protocol["isolation"]["filesystem"]
    assert (
        filesystem["unreadable_in_bare_arm"] and filesystem["unreadable_in_every_arm"]
    )
    assert protocol["tool_recording"]["environment_refusal_exit_code"] == 127
    assert layout.refusal_exit_code(protocol) == 127
    assert layout.artifact_origin(protocol) == "sandbox_deliverable"


def test_v2_declares_the_independent_checkers_and_their_waivers(
    protocol: dict[str, Any],
) -> None:
    independent = protocol["validity"]["independent"]
    assert independent["drc"]["tool"] == "magic"
    assert independent["lvs"]["tool"] == "netgen"
    assert layout.waived_rules(protocol) == WAIVES
    assert all(waive["reason"] for waive in independent["waived_rules"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["arms"][0]["phases"][0]["allowed_classes"].remove("draw"),
        lambda p: p["arms"][1]["phases"][0]["allowed_classes"].append("inspect"),
        lambda p: p["arms"].append(copy.deepcopy(p["arms"][0])),
        lambda p: p["arms"].pop(),
        lambda p: p.update(score={**p["score"], "relative_to": "klt"}),
        lambda p: p["validity"]["independent"]["waived_rules"].append(
            {"rule": "LU.2", "reason": "twice"}
        ),
        lambda p: p["validity"]["independent"]["drc"].update(tool="klt"),
        lambda p: p.update(
            tool_recording={
                k: v
                for k, v in p["tool_recording"].items()
                if k != "environment_refusal_exit_code"
            }
        ),
        lambda p: p.update(protocol_version="1.5.0"),
    ],
)
def test_v2_rejects_a_protocol_that_breaks_its_own_rules(
    protocol: dict[str, Any], mutate: Any
) -> None:
    broken = copy.deepcopy(protocol)
    mutate(broken)
    assert _errors(layout.validate_protocol(broken))


def test_v1_protocol_is_still_judged_by_v1_rules() -> None:
    v1 = layout.load_protocol()
    v1["arms"] = [
        {"id": "klt", "analog": "a", "description": "d", "seed": None, "phases": []},
        {"id": "bare", "analog": "a", "description": "d", "seed": None, "phases": []},
    ]
    assert "is not one of ['draw-only', 'gen-only', 'gen+refine']" in _errors(
        layout.validate_protocol(v1)
    )


# --------------------------------------------------------------------------
# Run records under 2.0.0
# --------------------------------------------------------------------------


def _check(sha: str = "1" * 64) -> dict[str, Any]:
    return {"status": "ok", "gds_sha256": sha, "report_sha256": "2" * 64}


def _v2_run(
    protocol: dict[str, Any], task: dict[str, Any], arm: str = "klt"
) -> dict[str, Any]:
    sha = "3" * 64
    drc, lvs = (
        _check(sha),
        {**_check(sha), "netlist_sha256": task["frozen_netlist"]["sha256"]},
    )
    drc["status"], lvs["status"] = "clean", "match"
    return {
        "schema": "klt.design_agent_benchmark.layout_run/1",
        "run_id": f"nfet-unit.{arm}.stub.r1.a1",
        "protocol_sha256": layout.document_sha256(protocol),
        "task_id": task["id"],
        "task_sha256": layout.document_sha256(task),
        "arm": arm,
        "agent": {
            "id": "stub",
            "provider": "interactive-agent",
            "model": "requested-model",
            "observed_model": "requested-model",
        },
        "replicate": 1,
        "seed_sha256": layout.run_seed_sha256(
            protocol,
            task_id=task["id"],
            task_sha256=layout.document_sha256(task),
            arm=arm,
            agent_id="stub",
            replicate=1,
        ),
        "seed_from": None,
        "tool_calls": [],
        "status": "valid",
        "artifact": {"gds_sha256": sha, "cell_name": "nfet_unit", "selected_round": 1},
        "validity": {
            "drc": drc,
            "lvs": lvs,
            "external": {
                "drc": {"status": "clean", "gds_sha256": sha},
                "lvs": {
                    "status": "match",
                    "gds_sha256": sha,
                    "netlist_sha256": task["frozen_netlist"]["sha256"],
                },
            },
        },
        "score": {"area_um2": 10.0, "utilization": None, "sim_margin": None},
        "usage": None,
        "notes": None,
    }


def test_report_rejects_run_from_before_a_verb_addition(
    protocol: dict[str, Any],
    task: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    revised = copy.deepcopy(protocol)
    revised["tool_classes"]["simulate"].append("example-verb")
    bare = _v2_run(protocol, task, "bare")
    klt = _v2_run(revised, task, "klt")
    assert layout.validate_run(bare, protocol, task)["valid"]

    protocol_path = tmp_path / "protocol.json"
    protocol_path.write_text(json.dumps(revised))
    (tmp_path / "runs.jsonl").write_text(
        "".join(json.dumps(run) + "\n" for run in (bare, klt))
    )
    code = dab.main(
        ["report-layout", "--protocol", str(protocol_path), "--out-dir", str(tmp_path)]
    )
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["integrity"]["rejected_records"] == [
        {
            "run_id": bare["run_id"],
            "errors": ["protocol_sha256 does not match the protocol document"],
        }
    ]
    assert report["provenance"]["protocol_sha256"] == [klt["protocol_sha256"]]
    assert not report["provenance"]["mixed_fingerprints"]
    (comparison,) = report["comparisons"]
    assert comparison["denominator"]["comparable_pairs"] == 0
    assert comparison["excluded"][0]["reason"] == "missing_bare"


@pytest.mark.parametrize("arm", ["klt", "bare"])
def test_valid_v2_run_needs_both_toolchains_to_pass_on_the_scored_gds(
    protocol: dict[str, Any], task: dict[str, Any], arm: str
) -> None:
    run = _v2_run(protocol, task, arm)
    assert layout.validate_run(run, protocol, task)["valid"]
    run["agent"]["observed_model"] = "another-model"
    assert layout.validate_run(run, protocol, task)["valid"]

    missing = _v2_run(protocol, task, arm)
    del missing["validity"]["external"]
    assert "validity.external: required" in _errors(
        layout.validate_run(missing, protocol, task)
    )

    magic = _v2_run(protocol, task, arm)
    magic["validity"]["external"]["drc"].update(
        status="violations", violations={"met1.1": 1}
    )
    assert "external/drc: status is" in _errors(
        layout.validate_run(magic, protocol, task)
    )

    unbound = _v2_run(protocol, task, arm)
    unbound["validity"]["external"]["lvs"]["gds_sha256"] = "9" * 64
    assert "independent lvs report was produced on a different GDS" in _errors(
        layout.validate_run(unbound, protocol, task)
    )

    other_netlist = _v2_run(protocol, task, arm)
    other_netlist["validity"]["external"]["lvs"]["netlist_sha256"] = SHA
    assert "independent lvs compared against a netlist other than" in _errors(
        layout.validate_run(other_netlist, protocol, task)
    )


def test_a_check_klt_passes_but_magic_fails_is_invalid_drc(
    protocol: dict[str, Any], task: dict[str, Any]
) -> None:
    run = _v2_run(protocol, task)
    run["validity"]["external"]["drc"]["status"] = "violations"
    assert "status valid but" not in _errors(layout.validate_run(run, protocol, task))
    run["status"], run["score"] = "invalid_drc", None
    assert layout.validate_run(run, protocol, task)["valid"]

    resized = _v2_run(protocol, task)
    resized["validity"]["external"]["lvs"]["status"] = "mismatch"
    resized["status"], resized["score"] = "invalid_lvs", None
    assert layout.validate_run(resized, protocol, task)["valid"]


def test_bare_arm_records_a_refused_klt_attempt_but_never_a_klt_call(
    protocol: dict[str, Any], task: dict[str, Any]
) -> None:
    attempt = {
        "seq": 1,
        "phase": "build",
        "verb": "drc",
        "class": "verify",
        "exit_code": 127,
    }
    run = _v2_run(protocol, task, "bare")
    run["tool_calls"] = [attempt]
    assert layout.validate_run(run, protocol, task)["valid"]

    ran = _v2_run(protocol, task, "bare")
    ran["tool_calls"] = [{**attempt, "exit_code": 0}]
    assert "cross-arm contamination" in _errors(
        layout.validate_run(ran, protocol, task)
    )


def test_a_run_of_the_other_protocol_major_is_refused(
    protocol: dict[str, Any], task: dict[str, Any]
) -> None:
    run = _v2_run(protocol, task)
    assert "not declared by protocol '1.0.0'" in _errors(
        layout.validate_run(run, layout.load_protocol())
    )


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
