"""Tests for layout protocol 2.0.0 (issue #10783): the same agent with and
without klt, and the run rules that bind a score to both toolchains.

These tests are synthetic and credential-free. The independent Magic and
Netgen checkers are tested in ``test_design_agent_benchmark_external.py``.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import design_agent_benchmark as dab  # noqa: E402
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
