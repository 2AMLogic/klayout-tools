"""SDC comparison and provenance for exception-backed timing evidence."""

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools._sta_multicycle import validate_multicycle_paths
from klayout_tools.post_route_sta import run_sta
from klayout_tools.signoff import build_signoff
from test_post_route_sta import _setup_multi_corner_env, _setup_verilog_success_env
from test_sdc_check import _block
from test_signoff import STA_SINGLE_CORNER_CLEAN_ENVELOPE, _grade_sta_item_5, _write
from test_signoff_sta_constraints import (
    _CC_COMPLETE,
    _CC_INCOMPLETE,
    _sta_with_constraints,
)
from test_sta_multicycle_run import (
    _mcp_stdout,
    _multicycle_constraints,
    _stub_openroad_multicycle,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")
ENTRY = {"from": "bank/a[0]", "through": "mux/Z", "to": "ff*/D", "setup": 4, "hold": 3}
PAIR = [
    "set_multicycle_path -from [get_cells bank/a[0]] -through mux/Z"
    " -to [get_pins ff*/D] -setup 4",
    "set_multicycle_path 3 -hold -from bank/a[0] -to ff*/D -through [get_pins mux/Z]",
]


def drift(tmp_path, lines, entries):
    return _block(tmp_path, "\n".join(lines), clocks=[], multicycle=entries)


def test_sdc_multicycle_matching_and_mismatch_values(tmp_path):
    assert drift(tmp_path, PAIR, [ENTRY])["status"] == "match"
    assert drift(tmp_path, PAIR, [ENTRY])["unchecked"] == []
    (missing,) = drift(tmp_path, PAIR[:1], [ENTRY])["mismatches"]
    assert (missing["bound"], missing["sdc_value"], missing["request_value"]) == (
        "hold",
        None,
        3,
    )
    assert "line" not in missing
    extras = drift(tmp_path, PAIR, [])["mismatches"]
    assert [(r["line"], r["sdc_value"], r["request_value"]) for r in extras] == [
        (1, 4, None),
        (2, 3, None),
    ]
    changed = drift(tmp_path, PAIR, [{**ENTRY, "setup": 5, "hold": 1}])["mismatches"]
    assert [(r["bound"], r["sdc_value"], r["request_value"]) for r in changed] == [
        ("setup", 4, 5),
        ("hold", 3, 1),
    ]
    for field in ("from", "through", "to"):
        rows = drift(tmp_path, PAIR, [{**ENTRY, field: "different"}])["mismatches"]
        assert len(rows) == 4
        assert {r[field] for r in rows} == {ENTRY[field], "different"}
        assert all(
            (r["sdc_value"] is None) != (r["request_value"] is None) for r in rows
        )


def test_sdc_multicycle_get_pins_selector_keeps_bus_brackets(tmp_path):
    entry = {**ENTRY, "through": "mux/Z[0]"}
    lines = [
        "set_multicycle_path -from [get_pins bank/a[0]] -through [get_pins mux/Z[0]]"
        " -to [get_pins ff*/D] -setup 4",
        "set_multicycle_path 3 -hold -from [get_pins bank/a[0]] -to ff*/D"
        " -through mux/Z[0]",
    ]
    out = drift(tmp_path, lines, [entry])
    assert out["status"] == "match"
    assert out["unchecked"] == [] and out["unchecked_supported_count"] == 0
    (changed,) = drift(tmp_path, lines, [{**entry, "setup": 5}])["mismatches"]
    assert (changed["bound"], changed["from"], changed["through"], changed["line"]) == (
        "setup",
        "bank/a[0]",
        "mux/Z[0]",
        1,
    )


def test_repeated_selection_and_optional_through(tmp_path):
    first = {"from": "a", "to": "b", "setup": 3, "hold": 2}
    second = {**first, "setup": 4}
    lines = [
        f"set_multicycle_path {n} -{side} -from a -to b"
        for n, side in [(4, "setup"), (2, "hold"), (3, "setup"), (2, "hold")]
    ]
    assert drift(tmp_path, lines, [first, second])["status"] == "match"
    (row,) = drift(tmp_path, lines[1:], [first, second])["mismatches"]
    assert (row["through"], row["request_value"], row["subject"]) == (None, 4, "a -> b")


@pytest.mark.parametrize(
    "args",
    [
        "2 -to x",
        "2 -start",
        "2 -end",
        "-setup 2 -rise_from y",
        "-setup 2 -reset_path",
        "-setup 2 -from {a b} -to x",
        "-setup 2 -from $a -to x",
        "-setup 2 -from a -to x;puts",
        "-setup 2 -from [get_cells a b] -to x",
        "-setup 2 -from [get_ports a b] -to x",
        "-setup 2 -from a -through [get_ports y] -to x",
        "-setup 2 -from [get_ports a] -from b -to x",
        "-setup 2 -from [all_registers] -to x",
        "-setup 2 -from [get_cells [sample_clock]] -to x",
        "-setup 2 -from a -to [get_pins bank/[sample_clock]/D]",
        "-setup 2 -from a -through [get_pins [sample_clock]] -to x",
        "-setup 2 -from bank/[sample_clock] -to x",
        "-setup 2 -from a -from b -to x",
        "-setup -hold 2 -from a -to b",
        "-setup 0 -from a -to b",
        "-hold 1.5 -from a -to b",
    ],
)
def test_unchecked_multicycle_suppresses_only_inferred_absence(tmp_path, args):
    out = drift(
        tmp_path, [PAIR[0], "set_multicycle_path " + args], [{**ENTRY, "setup": 5}]
    )
    (unchecked,) = out["unchecked"]
    assert unchecked["line"] == 2 and unchecked["reason"]
    (different,) = out["mismatches"]
    assert (different["line"], different["sdc_value"], different["request_value"]) == (
        1,
        4,
        5,
    )


@pytest.mark.parametrize(
    "prepare", [_setup_verilog_success_env, _setup_multi_corner_env]
)
def test_response_hashes_loaded_request_and_compares_sdc(
    tmp_path, monkeypatch, prepare
):
    path = Path(prepare(tmp_path, monkeypatch, constraints=_multicycle_constraints()))
    _stub_openroad_multicycle(monkeypatch, _mcp_stdout(5.4, -0.5, 2.3))
    request = json.loads(path.read_bytes())
    request["sdc_check"] = {"path": "constraints.sdc"}
    (tmp_path / "constraints.sdc").write_text(
        "create_clock -period 1 [get_ports clk]\n"
    )
    observed = []
    for field, value in [(None, None), ("from", "other/Q"), ("setup", 5)]:
        if field:
            request["constraints"]["multicycle_paths"][0][field] = value
        path.write_text(json.dumps(request, indent=2))
        report = run_sta(str(path))
        canonical = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        digest = report["provenance"]["request_sha256"]
        assert digest == hashlib.sha256(canonical).hexdigest()
        assert (
            len(
                [
                    r
                    for r in report["sdc_drift"]["mismatches"]
                    if r["command"] == "set_multicycle_path"
                ]
            )
            == 2
        )
        observed.append((digest, report["provenance"]["input"]["content_hash"]))
    assert len({d for d, _ in observed}) == 3 and len({h for _, h in observed}) == 1
    path.write_text(json.dumps(request, sort_keys=True))
    assert run_sta(str(path))["provenance"]["request_sha256"] == observed[-1][0]


def test_sta_citation_discloses_each_graded_corner(tmp_path):
    doc = _sta_with_constraints([_CC_COMPLETE, _CC_INCOMPLETE])
    doc["provenance"] = {**doc["provenance"], "request_sha256": "a" * 64}
    row = {"index": 0, **ENTRY}
    for c in doc["corners"]:
        c["multicycle_paths"] = [{**row, "matched_endpoints": 1}]
    expected = {
        "request_sha256": "a" * 64,
        "corners": [
            {"corner": c["corner"], "multicycle_paths": [row]} for c in doc["corners"]
        ],
    }
    detail = build_signoff([_write(tmp_path, "report.json", doc)])["checks"][0][
        "detail"
    ]
    assert detail["applied_exceptions"] == expected
    item = _grade_sta_item_5(tmp_path, doc)
    assert item["status"] == "met"
    assert item["detail"]["applied_exceptions"] == expected
    assert item["citation"]["detail"]["applied_exceptions"] == expected
    assert (
        _grade_sta_item_5(tmp_path, doc, require_complete_constraints=True)["status"]
        == "unmet"
    )


def test_flat_legacy_and_malformed_disclosure(tmp_path):
    def detail(doc):
        return build_signoff([_write(tmp_path, "flat.json", doc)])["checks"][0][
            "detail"
        ]

    doc = {**STA_SINGLE_CORNER_CLEAN_ENVELOPE}
    assert "applied_exceptions" not in detail(doc)
    assert "applied_exceptions" not in detail({**doc, "multicycle_paths": []})
    row = {"index": 0, **ENTRY}
    got = detail({**doc, "multicycle_paths": [row]})["applied_exceptions"]
    assert got == {
        "request_sha256": None,
        "corners": [{"corner": doc.get("corner"), "multicycle_paths": [row]}],
    }
    for malformed in (None, "bad", [{}], [False], [{**row, "setup": True}]):
        assert (
            detail({**doc, "multicycle_paths": malformed})["applied_exceptions"][
                "corners"
            ][0]["multicycle_paths"]
            is None
        )


# -- SDC drift: a qualified entry is compared by selector and edge ------------ #


def _drift(tmp_path, sdc_lines, entry):
    (validated,) = validate_multicycle_paths({"multicycle_paths": [entry]})
    return _block(tmp_path, "\n".join(sdc_lines), clocks=[], multicycle=[validated])


_PLAIN_PAIR = [
    "set_multicycle_path -from a -to b -setup 4",
    "set_multicycle_path 3 -hold -from a -to b",
]


def test_sdc_drift_never_matches_an_unqualified_line_to_a_qualified_entry(tmp_path):
    out = _drift(
        tmp_path,
        _PLAIN_PAIR,
        {"from": "a", "to": "b", "setup": 4, "hold": 3, "from_edge": "rise"},
    )
    assert out["status"] == "drift" and out["unchecked"] == []
    assert {(r["sdc_value"], r["request_value"]) for r in out["mismatches"]} == {
        (None, 4),
        (None, 3),
        (4, None),
        (3, None),
    }
    assert {r["subject"] for r in out["mismatches"]} == {"a (rise) -> b", "a -> b"}


def test_sdc_drift_edge_flag_lines_stay_unchecked_without_a_false_absence(tmp_path):
    edged = [
        "set_multicycle_path -rise_from a -to b -setup 4",
        "set_multicycle_path 3 -hold -rise_from a -to b",
    ]
    entry = {"from": "a", "to": "b", "setup": 4, "hold": 3, "from_edge": "rise"}
    out = _drift(tmp_path, edged, entry)
    assert out["status"] == "match" and out["mismatches"] == []
    assert [u["command"] for u in out["unchecked"]] == ["set_multicycle_path"] * 2
    # ... while a qualified entry the SDC lacks entirely is still reported
    absent = _drift(tmp_path, [], entry)
    assert [r["request_value"] for r in absent["mismatches"]] == [4, 3]


@pytest.mark.parametrize("side,getter", [("from", "get_cells"), ("to", "get_pins")])
def test_sdc_drift_distinguishes_port_and_cell_pin_selectors(tmp_path, side, getter):
    entry = {"from": "a", "to": "b", "setup": 4, "hold": 3}
    name = entry.pop(side)
    entry[f"{side}_port"] = name
    wrong = [
        line.replace(f"-{side} {name}", f"-{side} [{getter} {name}]")
        for line in _PLAIN_PAIR
    ]
    out = _drift(tmp_path, wrong, entry)
    assert out["status"] == "drift" and out["unchecked"] == []
    assert {(r["sdc_value"], r["request_value"]) for r in out["mismatches"]} == {
        (None, 4),
        (None, 3),
        (4, None),
        (3, None),
    }
    assert all(
        r[f"{side}_port"] == name
        for r in out["mismatches"]
        if r["request_value"] is not None
    )
    assert all(r[side] == name for r in out["mismatches"] if r["sdc_value"] is not None)

    matching = [
        line.replace(f"-{side} {name}", f"-{side} [get_ports {name}]")
        for line in _PLAIN_PAIR
    ]
    out = _drift(tmp_path, matching, entry)
    assert (
        out["status"] == "match" and out["mismatches"] == [] and out["unchecked"] == []
    )

    # The inverse mismatch is also visible.
    legacy = {"from": "a", "to": "b", "setup": 4, "hold": 3}
    assert _drift(tmp_path, matching, legacy)["status"] == "drift"


def test_sdc_drift_distinguishes_explicit_ports_from_legacy_bare_selectors(tmp_path):
    entry = {"from_port": "a", "to_port": "b", "setup": 4, "hold": 3}
    out = _drift(tmp_path, _PLAIN_PAIR, entry)
    assert out["status"] == "drift"
    assert len(out["mismatches"]) == 4
    ports = [
        line.replace("-from a", "-from [get_ports a]").replace(
            "-to b", "-to [get_ports b]"
        )
        for line in _PLAIN_PAIR
    ]
    out = _drift(tmp_path, ports, entry)
    assert out["status"] == "match" and not out["mismatches"] and not out["unchecked"]


@pytest.mark.parametrize("side", ["from", "to"])
@pytest.mark.parametrize(
    "expression", ["[sample_clock]", "bus[sample_clock]", "[[sample_clock]]"]
)
def test_sdc_drift_computed_port_pair_is_unchecked(tmp_path, side, expression):
    entry = {"from": "clk_in", "to": "ff", "setup": 2, "hold": 1}
    pair = [
        f"set_multicycle_path {n} -{bound} -from [get_cells clk_in] -to [get_cells ff]"
        for n, bound in [(2, "setup"), (1, "hold")]
    ]
    name = entry.pop(side)
    entry[f"{side}_port"] = name
    lines = ["proc sample_clock {} {return " + name + "}"] + [
        line.replace(f"-{side} [get_cells {name}]", f"-{side} [get_ports {expression}]")
        for line in pair
    ]
    out = _drift(tmp_path, lines, entry)
    assert out["status"] == "match" and out["mismatches"] == []
    assert [(u["command"], u["line"]) for u in out["unchecked"]] == [
        ("proc", 1),
        ("set_multicycle_path", 2),
        ("set_multicycle_path", 3),
    ]


def test_sdc_drift_matches_port_bus_bits(tmp_path):
    entry = {"from_port": "clk_in[0]", "to_port": "out[1][2]", "setup": 2, "hold": 1}
    lines = [
        f"set_multicycle_path {n} -{bound} -from [get_ports clk_in[0]]"
        " -to [get_ports out[1][2]]"
        for n, bound in [(2, "setup"), (1, "hold")]
    ]
    out = _drift(tmp_path, lines, entry)
    assert out["status"] == "match" and not out["mismatches"] and not out["unchecked"]


def test_signoff_discloses_mixed_legacy_and_qualified_exceptions(tmp_path):
    doc = {**STA_SINGLE_CORNER_CLEAN_ENVELOPE}
    legacy = {"index": 0, **ENTRY}
    edged = {**legacy, "index": 1, "from_edge": "fall", "to_edge": "rise"}
    ports = {
        "index": 2,
        "from_port": "a",
        "to_port": "b",
        "through": None,
        "setup": 2,
        "hold": 1,
    }
    rows = [legacy, edged, ports]
    doc["multicycle_paths"] = [{**row, "matched_endpoints": 1} for row in rows]
    detail = build_signoff([_write(tmp_path, "qualified.json", doc)])["checks"][0][
        "detail"
    ]
    assert detail["applied_exceptions"]["corners"] == [
        {"corner": doc.get("corner"), "multicycle_paths": rows}
    ]


@pytest.mark.parametrize(
    "extra", [{"from_port": "a"}, {"from_edge": None}, {"to_edge": "both"}]
)
def test_signoff_qualified_malformed_disclosure_fails_closed(tmp_path, extra):
    doc = {
        **STA_SINGLE_CORNER_CLEAN_ENVELOPE,
        "multicycle_paths": [{"index": 0, **ENTRY, **extra}],
    }
    detail = build_signoff([_write(tmp_path, "invalid.json", doc)])["checks"][0][
        "detail"
    ]
    assert detail["applied_exceptions"]["corners"][0]["multicycle_paths"] is None
