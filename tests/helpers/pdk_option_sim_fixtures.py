"""Shared request/netlist builders for the option-exclusion `klt sim` tests.

Issue #10314's sim-side tests split into three modules (the netlist scan,
the corner sweep, the ``--check-models`` entry point); these are the fixture
install, the two netlists and the request builders they share. The install
itself is ``helpers.pdk_option_fixtures`` (a trimmed gf180mcuD shape).
"""

from __future__ import annotations

import json

from helpers.pdk_option_fixtures import VARIANT, make_option_pdk
from klayout_tools import pdk, sim

#: A request's ``models.lib``, relative to the fixture variant directory.
LIB = "libs.tech/ngspice/sm141064.ngspice"
RUNNER = "libs.tech/klayout/tech/lvs/run_lvs.py"
RES_DECK = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"
MIM_DECK = "libs.tech/klayout/tech/lvs/rule_decks/mimcap_extraction.lvs"

#: The verified 2k high-voltage poly resistor (excluded under `poly_res=1k`)
#: and its 1k counterpart (the selected class), each with its source.
TWO_K = "V1 in 0 1\nXr in 0 0 ppolyf_u_2k_6p0 r_length=10u r_width=2u\n"
ONE_K = "V1 in 0 1\nXr in 0 0 ppolyf_u_1k_6p0 r_length=10u r_width=2u\n"


def store(tmp_path, monkeypatch, **kwargs):
    """A fixture install the ambient resolver finds, and its ``find_pdk``
    payload (what ``klt sim`` resolves for ``models.pdk``)."""
    root = make_option_pdk(tmp_path / "store", **kwargs)
    _isolate_pdk_search(monkeypatch, [root])
    return pdk.find_pdk(variant=VARIANT)


def _isolate_pdk_search(monkeypatch, stores):
    """Point the resolver's search space at ``stores`` and nothing else."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(store) for store in stores])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def write_body(tmp_path, text, name="body.spice"):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return str(tmp_path / name)


def body(tmp_path, text=TWO_K):
    """``write_body`` with the excluded 2k resistor as the default body."""
    return write_body(tmp_path, text)


def _write_request(tmp_path, request, name="request.json"):
    path = tmp_path / name
    path.write_text(json.dumps(request))
    return str(path)


def request(tmp_path, netlist=TWO_K, **overrides):
    """A one-corner local request over ``netlist`` against the fixture PDK."""
    write_body(tmp_path, netlist)
    spec = {
        "netlist": "body.spice",
        "models": {"pdk": VARIANT, "lib": LIB},
        "corners": {"process": ["res_typical"]},
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "current", "expr": "i(v1)"}],
        "options": {"keep_artifacts": False},
    }
    spec.update(overrides)
    return _write_request(tmp_path, spec)


def batch_request(tmp_path, netlist=TWO_K, name="request.json", **overrides):
    """The same request as a ``batch`` backend member named ``name``."""
    write_body(tmp_path, netlist)
    spec = {
        "netlist": "body.spice",
        "models": {"pdk": VARIANT, "lib": LIB},
        "backend": "batch",
        "corners": {"process": ["res_typical"]},
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "current", "expr": "i(v1)"}],
    }
    spec.update(overrides)
    return _write_request(tmp_path, spec, name=name)


def warnings(report):
    """The ``model_option_excluded`` records of a report's top-level list."""
    from klayout_tools.sim_pdk_option_check import MODEL_OPTION_EXCLUDED_CODE

    return [
        entry
        for entry in report.get("diagnostics", [])
        if entry["code"] == MODEL_OPTION_EXCLUDED_CODE
    ]


def install_fake_batch(monkeypatch):
    """Replace the batch dispatch with a fake that runs nothing and reports
    every corner as passed; returns the dispatch log."""
    dispatched = []

    def fake(*, corner_points, **kwargs):
        dispatched.append([point.corner_id for point in corner_points])
        corners = [
            {
                "corner_id": point.corner_id,
                "status": "pass",
                "measurements": [],
                "diagnostics": [],
            }
            for point in corner_points
        ]
        return corners, "46", {"provider": "aws-batch-fleet"}

    monkeypatch.setitem(sim._BACKENDS, "batch", fake)
    return dispatched
