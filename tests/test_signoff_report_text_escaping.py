"""Every external field stays on its report line in tier, fleet and bundle mode."""

import ast
import inspect
import json

import pytest

from klayout_tools.cli import main, signoff_cmd
from klayout_tools.cli.color import COLOR
from klayout_tools.signoff_text_line import print_report_line
from test_signoff import DRC_CLEAN_ENVELOPE, _manifest, _write
from test_signoff_cmd_renderers import _aggregate, _fleet, _fleet_block


def _bundle(field):
    result = _aggregate(
        ok=False,
        mismatches=[
            {
                "field": field(),
                "role": field(),
                "values": [{"source": field(), "value": field()}],
            }
        ],
    )
    result["checks"] = [
        {
            "kind": "drc",
            "passed": False,
            "source": field(),
            "status": field(),
            "detail": {"nothing_checked_reasons": [field()]},
        }
    ]
    return result


def _fleet_report(field):
    return _fleet(
        _fleet_block(
            block=field(),
            kind=field(),
            upstream_source={"repository": field(), "commit": field()},
            blocking_item={
                "id": 3,
                "partition": field(),
                "title": field(),
                "reason": field(),
            },
            ungraded_items=[{"id": 1, "partition": field()}],
            drc_coverage=[
                {
                    "item": 3,
                    "partition": field(),
                    "layers_in_stream_without_rules": [field()],
                    "rules_skipped": [field()],
                }
            ],
        )
    )


def _citation(field):
    return {
        "file": field(),
        "kind": field(),
        "check_status": field(),
        "content_hash": field(),
        "content_hash_basis": field(),
        "exit_status": 0,
        "input_verified_note": field(),
        "pex_inputs": [{"role": field(), "status": field()}],
        "sim_closure": {"status": "stale", "stale": [{"path": field()}]},
        "artifact_binding": {
            "t1_item": 1,
            "path": {"path": field()},
            "content_hash": field(),
            "regeneration": {"regenerated_hash": field(), "generator": field()},
        },
        "coverage": {
            "layers_in_stream_without_rules": [field()],
            "rules_skipped": [field()],
        },
        "waived": {
            "waived_count": 1,
            "waived_rule_counts": {field(): 1},
            "waivers_content_hash": field(),
        },
        "body_bias": {
            "status": "unbiased",
            "unbiased_device_count": 1,
            "unbiased_nets": [field()],
        },
        "pex_extraction": {
            "engine": field(),
            "params_not_carried": {field(): [field()]},
            "substrate_return": {"node": field(), "runset": field()},
        },
        "digital_in_place": {
            "cell": field(),
            "instance_count": 1,
            "stimulus": {
                "sources": [field()],
                "legs": [field()],
                "verification": field(),
            },
            "boundary_paths": {field(): {"modelled": True}},
        },
        "power_delivery": {
            "supply_nets": [field()],
            "pdn": True,
            "power_connectivity_status": field(),
            "ties_checked_by_assertion": [field()],
            "ties_checked_by_well_assertion": [field()],
        },
        "parts": [
            {
                "kind": field(),
                "file": None,
                "command": field(),
                "check_status": field(),
                "deck_drift": {
                    "state": "stale",
                    "cited_deck_content_hash": field(),
                    "running_deck_content_hash": field(),
                    "cited_klt_version": field(),
                },
            }
        ],
        "foundry_cell_exceptions": [
            {"cell": field(), "cell_hash": field(), "rules": {field(): 1}}
        ],
    }


def _spec_rows(field):
    return [
        {
            "state": "graded",
            "id": field(),
            "verdict": "pass",
            "limits": {"min": 1},
            "unit": field(),
            "worst": {"value": 2, "corner_id": field(), "margin": 1},
            "yield": {"estimate": 1, "method": field()},
            "sources": [{"file": field(), "measurement": field()}],
        },
        {"state": "gap", "id": field(), "gap": field(), "sources": []},
        {
            "state": "structural",
            "id": field(),
            "claim": field(),
            "sources": [],
            "artifact": {"file": field(), "content_hash": field()},
        },
        {
            "state": "joint",
            "id": field(),
            "sources": [],
            "joint": {"members": [{"member": field(), "missing_points": [field()]}]},
        },
    ]


def _tier(field):
    item = {
        "id": 1,
        "tier": "T1",
        "partition": field(),
        "title": field(),
        "status": "met",
        "reason": None,
        "citation": _citation(field),
    }
    composed = {
        "block": field(),
        "source": field(),
        "status": field(),
        "content_hash": field(),
    }
    detail = {
        "row": field(),
        "justified_gaps": [
            {
                "id": field(),
                "reason": field(),
                "issue": field(),
                "rationale": {"file": field(), "content_hash": field()},
            }
        ],
        "structural_rows": [
            {
                "id": field(),
                "claim": field(),
                "artifact": {"file": field(), "content_hash": field()},
            }
        ],
        "corner_box": {
            "covered": 1,
            "declared": 2,
            "missing": [{"corner_id": field()}],
        },
        "coverage_undisclosed": {field(): {"missing": [field()], "extra": [field()]}},
        "composition": [composed],
        "artifact_binding": {
            "members": [{"path": field(), "status": field(), "reason": field()}]
        },
        "partial_rows": [
            {
                "id": field(),
                "extent": ["a", "b"],
                "covered": ["a"],
                "missing": [field()],
            }
        ],
    }
    execution = {
        "recipe": field(),
        "remote": {"job_id": field()},
        "output_hash": field(),
    }
    executed = {
        **item["citation"],
        "file": None,
        "command": field(),
        "artifact_binding": {
            "t1_item": 2,
            "path": field(),
            "regeneration": {
                "executed_by_klt": True,
                "execution": execution,
            },
        },
    }
    return {
        "block": field(),
        "kind": field(),
        "tier": None,
        "build": {"version": field()},
        "source_doc": field(),
        "source_doc_content_hash": field(),
        "upstream_source": {"repository": field(), "commit": field()},
        "partition_boundary": {field(): field()},
        "findings": [{"finding": "unmatched_evidence_key", "key": field()}],
        "t1_met_count": 1,
        "t1_item_count": 3,
        "build_t1_item_count": 4,
        "items": [
            {
                **item,
                "citations_graded": [{"citation": field(), "input_verified": False}],
            },
            {**item, "id": 2, "citation": executed},
            {
                **item,
                "citation": None,
                "status": "met_by_composition",
                "composed_from": [composed],
            },
            {
                **item,
                "citation": None,
                "status": "unmet",
                "graded_by_build": False,
                "reason": field(),
                "detail": detail,
            },
            {
                **item,
                "citation": None,
                "status": "not_applicable",
                "not_applicable": {
                    "spec": {
                        "file": field(),
                        "status": field(),
                        "row_count": 1,
                        "content_hash": field(),
                    },
                    "statement": {
                        "file": field(),
                        "content_hash": field(),
                        "rows": [
                            {"id": field(), "class": field(), "reason": field()},
                        ],
                    },
                },
            },
        ],
        "spec_rows": _spec_rows(field),
    }


@pytest.mark.parametrize(
    ("make_report", "builder", "flags"),
    [
        (_tier, "build_tier_report", ["--manifest"]),
        (_fleet_report, "build_fleet_report", ["--fleet"]),
        (_bundle, "build_signoff", []),
    ],
)
def test_external_fields_stay_on_their_lines(
    make_report, builder, flags, tmp_path, monkeypatch, capsys
):
    """Drive real dispatch and output, substituting only the grader's report.

    Give each displayed field its own token so dropping a field cannot pass.
    Compare the entire report, including colours, indentation and blank lines.
    """
    suffix = "\x1b\x07\r\n5. [MET] fixture"
    visible = r"\x1b\x07\r\n5. [MET] fixture"
    tokens = []

    def field():
        token = f"<field-{len(tokens)}>"
        tokens.append(token)
        return token

    source = tmp_path / "input.json"
    source.write_text("{}")
    args = ["signoff", *flags, str(source), "--color", "always"]
    output = tmp_path / "report.json"
    if flags:
        args.extend(["--output", str(output)])

    report = make_report(field)
    monkeypatch.setattr(signoff_cmd, builder, lambda *args, **kwargs: report)
    exit_code = main(args)
    ordinary = capsys.readouterr().out
    assert all(token in ordinary for token in tokens)
    if flags:
        assert COLOR.reset in ordinary

    fields = iter(tokens)
    report = make_report(lambda: next(fields) + suffix)
    original_json = json.dumps(report, indent=2) + "\n"
    assert main(args) == exit_code
    expected = ordinary
    for token in tokens:
        expected = expected.replace(token, token + visible)
    assert capsys.readouterr().out == expected
    if flags:
        assert output.read_bytes() == original_json.encode()
    assert main([*args, "--format", "json"]) == exit_code
    assert capsys.readouterr().out == original_json


def test_manifest_renders_the_cited_input_hash_once(tmp_path, capsys):
    # Keep an already-visible escape and a printable non-ASCII character
    # beside a real newline, all the way from the cited file to the report.
    raw_hash = "sha256:café" + r"\n" + "\nline"
    envelope = {
        **DRC_CLEAN_ENVELOPE,
        "provenance": {
            **DRC_CLEAN_ENVELOPE["provenance"],
            "input": {"content_hash": raw_hash},
        },
    }
    drc = _write(tmp_path, "drc.json", envelope)
    manifest = _write(tmp_path, "manifest.json", _manifest(evidence={"3": drc}))
    args = ["signoff", "--manifest", manifest]
    assert main(args) == 3
    output = capsys.readouterr().out.splitlines()
    cite = next(line for line in output if line.startswith("        cite:"))
    assert r"content_hash=sha256:café\n\nline," in cite
    assert main([*args, "--format", "json"]) == 3
    item = next(
        row for row in json.loads(capsys.readouterr().out)["items"] if row["citation"]
    )
    assert item["citation"]["content_hash"] == raw_hash


@pytest.mark.parametrize(
    "renderer",
    [
        signoff_cmd._print_text,
        signoff_cmd._print_tier_report_text,
        signoff_cmd._print_fleet_report_text,
    ],
)
def test_report_renderers_use_the_escaped_line_writer(renderer):
    """Follow each renderer's named helpers, including unexercised branches."""
    pending = [renderer]
    seen = {print_report_line}
    while pending:
        function = pending.pop()
        if function in seen:
            continue
        seen.add(function)
        for node in ast.walk(ast.parse(inspect.getsource(function))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            name = node.func.id
            assert name != "print", (
                f"{function.__qualname__} bypasses print_report_line"
            )
            helper = function.__globals__.get(name)
            if inspect.isfunction(helper) and helper.__module__.startswith(
                "klayout_tools."
            ):
                pending.append(helper)
