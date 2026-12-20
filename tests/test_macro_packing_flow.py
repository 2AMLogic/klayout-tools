"""The routing and project-check flow a case declares (issue #10005, Phase 4).

``connectivity[]``, ``router`` and ``checks`` name what the legal candidates
of a search are fed through. They are read beside the geometry, reach every
flat case a variant selection reduces a case to, and leave the geometry
oracle's verdict untouched; a malformed declaration gives no verdict.
"""

from __future__ import annotations

import json
import sys
from functools import partial
from pathlib import Path

import pytest

from helpers import macro_packing_variants as fixtures

DATA = fixtures.ROOT / "benchmarks" / "macro-packing"
CASE = DATA / "routed-candidates" / "case.json"
SMALL = DATA / "small-case.json"
FLOW_KEYS = ("connectivity", "router", "checks")
NET = {"net": "sig", "pins": [{"block": "src", "port": "out"}]}
ROUTER = {"layer_role": "metal2", "width_um": 0.42}
LVS = {"deck": "sky130", "reference": "top.spice"}


def _set(path: list, value):
    """A mutation that replaces ``path`` in the case document."""

    def mutate(doc: dict) -> None:
        at = doc
        for key in path[:-1]:
            at = at[key]
        at[path[-1]] = value

    return mutate


def _drop(doc: dict, key: str) -> None:
    doc.pop(key)


def _append_net(doc: dict) -> None:
    doc["connectivity"].append(dict(doc["connectivity"][0]))


def _load(path: Path):
    sys.path.insert(0, str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    return oracle.load_case(path)


def _write(doc: dict, tmp_path: Path) -> Path:
    path = tmp_path / "case.json"
    path.write_text(json.dumps(doc))
    return path


def _error(doc: dict, tmp_path: Path) -> dict:
    proc = fixtures.verify(_write(doc, tmp_path), tmp_path / "none.csv")
    assert (proc.returncode, proc.stdout) == (2, "")
    return json.loads(proc.stderr)["error"]


def test_a_case_without_a_flow_has_none():
    case = _load(SMALL)
    assert (case.connectivity, case.router, case.checks) == ((), None, {})


def test_the_flow_is_read_and_reaches_every_flat_case(monkeypatch):
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_hierarchy as hierarchy

    case = _load(CASE)
    assert [(net.name, net.pins) for net in case.connectivity] == [
        ("sig", (("src", "out"), ("sink", "in")))
    ]
    assert case.router == ROUTER
    assert case.checks == {"drc": {"kind": "drc", "deck": "sky130"}}
    for plan in hierarchy.plans(case):
        assert (plan.case.connectivity, plan.case.router, plan.case.checks) == (
            case.connectivity,
            case.router,
            case.checks,
        )


def test_the_verifier_ignores_the_flow_in_its_verdict(tmp_path):
    """A flow changes no geometry verdict: the same rows score the same."""
    sys.path.insert(0, str(fixtures.SCRIPTS))
    import verify_macro_packing as oracle

    placement = [
        oracle.Placement("cap", 0, 0, 10000, 10000),
        oracle.Placement("sink", 10300, 0, 10000, 10000),
        oracle.Placement("src", 20600, 0, 10000, 10000),
    ]
    doc = json.loads(CASE.read_text())
    with_flow = oracle.verify(_load(_write(doc, tmp_path)), placement)
    for key in FLOW_KEYS:
        doc.pop(key)
    assert oracle.verify(_load(_write(doc, tmp_path)), placement) == with_flow
    assert (with_flow["geometry_legal"], with_flow["target_met"]) == (True, True)
    assert with_flow["open_fraction"] == 6000000 / 306000000


#: ``(mutation, error code, message fragment)``: every one gives no verdict.
DECLARATIONS = [
    (_set(["connectivity"], {}), "invalid_connectivity", "must be an array"),
    (_set(["connectivity"], ["sig"]), "invalid_connectivity", "must be an object"),
    (_set(["connectivity", 0], NET), "invalid_connectivity", "at least two"),
    (
        _set(["connectivity", 0, "pins", 1, "block"], "nope"),
        "invalid_connectivity",
        "unknown",
    ),
    (
        _set(["connectivity", 0, "pins", 0, "port"], "clk"),
        "invalid_connectivity",
        "no port",
    ),
    (
        _set(["connectivity", 0, "waypoints_um"], [[0, 0]]),
        "invalid_connectivity",
        "no field",
    ),
    (_set(["connectivity", 0, "net"], ""), "invalid_name", "non-empty string"),
    (_append_net, "invalid_connectivity", "repeats the net name"),
    (partial(_drop, key="router"), "invalid_router", "needs a router"),
    (_set(["router"], {"width_um": 0.42}), "missing_field", "layer_role"),
    (_set(["router", "width_um"], 0), "invalid_router", "positive finite"),
    (_set(["router", "width_um"], "0.42"), "invalid_router", "must be a number"),
    (_set(["router", "width_um"], True), "invalid_router", "must be a number"),
    (_set(["router"], {**ROUTER, "grid_um": 0.005}), "invalid_router", "no field"),
    (_set(["checks"], {"erc": {"deck": "sky130"}}), "invalid_checks", "no check"),
    (_set(["checks", "drc"], {}), "missing_field", "deck"),
    (_set(["checks", "drc", "deck"], 130), "invalid_name", "non-empty string"),
    (_set(["checks"], {"lvs": {"deck": "sky130"}}), "missing_field", "reference"),
    (_set(["checks"], {"lvs": {**LVS, "pins": []}}), "invalid_checks", "no field"),
]


@pytest.mark.parametrize(("mutate", "code", "message"), DECLARATIONS)
def test_every_declaration_error_gives_no_verdict(tmp_path, mutate, code, message):
    doc = json.loads(CASE.read_text())
    mutate(doc)
    error = _error(doc, tmp_path)
    assert error["code"] == code
    assert message in error["message"]


def test_nets_need_a_router_and_checks_need_nets(tmp_path):
    doc = json.loads(CASE.read_text())
    for key in ("router", "checks"):
        doc.pop(key)
    assert _error(doc, tmp_path)["code"] == "invalid_router"
    doc = json.loads(CASE.read_text())
    doc.pop("connectivity")
    assert _error(doc, tmp_path)["code"] == "invalid_router"
    doc = json.loads(CASE.read_text())
    for key in ("connectivity", "router"):
        doc.pop(key)
    assert _error(doc, tmp_path)["code"] == "invalid_checks"


def test_nets_without_checks_are_routing_only(tmp_path):
    """A case may route without declaring a check to run on the stream."""
    doc = json.loads(CASE.read_text())
    doc.pop("checks")
    case = _load(_write(doc, tmp_path))
    assert (len(case.connectivity), case.router, case.checks) == (1, ROUTER, {})


def test_each_check_may_name_its_own_top(tmp_path):
    doc = json.loads(CASE.read_text())
    doc["checks"] = {
        "drc": {"deck": "sky130", "top": "top"},
        "lvs": {**LVS, "top": "top"},
    }
    assert _load(_write(doc, tmp_path)).checks == {
        "drc": {"kind": "drc", "deck": "sky130", "top": "top"},
        "lvs": {"kind": "lvs", **LVS, "top": "top"},
    }
